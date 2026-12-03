"""Signed-distance sculpting of fetal shapes (weeks 10–40): body parts as ellipsoids and
tapered capsules ("round cones"), blended with smooth unions into ONE organic surface.
Frame matches the real-embryo morph: lateral side +z, head +y, face toward +x.

sculpt(params) → SDF on the shared morph grid (scan_morph.VOX / BOX).
"""
import numpy as np

import scan_morph as sm


def grid():
    shp = sm.grid_shape()
    ax = [sm.BOX[k, 0] + (np.arange(shp[k]) + 0.0) * sm.VOX for k in range(3)]
    X, Y, Z = np.meshgrid(*ax, indexing="ij")
    return X.astype(np.float32), Y.astype(np.float32), Z.astype(np.float32)


def smin(a, b, k):
    """Polynomial smooth minimum (blend radius k)."""
    h = np.clip(0.5 + 0.5 * (b - a) / k, 0, 1)
    return b * (1 - h) + a * h - k * h * (1 - h)


def smax(a, b, k):
    return -smin(-a, -b, k)


def ellipsoid(P, c, r, R=None):
    """Approximate SDF of an ellipsoid (centre c, radii r), optional rotation matrix R."""
    X, Y, Z = P
    d = np.stack([X - c[0], Y - c[1], Z - c[2]])
    if R is not None:
        d = np.tensordot(R.T, d, axes=1)
    r = np.asarray(r, np.float32)[:, None, None, None]
    k0 = np.sqrt(((d / r) ** 2).sum(0))
    k1 = np.sqrt(((d / r ** 2) ** 2).sum(0)) + 1e-9
    return k0 * (k0 - 1) / k1


def cone(P, a, b, ra, rb):
    """Capsule from a to b with radius ra → rb (round cone, approximate)."""
    X, Y, Z = P
    a = np.asarray(a, np.float32); b = np.asarray(b, np.float32)
    ab = b - a; L2 = float(ab @ ab)
    px, py, pz = X - a[0], Y - a[1], Z - a[2]
    t = np.clip((px * ab[0] + py * ab[1] + pz * ab[2]) / L2, 0, 1)
    dx, dy, dz = px - t * ab[0], py - t * ab[1], pz - t * ab[2]
    return np.sqrt(dx * dx + dy * dy + dz * dz) - (ra + (rb - ra) * t)


def chain(P, pts, radii, k):
    d = None
    for i in range(len(pts) - 1):
        s = cone(P, pts[i], pts[i + 1], radii[i], radii[i + 1])
        d = s if d is None else smin(d, s, k)
    return d


def rotz(deg):
    a = np.radians(deg); c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], np.float32)


def hand(P, wrist, dirn, side, size, curl):
    """Palm + 5 fingers, fingers curled toward the palm by `curl` (0 straight → 1 fist)."""
    dirn = np.asarray(dirn, float); dirn /= np.linalg.norm(dirn)
    up = np.array([0, 0, side], float)                      # palm normal points to the midline
    lat = np.cross(up, dirn); lat /= np.linalg.norm(lat)
    w = np.asarray(wrist, float)
    palm_c = w + dirn * size * 0.55
    d = ellipsoid(P, palm_c, (size * 0.55, size * 0.5, size * 0.22),
                  R=np.stack([dirn, lat, up], 1).astype(np.float32))
    for i, (off, ln) in enumerate(((-0.42, 0.55), (-0.15, 0.78), (0.1, 0.85), (0.33, 0.78), (0.52, 0.62))):
        base = w + dirn * size * (0.95 if i else 0.45) + lat * size * off * (1.0 if i else 1.4) + up * (size * 0.1 if i == 0 else 0)
        L = size * ln
        bend = curl * (0.9 if i else 0.4)
        mid = base + dirn * L * 0.5 * np.cos(bend * 0.5) - up * L * 0.5 * np.sin(bend * 0.5)
        tip = mid + dirn * L * 0.5 * np.cos(bend * 1.3) - up * L * 0.5 * np.sin(bend * 1.3)
        r = size * (0.13 if i else 0.15)
        d = smin(d, chain(P, [base, mid, tip], [r, r * 0.9, r * 0.75], size * 0.06), size * 0.12)
    return d


def foot(P, ankle, dirn, side, size):
    dirn = np.asarray(dirn, float); dirn /= np.linalg.norm(dirn)
    up = np.array([0, 0, side], float)
    lat = np.cross(up, dirn); lat /= np.linalg.norm(lat)
    a = np.asarray(ankle, float)
    d = ellipsoid(P, a + dirn * size * 0.5, (size * 0.62, size * 0.32, size * 0.24),
                  R=np.stack([dirn, lat, up], 1).astype(np.float32))
    d = smin(d, ellipsoid(P, a - dirn * size * 0.02, (size * 0.24, size * 0.26, size * 0.24)), size * 0.15)
    for i in range(5):
        off = -0.3 + 0.15 * i
        t = a + dirn * size * (1.08 - 0.06 * abs(i - 0.5)) + lat * size * off
        r = size * (0.11 if i == 0 else 0.08 - 0.006 * i)
        d = smin(d, ellipsoid(P, t, (r * 1.3, r, r)), size * 0.05)
    return d


def bend(P, kappa, cy=0.0, cx=-0.9):
    """Curl the body: rotate each point about the z axis through (cx, cy) by an angle
    proportional to its height → the trunk forms a C (back convex, chin toward chest)."""
    X, Y, Z = P
    a = kappa * (Y - cy)
    c, s = np.cos(a), np.sin(a)
    dx, dy = X - cx, Y - cy
    return (cx + dx * c - dy * s, cy + dx * s + dy * c, Z)


def fetus(P, fat=1.0, head=1.0, limb=1.0, curl=0.7, ear=1.0, kappa=0.22):
    """A fetus in the flexed fetal position. fat: subcutaneous fat (1 = term); head: head
    size factor; limb: limb length factor (relative to the trunk); curl: finger curl."""
    f = fat
    P = bend(P, kappa)
    # ---- head (cranium + face), tilted forward onto the chest
    H = 0.42 * head
    hc = np.array([0.04, 0.55, 0.0])
    d = ellipsoid(P, hc, (H * 0.96, H * 1.0, H * 0.86))
    face_c = hc + np.array([H * 0.48, -H * 0.38, 0])
    d = smin(d, ellipsoid(P, face_c, (H * 0.5, H * 0.55, H * 0.62)), H * 0.25)
    # cheeks (fat pads), chin, nose, brow
    for sz in (1, -1):
        d = smin(d, ellipsoid(P, face_c + np.array([H * 0.12, -H * 0.12, sz * H * 0.36]),
                               (H * 0.26 * (0.8 + 0.25 * f), H * 0.24 * (0.8 + 0.25 * f), H * 0.2 * (0.8 + 0.25 * f))), H * 0.12)
    d = smin(d, ellipsoid(P, face_c + np.array([H * 0.32, -H * 0.42, 0]), (H * 0.17, H * 0.14, H * 0.2)), H * 0.1)
    d = smin(d, ellipsoid(P, face_c + np.array([H * 0.52, H * 0.02, 0]), (H * 0.1, H * 0.13, H * 0.11)), H * 0.06)
    # closed eyes: shallow grooves; lips: a soft crease
    for sz in (1, -1):
        d = smax(d, -ellipsoid(P, face_c + np.array([H * 0.44, H * 0.2, sz * H * 0.26]), (H * 0.06, H * 0.035, H * 0.15)), H * 0.04)
    d = smax(d, -ellipsoid(P, face_c + np.array([H * 0.5, -H * 0.24, 0]), (H * 0.04, H * 0.02, H * 0.14)), H * 0.03)
    # ears: flattened shell + rim, behind the face
    for sz in (1, -1):
        ec = hc + np.array([-H * 0.05, -H * 0.12, sz * H * 0.84])
        e = ellipsoid(P, ec, (H * 0.2 * ear, H * 0.27 * ear, H * 0.07))
        e = smax(e, -ellipsoid(P, ec + np.array([H * 0.02, 0, sz * H * 0.05]), (H * 0.12 * ear, H * 0.18 * ear, H * 0.05)), H * 0.03)
        d = smin(d, e, H * 0.06)
    # ---- neck + trunk (C-curve: back convex), chest, belly, buttocks
    neck = cone(P, hc + np.array([-H * 0.25, -H * 0.75, 0]), (-0.12, 0.05, 0), 0.17 * (0.85 + 0.15 * f), 0.22 * (0.85 + 0.15 * f))
    d = smin(d, neck, 0.08)
    chest = ellipsoid(P, (-0.08, -0.05, 0.0), (0.27 * (0.88 + 0.14 * f), 0.3, 0.3 * (0.88 + 0.14 * f)))
    belly = ellipsoid(P, (0.0, -0.36, 0.0), (0.31 * (0.85 + 0.2 * f), 0.3, 0.31 * (0.85 + 0.18 * f)))
    back = cone(P, (-0.2, 0.08, 0), (-0.2, -0.55, 0), 0.2, 0.22)
    d = smin(d, smin(smin(chest, belly, 0.12), back, 0.1), 0.1)
    for sz in (1, -1):
        d = smin(d, ellipsoid(P, (-0.2, -0.62, sz * 0.12), (0.18 * (0.85 + 0.2 * f), 0.17, 0.15 * (0.85 + 0.2 * f))), 0.08)
    # ---- arms: shoulder → elbow (down at the side) → hand up by the face
    L = limb
    for sz in (1, -1):
        sh = np.array([-0.1, 0.12, sz * 0.27])
        el = sh + np.array([0.12 * L, -0.28 * L, sz * 0.05])
        wr = el + np.array([0.22 * L, 0.24 * L, -sz * 0.1])
        ra = 0.095 * (0.8 + 0.3 * f)
        d = smin(d, chain(P, [sh, el, wr], [ra, ra * 0.9, ra * 0.7], 0.03), 0.07)
        d = smin(d, hand(P, wr, wr - el + np.array([0.05, 0.08, -sz * 0.02]), sz, 0.11 * (0.9 + 0.15 * f), curl), 0.03)
    # ---- legs: hip → knee drawn up to the belly → ankle tucked under → foot
    for sz in (1, -1):
        hp = np.array([-0.06, -0.55, sz * 0.17])
        kn = hp + np.array([0.4 * L, 0.24 * L, sz * 0.07])        # knee drawn up toward the belly
        an = kn + np.array([-0.1 * L, -0.4 * L, -sz * 0.06])      # shin folded back down
        rl = 0.12 * (0.8 + 0.3 * f)
        d = smin(d, chain(P, [hp, kn, an], [rl * 1.15, rl * 0.85, rl * 0.6], 0.04), 0.09)
        d = smin(d, foot(P, an, (0.55, -0.35, -sz * 0.45), sz, 0.14 * (0.9 + 0.1 * f)), 0.04)
    # ---- umbilical cord: from the belly, looping away
    cord = chain(P, [(0.27, -0.42, 0.0), (0.45, -0.5, 0.05), (0.62, -0.72, 0.1), (0.66, -1.0, 0.12)],
                 [0.045, 0.042, 0.04, 0.04], 0.02)
    d = smin(d, cord, 0.03)
    return d
