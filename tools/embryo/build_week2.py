"""Week 2 (days 6–14), half-cut cross-section: implantation and the bilaminar disc.

Hatched blastocyst attaches by its embryonic pole → trophoblast splits into cyto- and
syncytiotrophoblast, which invades the endometrium; the conceptus sinks in and is fully
embedded by day ~9 (coagulation plug, then the epithelium closes). The inner cell mass
becomes the bilaminar disc (epiblast + hypoblast) with the amniotic cavity under the
epiblast; hypoblast cells line the cavity (Heuser's membrane) → primary yolk sac;
lacunae open in the syncytiotrophoblast and fill with maternal blood; extraembryonic
mesoderm fills the space, then the chorionic cavity opens in it; the yolk sac pinches
down to the secondary yolk sac (+ exocoelomic cyst); the connecting stalk links the disc
to the chorion; cytotrophoblast columns push into the syncytium (primary villi).

Orientation: the embryonic pole points DOWN (−y) into the endometrium (surface y = 0);
z = cranio-caudal (−z caudal, where the connecting stalk is). Cut plane x = 0.

    python3 tools/embryo/build_week2.py assets/model3d/_jk3d_week2.glb
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from glb import GLB  # noqa: E402
from shapes import shell, solid, smoothstep  # noqa: E402

KF = [6.0, 7.0, 7.5, 8.0, 9.0, 10.5, 12.0, 13.0, 14.0]


def tab(d, table):
    """Linear interpolation in a {day: value} table."""
    ks = sorted(table)
    if d <= ks[0]:
        return table[ks[0]]
    for a, b in zip(ks, ks[1:]):
        if d <= b:
            f = (d - a) / (b - a)
            return table[a] + (table[b] - table[a]) * f
    return table[ks[-1]]


R_ = {6: 1.0, 7: 1.03, 7.5: 1.06, 8: 1.12, 9: 1.3, 10.5: 1.55, 12: 1.85, 13: 2.05, 14: 2.2}
CY = {6: 1.05, 7: 0.62, 7.5: 0.3, 8: -0.15, 9: -1.62, 10.5: -1.98, 12: -2.32, 13: -2.52, 14: -2.68}
SYN_B = {6: 0.004, 7: 0.004, 7.5: 0.01, 8: 0.03, 9: 0.22, 10.5: 0.3, 12: 0.34, 13: 0.36, 14: 0.36}
SYN_C = {6: 0.0, 7: 0.3, 7.5: 0.42, 8: 0.5, 9: 0.3, 10.5: 0.24, 12: 0.2, 13: 0.18, 14: 0.18}
AMN = {6: 0.012, 7.5: 0.012, 8: 0.1, 9: 0.16, 10.5: 0.2, 12: 0.26, 13: 0.3, 14: 0.32}
RD = {6: 0.42, 7.5: 0.42, 8: 0.45, 9: 0.5, 10.5: 0.55, 12: 0.6, 13: 0.63, 14: 0.66}
SYN_R = {6: 0.0, 7: 0.06, 8: 0.14, 9: 0.2, 12: 0.22, 14: 0.22}     # amplitude of the syncytial fingers
VILLI = {6: 0.0, 12: 0.0, 13: 0.07, 14: 0.12}
CT, HE, HH, TA = 0.07, 0.1, 0.06, 0.025


def U(ph, th):
    return (math.sin(ph) * math.sin(th), math.cos(ph), math.sin(ph) * math.cos(th))


def sphere_f(c, rfun):
    """Point function: centre c, radius rfun(u) along direction u."""
    def f(ph, th):
        u = U(ph, th)
        r = rfun(u, ph, th)
        return (c[0] + u[0] * r, c[1] + u[1] * r, c[2] + u[2] * r)
    return f


def remap(f, a, b):
    """Run a point function over φ ∈ [a, b] while its grid parameter spans [0, π]."""
    return lambda ph, th: f(a + (b - a) * ph / math.pi, th)


def geo(d):
    """Every part's geometry (in the conceptus frame) on day d."""
    R = tab(d, R_)
    sb, sc, vil = tab(d, SYN_B), tab(d, SYN_C), tab(d, VILLI)
    rd, amn = tab(d, RD), tab(d, AMN)
    # irregular, finger-like syncytium ("in and out"): lumpy trabeculae invading the stroma,
    # strongest at the embryonic pole where invasion is most active
    rough = tab(d, SYN_R)
    def bumps(u):
        x, y, z = u
        n = (math.sin(9.1 * x + 1.3) * math.sin(8.3 * y + 0.7) * math.sin(9.7 * z + 2.1)
             + 0.6 * math.sin(15.2 * x + 4.0 * y + 0.4) * math.sin(14.1 * z - 3.3 * y + 1.9)
             + 0.35 * math.sin(23.0 * y + 5.0 * z) * math.sin(21.0 * x - 2.0))
        return max(0.0, n) ** 1.6
    syn_t = lambda u: sb + sc * smoothstep(0.1, 0.85, -u[1]) + rough * bumps(u) * (0.45 + 0.55 * smoothstep(0.3, -0.9, u[1]))
    villi = lambda ph, th: vil * max(0.0, math.cos(7 * ph) * math.cos(7 * th)) ** 2
    out = {}
    out["Cytotrophoblast"] = shell(sphere_f((0, 0, 0), lambda u, ph, th: R + villi(ph, th)),
                                   sphere_f((0, 0, 0), lambda u, ph, th: R - CT))
    out["Syncytiotrophoblast"] = shell(sphere_f((0, 0, 0), lambda u, ph, th: R + 0.002 + syn_t(u)),
                                       sphere_f((0, 0, 0), lambda u, ph, th: R + 0.002), 72, 72)
    floor = -(R - CT)                       # inner surface at the embryonic pole
    # inner cell mass (days 6–7.5): a lens on the floor
    out["Inner cell mass"] = solid(lambda ph, th: (0.4 * math.sin(ph) * math.sin(th), floor + 0.15 + 0.15 * math.cos(ph),
                                                   0.4 * math.sin(ph) * math.cos(th)), 20, 20)
    epi_y = floor + amn + HE / 2
    hyp_y = epi_y + HE / 2 + HH / 2
    ell = lambda c, r: (lambda ph, th: (c[0] + r[0] * math.sin(ph) * math.sin(th), c[1] + r[1] * math.cos(ph),
                                        c[2] + r[2] * math.sin(ph) * math.cos(th)))
    out["Epiblast"] = solid(ell((0, epi_y, 0), (rd, HE / 2, rd)), 20, 24)
    out["Hypoblast"] = solid(ell((0, hyp_y, 0), (rd * 0.97, HH / 2, rd * 0.97)), 20, 24) if d >= 7.5 else \
        solid(ell((0, floor + 0.30, 0), (0.34, 0.035, 0.34)), 20, 24)     # days 6–7.5: a cap on the ICM's cavity face
    eb = epi_y - HE / 2 + 0.01              # amnion hangs from the epiblast rim, down to the floor
    out["Amnion"] = shell(remap(ell((0, eb, 0), (rd + TA * 0.3, amn + 0.01, rd + TA * 0.3)), math.pi / 2, math.pi),
                          remap(ell((0, eb, 0), (rd - TA, amn - TA * 0.6, rd - TA)), math.pi / 2, math.pi), 16, 24)
    out["Amniotic cavity"] = solid(remap(ell((0, eb, 0), (rd - TA * 1.2, max(0.004, amn - TA), rd - TA * 1.2)),
                                         math.pi / 2, math.pi), 12, 20)
    # yolk sac: a sphere cap from the hypoblast rim up; it spreads from the hypoblast
    # (days 8–9, Heuser's membrane) and, from day 12, pinches down to the secondary sac
    top_y = hyp_y + HH / 2
    r_ys = tab(d, {6: R - CT - 0.04, 9: R - CT - 0.04, 10.5: R - CT - 0.38, 12: 0.75, 13: 0.62, 14: 0.6})
    r_ys = max(r_ys, rd * 1.05)
    cyy = top_y + math.sqrt(max(0.0, r_ys * r_ys - (rd * 0.97) ** 2))
    ph_rim = math.pi - math.asin(min(1.0, rd * 0.97 / r_ys))
    spread = tab(d, {6: 0.0, 8: 0.0, 9: 1.0})          # 0 → only at the hypoblast, 1 → full sac
    ph_top = ph_rim * (1 - spread) * 0.995
    ys = lambda rr: remap(sphere_f((0, cyy, 0), lambda u, ph, th: rr), ph_top, ph_rim)
    out["Yolk sac"] = shell(ys(r_ys), ys(r_ys - 0.03), 24, 28)
    # extraembryonic mesoderm: lines the cytotrophoblast (somatic) — thick and loose at
    # first (fills the space), thinning as the chorionic cavity opens inside it
    mth = tab(d, {6: 0.002, 9: 0.002, 10.5: 0.32, 12: 0.1, 13: 0.08, 14: 0.08})
    som = lambda rr: remap(sphere_f((0, 0, 0), lambda u, ph, th: rr), 0.0, math.pi - 0.62)
    out["Extraembryonic mesoderm"] = shell(som(R - CT - 0.002), som(R - CT - mth), 20, 28)
    # splanchnic layer around the (secondary) yolk sac
    spl = tab(d, {6: 0.001, 11: 0.001, 12: 0.06, 14: 0.07})
    out["Extraembryonic mesoderm (splanchnic)"] = shell(ys(r_ys + spl), ys(r_ys + 0.001), 24, 28)
    out["Chorionic cavity"] = solid(remap(sphere_f((0, 0, 0), lambda u, ph, th: R - CT - mth - 0.01), 0.0, math.pi - 0.62), 16, 24)
    # connecting stalk: caudal (−z), from the disc/amnion to the chorion
    zs = -(rd + 0.3)
    stalk_len = max(0.05, (R - CT) * 0.92 - rd)
    out["Connecting stalk"] = solid(ell((0, epi_y - 0.05, -(rd + stalk_len / 2)), (0.16, 0.2, stalk_len / 2 + 0.08)), 16, 20)
    return out, {"R": R, "syn_t": syn_t, "cy": tab(d, CY), "epi_y": epi_y, "floor": floor, "r_ys": r_ys, "cyy": cyy}


def build(path):
    g = GLB()
    mats = {
        "Endometrium": ((0.60, 0.28, 0.30), 0.32, 0.75),     # see-through: the conceptus reads from any side
        "Uterine epithelium": ((0.88, 0.62, 0.60), 0.45, 0.5),
        "Syncytiotrophoblast": ((0.52, 0.20, 0.34), 1.0, 0.6),
        "Cytotrophoblast": ((0.88, 0.58, 0.46), 1.0, 0.5),
        "Inner cell mass": ((0.22, 0.42, 0.85), 1.0, 0.5),      # = epiblast (hypoblast cap on top)
        "Epiblast": ((0.22, 0.42, 0.85), 1.0, 0.5),
        "Hypoblast": ((0.95, 0.76, 0.25), 1.0, 0.5),
        "Amnion": ((0.45, 0.70, 0.95), 1.0, 0.5),
        "Amniotic cavity": ((0.55, 0.80, 1.0), 0.12, 0.3),
        "Yolk sac": ((0.98, 0.88, 0.55), 1.0, 0.5),
        "Extraembryonic mesoderm": ((0.92, 0.62, 0.60), 0.85, 0.6),
        "Chorionic cavity": ((0.9, 0.85, 0.75), 0.07, 0.3),
        "Connecting stalk": ((0.86, 0.50, 0.48), 1.0, 0.55),
        "Lacunae": ((0.55, 0.04, 0.07), 1.0, 0.4),
        "Coagulation plug": ((0.70, 0.22, 0.20), 1.0, 0.6),
        "Exocoelomic cyst": ((0.95, 0.85, 0.45), 0.8, 0.5),
    }
    for n, (c, a, r) in mats.items():
        g.material(n, c, alpha=a, rough=r, double=True)

    states = [geo(d) for d in KF]
    tracks = []
    root = g.node("Week 2")
    conc = g.node("Conceptus", parent=root)
    tracks.append((conc, "translation", [(d, (0, st[1]["cy"], 0)) for d, st in zip(KF, states)], "LINEAR"))

    def onehot(n, i):
        return tuple(1.0 if j == i - 1 else 0.0 for j in range(n))

    def morph_part(name, mat, parent, life=None):
        base = states[0][0][name]
        targets = [st[0][name][0] for st in states[1:]]
        m = g.mesh(name, base[0], base[1], mat, targets=targets)
        nd = g.node(name, m, parent=parent)
        tracks.append((nd, "weights", [(d, onehot(len(targets), i)) for i, d in enumerate(KF)], "LINEAR"))
        if life:
            tracks.append((nd, "scale", life, "LINEAR"))
        return nd

    E = 0.002
    def window(a, b):
        return [(0, 0.0), (a - E, 0.0), (a, 1.0), (b, 1.0), (b + E, 0.0)] if b else [(0, 0.0), (a - E, 0.0), (a, 1.0)]

    morph_part("Syncytiotrophoblast", "Syncytiotrophoblast", conc)
    morph_part("Cytotrophoblast", "Cytotrophoblast", conc)
    morph_part("Inner cell mass", "Inner cell mass", conc, [(0, 1.0), (7.5 - E, 1.0), (7.5, 0.0)])
    morph_part("Epiblast", "Epiblast", conc, window(7.5, None))
    morph_part("Hypoblast", "Hypoblast", conc, window(6.0, None))
    morph_part("Amnion", "Amnion", conc, window(7.6, None))
    morph_part("Amniotic cavity", "Amniotic cavity", conc, window(7.8, None))
    # primary yolk sac (spreads from the hypoblast) → secondary yolk sac (identical
    # swap at day 11.8, so each can be labelled by name)
    for nm, lf in (("Primary yolk sac", window(8.05, 11.8)), ("Secondary yolk sac", window(11.8, None))):
        base = states[0][0]["Yolk sac"]
        m = g.mesh(nm, base[0], base[1], "Yolk sac", targets=[st[0]["Yolk sac"][0] for st in states[1:]])
        nd = g.node(nm, m, parent=conc)
        tracks.append((nd, "weights", [(d, onehot(len(KF) - 1, i)) for i, d in enumerate(KF)], "LINEAR"))
        tracks.append((nd, "scale", lf, "LINEAR"))
    morph_part("Extraembryonic mesoderm", "Extraembryonic mesoderm", conc, window(9.2, None))
    morph_part("Extraembryonic mesoderm (splanchnic)", "Extraembryonic mesoderm", conc, window(11.0, None))
    morph_part("Chorionic cavity", "Chorionic cavity", conc, window(11.4, None))
    morph_part("Connecting stalk", "Connecting stalk", conc, window(12.0, None))

    # lacunae: blood-filled spaces in the syncytium (cut in half by the section plane)
    lac = solid(lambda ph, th: (0.0 + math.sin(ph) * math.sin(th), math.cos(ph), math.sin(ph) * math.cos(th)), 12, 14)
    m_lac = g.mesh("Lacunae", [(v[0] - 0.006, v[1], v[2]) for v in lac[0]], lac[1], "Lacunae")
    angs = [0.35, 0.8, 1.25, 1.75, 2.2, 2.65, -0.55, -1.0, -1.5, -1.95, -2.4, 3.0]
    for k, a in enumerate(angs):
        keys_t, keys_s = [], []
        for d, st in zip(KF, states):
            info = st[1]
            u = (0.0, -math.cos(a), math.sin(a))          # direction in the cut plane
            t = info["syn_t"](u)
            r = info["R"] + 0.002 + t * 0.5
            keys_t.append((d, (0.0, u[1] * r, u[2] * r)))
            grow = smoothstep(9.0 + 0.15 * (k % 4), 11.0, d)
            keys_s.append((d, max(0.0, t * 0.38 * grow)))
        nd = g.node("Lacunae", m_lac, s=0.0, parent=conc)
        tracks.append((nd, "translation", keys_t, "LINEAR"))
        tracks.append((nd, "scale", [(0, 0.0)] + keys_s[1:], "LINEAR"))
    # exocoelomic cyst (pinched off from the primary yolk sac), abembryonic side
    cyst = solid(lambda ph, th: (math.sin(ph) * math.sin(th), math.cos(ph), math.sin(ph) * math.cos(th)), 12, 14)
    m_cy = g.mesh("Exocoelomic cyst", cyst[0], cyst[1], "Exocoelomic cyst")
    cy_keys = []
    for d, st in zip(KF, states):
        info = st[1]
        cy_keys.append((d, (0.0, info["R"] - 0.55, 0.35)))
    ndc = g.node("Exocoelomic cyst", m_cy, s=0.0, parent=conc)
    tracks.append((ndc, "translation", cy_keys, "LINEAR"))
    tracks.append((ndc, "scale", [(0, 0.0), (12.0, 0.0), (13.0, 0.22), (14.0, 0.24)], "LINEAR"))

    # endometrium: a block with the conceptus set into its cut face (hole follows the
    # syncytium's outline), translucent epithelium on top, coagulation plug at the entry
    W, D, X = 3.4, 5.9, 2.2
    REF = (0.0, -2.6)
    def holed_face(info, n=96):
        f = sphere_f((0, 0, 0), lambda u, ph, th: info["R"] + 0.004 + info["syn_t"](u))
        loop = []
        for i in range(n // 2 + 1):
            ph = math.pi * i / (n // 2)
            p = f(ph, 0.0); loop.append((p[1] + info["cy"], p[2]))
        for i in range(n // 2 - 1, 0, -1):
            ph = math.pi * i / (n // 2)
            p = f(ph, math.pi); loop.append((p[1] + info["cy"], p[2]))
        hole, outer = [], []
        for y, z in loop:
            y = min(y, -0.0005)                         # above the surface: no hole
            hole.append((0.004, y, z))
            dy, dz = y - REF[0] - REF[1], z
            dy = y - REF[1]
            ts = []
            if dy > 1e-9: ts.append((0.0 - REF[1]) / dy)
            if dy < -1e-9: ts.append((-D - REF[1]) / dy)
            if dz > 1e-9: ts.append(W / dz)
            if dz < -1e-9: ts.append(-W / dz)
            t = min(ts)
            outer.append((0.004, REF[1] + dy * t, dz * t))
        hole.append(hole[0]); outer.append(outer[0])
        vs = hole + outer
        m = len(hole)
        fs = []
        for i in range(m - 1):
            a, b, c, e = i, i + 1, m + i, m + i + 1
            fs += [(a, b, c), (b, e, c)]
        return vs, fs
    faces = [holed_face(st[1]) for st in states]
    m_face = g.mesh("Endometrium", faces[0][0], faces[0][1], "Endometrium", targets=[f[0] for f in faces[1:]])
    nf = g.node("Endometrium", m_face, parent=root)
    tracks.append((nf, "weights", [(d, onehot(len(KF) - 1, i)) for i, d in enumerate(KF)], "LINEAR"))
    def quad(p0, du, dv, n=4):
        vs = [tuple(p0[k] + du[k] * i / n + dv[k] * j / n for k in range(3)) for i in range(n + 1) for j in range(n + 1)]
        fs = []
        for i in range(n):
            for j in range(n):
                a, b, c, e = i * (n + 1) + j, i * (n + 1) + j + 1, (i + 1) * (n + 1) + j, (i + 1) * (n + 1) + j + 1
                fs += [(a, c, b), (b, c, e)]
        return vs, fs
    body = []
    for q in (quad((X, -D, -W), (0, D, 0), (0, 0, 2 * W)), quad((0, -D, -W), (X, 0, 0), (0, 0, 2 * W)),
              quad((0, -D, -W), (X, 0, 0), (0, D, 0)), quad((0, -D, W), (X, 0, 0), (0, D, 0))):
        o = len(body and body[0] or [])
        body.append(q)
    vs, fs = [], []
    for v, f in body:
        o = len(vs); vs += v; fs += [(a + o, b + o, c + o) for a, b, c in f]
    g.node("Endometrium", g.mesh("Endometrium body", vs, fs, "Endometrium"), parent=root)
    ep = quad((0, 0, -W), (X, 0, 0), (0, 0, 2 * W), 6)
    ep2 = quad((0, -0.06, -W), (X, 0, 0), (0, 0, 2 * W), 6)
    g.node("Uterine epithelium", g.mesh("Uterine epithelium", ep[0] + ep2[0], ep[1] + [(a + len(ep[0]), b + len(ep[0]), c + len(ep[0])) for a, b, c in ep2[1]], "Uterine epithelium"), parent=root)
    plug = solid(lambda ph, th: (0.55 * math.sin(ph) * math.sin(th), 0.08 * math.cos(ph), 0.55 * math.sin(ph) * math.cos(th)), 10, 16)
    npl = g.node("Coagulation plug", g.mesh("Coagulation plug", [(v[0] - 0.008, v[1] - 0.03, v[2]) for v in plug[0]], plug[1], "Coagulation plug"), s=0.0, parent=root)
    tracks.append((npl, "scale", [(0, 0.0), (9.0, 0.0), (9.4, 1.0), (11.5, 1.0), (12.5, 0.0)], "LINEAR"))

    g.animate("Development", tracks)
    stages = [[6.0, "Day 6 · Blastocyst attaches"], [6.6, "Day 7 · Syncytiotrophoblast invades"],
              [7.5, "Day 7.5 · Bilaminar disc (epiblast + hypoblast)"], [7.8, "Day 8 · Amniotic cavity"],
              [8.4, "Day 8–9 · Primary yolk sac (Heuser's membrane)"], [9.0, "Day 9 · Fully embedded · lacunae"],
              [10.0, "Day 10–11 · Extraembryonic mesoderm"], [11.4, "Day 12 · Chorionic cavity opens"],
              [12.2, "Day 12–13 · Secondary yolk sac · connecting stalk"], [13.2, "Day 13–14 · Primary villi"],
              [14.0, "Day 14"]]
    n = g.write(path, stages)
    print("wrote", path, n, "bytes")


if __name__ == "__main__":
    build(sys.argv[1])
