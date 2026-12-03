"""Weeks 5–8, SMOOTH version: one tracked surface instead of a flipbook.

Same registration + blended fields as build_weeks5_8_real.py, but the first frame's
surface is carried through every later frame: each vertex is pulled onto that frame's
surface (Newton steps along the field gradient), with tangential relaxation to keep
the mesh even. One mesh + one morph target per frame → the viewer blends continuously;
size grows continuously too (node scale keyed per frame, linear).

    venv/bin/python tools/embryo/build_weeks5_8_track.py <raw scan dir> <out .glb>
"""
import os
import sys
import time

import numpy as np
from scipy import ndimage as ndi
import scipy.sparse as sp

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import scan_morph as sm  # noqa: E402
import scan_tools as st  # noqa: E402
from build_weeks5_8_real import (QGLB, STAGES as REAL_STAGES, LANDMARKS, LABELS, snap, GL, GL_MAX,  # noqa: E402
                                 MM_PER_UNIT, vertex_normals)
import world  # noqa: E402

# the morph starts from week 4's last frame (day 28, cut closed) so the two models meet exactly
STAGES = [("w4", 28.0, "Day 28")] + REAL_STAGES
GL = dict(GL, w4=world.len_mm(28.0))


def size_at(day):
    ds = [s_[1] for s_ in STAGES]; gs = [GL[s_[0]] for s_ in STAGES]
    return float(np.interp(day, ds, gs)) / GL_MAX


def week4_end():
    """Week 4's day-28 embryo, both halves (the ectoderm = outer surface), in the scan frame,
    normalized like the scans (bounding-box centre, longest extent 2)."""
    import build_week3 as w3
    import build_week4b as w4b
    vs, fs = w4b.deform_mesh(w3.geo(21.0)[0]["Ectoderm"], w4b.Deform(28.0), True)
    V, F = np.array(vs), np.array(fs)
    V = np.vstack([V, V * [-1, 1, 1]]); F = np.vstack([F, F[:, ::-1] + len(vs)])
    V = V @ np.array(world.R).T
    c = (V.min(0) + V.max(0)) / 2
    m = float(np.abs(V - c).max())
    WEEK4_FRAME.update(c=c, m=m)
    return (V - c) / m, F


WEEK4_FRAME = {}


def qmul(a, b):
    ax, ay, az, aw = a; bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def slerp(a, b, t):
    a, b = np.array(a), np.array(b)
    if a @ b < 0:
        b = -b
    om = np.arccos(min(1.0, float(a @ b)))
    if om < 1e-6:
        return a
    return (np.sin((1 - t) * om) * a + np.sin(t * om) * b) / np.sin(om)


def root_keys(days):
    """Root transform: on day 28 the model sits exactly in week 4's frame (so the week chips can
    carry the camera across and the two frames match); by day 33 it has righted itself — head up,
    lateral side toward week 4's viewing side (−x). Scale stays constant: growth is the Embryo node's."""
    week4_end()
    c, m = WEEK4_FRAME["c"], WEEK4_FRAME["m"]
    k = m / size_at(28.0)
    qR = world.quat(); q0 = (-qR[0], -qR[1], -qR[2], qR[3])            # scan → week-4 frame
    q1 = (0.0, -np.sin(np.pi / 4), 0.0, np.cos(np.pi / 4))              # rotY(−90°)
    T = tuple(np.array(world.R).T @ c)
    rot = [tuple(slerp(q0, q1, 0.5 - 0.5 * np.cos(np.pi * float(np.clip((d - 28.0) / 5.0, 0, 1))))) for d in days]
    return k, T, rot

PER_DAY = 1.5


def adjacency(n, f):
    e = np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    A = sp.coo_matrix((np.ones(len(e) * 2), (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(n, n)).tocsr()
    A.data[:] = 1
    return A, np.asarray(A.sum(1)).ravel() + 1e-12


def project(v, field, iters=5):
    """Newton steps onto the 0-level of `field` (voxel-unit SDF on the morph grid)."""
    gz = np.array(np.gradient(field.astype(np.float32)))
    for _ in range(iters):
        ij = sm.to_idx(v).T
        phi = ndi.map_coordinates(field, ij, order=1, mode="nearest")
        g = np.stack([ndi.map_coordinates(gz[k], ij, order=1, mode="nearest") for k in range(3)], 1)
        g2 = (g ** 2).sum(1, keepdims=True) + 1e-6
        v = v - (phi[:, None] * g / g2) * sm.VOX
    return v


def advect(p0, u, t, iters=6):
    """Where the start-surface point p0 sits in the blended field at time t: the A-side
    of the blend is A(x + t·u(x)), so solve x + t·u(x) = p0 by fixed-point iteration."""
    x = p0.copy()
    for _ in range(iters):
        ij = sm.to_idx(x).T
        ux = np.stack([ndi.map_coordinates(u[k], ij, order=1, mode="nearest") for k in range(3)], 1)
        x = p0 - t * ux * sm.VOX
    return x


def relax(v, f, A, deg, iters=2, lam=0.5):
    """Tangential Laplacian relaxation (keeps triangles even, doesn't shrink the shape)."""
    for _ in range(iters):
        n = vertex_normals(v, f)
        avg = (A @ v) / deg[:, None]
        d = avg - v
        d -= (d * n).sum(1, keepdims=True) * n
        v = v + lam * d
    return v


def main(raw, out, vox=0.012, decim=0.016):
    sm.VOX = vox
    t0 = time.time()
    if os.path.exists(out + ".track.npz") and "--rebuild" not in sys.argv:      # re-export only
        z = np.load(out + ".track.npz")
        return export(list(z["days"]), list(z["pos"]), z["F"], out)
    S = []
    for key, day, cs in STAGES:
        V, F = week4_end() if key == "w4" else st.aligned(raw, key)
        S.append(sm.sdf(sm.solid(V, F)).astype(np.float32))
    print("sdfs", round(time.time() - t0, 1), flush=True)
    fields = []
    for i in range(len(S) - 1):
        cache = "%s.reg_%s_%s.npz" % (out, STAGES[i][0], STAGES[i + 1][0])
        if os.path.exists(cache):
            z = np.load(cache); u, v = z["u"], z["v"]
        else:
            a, b = S[i][::2, ::2, ::2] / 2, S[i + 1][::2, ::2, ::2] / 2
            uc = sm.demons(b, a, iters=160); vc = sm.demons(a, b, iters=160)
            up = lambda w: np.array([ndi.zoom(c, 2, order=1)[:S[i].shape[0], :S[i].shape[1], :S[i].shape[2]] * 2 for c in w], np.float32)
            u, v = up(uc), up(vc)
            np.savez_compressed(cache, u=u, v=v)
        fields.append((u, v))
        print("registered", STAGES[i][0], round(time.time() - t0, 1), flush=True)
    days, pos = [], []
    V0 = F0 = None
    A = deg = None
    SUB = 8                                            # internal steps between exported frames
    def field(i, t):
        u, v = fields[i]
        return ndi.gaussian_filter((1 - t) * sm.warp(S[i], t * u) + t * sm.warp(S[i + 1], (1 - t) * v), 0.8)
    for i in range(len(S) - 1):
        d0, d1 = STAGES[i][1], STAGES[i + 1][1]
        n = max(2, int(round((d1 - d0) * PER_DAY)))
        last = i == len(S) - 2
        for k in range(n + (1 if last else 0)):
            t = k / n
            if V0 is None:                               # the tracked surface starts here
                vv, ff = sm.surface(field(i, 0.0))
                V0, F0 = sm.decimate(vv, ff, decim)
                A, deg = adjacency(len(V0), F0)
                cur = V0.copy()
            else:
                # small steps from the previous exported frame to this one
                t_prev = (k - 1) / n if k > 0 else None
                steps = [(i, t_prev + (t - t_prev) * j / SUB) for j in range(1, SUB + 1)] if k > 0 else \
                        [(i - 1, (n_prev - 1) / n_prev + (1 / n_prev) * j / SUB) for j in range(1, SUB + 1)]
                for (ii, ts) in steps:
                    fl = field(ii, min(1.0, ts))
                    cur = project(cur, fl, 3)
                    cur = relax(cur, F0, A, deg, 1)
                cur = project(cur, field(i, t), 3)
            days.append(d0 + (d1 - d0) * t); pos.append(cur.copy())
            print("frame day %.2f" % days[-1], flush=True)
        n_prev = n
    np.savez_compressed(out + ".track.npz", days=np.array(days), pos=np.array(pos), F=F0)
    export(days, pos, F0, out)
    print("done", round(time.time() - t0, 1))


def main_reverse(raw, out, vox=0.012, decim=0.016):
    """Like main(), but the tracked surface starts from the LAST stage (CS23, most detailed)
    and is pulled backward: collapsing detail stays clean, while growing new creases from a
    simpler surface folds the mesh into them (slivers along the ventral midline)."""
    sm.VOX = vox
    real = [s_ for s_ in STAGES if s_[0] != "w4"]
    S = [sm.sdf(sm.solid(*st.aligned(raw, k))).astype(np.float32) for k, _, _ in real]
    fields = []
    for i in range(len(S) - 1):
        z = np.load("%s.reg_%s_%s.npz" % (out, real[i][0], real[i + 1][0])); fields.append((z["u"], z["v"]))
    def field(i, t):
        u, v = fields[i]
        return ndi.gaussian_filter((1 - t) * sm.warp(S[i], t * u) + t * sm.warp(S[i + 1], (1 - t) * v), 0.8)
    vv, ff = sm.surface(S[-1])
    cur, F = sm.decimate(vv, ff, decim)
    A, deg = adjacency(len(cur), F)
    SUB = 8
    frames = [(real[-1][1], cur.copy())]
    for i in range(len(S) - 2, -1, -1):
        d0, d1 = real[i][1], real[i + 1][1]
        n = max(2, int(round((d1 - d0) * PER_DAY)))
        for k in range(n - 1, -1, -1):
            t, t_prev = k / n, (k + 1) / n
            for j in range(1, SUB + 1):
                cur = project(cur, field(i, t_prev + (t - t_prev) * j / SUB), 3)
                cur = 0.7 * cur + 0.3 * (A @ cur) / deg[:, None]      # keep collapsing detail smooth
                cur = relax(cur, F, A, deg, 1)
            cur = project(cur, field(i, t), 3)
            frames.append((d0 + (d1 - d0) * t, cur.copy()))
            print("frame day %.2f" % frames[-1][0], flush=True)
    frames.reverse()
    np.savez_compressed(out + ".real.npz", days=np.array([f[0] for f in frames]), pos=np.array([f[1] for f in frames]), F=F)


def bridge(raw, out, real_npz, vox=0.012, steps=48):
    """Days 28 → 33: the tracked CS14 surface (first frame of the real-scan tracking) pulled
    BACKWARD onto week 4's day-28 shape (collapsing detail is well-posed; growing it from the
    simple shape is not). Same mesh as the rest → one continuous morph 28 → 56."""
    sm.VOX = vox
    z = np.load(real_npz)
    days, pos, F = list(z["days"]), list(z["pos"]), z["F"]
    # day-28 target: week 4's closed body, lightly smoothed (its ventral creases would crush and
    # fold the CS14 detail → self-intersecting, flickering patches); week 4's final skin mesh IS
    # this bridge's first frame (written alongside), so the hand-off stays exact
    occ = sm.solid(*week4_end(), close=3)
    for ax in (2, 0):                    # fill the open belly: everything between the outermost walls
        occ = occ | (np.maximum.accumulate(occ, axis=ax) & np.flip(np.maximum.accumulate(np.flip(occ, ax), axis=ax), ax))
    Sa = ndi.gaussian_filter(sm.sdf(occ).astype(np.float32), 2.5)
    Sb = sm.sdf(sm.solid(*st.aligned(raw, "cs14"))).astype(np.float32)
    cache = "%s.reg_w4h_cs14.npz" % out
    if os.path.exists(cache):
        zz = np.load(cache); u, v = zz["u"], zz["v"]
    else:
        a2, b2 = Sa[::2, ::2, ::2] / 2, Sb[::2, ::2, ::2] / 2
        uc = sm.demons(b2, a2, iters=160); vc = sm.demons(a2, b2, iters=160)
        up = lambda w: np.array([ndi.zoom(c, 2, order=1)[:Sa.shape[0], :Sa.shape[1], :Sa.shape[2]] * 2 for c in w], np.float32)
        u, v = up(uc), up(vc)
        np.savez_compressed(cache, u=u, v=v)
    A, deg = adjacency(len(pos[0]), F)
    field = lambda t: ndi.gaussian_filter((1 - t) * sm.warp(Sa, t * u) + t * sm.warp(Sb, (1 - t) * v), 0.8)
    n = int(round(5 * PER_DAY * 1.2))
    cur = pos[0].copy(); out_frames = {}
    for j in range(steps, -1, -1):
        t = j / steps
        cur = project(cur, field(t), 3)
        it = int(round(6 * (1 - t) ** 1.5))
        for _ in range(it):                              # untangle as the detail flattens
            cur = 0.5 * cur + 0.5 * (A @ cur) / deg[:, None]
        cur = relax(project(cur, field(t), 2), F, A, deg, 2 if t < 0.5 else 1)
        for k in range(n):
            if abs(k / n - t) < 0.5 / steps:
                out_frames[k] = project(cur, field(t), 2)
    # week 4's day-28 skin, in week 4's own frame (inverse of the root transform at day 28)
    week4_end(); c, m = WEEK4_FRAME["c"], WEEK4_FRAME["m"]
    skin = (out_frames[0] * m + c) @ np.array(world.R)
    np.savez_compressed(os.path.join(os.path.dirname(__file__), "week4_skin28.npz"), v=skin, f=F)
    bd = [28.0 + 5.0 * k / n for k in range(n)]
    days = bd + days; pos = [out_frames[k] for k in range(n)] + pos
    np.savez_compressed(out + ".track.npz", days=np.array(days), pos=np.array(pos), F=F)
    export(days, pos, F, out)


def export(days, pos, F, out):
    ext = 1.12
    g = QGLB(extent=ext)
    k, T, rot = root_keys(days)
    g.mm = MM_PER_UNIT / k
    root = g.node("Weeks 5-8", s=k, t=[float(x) for x in T])
    g.track(root, "rotation", days, [[float(x) for x in q] for q in rot], "LINEAR")
    base = pos[0]
    m = g.mesh("Embryo", base, F)
    prim = g.j["meshes"][m]["primitives"][0]
    prim["targets"] = []
    for p in pos[1:]:
        dP = ((p - base) / ext).astype(np.float32)
        acc = g.acc(bufferView=g.view(dP.tobytes(), 34962), componentType=5126, count=len(dP), type="VEC3",
                    min=dP.min(0).tolist(), max=dP.max(0).tolist())
        prim["targets"].append({"POSITION": acc})
    g.j["meshes"][m]["weights"] = [0.0] * (len(pos) - 1)
    nd = g.node("Embryo", m, s=ext * size_at(days[0]), parent=root)
    g.track(nd, "weights", days, [1.0 if j == i - 1 else 0.0 for i in range(len(days)) for j in range(len(days) - 1)], "LINEAR")
    g.track(nd, "scale", days, [[ext * size_at(d)] * 3 for d in days], "LINEAR")      # continuous growth
    keys = [s_[1] for s_ in STAGES]
    for name in LABELS:
        tr, sc = [], []
        for day, p in zip(days, pos):
            i = max(0, min(len(keys) - 2, int(np.searchsorted(keys, day, side="right")) - 1))
            t = (day - keys[i]) / (keys[i + 1] - keys[i])
            a = LANDMARKS.get(STAGES[i][0], {}).get(name); b = LANDMARKS.get(STAGES[i + 1][0], {}).get(name)
            if a and b:
                xy, on = ((1 - t) * a[0] + t * b[0], (1 - t) * a[1] + t * b[1]), 1.0
            elif a or b:
                xy, on = a or b, 1.0 if (a and t < 0.5) or (b and t >= 0.5) else 0.0
            else:
                xy, on = (0, 0), 0.0
            q = snap(p, *xy) * size_at(day)
            tr.append([float(c) for c in q]); sc.append([on] * 3)
        na = g.node(name, None, s=1.0, parent=root)
        g.track(na, "translation", days, tr, "LINEAR")
        g.track(na, "scale", days, sc, "STEP")
    stages = [[28, "Day 28 · end of week 4 · ~4.5 mm · C-shaped, neural tube closed"],
              [33, "Day 33 · CS14 · 5–7 mm · arches, limb buds, lens pit"],
              [39, "Day 39 · CS16 · 8–11 mm · hand plate, auricular hillocks"],
              [44, "Day 44 · CS18 · 13–17 mm · digital rays, elbow, eyelid folds"],
              [49, "Day 49 · CS20 · 18–22 mm · fingers separating, arms bent"],
              [56, "Day 56 · CS23 · 27–31 mm · end of the embryonic period"]]
    size = g.write(out, stages)
    print("wrote", out, size, "bytes", len(pos), "frames", len(base), "verts")


if __name__ == "__main__":
    if "--reverse" in sys.argv:                 # reverse <raw> <out>  → <out>.real.npz
        main_reverse(sys.argv[1], sys.argv[2])
    elif "--bridge" in sys.argv:                  # bridge <raw> <out> <real-only .track.npz>
        bridge(sys.argv[1], sys.argv[2], sys.argv[3])
    else:
        main(sys.argv[1], sys.argv[2])
