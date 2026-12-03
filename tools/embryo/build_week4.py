"""Week 4 (days 21–28): neurulation, somites, body folding, gut tube, heart tube, arches.

Everything is placed in flat BODY coordinates (s ∈ [−1, 1] caudal→cranial, x lateral,
h dorsal height) and then pushed through a bending map: the body axis curls with the
head fold, tail fold and the C-shaped flexure, which also swings the heart (cranial to
the neural plate) ventrally under the foregut — as in the embryo.

Sheets (neural tube, gut, surface ectoderm) are cross-section arcs whose fold angle
grows with time: flat (Θ = 0) → folds (Θ < π) → closed tube (Θ = π). The neural tube
closes from the cervical region (day 22) toward both ends: cranial neuropore closes ~25,
caudal ~27–28. Lateral folding closes the foregut/hindgut; the midgut stays open to the
yolk sac (vitelline duct). Somites appear cranio-caudally (~3 pairs/day).

    python3 tools/embryo/build_week4.py assets/model3d/_jk3d_week4.glb
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from glb import GLB, icosphere  # noqa: E402
from shapes import smoothstep  # noqa: E402

KF = [21.0 + 0.5 * i for i in range(15)]          # 21 … 28
L = 2.6                                            # body length (flat)


def tab(d, t):
    ks = sorted(t)
    if d <= ks[0]:
        return t[ks[0]]
    for a, b in zip(ks, ks[1:]):
        if d <= b:
            return t[a] + (t[b] - t[a]) * (d - a) / (b - a)
    return t[ks[-1]]


def bump(s, c, w):
    return math.exp(-((s - c) / w) ** 2)


# ---------------------------------------------------------------- bending map
def bend_frame(d, n=400):
    """Centreline of the curled body on day d: arrays of (C, N, T) at s = −1…1."""
    kh, kt, km = tab(d, {21: 0, 23: 2.0, 25: 3.0, 28: 3.5}), tab(d, {21: 0, 24: 1.4, 26: 2.7, 28: 3.3}), tab(d, {21: 0, 24.5: 0.35, 28: 0.95})
    def k(s):
        return kh * smoothstep(0.5, 0.95, s) + kt * smoothstep(-0.5, -0.95, s) + km
    ss = [-1 + 2 * i / n for i in range(n + 1)]
    mid = n // 2
    alpha = [0.0] * (n + 1)
    for i in range(mid + 1, n + 1):
        alpha[i] = alpha[i - 1] + k(ss[i]) * (ss[i] - ss[i - 1])
    for i in range(mid - 1, -1, -1):
        alpha[i] = alpha[i + 1] - k(ss[i]) * (ss[i + 1] - ss[i])
    C = [(0.0, 0.0, 0.0)] * (n + 1)
    for i in range(mid + 1, n + 1):
        a = alpha[i]; ds = (ss[i] - ss[i - 1]) * L / 2
        C[i] = (0.0, C[i - 1][1] - math.sin(a) * ds, C[i - 1][2] + math.cos(a) * ds)
    for i in range(mid - 1, -1, -1):
        a = alpha[i]; ds = (ss[i + 1] - ss[i]) * L / 2
        C[i] = (0.0, C[i + 1][1] + math.sin(a) * ds, C[i + 1][2] - math.cos(a) * ds)
    return ss, C, alpha


class Body:
    def __init__(self, d):
        self.d = d
        self.ss, self.C, self.alpha = bend_frame(d)
        self.n = len(self.ss) - 1

    def at(self, s):
        f = (max(-3.0, min(3.0, s)) + 1) / 2 * self.n
        if f <= 0 or f >= self.n:            # beyond the ends: extend straight
            i = 0 if f <= 0 else self.n
            a = self.alpha[i]
            T = (0.0, -math.sin(a), math.cos(a))
            ext = (f - i) / self.n * 2 * L / 2
            C = tuple(self.C[i][k] + T[k] * ext for k in range(3))
            return C, a
        i = int(f); u = f - i
        C = tuple(self.C[i][k] * (1 - u) + self.C[i + 1][k] * u for k in range(3))
        return C, self.alpha[i] * (1 - u) + self.alpha[i + 1] * u

    def P(self, s, x, h):
        C, a = self.at(s)
        N = (0.0, math.cos(a), math.sin(a))
        return (x, C[1] + h * N[1], C[2] + h * N[2])

    def quat(self, s):
        """Rotation taking local (x lateral, y dorsal, z along body) to the bent frame."""
        _, a = self.at(s)
        # rotation about +x by −a (tangent tips downward as a grows)
        return (math.sin(-a / 2), 0.0, 0.0, math.cos(-a / 2))


# ---------------------------------------------------------------- folding sheets
def arc(v, theta, width, up):
    """Cross-section point of a sheet of total width `width` bent by fold angle theta
    (0 = flat, π = closed circle). v ∈ [−1, 1]. Returns (x, dh, centre-dh) — dh is the
    height offset from the sheet's attachment line (rises if up, drops otherwise)."""
    if theta < 1e-4:
        return v * width / 2, 0.0, 0.0
    rho = (width / 2) / theta
    a = v * theta
    x = rho * math.sin(a)
    dh = rho * (1 - math.cos(a))
    return x, (dh if up else -dh), rho


def thick_sheet(P, ns, nv, closed_ends=True):
    """Two-sided sheet from P(i, j, side) (side ±1), with its four borders stitched."""
    vs, fs = [], []
    def grid(side):
        o = len(vs)
        for i in range(ns + 1):
            for j in range(nv + 1):
                vs.append(P(i, j, side))
        for i in range(ns):
            for j in range(nv):
                a, b, c, e = o + i * (nv + 1) + j, o + i * (nv + 1) + j + 1, o + (i + 1) * (nv + 1) + j, o + (i + 1) * (nv + 1) + j + 1
                fs.extend([(a, b, c), (b, e, c)] if side > 0 else [(a, c, b), (b, c, e)])
    grid(1); grid(-1)
    def border(pts_a, pts_b):
        o = len(vs); n = len(pts_a)
        vs.extend(pts_a); vs.extend(pts_b)
        for k in range(n - 1):
            fs.extend([(o + k, o + n + k, o + k + 1), (o + k + 1, o + n + k, o + n + k + 1)])
    border([P(i, 0, 1) for i in range(ns + 1)], [P(i, 0, -1) for i in range(ns + 1)])
    border([P(i, nv, -1) for i in range(ns + 1)], [P(i, nv, 1) for i in range(ns + 1)])
    if closed_ends:
        border([P(0, j, -1) for j in range(nv + 1)], [P(0, j, 1) for j in range(nv + 1)])
        border([P(ns, j, 1) for j in range(nv + 1)], [P(ns, j, -1) for j in range(nv + 1)])
    return vs, fs


def tube(P, ns, nr, r_of):
    """A swept tube: centreline P(i) and frame from finite differences; radius r_of(i)."""
    pts = [P(i) for i in range(ns + 1)]
    vs, fs = [], []
    for i in range(ns + 1):
        a = pts[max(0, i - 1)]; b = pts[min(ns, i + 1)]
        T = [b[k] - a[k] for k in range(3)]; l = math.sqrt(sum(c * c for c in T)) or 1; T = [c / l for c in T]
        up = (0, 1, 0) if abs(T[1]) < 0.9 else (1, 0, 0)
        X = [up[1] * T[2] - up[2] * T[1], up[2] * T[0] - up[0] * T[2], up[0] * T[1] - up[1] * T[0]]
        l = math.sqrt(sum(c * c for c in X)) or 1; X = [c / l for c in X]
        Y = [T[1] * X[2] - T[2] * X[1], T[2] * X[0] - T[0] * X[2], T[0] * X[1] - T[1] * X[0]]
        r = r_of(i)
        for j in range(nr):
            t = 2 * math.pi * j / nr
            vs.append(tuple(pts[i][k] + r * (math.cos(t) * X[k] + math.sin(t) * Y[k]) for k in range(3)))
    for i in range(ns):
        for j in range(nr):
            a, b = i * nr + j, i * nr + (j + 1) % nr
            c, e = (i + 1) * nr + j, (i + 1) * nr + (j + 1) % nr
            fs.extend([(a, c, b), (b, c, e)])
    o = len(vs); vs.append(pts[0]); vs.append(pts[-1])
    for j in range(nr):
        fs.append((o, (j + 1) % nr, j)); fs.append((o + 1, ns * nr + j, ns * nr + (j + 1) % nr))
    return vs, fs


# ---------------------------------------------------------------- the embryo on day d
def W(s):
    return 0.62 * math.sqrt(max(0.0, 1 - (s / 1.02) ** 2)) * (0.85 + 0.15 * smoothstep(-1, 1, s)) + 0.02


def neural_width(s, d):
    g = smoothstep(21, 26, d)
    return (0.42 + 0.5 * smoothstep(0.4, 0.85, s)
            + g * (0.22 * bump(s, 0.92, 0.06) + 0.16 * bump(s, 0.78, 0.05) + 0.12 * bump(s, 0.64, 0.06)))


def neural_theta(s, d):
    e = tab(d, {21: 0.22, 21.5: 0.4, 22: 0.6, 23: 0.7})
    zr = tab(d, {21: 0.3, 22: 0.3, 22.01: 0.32, 23: 0.6, 24: 0.86, 25: 1.05})
    zc = tab(d, {21: 0.3, 22: 0.3, 22.01: 0.28, 24: 0.0, 26: -0.6, 27.5: -1.05})
    inside = 0.0 if d < 22 else smoothstep(zc - 0.12, zc, s) * smoothstep(zr + 0.12, zr, s)
    return math.pi * (e + (1 - e) * inside) * smoothstep(-1.0, -0.9, s) * smoothstep(1.02, 0.94, s) + 1e-3


def gut_theta(s, d):
    fore = tab(d, {21: 1.05, 22: 0.95, 24: 0.6, 26: 0.3, 28: 0.22})      # foregut closed above this s
    hind = tab(d, {21: -1.05, 24: -0.95, 26: -0.55, 28: -0.38})          # hindgut closed below this s
    f = 0.12 + 0.33 * smoothstep(21, 26, d)
    closed = max(smoothstep(fore - 0.1, fore, s), smoothstep(hind + 0.1, hind, s))
    return math.pi * (f + (1 - f) * closed) * 0.985


def wall_theta(s, d):
    f = tab(d, {21: 0.0, 23: 0.35, 25: 0.68, 26.5: 0.86, 28: 0.94})
    umb = 1 - 0.3 * bump(s, -0.12, 0.25) * smoothstep(23, 27, d)           # umbilical ring stays open
    return math.pi * min(0.96, f * umb)


def geo(d):
    B = Body(d)
    out, nodes = {}, {}
    hn = 0.1                                       # neural plate rests on the notochord level
    # ---- neural plate → folds → tube (thickness 0.05)
    def NP(i, j, side, ns=90, nv=26):
        s = -0.96 + 1.94 * i / ns
        v = -1 + 2 * j / nv
        th = neural_theta(s, d)
        wn = neural_width(s, d)
        x, dh, rho = arc(v, th, wn, True)
        if rho:
            cx, ch = 0.0, rho                     # centre of the arc above the attachment line
            vx, vh = x - cx, dh - ch
            l = math.hypot(vx, vh) or 1
            x, dh = x + vx / l * 0.025 * side, dh + vh / l * 0.025 * side
        else:
            dh += 0.025 * side
        return B.P(s, x, hn + dh)
    out["Neural tube"] = thick_sheet(lambda i, j, sd: NP(i, j, sd), 90, 26)
    # ---- surface ectoderm / body wall: translucent, folds ventrally
    def SE(i, j, side, ns=70, nv=30):
        s = -1.0 + 2.0 * i / ns
        v = -1 + 2 * j / nv
        th = wall_theta(s, d)
        top = hn + 0.05 + neural_width(s, d) / math.pi * (neural_theta(s, d) / math.pi) * 1.05
        x, dh, rho = arc(v, th, 2 * W(s) + 0.4, False)
        return B.P(s, x * (1 + 0.012 * side), top + dh + 0.012 * side)
    out["Surface ectoderm"] = thick_sheet(SE, 70, 30)
    # ---- endoderm → gut tube (foregut / midgut / hindgut)
    def GT(s0, s1, ns):
        def P(i, j, side, nv=22):
            s = s0 + (s1 - s0) * i / ns
            v = -1 + 2 * j / nv
            th = gut_theta(s, d)
            x, dh, rho = arc(v, th, 0.95 * W(s) * 2 * (0.55 if th > 2.5 else 1.0) + 0.05, False)
            return B.P(s, x, -0.1 + dh + 0.02 * side)
        return thick_sheet(P, ns, 22)
    out["Foregut"] = GT(0.3, 0.92, 26)
    out["Midgut"] = GT(-0.3, 0.3, 24)
    out["Hindgut"] = GT(-0.9, -0.3, 24)
    # ---- notochord
    out["Notochord"] = tube(lambda i: B.P(-0.85 + 1.65 * i / 60, 0.0, 0.02), 60, 10, lambda i: 0.035)
    # ---- heart: paired cardiogenic tubes (horseshoe) → one tube → loop (local frame, placed at s=1.1)
    loop = smoothstep(23, 28, d)
    fuse = smoothstep(21, 22.5, d)
    def HP(i, n=40):
        u = -1 + 2 * i / n                         # along the tube
        # horseshoe across the midline → straight along the body axis → S-loop
        hx = (1 - fuse) * 0.5 * math.sin(u * 1.4) + fuse * loop * 0.32 * math.sin(u * math.pi)
        hz = (1 - fuse) * 0.18 * (1 - math.cos(u * 1.4)) + fuse * u * 0.42 * (1 - 0.35 * loop)
        hy = fuse * loop * 0.22 * math.sin(u * math.pi * 0.5 + 0.6)
        return (hx, -0.12 + hy, hz)
    hl = tube(lambda i: tuple(c * 0.62 for c in HP(i)), 40, 14, lambda i: 0.05 + 0.02 * fuse * bump(-1 + 2 * i / 40, 0.15, 0.4))
    out["Heart tube"] = hl
    nodes["Heart tube"] = (B.P(1.12, 0.0, -0.25), B.quat(1.12))
    # ---- yolk sac (+ vitelline duct) under the midgut
    nodes["Yolk sac"] = (B.P(-0.05, 0.0, -1.0 - 0.15 * smoothstep(21, 26, d)), (0, 0, 0, 1))
    nodes["Vitelline duct"] = (B.P(-0.05, 0.0, -0.45), B.quat(-0.05))
    nodes["Connecting stalk"] = (B.P(-0.62, 0.0, -0.5), B.quat(-0.62))
    # ---- arches, optic vesicle, otic pit (lateral bulges), neural crest — placed on the body
    for k, (sa, born) in enumerate(((0.86, 22.0), (0.79, 24.0), (0.73, 26.0), (0.68, 28.0))):
        nodes["Pharyngeal arch %d" % (k + 1)] = (B.P(sa, W(sa) * 0.62, -0.18), B.quat(sa), born)
    nodes["Optic vesicle"] = (B.P(0.9, neural_width(0.9, d) / math.pi * 0.95, hn + 0.12), B.quat(0.9), 22.5)
    nodes["Otic pit"] = (B.P(0.7, W(0.7) * 0.58, 0.12), B.quat(0.7), 22.5)
    return out, nodes, B


def build(path):
    g = GLB()
    mats = {
        "Neural tube": ((0.20, 0.38, 0.86), 1.0), "Surface ectoderm": ((0.62, 0.78, 0.98), 0.22),
        "Foregut": ((0.97, 0.76, 0.22), 1.0), "Midgut": ((0.97, 0.80, 0.30), 1.0), "Hindgut": ((0.95, 0.70, 0.18), 1.0),
        "Notochord": ((0.35, 0.78, 0.42), 1.0), "Somite": ((0.86, 0.30, 0.28), 1.0),
        "Heart tube": ((0.80, 0.10, 0.16), 1.0), "Yolk sac": ((0.98, 0.86, 0.48), 0.9),
        "Vitelline duct": ((0.97, 0.80, 0.32), 1.0), "Connecting stalk": ((0.86, 0.50, 0.48), 1.0),
        "Pharyngeal arch": ((0.92, 0.55, 0.45), 1.0), "Optic vesicle": ((0.20, 0.38, 0.86), 1.0),
        "Otic pit": ((0.6, 0.85, 0.95), 1.0), "Neural crest": ((0.30, 0.80, 0.55), 1.0),
    }
    for n, (c, a) in mats.items():
        g.material(n, c, alpha=a, rough=0.5, double=True)
    S = [geo(d) for d in KF]
    tracks = []
    root = g.node("Week 4")

    def onehot(n, i):
        return tuple(1.0 if j == i - 1 else 0.0 for j in range(n))

    for name in S[0][0]:
        base = S[0][0][name]
        tg = [st[0][name][0] for st in S[1:]]
        nd = g.node(name, g.mesh(name, base[0], base[1], name, targets=tg), parent=root)
        tracks.append((nd, "weights", [(d, onehot(len(tg), i)) for i, d in enumerate(KF)], "LINEAR"))
        if name in S[0][1]:
            tracks.append((nd, "translation", [(d, st[1][name][0]) for d, st in zip(KF, S)], "LINEAR"))
            tracks.append((nd, "rotation", [(d, st[1][name][1]) for d, st in zip(KF, S)], "LINEAR"))
    # small repeated parts (somites, crest cells…) use light spheres: there are ~110 of them
    ico_v, ico_f = icosphere(2)
    ico1 = icosphere(1)
    m_ball = {}
    def ball(mat):
        if mat not in m_ball:
            vv, ff = (ico1 if mat == "Neural crest" else (ico_v, ico_f))
            m_ball[mat] = g.mesh(mat, vv, ff, mat)
        return m_ball[mat]
    # yolk sac, duct, stalk
    ys = g.node("Yolk sac", ball("Yolk sac"), s=0.62, parent=root)
    tracks.append((ys, "translation", [(d, st[1]["Yolk sac"][0]) for d, st in zip(KF, S)], "LINEAR"))
    tracks.append((ys, "scale", [(21, 0.55), (28, 0.42)], "LINEAR"))
    for nm, sc in (("Vitelline duct", [(21, (0.32, 0.18, 0.32)), (24, (0.2, 0.3, 0.2)), (28, (0.1, 0.35, 0.1))]),
                   ("Connecting stalk", [(21, (0.16, 0.16, 0.4)), (28, (0.16, 0.16, 0.5))])):
        nd = g.node(nm, ball(nm), parent=root)
        tracks.append((nd, "translation", [(d, st[1][nm][0]) for d, st in zip(KF, S)], "LINEAR"))
        tracks.append((nd, "rotation", [(d, st[1][nm][1]) for d, st in zip(KF, S)], "LINEAR"))
        tracks.append((nd, "scale", sc, "LINEAR"))
    # arches / optic vesicle / otic pit (both sides), appearing on their day
    for nm in ["Pharyngeal arch %d" % k for k in range(1, 5)] + ["Optic vesicle", "Otic pit"]:
        mat = "Pharyngeal arch" if nm.startswith("Pharyngeal") else nm
        born = S[0][1][nm][2]
        size = {"Optic vesicle": (0.09, 0.1, 0.1), "Otic pit": (0.05, 0.05, 0.05)}.get(nm, (0.1, 0.13, 0.07))
        for sx in (1, -1):
            nd = g.node(nm, ball(mat), s=0.0, parent=root)
            tracks.append((nd, "translation", [(d, (sx * st[1][nm][0][0],) + st[1][nm][0][1:]) for d, st in zip(KF, S)], "LINEAR"))
            tracks.append((nd, "rotation", [(d, st[1][nm][1]) for d, st in zip(KF, S)], "LINEAR"))
            tracks.append((nd, "scale", [(21, (0, 0, 0)), (born - 0.01, (0, 0, 0)), (born + 0.8, size)], "LINEAR"))
    # somites: pairs appear cranio-caudally (~3/day), riding on the bending body
    for k in range(30):
        sk = 0.52 - k * 0.046
        born = 20.0 + k / 3.0
        for sx in (1, -1):
            nd = g.node("Somite", ball("Somite"), s=0.0, parent=root)
            tr, ro = [], []
            for d, st in zip(KF, S):
                B = st[2]
                p = B.P(sk, sx * (0.26 + 0.05 * smoothstep(-0.9, 0.5, sk)), 0.05)
                tr.append((d, p)); ro.append((d, B.quat(sk)))
            tracks.append((nd, "translation", tr, "LINEAR"))
            tracks.append((nd, "rotation", ro, "LINEAR"))
            sz = (0.075, 0.07, 0.024)
            tracks.append((nd, "scale", [(21, sz if born <= 21 else (0, 0, 0))] + ([(born - 0.01, (0, 0, 0)), (born + 0.3, sz)] if born > 21 else []), "LINEAR"))
    # neural crest cells: leave the fold crests as they meet, migrate ventrolaterally
    for k in range(24):
        sk = 0.75 - k * 0.06
        t0 = 22.0 + abs(sk - 0.3) * 3.2
        for sx in (1, -1):
            nd = g.node("Neural crest", ball("Neural crest"), s=0.0, parent=root)
            tr = []
            for d, st in zip(KF, S):
                B = st[2]
                u = smoothstep(t0, t0 + 1.6, d)
                tr.append((d, B.P(sk, sx * (0.06 + 0.3 * u), 0.33 - 0.38 * u)))
            tracks.append((nd, "translation", tr, "LINEAR"))
            tracks.append((nd, "scale", [(21, 0.0), (t0, 0.0), (t0 + 0.2, 0.028), (t0 + 1.6, 0.028), (t0 + 2.0, 0.0)], "LINEAR"))
    g.animate("Development", tracks)
    stages = [[21.0, "Day 21 · Neural plate · folds rising"], [22.0, "Day 22 · Neural tube starts closing (neck) · heart tube"],
              [23.0, "Day 23 · Head & tail folds · heart loops"], [24.0, "Day 24 · Pharyngeal arches 1–2 · foregut"],
              [25.0, "Day 25 · Cranial neuropore closes"], [26.0, "Day 26 · Arch 3 · lateral folding"],
              [27.5, "Day 27–28 · Caudal neuropore closes · C-shaped embryo"], [28.0, "Day 28"]]
    n = g.write(path, stages)
    print("wrote", path, n, "bytes")


if __name__ == "__main__":
    build(sys.argv[1])
