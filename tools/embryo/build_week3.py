"""Week 3 (days 14–21), half-cut through the midline: gastrulation → trilaminar disc.

Primitive streak (+ node) appears caudally (day 15) and lengthens; epiblast cells
ingress through it — first displacing the hypoblast (→ definitive endoderm), then
spreading between the layers as intraembryonic mesoderm (except at the oropharyngeal
and cloacal membranes); the notochordal process grows cranially from the node to the
prechordal plate; the allantois buds into the connecting stalk; the cardiogenic area
forms cranially; the neural plate thickens over the notochord; the streak regresses.

Orientation: dorsal (ectoderm) = +y, cranial = +z, cut plane x = 0 (right half kept).

    python3 tools/embryo/build_week3.py assets/model3d/_jk3d_week3.glb
"""
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(__file__))
from glb import GLB  # noqa: E402
from shapes import solid, shell, smoothstep  # noqa: E402

KF = [14.0, 15.0, 16.0, 17.0, 18.0, 19.0, 20.0, 21.0]


def tab(d, t):
    ks = sorted(t)
    if d <= ks[0]:
        return t[ks[0]]
    for a, b in zip(ks, ks[1:]):
        if d <= b:
            return t[a] + (t[b] - t[a]) * (d - a) / (b - a)
    return t[ks[-1]]


L_ = {14: 1.8, 15: 1.9, 16: 2.05, 17: 2.2, 18: 2.35, 19: 2.45, 20: 2.55, 21: 2.65}
W_ = {14: 0.9, 17: 0.86, 21: 0.82}
PEAR = {14: 0.0, 16: 0.15, 18: 0.28, 21: 0.38}
GAP = {14: 0.015, 15: 0.04, 16: 0.08, 17: 0.12, 21: 0.13}
NODE = {14: -0.42, 15: -0.18, 16: 0.0, 17: 0.02, 18: 0.0, 19: -0.08, 20: -0.18, 21: -0.28}   # × L/2
CAUD = -0.9                                                                                   # streak's caudal end × L/2
MESO_W = {14: 0.0, 15: 0.18, 16: 0.65, 17: 1.0}            # mesoderm reach, fraction of half-width
MESO_Z1 = {14: -0.6, 15: -0.2, 16: 0.45, 17: 0.82}         # its cranial limit × L/2 (stops at the oropharyngeal membrane)
ENDO_W = {14: 0.0, 15: 0.25, 16: 0.75, 17: 1.0}            # definitive endoderm replaces the hypoblast
NOTO = {14: 0.0, 16: 0.0, 17: 0.35, 18: 0.6, 19: 0.74, 21: 0.76}   # notochord cranial tip × L/2 (from the node)
NPLATE = {14: 0.0, 17.5: 0.0, 18.5: 0.35, 20: 0.55, 21: 0.6}       # neural plate half-width × W
TE, TN, TM = 0.11, 0.06, 0.0


def width(z, L, W, pear):
    """Half-width of the pear-shaped disc at z (broader cranially)."""
    u = max(-1.0, min(1.0, z / (L / 2)))
    t = (u + 1) / 2
    return W * math.sqrt(max(0.0, 1 - u * u)) * (1 - pear * 0.5 + pear * t)


def sheet(z0, z1, xin, xout, ytop, ybot, nz=40, nx=10):
    """A slab over z ∈ [z0, z1], x ∈ [xin(z), xout(z)], between ybot(z,x) and ytop(z,x):
    top + bottom + outer rim + inner side (the cut face when xin = 0) + end caps."""
    def P(i, j, top):
        z = z0 + (z1 - z0) * i / nz
        a, b = xin(z), xout(z)
        x = a + (b - a) * j / nx
        return (x, ytop(z, x) if top else ybot(z, x), z)
    vs, fs = [], []
    def grid(top):
        o = len(vs)
        for i in range(nz + 1):
            for j in range(nx + 1):
                vs.append(P(i, j, top))
        for i in range(nz):
            for j in range(nx):
                a, b, c, d = o + i * (nx + 1) + j, o + i * (nx + 1) + j + 1, o + (i + 1) * (nx + 1) + j, o + (i + 1) * (nx + 1) + j + 1
                fs.extend([(a, b, c), (b, d, c)] if top else [(a, c, b), (b, c, d)])
    grid(True); grid(False)
    def side(j, flip):
        o = len(vs)
        for i in range(nz + 1):
            vs.append(P(i, j, True)); vs.append(P(i, j, False))
        for i in range(nz):
            a, b, c, d = o + 2 * i, o + 2 * i + 1, o + 2 * i + 2, o + 2 * i + 3
            fs.extend([(a, c, b), (b, c, d)] if not flip else [(a, b, c), (b, d, c)])
    side(nx, False); side(0, True)
    def cap(i, flip):
        o = len(vs)
        for j in range(nx + 1):
            vs.append(P(i, j, True)); vs.append(P(i, j, False))
        for j in range(nx):
            a, b, c, d = o + 2 * j, o + 2 * j + 1, o + 2 * j + 2, o + 2 * j + 3
            fs.extend([(a, c, b), (b, c, d)] if flip else [(a, b, c), (b, d, c)])
    cap(0, False); cap(nz, True)
    return vs, fs


def half_tube(pts, rad, nr=12):
    """A tube along pts cut by the plane x = 0 (keeps x ≥ 0): half-round wall + flat cut
    face. Assumes the path lies in the x = 0 plane."""
    n = len(pts) - 1
    vs, fs = [], []
    frames = []
    for i in range(n + 1):
        a = pts[max(0, i - 1)]; b = pts[min(n, i + 1)]
        T = [b[k] - a[k] for k in range(3)]; l = math.sqrt(sum(c * c for c in T)) or 1; T = [c / l for c in T]
        N = (0.0, -T[2], T[1])                       # in-plane normal (perpendicular to T, x = 0)
        frames.append(N)
    for i in range(n + 1):                           # half-round wall: angle −90°…90° around T, x ≥ 0
        N = frames[i]
        for j in range(nr + 1):
            a = -math.pi / 2 + math.pi * j / nr
            r = rad[i]
            vs.append((r * math.cos(a), pts[i][1] + r * math.sin(a) * N[1], pts[i][2] + r * math.sin(a) * N[2]))
    W = nr + 1
    for i in range(n):
        for j in range(nr):
            p, q, r_, t = i * W + j, i * W + j + 1, (i + 1) * W + j, (i + 1) * W + j + 1
            fs += [(p, r_, q), (q, r_, t)]
    o = len(vs)                                      # flat cut face (x = 0)
    for i in range(n + 1):
        N = frames[i]
        vs.append((0.0, pts[i][1] + rad[i] * N[1], pts[i][2] + rad[i] * N[2]))
        vs.append((0.0, pts[i][1] - rad[i] * N[1], pts[i][2] - rad[i] * N[2]))
    for i in range(n):
        a, b, c, d = o + 2 * i, o + 2 * i + 1, o + 2 * i + 2, o + 2 * i + 3
        fs += [(a, b, c), (b, d, c)]
    return vs, fs


def ell(c, r):
    return lambda ph, th: (c[0] + r[0] * math.sin(ph) * math.sin(th), c[1] + r[1] * math.cos(ph), c[2] + r[2] * math.sin(ph) * math.cos(th))


def remap(f, a, b):
    return lambda ph, th: f(a + (b - a) * ph / math.pi, th)


def geo(d):
    L, W, pear, g = tab(d, L_), tab(d, W_), tab(d, PEAR), tab(d, GAP)
    w = lambda z: width(z, L, W, pear)
    H = L / 2
    out = {}
    # ectoderm (epiblast) on top, a little thicker over the neural plate later
    npw = tab(d, NPLATE) * W
    zn = tab(d, NODE) * H
    def ecto_top(z, x):
        bump = 0.0
        if npw > 0 and z > zn:
            bump = 0.07 * smoothstep(npw, npw * 0.6, x) * smoothstep(zn, zn + 0.2, z) * smoothstep(H * 0.98, H * 0.8, z)
        return g / 2 + TE + bump
    out["Ectoderm"] = sheet(-H, H, lambda z: 0.0, w, ecto_top, lambda z, x: g / 2)
    # endoderm: definitive endoderm from the midline out; hypoblast pushed to the rim
    we = tab(d, ENDO_W)
    out["Endoderm"] = sheet(-H, H, lambda z: 0.0, lambda z: max(1e-4, w(z) * we), lambda z, x: -g / 2, lambda z, x: -g / 2 - TN)
    out["Hypoblast"] = sheet(-H, H, lambda z: w(z) * we, lambda z: max(w(z) * we + 1e-4, w(z)), lambda z, x: -g / 2, lambda z, x: -g / 2 - TN * 0.8)
    # intraembryonic mesoderm between them, spreading from the streak
    mw, mz1 = tab(d, MESO_W), tab(d, MESO_Z1) * H
    mz0 = -0.86 * H
    zc = max(mz0 + 0.02, mz1)
    out["Intraembryonic mesoderm"] = sheet(mz0, zc, lambda z: 0.0, lambda z: max(1e-4, w(z) * 0.97 * mw * smoothstep(mz0, mz0 + 0.15, z) * smoothstep(zc, zc - 0.15, z)),
                                           lambda z, x: g / 2 - 0.004, lambda z, x: -g / 2 + 0.004, 36, 8)
    # primitive streak (ridge along the caudal midline) and node at its cranial end
    zs0 = CAUD * H
    ln = max(0.004, zn - zs0)
    out["Primitive streak"] = solid(ell((0.0, g / 2 + TE, zs0 + ln / 2), (0.05, 0.03, ln / 2)), 10, 20)
    nr = 0.07 if zn > zs0 + 0.02 else 0.002
    out["Primitive node"] = solid(ell((0.0, g / 2 + TE + 0.01, zn), (nr, nr * 0.7, nr)), 10, 16)
    # notochord: a rod from the node cranially to the prechordal plate (in the mesoderm layer)
    nt = tab(d, NOTO) * H
    nl = max(0.004, nt - zn) if nt > zn else 0.004
    nr2 = 0.045 if nt > zn + 0.01 else 0.002
    out["Notochord"] = solid(ell((0.0, 0.0, zn + nl / 2), (nr2, min(nr2, g / 2), nl / 2)), 10, 22)
    pp = smoothstep(16.5, 17.5, d)
    out["Prechordal plate"] = solid(ell((0.0, -g / 2 - TN * 0.5, 0.8 * H), (0.12 * pp + 0.002, 0.04, 0.07 * pp + 0.002)), 10, 14)
    out["Oropharyngeal membrane"] = solid(ell((0.0, 0.0, 0.9 * H), (0.1, g / 2 + 0.01, 0.05)), 8, 12)
    out["Cloacal membrane"] = solid(ell((0.0, 0.0, -0.92 * H), (0.08, g / 2 + 0.01, 0.04)), 8, 12)
    cg = smoothstep(17.5, 18.5, d)
    out["Cardiogenic area"] = solid(ell((w(0.95 * H) * 0.6, 0.0, 0.96 * H + 0.06), (0.22 * cg + 0.002, g / 2 * 0.9 + 0.002, 0.06 * cg + 0.002)), 10, 16)
    # amnion (dome over the ectoderm), yolk sac (under the endoderm), connecting stalk + allantois
    top = g / 2 + TE
    out["Amnion"] = shell(remap(ell((0, top, 0), (W * 1.02, 0.55, H * 1.02)), 0.0, math.pi / 2),
                          remap(ell((0, top, 0), (W * 1.0, 0.53, H * 1.0)), 0.0, math.pi / 2), 18, 26)
    bot = -g / 2 - TN
    out["Yolk sac"] = shell(remap(ell((0, bot, 0), (W * 1.0, 1.0, H * 0.98)), math.pi / 2, math.pi),
                            remap(ell((0, bot, 0), (W * 0.97, 0.97, H * 0.95)), math.pi / 2, math.pi), 18, 26)
    # connecting stalk: a thick mesodermal stalk from the CAUDAL END of the disc (where the
    # amnion and yolk sac meet), running caudally and dorsally toward the chorion
    def path(u):
        z = -H * 0.92 - 1.1 * u
        y = (top + bot) / 2 + 0.95 * u * u + 0.15 * u
        return (0.0, y, z)
    sp = [path(i / 24) for i in range(25)]
    out["Connecting stalk"] = half_tube(sp, [0.26 - 0.06 * (i / 24) for i in range(25)], 14)
    # allantois: a narrow diverticulum from the caudal wall of the yolk sac into the stalk
    al = smoothstep(15.5, 17.5, d)
    ap = [(0.0, path(i / 24 * 0.75 * al)[1] - 0.04 - 0.25 * (1 - i / 24) * 0.6, path(i / 24 * 0.75 * al)[2] + 0.12 * (1 - i / 24))
          for i in range(25)]
    out["Allantois"] = half_tube(ap, [0.002 + 0.05 * al] * 25, 8)
    return out, {"L": L, "W": W, "g": g, "zn": zn, "zs0": zs0, "H": H, "w": w, "mz1": mz1}


def build(path):
    g = GLB()
    mats = {
        "Ectoderm": ((0.24, 0.45, 0.88), 1.0), "Endoderm": ((0.97, 0.78, 0.22), 1.0),
        "Hypoblast": ((0.98, 0.9, 0.62), 1.0), "Intraembryonic mesoderm": ((0.86, 0.28, 0.28), 1.0),
        "Primitive streak": ((0.55, 0.3, 0.75), 1.0), "Primitive node": ((0.62, 0.36, 0.82), 1.0),
        "Notochord": ((0.35, 0.78, 0.42), 1.0), "Prechordal plate": ((0.95, 0.6, 0.15), 1.0),
        "Oropharyngeal membrane": ((0.95, 0.95, 0.95), 1.0), "Cloacal membrane": ((0.95, 0.95, 0.95), 1.0),
        "Cardiogenic area": ((0.75, 0.12, 0.2), 1.0), "Amnion": ((0.55, 0.78, 1.0), 0.18),
        "Yolk sac": ((0.98, 0.86, 0.5), 0.55), "Connecting stalk": ((0.86, 0.5, 0.48), 1.0),
        "Allantois": ((0.98, 0.8, 0.35), 1.0), "Ingressing cells": ((0.95, 0.45, 0.45), 1.0),
    }
    for n, (c, a) in mats.items():
        g.material(n, c, alpha=a, rough=0.5, double=True)
    states = [geo(d) for d in KF]
    tracks = []
    root = g.node("Week 3")

    def onehot(n, i):
        return tuple(1.0 if j == i - 1 else 0.0 for j in range(n))

    # when each part exists (outside its window it's scaled to 0 → no label, no sliver)
    LIFE = {"Primitive streak": (14.9, 21.5), "Primitive node": (14.9, 21.5), "Intraembryonic mesoderm": (14.9, 99),
            "Notochord": (16.4, 99), "Prechordal plate": (16.4, 99), "Cardiogenic area": (17.5, 99),
            "Allantois": (15.5, 99), "Hypoblast": (0, 17.0), "Oropharyngeal membrane": (16.8, 99),
            "Cloacal membrane": (16.8, 99)}
    E = 0.002
    for name in states[0][0]:
        base = states[0][0][name]
        tg = [st[0][name][0] for st in states[1:]]
        nd = g.node(name, g.mesh(name, base[0], base[1], name, targets=tg), parent=root)
        tracks.append((nd, "weights", [(d, onehot(len(tg), i)) for i, d in enumerate(KF)], "LINEAR"))
        if name in LIFE:
            a, b = LIFE[name]
            keys = [(0, 0.0 if a > 0 else 1.0)]
            if a > 0:
                keys += [(a - E, 0.0), (a, 1.0)]
            if b < 99:
                keys += [(b - E, 1.0), (b, 0.0)]
            tracks.append((nd, "scale", keys, "LINEAR"))

    # ingressing epiblast cells: down through the streak, then out between the layers
    rnd = random.Random(7)
    ico = solid(lambda ph, th: (math.sin(ph) * math.sin(th), math.cos(ph), math.sin(ph) * math.cos(th)), 5, 7)
    full = ([(-v[0], v[1], v[2]) for v in ico[0]] + list(ico[0]), ico[1] + [(a + len(ico[0]), c + len(ico[0]), b + len(ico[0])) for a, b, c in ico[1]])
    m_cell = g.mesh("Ingressing cells", full[0], full[1], "Ingressing cells")
    def info(d):
        return geo(d)[1]
    cache = {}
    def inf(d):
        d = round(d * 20) / 20                     # geo() is slow: share it between cells
        if d not in cache:
            cache[d] = info(d)
        return cache[d]
    # lots of cells, each with a visible life: sitting in the epiblast → converging on the
    # streak → diving through it → spreading out between the layers → settling (fades)
    N = 160
    for k in range(N):
        t0 = 14.9 + 2.9 * k / N + rnd.uniform(-0.08, 0.08)       # moment it dives into the streak
        to_endo = t0 < 16.0 and k % 2 == 0
        I0 = inf(t0)
        zs = rnd.uniform(I0["zs0"] + 0.05, max(I0["zs0"] + 0.06, I0["zn"] - 0.02))
        top = I0["g"] / 2 + TE
        x0 = rnd.uniform(0.12, 0.6) * I0["w"](zs)                 # where it starts in the epiblast
        z0 = zs + rnd.uniform(-0.15, 0.15)
        I1 = inf(t0 + 1.2)
        x1 = rnd.uniform(0.15, 0.95) * I1["w"](zs)
        z1 = min(I1["mz1"] - 0.05, zs + rnd.uniform(-0.15, 1.3))
        y1 = -I1["g"] / 2 - TN / 2 if to_endo else rnd.uniform(-0.25, 0.25) * I1["g"]
        ta = t0 - 0.7                                              # appears in the epiblast
        keys_t = [(0, (x0, top + 0.01, z0)), (ta, (x0, top + 0.01, z0)),
                  (t0, (0.03, top, zs)),                            # converged on the streak
                  (t0 + 0.3, (0.02, 0.0 if not to_endo else -0.02, zs)),
                  (t0 + 0.7, (max(0.05, x1 * 0.45), y1, (zs + z1) / 2)),
                  (t0 + 1.2, (max(0.06, x1), y1, z1))]
        r = 0.04
        nd = g.node("Ingressing cells", m_cell, s=0.0, parent=root)
        tracks.append((nd, "translation", keys_t, "LINEAR"))
        tracks.append((nd, "scale", [(0, 0.0), (ta - 0.05, 0.0), (ta, r), (t0 + 1.6, r), (t0 + 1.9, 0.0)], "LINEAR"))
    g.animate("Development", tracks)
    stages = [[14.0, "Day 14 · Bilaminar disc"], [15.0, "Day 15 · Primitive streak + node appear"],
              [15.3, "Day 15–16 · Gastrulation: endoderm displaces hypoblast"],
              [16.0, "Day 16 · Mesoderm spreads · allantois"], [16.6, "Day 17 · Notochordal process grows cranially"],
              [17.6, "Day 18 · Cardiogenic area · neural plate begins"], [19.0, "Day 19–21 · Neural plate · streak regresses"],
              [21.0, "Day 21 · Trilaminar disc"]]
    n = g.write(path, stages)
    print("wrote", path, n, "bytes")


if __name__ == "__main__":
    build(sys.argv[1])
