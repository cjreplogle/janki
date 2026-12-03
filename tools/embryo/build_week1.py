"""Week 1 (engine test + first content): fertilized zygote → cleavage → compaction →
morula, inside the zona pellucida. Schematic; cell volume is conserved through
cleavage (each daughter = parent radius × 2^-1/3). Time unit = days post-fertilization.

    python3 tools/embryo/build_week1.py assets/model3d/_jk3d_week1.glb
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from glb import GLB, icosphere, hemisphere  # noqa: E402

ZONA_IN = 1.0                       # inner radius of the zona (cells live inside)
R0 = 0.86                           # zygote radius
DIV = [(0, 1), (1.25, 2), (2.0, 4), (2.7, 8), (3.3, 16), (4.0, 32)]   # (day, cells)
MOVE = 0.35                         # days a division takes to settle
COMPACT = 3.0                       # from 8 cells on, cells press together (compaction)


def fib_sphere(n, r):
    pts = []
    for i in range(n):
        y = 1 - 2 * (i + 0.5) / n
        rr = math.sqrt(1 - y * y)
        a = i * math.pi * (3 - 5 ** 0.5)
        pts.append((r * rr * math.cos(a), r * y, r * rr * math.sin(a)))
    return pts


def layout(n, rc):
    """Cell centres for n cells of radius rc packed inside the zona."""
    if n == 1:
        return [(0, 0, 0)]
    if n == 2:
        return [(-rc * 0.98, 0, 0), (rc * 0.98, 0, 0)]
    if n == 4:                     # crosswise (≈ tetrahedral), as in human 4-cell embryos
        d = rc * 1.05
        return [(-d, d * 0.55, 0), (d, d * 0.55, 0), (0, -d * 0.55, -d), (0, -d * 0.55, d)]
    if n == 8:
        d = rc * 0.98
        return [(sx * d, sy * d, sz * d) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
    return fib_sphere(n, ZONA_IN - rc * 1.02)


RD = 0.5 ** (1 / 3)                 # daughter radius / parent radius (volume halves)
CLEAVE = 0.25                       # days the furrow takes to pinch a cell in two
STEPS = (0.25, 0.5, 0.75, 1.0)      # morph targets along the way


def cleave_shape(verts, s):
    """The dividing cell at progress s (0 = round, 1 = two touching daughters), as the
    union of two spheres traced radially from the centre (same topology as the sphere,
    so it can be a morph target). Lobes separate along local +x; the furrow is the
    waist where they meet. Lobes shrink toward daughter size as they separate."""
    rd = 1 + (RD - 1) * s
    c = s * 0.97 * rd
    out = []
    for u in verts:
        best = 0.0
        for sign in (-1, 1):
            b = u[0] * sign * c
            best = max(best, b + math.sqrt(max(0.0, b * b - c * c + rd * rd)))
        out.append((u[0] * best, u[1] * best, u[2] * best))
    return out


def jitter(gen, i):
    """Deterministic per-cell offset (days) for asynchronous cleavage: the 1st division
    is synchronous, later ones spread out (→ 3-cell, 5–7-cell stages appear)."""
    if gen <= 1:
        return 0.0
    h = math.sin((gen * 97 + i * 31) * 12.9898) * 43758.5453
    return ((h - math.floor(h)) - 0.5) * (0.3 if gen == 2 else 0.4)


def norm(v):
    l = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / l for c in v)


def dotp(a, b):
    return sum(a[k] * b[k] for k in range(3))


def pair_one(srcs, dsts):
    """Match each source to its nearest unclaimed destination (greedy)."""
    free, out = list(range(len(dsts))), []
    for p in srcs:
        free.sort(key=lambda i: sum((dsts[i][k] - p[k]) ** 2 for k in range(3)))
        out.append(dsts[free.pop(0)])
    return out


def tile(verts, d, R, th, alpha):
    """A unit sphere's vertices mapped onto a curved tile of a shell (radius R, thickness
    th) centred on direction d: the sphere's front half → outer face, back half → inner."""
    a = (1.0, 0.0, 0.0) if abs(d[0]) < 0.9 else (0.0, 1.0, 0.0)
    e1 = norm((a[1] * d[2] - a[2] * d[1], a[2] * d[0] - a[0] * d[2], a[0] * d[1] - a[1] * d[0]))
    e2 = (d[1] * e1[2] - d[2] * e1[1], d[2] * e1[0] - d[0] * e1[2], d[0] * e1[1] - d[1] * e1[0])
    out = []
    for u in verts:
        ud = dotp(u, d)
        v = [u[k] - ud * d[k] for k in range(3)]
        vl = math.sqrt(dotp(v, v))
        th_ang = vl * alpha
        dirn = d if vl < 1e-9 else tuple(d[k] * math.cos(th_ang) + v[k] / vl * math.sin(th_ang) for k in range(3))
        r = R + ud * th / 2
        out.append(tuple(dirn[k] * r for k in range(3)))
    return out


def quat_x_to(a):
    """Rotation taking +x onto unit vector a."""
    w = 1 + a[0]
    if w < 1e-6:
        return (0.0, 1.0, 0.0, 0.0)
    q = (0.0, -a[2], a[1], w)          # (x, y, z, w) = (x × a, 1 + x·a)
    l = math.sqrt(sum(c * c for c in q))
    return tuple(c / l for c in q)


def pair(parents, targets):
    """Give each parent its two nearest unclaimed daughter positions."""
    free, out = list(range(len(targets))), []
    for p in parents:
        free.sort(key=lambda i: sum((targets[i][k] - p[k]) ** 2 for k in range(3)))
        a, b = free.pop(0), free.pop(0)
        out.append((targets[a], targets[b]))
    return out


def build(path):
    g = GLB()
    # deeper tones: model-viewer's lighting bleaches pale colours toward white
    g.material("Zona pellucida", (0.55, 0.68, 0.85), alpha=0.22, rough=0.3)
    g.material("Zygote", (0.80, 0.42, 0.42), rough=0.5)
    # until syngamy the zygote is see-through, so the pronuclei show inside it
    g.material("Zygote (fertilized)", (0.85, 0.50, 0.50), alpha=0.42, rough=0.4)
    g.material("Female pronucleus", (0.50, 0.16, 0.62), rough=0.45)
    g.material("Male pronucleus", (0.12, 0.30, 0.78), rough=0.45)
    g.material("Blastomere", (0.80, 0.42, 0.42), rough=0.5)
    g.material("Polar body", (0.78, 0.66, 0.30), rough=0.55)
    g.material("Inner cell mass", (0.80, 0.42, 0.42), rough=0.5)   # same look as the morula cells
    g.material("Epiblast", (0.22, 0.42, 0.85), rough=0.5)              # week 2's colours
    g.material("Hypoblast", (0.95, 0.76, 0.25), rough=0.5)
    g.material("Trophoblast", (0.86, 0.52, 0.46), alpha=0.3, rough=0.45)

    hi, lo = icosphere(4), icosphere(3)
    m_zona = g.mesh("Zona pellucida", [tuple(c * 1.12 for c in v) for v in hi[0]], hi[1],
                    "Zona pellucida")
    m_zyg = g.mesh("Zygote", *hi, "Zygote")
    # dividing cells: round → furrowed → pinched in two (morph targets)
    cl = {}
    for key, (vs, fs), mat in (("zyg", hi, "Zygote"), ("hi", hi, "Blastomere"), ("lo", lo, "Blastomere")):
        cl[key] = g.mesh("Cleaving " + mat.lower(), vs, fs, mat,
                         targets=[cleave_shape(vs, st) for st in STEPS])
    m_big = g.mesh("Blastomere", *hi, "Blastomere")
    m_small = g.mesh("Blastomere small", *lo, "Blastomere")
    m_pb = g.mesh("Polar body", *lo, "Polar body")

    root = g.node("Embryo")
    # the zona as two halves (seamless while closed) so it can crack open at hatching
    hv, hf = hemisphere()
    m_zh = g.mesh("Zona pellucida", [tuple(c * 1.12 for c in v) for v in hv], hf, "Zona pellucida")
    zA = g.node("Zona pellucida", m_zh, parent=root)
    zB = g.node("Zona pellucida", m_zh, r=(0.0, 1.0, 0.0, 0.0), parent=root)
    tracks = []
    T_END = 4.6

    # zygote + 2nd polar body
    # Day 0–1: fertilization → pronuclei form, migrate, meet → syngamy (≈ day 0.85),
    # then the first cleavage. Before syngamy a see-through copy of the zygote is shown.
    SYN = 0.9
    m_zygt = g.mesh("Zygote (fertilized)", *hi, "Zygote (fertilized)")
    zygt = g.node("Zygote", m_zygt, s=R0, parent=root)
    tracks.append((zygt, "scale", [(0, R0), (SYN - 0.0005, R0), (SYN, 0.0)], "LINEAR"))
    zyg = g.node("Zygote", m_zyg, s=0.0, parent=root)
    m_fp = g.mesh("Female pronucleus", *lo, "Female pronucleus")
    m_mp = g.mesh("Male pronucleus", *lo, "Male pronucleus")
    fp = g.node("Female pronucleus", m_fp, s=0.0, parent=root)
    mp = g.node("Male pronucleus", m_mp, s=0.0, parent=root)
    # female forms under the polar bodies, male at the sperm-entry side; they grow,
    # drift to the centre until they touch, then their envelopes break down (shrink)
    tracks.append((fp, "translation", [(0, (0, 0.55, 0)), (0.3, (0, 0.45, 0)), (0.62, (0, 0.19, 0))], "LINEAR"))
    tracks.append((mp, "translation", [(0, (0.32, -0.5, 0.2)), (0.3, (0.22, -0.38, 0.12)), (0.62, (0, -0.19, 0))], "LINEAR"))
    for n in (fp, mp):
        tracks.append((n, "scale", [(0, 0.0), (0.3, 0.17), (0.62, 0.19), (0.8, 0.19), (SYN, 0.0)], "LINEAR"))
    # 1st polar body already there; the 2nd is pushed out at fertilization (meiosis II)
    pb = g.node("Polar body", m_pb, t=(0.0, R0 + 0.07, 0.0), s=0.09, parent=root)
    tracks.append((pb, "scale", [(0, 0.09), (1.8, 0.09), (2.3, 0.0)], "LINEAR"))
    pb2 = g.node("Polar body", m_pb, t=(0.15, R0 + 0.03, 0.05), s=0.0, parent=root)
    tracks.append((pb2, "scale", [(0, 0.0), (0.15, 0.08), (1.8, 0.08), (2.3, 0.0)], "LINEAR"))

    # cleavage tree. Each division: the parent is swapped for a "cleaving" copy (same
    # size, rotated so its furrow is across the division axis) that pinches in two over
    # CLEAVE days; then it's swapped for two daughter cells sitting exactly in its lobes,
    # which round up / move to their place. Swaps are invisible (identical shapes).
    E = 0.0005
    scale = {zyg: [(0, 0.0), (SYN - E, 0.0), (SYN, R0)]}   # node: scale keys (linear, E-wide steps)
    def gone(node, t):
        v = scale[node][-1][1]
        scale[node] += [(t - E, v), (t, 0.0)]
    first = {}                            # gen: earliest division (cell count starts rising)
    prev = [(zyg, (0, 0, 0), R0, "zyg", 0.0)]
    for gen, (td_gen, n) in enumerate(DIV[1:], 1):
        rc = R0 * (1 / n) ** (1 / 3)
        if n >= 8:
            rc *= 1.06                    # compaction: cells press together (overlap)
        targets = layout(n, rc)
        nxt = []
        for i, ((pnode, ppos, prad, kind, born), (ta, tb)) in enumerate(zip(prev, pair([p[1] for p in prev], targets))):
            # this cell's own division time (never before it has settled from its birth)
            td = max(td_gen + jitter(gen, i), born + MOVE + CLEAVE + 0.05)
            t0 = td - CLEAVE
            first[gen] = min(first.get(gen, 99), td)
            ax = [tb[k] - ta[k] for k in range(3)]
            l = math.sqrt(sum(c * c for c in ax)) or 1.0
            ax = [c / l for c in ax]
            gone(pnode, t0)
            cn = g.node("Cleaving", cl[kind if kind == "zyg" else ("hi" if n <= 4 else "lo")],
                        t=ppos, r=quat_x_to(ax), s=0.0, parent=root)
            scale[cn] = [(0, 0.0), (t0 - E, 0.0), (t0, prad)]
            gone(cn, td)
            wk = [(t0, (0.0,) * len(STEPS))]
            for i in range(len(STEPS)):
                wk.append((t0 + CLEAVE * (i + 1) / len(STEPS), tuple(1.0 if j == i else 0.0 for j in range(len(STEPS)))))
            tracks.append((cn, "weights", wk, "LINEAR"))
            lobe = 0.97 * RD * prad          # lobe centre offset at the end of the pinch
            for sign, tp in ((-1, ta), (1, tb)):
                start = tuple(ppos[k] + sign * ax[k] * lobe for k in range(3))
                d = g.node("Blastomere", m_big if n <= 4 else m_small, t=start, s=0.0, parent=root)
                scale[d] = [(0, 0.0), (td - E, 0.0), (td, RD * prad), (td + MOVE, rc)]
                tracks.append((d, "translation", [(0, start), (td, start), (td + MOVE, tp)], "LINEAR"))
                nxt.append((d, tp, rc, "cell", td))
        prev = nxt
    # ---- Day ~4.5–6: cavitation → blastocyst → hatching
    # Fluid collects inside the morula: the outer cells flatten into the trophoblast
    # (a thin shell; each cell morphs into one curved tile of it), the inner cells gather
    # at the embryonic pole as the inner cell mass, and the cavity (blastocele) opens.
    # The blastocyst expands, the zona cracks, and it hatches out (zona degrades).
    B0 = max(c[4] for c in prev) + MOVE + 0.05
    B1, B2 = B0 + 0.5, B0 + 1.1
    H1 = B2 + 0.5
    R1, R2, R3, TH = 0.95, 1.04, 1.25, 0.12
    P = norm((-0.2, 0.8, 0.4))
    cells = sorted(prev, key=lambda c: -dotp(c[1], P))
    icm, tro = cells[:8], cells[8:]
    # inner cell mass: a lens of cells against the inner wall at the pole
    C = [P[k] * (R1 - TH / 2 - icm[0][2] * 1.25) for k in range(3)]
    pts = []
    for q in fib_sphere(8, icm[0][2] * 1.3):
        along = dotp(q, P)
        pts.append(tuple(C[k] + q[k] - P[k] * along * 0.45 for k in range(3)))
    m_icm = g.mesh("Inner cell mass", *lo, "Inner cell mass")
    m_tro = g.mesh("Trophoblast wall", *hi, "Trophoblast")
    # late blastocyst: the ICM segregates — cells facing the cavity become hypoblast, the rest
    # epiblast (the bilaminar disc week 2 starts from)
    m_epi = g.mesh("Epiblast", *lo, "Epiblast")
    m_hyp = g.mesh("Hypoblast", *lo, "Hypoblast")
    SPLIT = B2 + 0.15
    pairs = list(zip(icm, pair_one([c[1] for c in icm], pts)))
    cav = sorted(range(len(pairs)), key=lambda i: dotp(pairs[i][1], P))[:3]     # nearest the cavity
    for i, ((node, pos, rc, kind, born), tp) in enumerate(pairs):
        gone(node, B0)
        p2 = tuple(tp[k] + P[k] * (R2 - R1) for k in range(3))
        p3 = tuple(tp[k] + P[k] * (R3 - R1) for k in range(3))
        tr = [(0, pos), (B0, pos), (B1, tp), (B2, p2), (H1, p3)]
        nn = g.node("Inner cell mass", m_icm, t=pos, s=0.0, parent=root)
        scale[nn] = [(0, 0.0), (B0 - E, 0.0), (B0, rc), (SPLIT - E, rc), (SPLIT, 0.0)]
        tracks.append((nn, "translation", tr, "LINEAR"))
        hy = i in cav
        n2 = g.node("Hypoblast" if hy else "Epiblast", m_hyp if hy else m_epi, t=pos, s=0.0, parent=root)
        scale[n2] = [(0, 0.0), (SPLIT - E, 0.0), (SPLIT, rc)]
        tracks.append((n2, "translation", tr, "LINEAR"))
    # trophoblast: each outer cell becomes one tile of the shell (morph targets at R1/R2/R3)
    D = [norm(v) for v in fib_sphere(len(tro), 1.0)]
    alpha = math.acos(1 - 2 / len(tro)) * 1.08         # tile angular radius (overlapping)
    for (node, pos, rc, kind, born), d in zip(tro, pair_one([c[1] for c in tro], D)):
        gone(node, B0)
        tg = [[tuple((w[k] - pos[k]) / rc for k in range(3)) for w in tile(lo[0], d, R, TH, alpha)]
              for R in (R1, R2, R3)]
        mt = g.mesh("Trophoblast", lo[0], lo[1], "Trophoblast", targets=tg)
        nn = g.node("Trophoblast", mt, t=pos, s=0.0, parent=root)
        scale[nn] = [(0, 0.0), (B0 - E, 0.0), (B0, rc)]
        gone(nn, B1)
        tracks.append((nn, "weights", [(B0, (0, 0, 0)), (B1, (1, 0, 0))], "LINEAR"))
    # once flattened, the tiles read as one smooth epithelial wall: a see-through shell
    # (outer + inner surface show its thickness) that expands and hatches
    for dr in (TH / 2, -TH / 2):
        sh = g.node("Trophoblast", m_tro, s=0.0, parent=root)
        scale[sh] = [(0, 0.0), (B1 - E, 0.0), (B1, R1 + dr), (B2, R2 + dr), (H1, R3 + dr)]
    # the zona cracks and the halves drift apart, then break down
    for zn, sx in ((zA, 1), (zB, -1)):
        tracks.append((zn, "translation", [(0, (0, 0, 0)), (B2, (0, 0, 0)), (H1, (sx * 0.55, -0.1, 0)), (H1 + 0.4, (sx * 0.8, -0.2, 0))], "LINEAR"))
        tracks.append((zn, "scale", [(0, 1.0), (B2, 1.0), (H1, 0.96), (H1 + 0.4, 0.0)], "LINEAR"))
    global T_END_W1
    T_END_W1 = H1 + 0.4
    BLAST = (B0, B1, B2, H1)
    for node, keys in scale.items():
        tracks.append((node, "scale", keys, "LINEAR"))
    g.animate("Development", tracks)
    stages = [[0, "Day 0 · Fertilization"], [0.25, "Day 0 · Pronuclei form"],
              [0.45, "Day 0.5 · Pronuclei migrate"], [0.62, "Day 0.6 · Pronuclei meet"], [0.8, "Day 1 · Syngamy → zygote"],
              [first[1] - CLEAVE, "Day 1 · First cleavage"],
              [first[1], "Day 1–1.5 · 2-cell"], [first[2], "Day ~2 · 3-cell → 4-cell"],
              [max(first[2] + 0.25, DIV[2][0] + 0.1), "Day 2 · 4-cell"],
              [first[3], "Day ~2.5 · 5–7-cell → 8-cell"], [COMPACT, "Day 3 · 8-cell, compaction"],
              [first[4], "Day 3.5 · Morula (→16 cells)"], [first[5], "Day 4 · Morula (→32 cells)"],
              [BLAST[0], "Day 4.5 · Cavitation"], [BLAST[1], "Day 5 · Blastocyst"],
              [BLAST[2], "Day 5.5 · Hatching from the zona"], [BLAST[3], "Day 6 · Hatched blastocyst"]]
    stages.sort(key=lambda x: x[0])
    n = g.write(path, stages)
    print("wrote", path, n, "bytes")


if __name__ == "__main__":
    build(sys.argv[1])
