"""Week 4 (days 21–28), CONTINUOUS with week 3: every week-3 structure as it is on day 21
is carried through one deformation (lateral folding + head/tail folds + C-curve), so
week 4 starts exactly where week 3 ends. Same half-cut convention (x ≥ 0 kept, cut face
at x = 0, camera from −x), same colours.

New structures grow in: the neural tube (rises from the neural plate; the ectoderm
closes over it), somites, the heart tube (out of the cardiogenic area), pharyngeal
arches, optic vesicle, otic pit, neural crest. The amnion expands around the folding
embryo; the yolk sac pinches down onto the vitelline duct; the connecting stalk and
allantois swing ventrally with the tail fold. Gut regions are labelled via anchors.

    python3 tools/embryo/build_week4b.py assets/model3d/_jk3d_week4.glb
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import build_week3 as w3  # noqa: E402
import build_week4 as w4  # noqa: E402
from glb import GLB, icosphere  # noqa: E402
from shapes import shell, smoothstep  # noqa: E402

KF = [21.0 + 0.5 * i for i in range(15)]
D21 = 21.0
H = w3.tab(D21, w3.L_) / 2                  # half-length of the day-21 disc
w4.L = 2 * H                                 # the bending map uses the same body length
G = w3.tab(D21, w3.GAP); TOP = G / 2 + w3.TE; BOT = -G / 2 - w3.TN


def w21(z):
    return w3.width(z, 2 * H, w3.tab(D21, w3.W_), w3.tab(D21, w3.PEAR))


def fold(s, d):
    """Fraction of a full lateral fold (0 flat … 1 closed) at axial position s on day d."""
    return w4.wall_theta(s, d) / math.pi


def closure(s, d):
    """How closed the neural tube is at s (0 plate … 1 tube)."""
    return (w4.neural_theta(s, d) / math.pi - 0.22) / 0.78


class Deform:
    """Flat day-21 coordinates (x lateral ≥ 0, y height, z axial) → day d."""
    def __init__(self, d):
        self.d = d
        self.B = w4.Body(d)

    def __call__(self, p, ecto=False):
        x, y, z = p
        s = z / H
        if ecto:      # the ectoderm closes over the neural tube along the midline
            c = max(0.0, min(1.0, closure(max(-1, min(1, s)), self.d)))
            y += c * 0.26 * smoothstep(0.38, 0.02, x)
        th = math.pi * fold(max(-1, min(1, s)), self.d)
        wt = max(0.05, w21(max(-H * 0.98, min(H * 0.98, z))) + 0.02)
        if th < 1e-4:
            X, Y = x, y
        else:
            rho = wt / th
            a = min(1.0, x / wt) * th + max(0.0, x - wt) / rho      # beyond the rim: keep curling
            X = (rho + y) * math.sin(a)
            Y = (rho + y) * math.cos(a) - rho
        return self.B.P(s, max(0.0, X), Y)


def deform_mesh(mesh, D, ecto=False):
    vs, fs = mesh
    return [D(v, ecto) for v in vs], fs


def build(path):
    g = GLB()
    base = w3.geo(D21)[0]              # week 3 exactly as it ends
    mats = {
        "Ectoderm": ((0.24, 0.45, 0.88), 1.0), "Endoderm": ((0.97, 0.78, 0.22), 1.0),
        "Intraembryonic mesoderm": ((0.86, 0.28, 0.28), 1.0), "Primitive streak": ((0.55, 0.3, 0.75), 1.0),
        "Primitive node": ((0.62, 0.36, 0.82), 1.0), "Notochord": ((0.35, 0.78, 0.42), 1.0),
        "Prechordal plate": ((0.95, 0.6, 0.15), 1.0), "Oropharyngeal membrane": ((0.95, 0.95, 0.95), 1.0),
        "Cloacal membrane": ((0.95, 0.95, 0.95), 1.0), "Cardiogenic area": ((0.75, 0.12, 0.2), 1.0),
        "Amnion": ((0.45, 0.72, 1.0), 0.38), "Yolk sac": ((0.98, 0.86, 0.5), 0.55),
        "Connecting stalk": ((0.86, 0.5, 0.48), 1.0), "Allantois": ((0.98, 0.8, 0.35), 1.0),
        "Neural tube": ((0.20, 0.38, 0.86), 1.0), "Somite": ((0.86, 0.30, 0.28), 1.0),
        "Heart tube": ((0.80, 0.10, 0.16), 1.0), "Pharyngeal arch": ((0.92, 0.55, 0.45), 1.0),
        "Optic vesicle": ((0.20, 0.38, 0.86), 1.0), "Otic pit": ((0.6, 0.85, 0.95), 1.0),
        "Neural crest": ((0.30, 0.80, 0.55), 1.0),
    }
    for n, (c, a) in mats.items():
        g.material(n, c, alpha=a, rough=0.5, double=True)
    Ds = [Deform(d) for d in KF]
    tracks = []
    root = g.node("Week 4")
    # day 27.2 → 28 the half-cut closes (a mirrored copy of the surface grows out of the cut face),
    # the amnion / yolk sac / stalk recede, and on ~27.9 the ectoderm becomes skin with everything
    # inside hidden: day 28 then equals the first frame of weeks 5–8 (one closed surface)
    inner = g.node("Tissues", parent=root)
    tracks.append((inner, "scale", [(21, (1, 1, 1)), (27.86, (1, 1, 1)), (27.9, (0, 0, 0))], "LINEAR"))
    g.material("Skin", (0.93, 0.66, 0.58), alpha=1.0, rough=0.55, double=True)
    CLOSE0, CLOSE1, SWAP = 27.2, 27.8, 27.88
    RECEDE = [(21, 1.0), (CLOSE0, 1.0), (CLOSE1, 0.0)]

    def onehot(n, i):
        return tuple(1.0 if j == i - 1 else 0.0 for j in range(n))

    def morph(name, mat, frames, life=None, parent=None, s=None):
        m = g.mesh(name, frames[0][0], frames[0][1], mat, targets=[f[0] for f in frames[1:]])
        nd = g.node(name, m, parent=inner if parent is None else parent, s=s)
        tracks.append((nd, "weights", [(d, onehot(len(KF) - 1, i)) for i, d in enumerate(KF)], "LINEAR"))
        if life:
            tracks.append((nd, "scale", life, "LINEAR"))
        return nd

    # ---- week-3 tissues carried through the folding
    for name in ("Ectoderm", "Endoderm", "Intraembryonic mesoderm", "Notochord", "Prechordal plate",
                 "Oropharyngeal membrane", "Cloacal membrane"):
        frames = [deform_mesh(base[name], D, ecto=(name == "Ectoderm")) for D in Ds]
        life = None
        if name == "Oropharyngeal membrane":
            life = [(21, 1.0), (25.5, 1.0), (26.5, 0.0)]          # ruptures → stomodeum opens
        if name == "Ectoderm":
            hide = [(21, (0, 0, 0)), (CLOSE0 - 0.01, (0, 0, 0))]
            morph(name, name, frames, [(21, (1, 1, 1)), (SWAP - 0.01, (1, 1, 1)), (SWAP, (0, 0, 0))], parent=root)
            morph("Ectoderm (closing)", name, frames, hide + [(CLOSE0, (-0.001, 1, 1)), (CLOSE1, (-1, 1, 1)),
                                                               (SWAP - 0.01, (-1, 1, 1)), (SWAP, (0, 0, 0))], parent=root, s=0.0)
            # the skin = weeks 5–8's first frame (build_weeks5_8_track.py --bridge writes it)
            import numpy as np
            z = np.load(os.path.join(os.path.dirname(__file__), "week4_skin28.npz"))
            sk = g.node("Skin", g.mesh("Skin", [tuple(map(float, q)) for q in z["v"]],
                                       [tuple(map(int, q)) for q in z["f"]], "Skin"), parent=root, s=0.0)
            tracks.append((sk, "scale", [(21, (0, 0, 0)), (SWAP - 0.01, (0, 0, 0)), (SWAP, (1, 1, 1))], "LINEAR"))
            continue
        morph(name, name, frames, life)
    # primitive streak + node regress (shrink toward the caudal end) and vanish
    for name in ("Primitive streak", "Primitive node"):
        frames = [deform_mesh(base[name], D) for D in Ds]
        morph(name, name, frames, [(21, 1.0), (23.5, 0.0)])
    # cardiogenic area: carried ventrally by the head fold, then gives way to the heart tube
    frames = [deform_mesh(base["Cardiogenic area"], D) for D in Ds]
    morph("Cardiogenic area", "Cardiogenic area", frames, [(21, 1.0), (21.8, 1.0), (22.6, 0.0)])

    # ---- amnion: from the week-3 dome to a sac around the folding embryo
    def amnion(d):
        u = smoothstep(21, 28, d)
        B = Ds[KF.index(d)].B
        c0 = (0.0, TOP, 0.0); c1 = B.P(0.1, 0.0, -0.25)
        c = tuple(c0[k] + (c1[k] - c0[k]) * u for k in range(3))
        r = (w3.tab(D21, w3.W_) * 1.02 + 0.55 * u, 0.55 + 0.75 * u, H * 1.02 + 0.2 * u)
        ph1 = math.pi / 2 + (0.82 * math.pi - math.pi / 2) * u
        f_o = w3.remap(w3.ell(c, r), 0.0, ph1)
        f_i = w3.remap(w3.ell(c, (r[0] - 0.02, r[1] - 0.02, r[2] - 0.02)), 0.0, ph1)
        return shell(f_o, f_i, 18, 26)
    morph("Amnion", "Amnion", life=[(21, 1.0), (26.5, 1.0), (27.5, 0.0)], frames=[amnion(d) for d in KF])

    # ---- yolk sac: the week-3 hemisphere pinches down onto the vitelline duct
    def yolk(d):
        u = smoothstep(21, 27, d)
        B = Ds[KF.index(d)].B
        W = w3.tab(D21, w3.W_)
        c0 = (0.0, BOT, 0.0); c1 = B.P(-0.05, 0.0, -1.15)
        c = tuple(c0[k] + (c1[k] - c0[k]) * u for k in range(3))
        r = (W * (1 - 0.5 * u), 1.0 - 0.55 * u, H * 0.98 * (1 - 0.65 * u))
        ph0 = math.pi / 2 - 0.4 * math.pi * u
        f_o = w3.remap(w3.ell(c, r), ph0, math.pi)
        f_i = w3.remap(w3.ell(c, (r[0] * 0.97, r[1] * 0.97, r[2] * 0.97)), ph0, math.pi)
        return shell(f_o, f_i, 18, 26)
    morph("Yolk sac", "Yolk sac", life=RECEDE, frames=[yolk(d) for d in KF])

    # ---- connecting stalk + allantois: start where week 3 has them, swing ventrally
    def stalk_pts(d, inner=False):
        D = Ds[KF.index(d)]
        u = smoothstep(21, 28, d)
        pts = []
        for i in range(25):
            t = i / 24
            # week-3 path (flat coords), then carried by the folding; the far end drifts ventrally
            z = -H * 0.92 - 1.1 * t
            y = (TOP + BOT) / 2 + 0.95 * t * t + 0.15 * t
            if inner:
                y -= 0.04 + 0.25 * (1 - t) * 0.6
                z += 0.12 * (1 - t)
            P0 = D((0.0, y, -H * 0.92 if t == 0 else z))
            V = D.B.P(-0.35, 0.0, -0.35 - 1.1 * t)                      # ventral course by day 28
            pts.append(tuple(P0[k] + (V[k] - P0[k]) * u * smoothstep(0.0, 0.25, t) for k in range(3)))
        return pts
    morph("Connecting stalk", "Connecting stalk", life=RECEDE, frames=
          [w3.half_tube(stalk_pts(d), [0.26 - 0.06 * (i / 24) for i in range(25)], 14) for d in KF])
    morph("Allantois", "Allantois", life=RECEDE, frames=[w3.half_tube(stalk_pts(d, True), [0.052] * 25, 8) for d in KF])

    # ---- neural tube: half (x ≥ 0) of week 4's plate → folds → tube, seated on the ectoderm
    def neural(d):
        D = Ds[KF.index(d)]
        def P(i, j, side, ns=90, nv=13):
            s = -0.96 + 1.94 * i / ns
            v = j / nv
            th = w4.neural_theta(s, d)
            wn = w4.neural_width(s, d) * 0.9
            x, dh, rho = w4.arc(v, th, wn, True)
            if rho:
                vx, vh = x, dh - rho
                l = math.hypot(vx, vh) or 1
                x, dh = x + vx / l * 0.025 * side, dh + vh / l * 0.025 * side
            else:
                dh += 0.025 * side
            return D((max(0.0, x), TOP + 0.03 + dh, s * H))
        return w4.thick_sheet(P, 90, 13)
    morph("Neural tube", "Neural tube", [neural(d) for d in KF])

    # ---- heart tube: grows out of the cardiogenic area, folds under the head, loops
    def heart(d):
        D = Ds[KF.index(d)]
        fuse = smoothstep(21.4, 22.6, d); loop = smoothstep(23, 28, d)
        pts = []
        for i in range(41):
            u = -1 + 2 * i / 40
            hx = (1 - fuse) * 0.45 * (u + 1) / 2 + fuse * loop * 0.22 * (math.sin(u * math.pi) + 1)
            hz = H * 1.0 + 0.06 + fuse * u * 0.28 * (1 - 0.35 * loop)
            hy = -0.02 + fuse * loop * 0.15 * math.sin(u * math.pi * 0.5 + 0.6)
            pts.append(D((hx, hy, hz)))
        rad = [0.002 + smoothstep(21.3, 22.4, d) * (0.05 + 0.02 * w4.bump(-1 + 2 * i / 40, 0.15, 0.4)) for i in range(41)]
        vs, fs = w4.tube(lambda i: pts[i], 40, 14, lambda i: rad[i])
        return [(max(0.0, v[0]), v[1], v[2]) for v in vs], fs
    morph("Heart tube", "Heart tube", [heart(d) for d in KF])

    # ---- small parts on the body surface (right side only, cut convention)
    ico = icosphere(2); ico1 = icosphere(1)
    balls = {}
    def ball(mat):
        if mat not in balls:
            vv, ff = ico1 if mat == "Neural crest" else ico
            balls[mat] = g.mesh(mat, vv, ff, mat)
        return balls[mat]
    def placed(name, mat, flat, size_fn, born):
        nd = g.node(name, ball(mat), s=0.0, parent=inner)
        tracks.append((nd, "translation", [(d, D(flat(d))) for d, D in zip(KF, Ds)], "LINEAR"))
        tracks.append((nd, "rotation", [(d, D.B.quat(flat(d)[2] / H)) for d, D in zip(KF, Ds)], "LINEAR"))
        keys = [(21, (0, 0, 0)), (max(21.001, born - 0.01), (0, 0, 0))] if born > 21 else []
        tracks.append((nd, "scale", keys + [(max(21.002, born + 0.4), size_fn(born + 0.4)), (28, size_fn(28))], "LINEAR"))
    for k in range(30):                                   # somites: ~3 pairs/day from day 21
        sk = 0.52 - k * 0.046
        placed("Somite", "Somite", lambda d, sk=sk: (0.24, 0.0, sk * H), lambda d: (0.075, 0.07, 0.024), 21.05 + k / 3.0)
    for k, (sa, born) in enumerate(((0.86, 22.0), (0.79, 24.0), (0.73, 26.0), (0.68, 27.6))):
        placed("Pharyngeal arch %d" % (k + 1), "Pharyngeal arch", lambda d, sa=sa: (w21(sa * H) * 0.75, -0.02, sa * H),
               lambda d: (0.1, 0.13, 0.07), born)
    placed("Optic vesicle", "Optic vesicle", lambda d: (0.3, TOP + 0.08, 0.9 * H), lambda d: (0.09, 0.1, 0.1), 22.5)
    placed("Otic pit", "Otic pit", lambda d: (0.32, TOP + 0.02, 0.7 * H), lambda d: (0.05, 0.05, 0.05), 22.5)
    for k in range(24):                                   # neural crest leaves the fold crests
        sk = 0.75 - k * 0.06
        t0 = 22.0 + abs(sk - 0.3) * 3.2
        nd = g.node("Neural crest", ball("Neural crest"), s=0.0, parent=inner)
        tr = []
        for d, D in zip(KF, Ds):
            u = smoothstep(t0, t0 + 1.6, d)
            tr.append((d, D((0.06 + 0.3 * u, TOP + 0.2 - 0.3 * u, sk * H))))
        tracks.append((nd, "translation", tr, "LINEAR"))
        tracks.append((nd, "scale", [(21, 0.0), (t0, 0.0), (t0 + 0.2, 0.028), (t0 + 1.6, 0.028), (t0 + 2.0, 0.0)], "LINEAR"))
    # gut regions: anchors in the endoderm (labels follow them)
    for name, s0 in (("Foregut", 0.62), ("Midgut", 0.0), ("Hindgut", -0.62)):
        nd = g.node(name, parent=root)
        tracks.append((nd, "translation", [(d, D((0.05, BOT + 0.03, s0 * H))) for d, D in zip(KF, Ds)], "LINEAR"))
    g.animate("Development", tracks)
    stages = [[21.0, "Day 21 · Neural plate · folds rising"], [22.0, "Day 22 · Neural tube starts closing (neck) · heart tube"],
              [23.0, "Day 23 · Head & tail folds · heart loops"], [24.0, "Day 24 · Pharyngeal arches 1–2 · foregut"],
              [25.0, "Day 25 · Cranial neuropore closes"], [26.0, "Day 26 · Arch 3 · lateral folding · oropharyngeal membrane ruptures"],
              [27.5, "Day 27–28 · Caudal neuropore closes · C-shaped embryo"], [28.0, "Day 28"]]
    n = g.write(path, stages)
    print("wrote", path, n, "bytes")


if __name__ == "__main__":
    build(sys.argv[1])
