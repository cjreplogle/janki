"""Fetal period (fertilization day 56 → 266, i.e. gestational weeks 10 → 40), modelled.

No open fetal surface scans exist past the embryonic period, so the fetus is grown
from the REAL day-56 surface (last frame of the weeks 5–8 morph, so the two join
exactly) with a skeleton-driven deformation: a simple skeleton is fitted inside the
surface, every vertex is skinned to nearby bones, and published growth proportions
are applied per age (head shrinks relative to the body ≈ ½ → ¼ of length, limbs —
legs fastest — and trunk lengthen, subcutaneous fat rounds the body from ~28 weeks).
One mesh, morph targets per keyframe → smooth. Two to-scale sections (9–20, 21–40).

    venv/bin/python tools/embryo/build_fetal.py <last weeks5_8 frame .npz> <out dir>
"""
import json
import struct
import sys

import numpy as np

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from build_weeks5_8_real import QGLB, LANDMARKS, snap, vertex_normals  # noqa: E402

GA = lambda w: (w - 2) * 7.0                    # gestational weeks → fertilization days
MM0 = 14.5                                       # mm per model unit at day 56 (weeks 5–8 export)

# crown–rump length (mm) by fertilization day (≈ Robinson/Hadlock, mid values)
CRL = {56: 31, 63: 41, 70: 55, 84: 85, 98: 115, 112: 140, 126: 165, 154: 210, 182: 250,
       210: 290, 238: 320, 266: 360}
# proportions relative to the day-56 embryo
HEAD = {56: 1.0, 70: 0.9, 98: 0.78, 126: 0.7, 182: 0.64, 266: 0.58}     # head size vs body
ARM = {56: 1.0, 70: 1.18, 98: 1.32, 126: 1.42, 182: 1.48, 266: 1.52}
LEG = {56: 1.0, 70: 1.25, 98: 1.6, 126: 1.85, 182: 2.0, 266: 2.15}
TRUNK = {56: 1.0, 70: 1.1, 98: 1.25, 126: 1.35, 182: 1.42, 266: 1.48}
FAT = {56: 1.0, 154: 1.0, 182: 1.08, 210: 1.16, 238: 1.24, 266: 1.3}      # girth (trunk, limbs)

SECTIONS = [("_jk3d_weeks9_20.glb", [56, 63, 70, 84, 98, 112, 126]),
            ("_jk3d_weeks21_40.glb", [126, 154, 182, 210, 238, 266])]

CHECKPOINTS = [
    (GA(10), "GA 10 wk · fetal period begins · midgut returning"),
    (GA(12), "GA 12 wk · ~5.5 cm CRL · external genitalia distinguishable · NT scan (11–14 wk)"),
    (GA(14), "GA 14 wk · 2nd trimester · face more human"),
    (GA(16), "GA 16 wk · ~12 cm · skeleton ossifying · sex visible on ultrasound"),
    (GA(18), "GA 18–20 wk · quickening · anatomy scan (18–22 wk) · vernix + lanugo"),
    (GA(20), "GA 20 wk · ~16.5 cm CRL · ~300 g · halfway"),
    (GA(24), "GA 24 wk · viability threshold · surfactant production begins · ~600 g"),
    (GA(26), "GA 26 wk · eyelids reopen"),
    (GA(28), "GA 28 wk · 3rd trimester · ~1 kg · fat deposition begins"),
    (GA(32), "GA 32 wk · ~1.7 kg · rapid weight gain"),
    (GA(36), "GA 34–36 wk · lungs mature · ~2.6 kg"),
    (GA(37), "GA 37 wk · term"),
    (GA(40), "GA 40 wk · ~3.4 kg · ~50 cm crown–heel · birth"),
]


def tab(d, t):
    ks = sorted(t)
    return float(np.interp(d, ks, [t[k] for k in ks]))


# skeleton inside the day-56 surface (common frame: lateral +z, head +y, face +x).
# bilateral joints listed for z > 0 and mirrored.
J = {"pelvis": (-0.05, -0.5, 0.0), "belly": (-0.02, -0.25, 0.0), "chest": (-0.05, 0.0, 0.0),
     "neck": (-0.03, 0.22, 0.0), "head": (0.05, 0.62, 0.0), "crown": (0.05, 1.0, 0.0)}
JS = {"shoulder": (-0.12, 0.12, 0.28), "elbow": (-0.02, -0.08, 0.3), "wrist": (0.18, 0.0, 0.18),
      "fingers": (0.26, 0.02, 0.12), "hip": (-0.05, -0.55, 0.18), "knee": (0.25, -0.6, 0.2),
      "ankle": (0.28, -0.85, 0.15), "toes": (0.38, -0.88, 0.1)}
# bones: (name, from, to, radius, kind)
TRUNK_B = [("lower trunk", "pelvis", "belly", 0.3, "trunk"), ("mid trunk", "belly", "chest", 0.3, "trunk"),
           ("upper trunk", "chest", "neck", 0.25, "trunk"), ("head", "neck", "crown", 0.37, "head")]
LIMB_B = [("upper arm", "shoulder", "elbow", 0.07, "arm"), ("forearm", "elbow", "wrist", 0.06, "arm"),
          ("hand", "wrist", "fingers", 0.06, "arm"), ("thigh", "hip", "knee", 0.09, "leg"),
          ("shin", "knee", "ankle", 0.07, "leg"), ("foot", "ankle", "toes", 0.06, "leg")]


def joints():
    P = {k: np.array(v, float) for k, v in J.items()}
    for side, sz in (("R", 1), ("L", -1)):
        for k, v in JS.items():
            P[k + side] = np.array([v[0], v[1], v[2] * sz])
    return P


def bones():
    B = list(TRUNK_B)
    for side in ("R", "L"):
        B += [(n + " " + side, a + side, b + side, r, k) for n, a, b, r, k in LIMB_B]
    return B


def seg_dist(V, a, b):
    ab = b - a
    t = np.clip(((V - a) @ ab) / (ab @ ab), 0, 1)
    return np.linalg.norm(V - (a + t[:, None] * ab), axis=1), t


def weights(V, P, B):
    W = []
    for name, a, b, r, kind in B:
        d, _ = seg_dist(V, P[a], P[b])
        fall = 0.035 if kind in ("arm", "leg") else 0.12
        W.append(np.exp(-(np.maximum(0, d - r) / fall) ** 2))
    W = np.array(W).T + 1e-9
    return W / W.sum(1, keepdims=True)


def grown_joints(P, day):
    """New joint positions: trunk lengthens from the pelvis, the head rides on the neck,
    limb segments lengthen from their roots (legs faster than arms)."""
    tr, ar, lg = tab(day, TRUNK), tab(day, ARM), tab(day, LEG)
    Q = {}
    base = P["pelvis"]
    for k in ("pelvis", "belly", "chest", "neck"):
        Q[k] = base + (P[k] - base) * np.array([1, tr, 1])
    hd = tab(day, HEAD)
    for k in ("head", "crown"):
        Q[k] = Q["neck"] + (P[k] - P["neck"]) * hd
    for s in ("R", "L"):
        Q["shoulder" + s] = P["shoulder" + s] + (Q["chest"] - P["chest"]) * 1.0 + (Q["neck"] - P["neck"]) * 0.3
        Q["hip" + s] = P["hip" + s]
        for chain, f in ((("shoulder", "elbow", "wrist", "fingers"), ar), (("hip", "knee", "ankle", "toes"), lg)):
            for a, b in zip(chain, chain[1:]):
                Q[b + s] = Q[a + s] + (P[b + s] - P[a + s]) * f
    return Q


def deform(V, W, P, B, day):
    Q = grown_joints(P, day)
    fat = tab(day, FAT)
    hd = tab(day, HEAD)
    out = np.zeros_like(V)
    for i, (name, a, b, r, kind) in enumerate(B):
        p0, p1, q0, q1 = P[a], P[b], Q[a], Q[b]
        if kind == "head":
            T = q0 + (V - p0) * hd
        else:
            ax = (p1 - p0); L = np.linalg.norm(ax); ax = ax / L
            L2 = np.linalg.norm(q1 - q0); ax2 = (q1 - q0) / L2
            rel = V - p0
            along = rel @ ax
            perp = rel - along[:, None] * ax
            g = fat if kind == "trunk" else (1 + (fat - 1) * 0.7)
            # bones keep their direction here (no re-posing); stretch along, fatten across
            T = q0 + along[:, None] * (L2 / L) * ax2 + perp * g
        out += W[:, i:i + 1] * T
    return out


def build(frame_npz, out_dir):
    z = np.load(frame_npz)
    V, F = z["v"].astype(float), z["f"]
    P, B = joints(), bones()
    W = weights(V, P, B)
    # label anchors on the day-56 surface (from the weeks 5–8 landmarks, CS23)
    L = LANDMARKS["cs23"]
    anchors = {n: snap(V, *xy) for n, xy in L.items()}
    for sec_file, days in SECTIONS:
        shapes = [deform(V, W, P, B, d) for d in days]
        ext = max(np.abs(s).max() for s in shapes) * 1.02
        g = QGLB(extent=ext)
        root = g.node("Fetus")
        base = shapes[0]
        # mesh with morph targets (float deltas)
        m = g.mesh("Fetus", base, F)
        prim = g.j["meshes"][m]["primitives"][0]
        prim["targets"] = []
        for s in shapes[1:]:
            dP = ((s - base) / ext).astype(np.float32)        # same (normalized) space as POSITION
            acc = g.acc(bufferView=g.view(dP.tobytes(), 34962), componentType=5126, count=len(dP), type="VEC3",
                        min=dP.min(0).tolist(), max=dP.max(0).tolist())
            prim["targets"].append({"POSITION": acc})
        g.j["meshes"][m]["weights"] = [0.0] * (len(shapes) - 1)
        nd = g.node("Fetus", m, s=ext, parent=root)
        # weights: one-hot per keyframe, linear in between
        wk = []
        for i, d in enumerate(days):
            wk.append([1.0 if j == i - 1 else 0.0 for j in range(len(days) - 1)])
        g.track(nd, "weights", days, [x for w in wk for x in w], "LINEAR")
        # to scale: node scale so the fetus's length = CRL(day)
        # normalise: the section's last keyframe spans its own height in units; earlier ones smaller
        last_gl = shapes[-1][:, 1].max() - shapes[-1][:, 1].min()
        mm_per_unit = tab(days[-1], CRL) / (last_gl)                # mm per (scaled) model unit
        sc = []
        for d, s in zip(days, shapes):
            gl = s[:, 1].max() - s[:, 1].min()
            sc.append((tab(d, CRL) / mm_per_unit) / gl * ext)
        g.track(nd, "scale", days, [[x, x, x] for x in sc], "LINEAR")
        for name, p in anchors.items():
            tr = []
            for d, s, x in zip(days, shapes, sc):
                pv = deform(p[None, :], weights(p[None, :], P, B), P, B, d)[0] * (x / ext)
                tr.append([float(c) for c in pv])
            na = g.node(name, None, s=1.0, parent=root)
            g.track(na, "translation", days, tr, "LINEAR")
        stages = [[d, n] for d, n in CHECKPOINTS if days[0] - 1e-6 <= d <= days[-1] + 1e-6]
        if not stages or stages[0][0] > days[0]:
            stages.insert(0, [days[0], "GA %d wk" % round(days[0] / 7 + 2)])
        g.mm = mm_per_unit
        size = g.write(out_dir + "/" + sec_file, stages)
        print("wrote", sec_file, size, "bytes", "mm/unit %.1f" % mm_per_unit)


if __name__ == "__main__":
    build(sys.argv[1], sys.argv[2])
