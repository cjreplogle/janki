"""Weeks 5–8 (days 28–56, Carnegie stages 13–23): external form of the embryo.

The body is a swept tube along a curled centreline (C-shape at day 28, straightening
later) with a radius profile: the head grows relatively large, a neck appears, the
heart and liver bulge ventrally, the tail regresses. On it: pharyngeal arches (fade as
the face forms), the eye (moves from lateral toward the front), the ear (auricular
hillocks → auricle, rising from the neck), limb buds → paddles → digital rays → notched →
free digits (upper limb ~3 days ahead of the lower), elbows/knees, the umbilical cord
with the physiologically herniated midgut loop (from ~day 42), genital tubercle.
Paired structures are built for the right side and mirrored (scale x = −1).

Normalized size; real crown–rump length is in the stage names.

    python3 tools/embryo/build_weeks5_8.py assets/model3d/_jk3d_weeks5_8.glb
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from glb import GLB, icosphere  # noqa: E402
from shapes import smoothstep  # noqa: E402

KF = [28, 30, 32, 35, 38, 41, 44, 47, 50, 53, 56]
KF_FETAL = [56, 58, 60, 63, 66, 70]
L = 2.6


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


def qmul(a, b):
    ax, ay, az, aw = a; bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def quat_x_to(a):
    l = math.sqrt(sum(c * c for c in a)) or 1
    a = [c / l for c in a]
    w = 1 + a[0]
    if w < 1e-6:
        return (0.0, 1.0, 0.0, 0.0)
    q = (0.0, -a[2], a[1], w)
    l = math.sqrt(sum(c * c for c in q))
    return tuple(c / l for c in q)


class Body:
    """Curled centreline (s ∈ [−1, 1], tail→crown) on day d, as in week 4."""
    def __init__(self, d, n=400):
        kh = tab(d, {28: 3.4, 38: 3.0, 47: 2.4, 56: 1.9, 70: 1.45})          # head flexion persists
        kt = tab(d, {28: 3.3, 38: 2.6, 47: 1.8, 56: 1.2, 70: 0.7})          # tail curl relaxes
        km = tab(d, {28: 0.95, 35: 0.8, 44: 0.45, 56: 0.2, 70: 0.12})        # trunk straightens
        tail = tab(d, {28: 1.0, 44: 0.8, 50: 0.55, 56: 0.3, 63: 0.18})       # tail length factor
        self.tail = tail
        def k(s):
            return kh * smoothstep(0.42, 0.75, s) + kt * smoothstep(-0.45, -0.95, s) + km
        ss = [-1 + 2 * i / n for i in range(n + 1)]
        mid = n // 2
        al = [0.0] * (n + 1)
        for i in range(mid + 1, n + 1):
            al[i] = al[i - 1] + k(ss[i]) * (ss[i] - ss[i - 1])
        for i in range(mid - 1, -1, -1):
            al[i] = al[i + 1] - k(ss[i]) * (ss[i + 1] - ss[i])
        def seglen(s):            # the tail segment shortens as it regresses
            return L / 2 * (tail if s < -0.55 else 1.0)
        C = [(0.0, 0.0, 0.0)] * (n + 1)
        for i in range(mid + 1, n + 1):
            a = al[i]; ds = (ss[i] - ss[i - 1]) * seglen(ss[i])
            C[i] = (0.0, C[i - 1][1] - math.sin(a) * ds, C[i - 1][2] + math.cos(a) * ds)
        for i in range(mid - 1, -1, -1):
            a = al[i]; ds = (ss[i + 1] - ss[i]) * seglen(ss[i])
            C[i] = (0.0, C[i + 1][1] + math.sin(a) * ds, C[i + 1][2] - math.cos(a) * ds)
        self.ss, self.C, self.al, self.n, self.d = ss, C, al, n, d

    def at(self, s):
        f = (max(-1.0, min(1.0, s)) + 1) / 2 * self.n
        i = min(self.n - 1, int(f)); u = f - i
        C = tuple(self.C[i][k] * (1 - u) + self.C[i + 1][k] * u for k in range(3))
        return C, self.al[i] * (1 - u) + self.al[i + 1] * u

    def P(self, s, x, h):
        C, a = self.at(s)
        return (x, C[1] + h * math.cos(a), C[2] + h * math.sin(a))

    def q(self, s):
        _, a = self.at(s)
        return (math.sin(-a / 2), 0.0, 0.0, math.cos(-a / 2))


def radius(s, d):
    """Trunk half-height (dorsoventral) at s; lateral half-width is ~0.8 of it. The
    head is its own near-sphere (head_*), so the tube just narrows into a neck there."""
    neck = smoothstep(32, 50, d)
    r = 0.26 + 0.07 * bump(s, 0.1, 0.35)
    r *= 1 - (0.35 + 0.15 * neck) * smoothstep(0.45, 0.68, s)
    tailr = smoothstep(-1.0, -0.55, s)
    return max(0.012, r * (0.25 + 0.75 * tailr))


SH = 0.82                                   # where the head sits on the axis


def head_r(d):
    return tab(d, {28: 0.4, 38: 0.48, 47: 0.56, 56: 0.64, 70: 0.7})


def rot(q, v):
    """Rotate vector v by quaternion q (x, y, z, w)."""
    x, y, z, w = q
    tx, ty, tz = 2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])
    return (v[0] + w * tx + y * tz - z * ty, v[1] + w * ty + z * tx - x * tz, v[2] + w * tz + x * ty - y * tx)


def head_c(d, B):
    return B.P(SH, 0.0, -0.06)


def on_head(d, B, v, out=1.0):
    """Point on the head surface in the head's local direction v (x lateral, y dorsal,
    z cranial along the body)."""
    l = math.sqrt(sum(c * c for c in v)) or 1
    w = rot(B.q(SH), tuple(c / l for c in v))
    c, r = head_c(d, B), head_r(d) * out
    return tuple(c[k] + w[k] * r for k in range(3))


def ventral(s, d):
    """Extra ventral bulge: heart prominence (week 5–6), liver prominence (5–8)."""
    hp = tab(d, {28: 0.22, 38: 0.18, 47: 0.08, 56: 0.03})
    lp = tab(d, {28: 0.1, 38: 0.18, 47: 0.17, 56: 0.12})
    return hp * bump(s, 0.38, 0.08) + lp * bump(s, 0.18, 0.12)


def body_mesh(d, ns=110, nr=36):
    B = Body(d)
    vs, fs = [], []
    for i in range(ns + 1):
        s = -1 + 2 * i / ns
        r = radius(s, d)
        for j in range(nr):
            a = 2 * math.pi * j / nr
            x = 0.82 * r * math.sin(a)
            hy = r * math.cos(a)
            if hy < 0:
                hy -= ventral(s, d) * (-math.cos(a)) ** 2
            # dorsal somite ridges (weeks 5–6)
            som = tab(d, {28: 0.012, 41: 0.008, 47: 0.0})
            if hy > 0 and -0.6 < s < 0.5:
                hy += som * max(0, math.cos(s * 70)) * math.sin(a) ** 2
            vs.append(B.P(s, x, hy))
    for i in range(ns):
        for j in range(nr):
            a, b = i * nr + j, i * nr + (j + 1) % nr
            c, e = (i + 1) * nr + j, (i + 1) * nr + (j + 1) % nr
            fs.extend([(a, b, c), (b, e, c)])
    o = len(vs); vs.append(B.P(-1, 0, 0)); vs.append(B.P(1, 0, 0))
    for j in range(nr):
        fs.append((o, (j + 1) % nr, j)); fs.append((o + 1, ns * nr + j, ns * nr + (j + 1) % nr))
    return (vs, fs), B


def tube(pts, rad, nr=14, caps=True):
    vs, fs = [], []
    n = len(pts) - 1
    for i in range(n + 1):
        a = pts[max(0, i - 1)]; b = pts[min(n, i + 1)]
        T = [b[k] - a[k] for k in range(3)]; l = math.sqrt(sum(c * c for c in T)) or 1; T = [c / l for c in T]
        up = (0, 1, 0) if abs(T[1]) < 0.9 else (0, 0, 1)
        X = [up[1] * T[2] - up[2] * T[1], up[2] * T[0] - up[0] * T[2], up[0] * T[1] - up[1] * T[0]]
        l = math.sqrt(sum(c * c for c in X)) or 1; X = [c / l for c in X]
        Y = [T[1] * X[2] - T[2] * X[1], T[2] * X[0] - T[0] * X[2], T[0] * X[1] - T[1] * X[0]]
        r = rad[i]
        for j in range(nr):
            t = 2 * math.pi * j / nr
            vs.append(tuple(pts[i][k] + r * (math.cos(t) * X[k] + math.sin(t) * Y[k]) for k in range(3)))
    for i in range(n):
        for j in range(nr):
            a, b = i * nr + j, i * nr + (j + 1) % nr
            c, e = (i + 1) * nr + j, (i + 1) * nr + (j + 1) % nr
            fs.extend([(a, c, b), (b, c, e)])
    if caps:
        o = len(vs); vs.append(pts[0]); vs.append(pts[-1])
        for j in range(nr):
            fs.append((o, (j + 1) % nr, j)); fs.append((o + 1, n * nr + j, n * nr + (j + 1) % nr))
    return vs, fs


# ---------------------------------------------------------------- limbs
UPPER = {"len": {28: 0.06, 31: 0.16, 35: 0.3, 41: 0.46, 47: 0.6, 56: 0.74, 70: 0.92},
         "plate": {28: 0.0, 32: 0.02, 35: 0.075, 41: 0.11, 47: 0.13, 56: 0.14, 70: 0.16},
         "rays": {28: 0.0, 37: 0.0, 41: 0.25, 47: 0.45, 52: 0.75, 56: 0.9},
         "notch": {28: 0.0, 43: 0.0, 46: 0.35, 50: 0.75, 53: 0.95, 56: 1.0},
         "elbow": {28: 0.0, 41: 0.0, 47: 0.6, 56: 1.15, 70: 1.3}}
LOWER = {k: {d + 3: v for d, v in t.items()} for k, t in UPPER.items()}


def limb(d, P, lower=False):
    """Arm/leg (shoulder at the origin, growing along +x), returns (mesh, wrist pos)."""
    Ln, el = tab(d, P["len"]), tab(d, P["elbow"])
    pts, rad = [], []
    n = 24
    bud = smoothstep(0.06, 0.3, Ln)
    for i in range(n + 1):
        u = i / n
        # elbow bend at 45 % of the length, flexing ventrally (−y)
        if u < 0.45:
            p = (u * Ln, 0.0, 0.0)
        else:
            e = 0.45 * Ln; v = (u - 0.45) * Ln
            p = (e + v * math.cos(el), -v * math.sin(el) * (0.8 if not lower else -0.3), v * math.sin(el) * (0.0 if not lower else 0.7))
        pts.append(p)
        rb = 0.07 * (1 - bud) * math.sqrt(max(0.0, 1 - u * u)) + bud * (0.07 - 0.025 * u)
        rad.append(max(0.008, rb) * (1.0 if not lower else 1.1))
    return tube(pts, rad, 14), pts[-1]


def hand(d, P, nphi=120, nr=6):
    """Hand/foot plate in its own frame (fan along +x, spread in z, thin in y):
    paddle → digital rays (5 ridges) → interdigital notches deepen → free digits."""
    hp, A, N = tab(d, P["plate"]), tab(d, P["rays"]), tab(d, P["notch"])
    hp = max(hp, 0.004)
    rays = [-0.95, -0.47, 0.0, 0.45, 0.88]
    def R(phi):
        if abs(phi) > math.pi / 2:
            return hp * 0.55
        f = max(math.exp(-((phi - c) / 0.13) ** 2) for c in rays)
        return hp * ((1 - 0.7 * N) + (A * 1.6 + 0.7 * N) * f)
    vs, fs = [], []
    th = 0.025 + 0.15 * hp
    for side in (1, -1):
        o = len(vs)
        for i in range(nr + 1):
            for j in range(nphi):
                phi = -math.pi + 2 * math.pi * j / nphi
                rr = R(phi) * i / nr
                vs.append((rr * math.cos(phi), side * th * (1 - (i / nr) ** 2 * 0.6), rr * math.sin(phi)))
        for i in range(nr):
            for j in range(nphi):
                a, b = o + i * nphi + j, o + i * nphi + (j + 1) % nphi
                c, e = o + (i + 1) * nphi + j, o + (i + 1) * nphi + (j + 1) % nphi
                fs.extend([(a, c, b), (b, c, e)] if side > 0 else [(a, b, c), (b, e, c)])
    o2 = nphi * nr
    m = (nr + 1) * nphi
    for j in range(nphi):
        a, b = o2 + j, o2 + (j + 1) % nphi
        c, e = m + o2 + j, m + o2 + (j + 1) % nphi
        fs.extend([(a, b, c), (b, e, c)])
    return vs, fs


def build(path, fetal=False):
    global KF
    if fetal:
        KF = KF_FETAL
    g = GLB()
    mats = {"Embryo": ((0.93, 0.62, 0.55), 1.0, 0.55), "Upper limb": ((0.93, 0.6, 0.52), 1.0, 0.55),
            "Lower limb": ((0.93, 0.6, 0.52), 1.0, 0.55), "Hand plate": ((0.94, 0.62, 0.55), 1.0, 0.55),
            "Foot plate": ((0.94, 0.62, 0.55), 1.0, 0.55), "Eye": ((0.12, 0.10, 0.14), 1.0, 0.3),
            "Lens": ((0.75, 0.78, 0.85), 1.0, 0.2), "Auricle": ((0.95, 0.58, 0.5), 1.0, 0.55),
            "Pharyngeal arches": ((0.96, 0.66, 0.58), 1.0, 0.55), "Umbilical cord": ((0.85, 0.82, 0.9), 0.55, 0.4),
            "Herniated midgut": ((0.97, 0.78, 0.3), 1.0, 0.5), "Heart prominence": ((0.92, 0.5, 0.5), 1.0, 0.5),
            "Liver prominence": ((0.85, 0.48, 0.45), 1.0, 0.5), "Genital tubercle": ((0.92, 0.55, 0.5), 1.0, 0.5),
            "Nasal pit": ((0.55, 0.3, 0.3), 1.0, 0.5), "Eyelids": ((0.93, 0.6, 0.53), 1.0, 0.55)}
    for n, (c, a, r) in mats.items():
        g.material(n, c, alpha=a, rough=r, double=True)
    tracks = []
    root = g.node("Weeks 5-8")
    mirror = g.node("Left side", s=(-1.0, 1.0, 1.0), parent=root)

    def onehot(n, i):
        return tuple(1.0 if j == i - 1 else 0.0 for j in range(n))
    def W(nd, n):
        tracks.append((nd, "weights", [(d, onehot(n, i)) for i, d in enumerate(KF)], "LINEAR"))

    bodies = [body_mesh(d) for d in KF]
    Bs = [b[1] for b in bodies]
    nb = g.node("Embryo", g.mesh("Embryo", bodies[0][0][0], bodies[0][0][1], "Embryo",
                                 targets=[b[0][0] for b in bodies[1:]]), parent=root)
    W(nb, len(KF) - 1)

    ico = icosphere(3)
    balls = {}
    def ball(mat):
        if mat not in balls:
            balls[mat] = g.mesh(mat, ico[0], ico[1], mat)
        return balls[mat]

    def placed(name, mat, pos_fn, size_fn, rot_fn=None, sides=(root, mirror)):
        for par in sides:
            nd = g.node(name, ball(mat), s=0.0, parent=par)
            tracks.append((nd, "translation", [(d, pos_fn(d, B)) for d, B in zip(KF, Bs)], "LINEAR"))
            tracks.append((nd, "scale", [(d, size_fn(d)) for d in KF], "LINEAR"))
            if rot_fn:
                tracks.append((nd, "rotation", [(d, rot_fn(d, B)) for d, B in zip(KF, Bs)], "LINEAR"))

    # head (its own near-sphere, growing relatively larger)
    hm = g.mesh("Head", *icosphere(4), "Embryo")
    nh_ = g.node("Embryo", hm, parent=root)
    tracks.append((nh_, "translation", [(d, head_c(d, B)) for d, B in zip(KF, Bs)], "LINEAR"))
    tracks.append((nh_, "rotation", [(d, B.q(SH)) for d, B in zip(KF, Bs)], "LINEAR"))
    tracks.append((nh_, "scale", [(d, (head_r(d) * 0.94, head_r(d), head_r(d) * 1.06)) for d in KF], "LINEAR"))
    # face: the front of the head looks ventrally (head flexed onto the chest)
    FACE = (0.0, -0.75, 0.66)
    def eye_v(d):
        a = tab(d, {28: 0.35, 41: 0.75, 56: 1.05})          # radians from lateral toward the face
        return tuple(math.cos(a) * (1, 0, 0)[k] + math.sin(a) * FACE[k] for k in range(3))
    placed("Eye", "Eye", lambda d, B: on_head(d, B, eye_v(d), 0.97), lambda d: (0.075 * tab(d, {28: 0.6, 38: 1.0, 56: 1.15}),) * 3)
    placed("Lens", "Lens", lambda d, B: on_head(d, B, eye_v(d), 1.02), lambda d: (0.032 * tab(d, {28: 0.0, 32: 0.6, 38: 1.0, 56: 1.1}),) * 3)
    # nasal pits (week 5–6), on the front of the face
    placed("Nasal pit", "Nasal pit", lambda d, B: on_head(d, B, (0.18, -0.62, 0.78), 0.99),
           lambda d: (tab(d, {28: 0.0, 32: 0.035, 41: 0.04, 47: 0.0}),) * 3)
    # pharyngeal arches (neck sides), fading into face/neck by week 7
    for k in range(3):
        sa = 0.6 - 0.05 * k
        placed("Pharyngeal arches", "Pharyngeal arches",
               lambda d, B, sa=sa: B.P(sa, radius(sa, d) * 0.72, -radius(sa, d) * 0.25),
               lambda d, k=k: tuple(v * tab(d, {28: 1.0, 38: 0.7, 44: 0.25, 47: 0.0}) for v in (0.07, 0.1, 0.05)),
               lambda d, B, sa=sa: B.q(sa))
    # auricle: from the hillocks at the 1st groove (low, by the neck) rising up the side of the head
    def ear_v(d):
        up = tab(d, {35: -0.75, 47: -0.35, 56: -0.05})        # caudal-ventral → level with the eye
        return (1.0, up * 0.6, up)
    placed("Auricle", "Auricle", lambda d, B: on_head(d, B, ear_v(d), 0.98),
           lambda d: (tab(d, {28: 0.0, 35: 0.0, 38: 0.04, 47: 0.06, 56: 0.065}), tab(d, {28: 0.0, 35: 0.0, 38: 0.06, 47: 0.1, 56: 0.11}), tab(d, {28: 0.0, 35: 0.0, 38: 0.05, 47: 0.07, 56: 0.08})),
           lambda d, B: B.q(0.7))
    # genital tubercle (between the lower limbs, week 6–8)
    placed("Genital tubercle", "Genital tubercle", lambda d, B: B.P(-0.42, 0.0, -radius(-0.42, d) * 1.05),
           lambda d: (tab(d, {28: 0.0, 41: 0.0, 47: 0.05, 56: 0.06}),) * 3, sides=(root,))
    # umbilical cord + herniated midgut loop (from ~day 42)
    cords, guts = [], []
    for d, B in zip(KF, Bs):
        base = B.P(0.0, 0.0, -radius(0.0, d) - ventral(0.0, d))
        pts = [tuple(base[k] + (0.0, -1, -0.15)[k] * 0.9 * u + (0.0, 0.0, -0.2)[k] * u * u for k in range(3)) for u in [i / 20 for i in range(21)]]
        cords.append(tube(pts, [0.12] * 21, 18))
        h = tab(d, {28: 0.0, 41: 0.0, 44: 0.6, 47: 1.0, 56: 1.1, 63: 1.1, 70: 0.0})   # returns ~week 10
        gp = [tuple(base[k] + (0.06 * math.sin(2 * math.pi * u) * h, -(0.05 + 0.35 * h * math.sin(math.pi * u)), 0.06 * math.cos(2 * math.pi * u) * h)[k] for k in range(3)) for u in [i / 30 for i in range(31)]]
        guts.append(tube(gp, [0.03 * max(0.15, h)] * 31, 10))
    nc = g.node("Umbilical cord", g.mesh("Umbilical cord", cords[0][0], cords[0][1], "Umbilical cord", targets=[c[0] for c in cords[1:]]), parent=root)
    W(nc, len(KF) - 1)
    ng = g.node("Herniated midgut", g.mesh("Herniated midgut", guts[0][0], guts[0][1], "Herniated midgut", targets=[c[0] for c in guts[1:]]), parent=root)
    W(ng, len(KF) - 1)
    tracks.append((ng, "scale", [(0, 0.0), (41.9, 0.0), (42.0, 1.0), (69.5, 1.0), (70.0, 0.0)], "LINEAR"))
    # eyelids: grow over the eye and fuse (~week 9–10)
    placed("Eyelids", "Eyelids", lambda d, B: on_head(d, B, eye_v(d), 0.99),
           lambda d: (tab(d, {28: 0.0, 53: 0.0, 58: 0.07, 70: 0.09}), tab(d, {28: 0.0, 53: 0.0, 58: 0.05, 62: 0.088, 70: 0.095}), tab(d, {28: 0.0, 53: 0.0, 58: 0.05, 70: 0.06})),
           lambda d, B: qmul(B.q(SH), quat_x_to(eye_v(d))))
    # limbs (right side, mirrored to the left): arm/leg tube + hand/foot plate at the wrist
    for name, plate, P, s_at, aim in (("Upper limb", "Hand plate", UPPER, 0.42, {28: (1, 0, 0.1), 41: (0.7, -0.55, 0.2), 56: (0.45, -0.75, 0.35)}),
                                      ("Lower limb", "Foot plate", LOWER, -0.36, {28: (1, 0, -0.1), 44: (0.7, -0.45, -0.2), 56: (0.5, -0.55, 0.2)})):
        lim = [limb(d, P, name == "Lower limb") for d in KF]
        hands = [hand(d, P) for d in KF]
        lm = g.mesh(name, lim[0][0][0], lim[0][0][1], name, targets=[l[0][0] for l in lim[1:]])
        hm = g.mesh(plate, hands[0][0], hands[0][1], plate, targets=[h[0] for h in hands[1:]])
        for par in (root, mirror):
            nl = g.node(name, lm, parent=par)
            W(nl, len(KF) - 1)
            tr, ro = [], []
            for d, B in zip(KF, Bs):
                tr.append((d, B.P(s_at, radius(s_at, d) * 0.72, -0.04)))
                a = tab(d, {k: v[0] for k, v in aim.items()}), tab(d, {k: v[1] for k, v in aim.items()}), tab(d, {k: v[2] for k, v in aim.items()})
                ro.append((d, qmul(B.q(s_at), quat_x_to(a))))
            tracks.append((nl, "translation", tr, "LINEAR"))
            tracks.append((nl, "rotation", ro, "LINEAR"))
            nh = g.node(plate, hm, parent=nl)
            W(nh, len(KF) - 1)
            tracks.append((nh, "translation", [(d, l[1]) for d, l in zip(KF, lim)], "LINEAR"))
            t_plate = 32.0 if name == "Upper limb" else 35.0        # hand/foot plate visible from here
            tracks.append((nh, "scale", [(0, 0.0), (t_plate - 0.1, 0.0), (t_plate, 1.0)], "LINEAR"))
            # the hand turns to face the body as the elbow bends
            tracks.append((nh, "rotation", [(d, quat_x_to((math.cos(tab(d, P["elbow"])), -math.sin(tab(d, P["elbow"])) * 0.8, 0.0))) for d in KF], "LINEAR"))
    g.animate("Development", tracks)
    if fetal:
        stages = [[56, "Day 56 · Week 9 begins · fetal period · ~30 mm CRL"], [58, "Week 9 · eyelids grow over the eyes"],
                  [61, "Week 9 · ~40 mm · eyelids fused"], [63, "Week 10 · head ≈ half the CRL"],
                  [66, "Week 10 · ~50 mm · midgut returning to the abdomen"], [70, "Day 70 · end of week 10 · ~60 mm · intestines back in"]]
        n = g.write(path, stages)
        print("wrote", path, n, "bytes")
        return
    stages = [[28, "Day 28 · CS13 · 4–6 mm · C-shaped, limb buds"], [30, "Day 30 · CS13–14 · arches, lens placode"],
              [32, "Day 32 · CS14 · 5–7 mm · upper limb paddle begins"], [35, "Day 35 · CS15 · 7–9 mm · hand plate, nasal pits"],
              [38, "Day 38 · CS16 · 8–11 mm · foot plate, auricular hillocks"], [41, "Day 41 · CS17 · 11–14 mm · digital rays (hand)"],
              [44, "Day 44 · CS18 · 13–17 mm · notches between rays, elbow region"], [47, "Day 47 · CS19 · 16–18 mm · trunk straightening, midgut herniated"],
              [50, "Day 50 · CS20 · 18–22 mm · fingers separating, elbows bent"], [53, "Day 53 · CS21–22 · 22–28 mm · fingers free, toes separating"],
              [56, "Day 56 · CS23 · 27–31 mm · end of embryonic period, tail gone"]]
    n = g.write(path, stages)
    print("wrote", path, n, "bytes")


if __name__ == "__main__":
    build(sys.argv[1], fetal=len(sys.argv) > 2 and sys.argv[2] == "fetal")
