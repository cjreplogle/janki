"""One world for weeks 3 → 8 so the week boundaries line up exactly (and the week
buttons can carry the camera across):

  * units: 1 unit = 14.5 mm (the real-embryo models: CS23's 29 mm greatest length = 2 units)
  * orientation: the real-scan frame — head +y, face +x, lateral +z (sagittal plane z = 0)
  * size: each model grows to scale (greatest length in mm by day)

The procedural weeks (3, 4) are built in their own frame (x lateral, y dorsal, z cranial,
flat disc length L ≈ 2.65); their ROOT node carries the rotation into the scan frame, a
centring offset, and an animated scale (mm / 14.5 per model unit).
"""
import math

MM_PER_UNIT = 14.5
DISC_L = 2.65                    # weeks 3–4 model length (units of their own frame)

# greatest length (mm) by fertilization day: disc (wk 3) → embryo (wk 4) → real stages
LEN_MM = {14: 0.3, 15: 0.4, 17: 0.7, 19: 1.0, 21: 1.5, 23: 2.2, 25: 3.0, 26: 3.5, 28: 4.5,
          33: 6.0, 39: 9.5, 44: 15.0, 49: 20.0, 56: 29.0}


def len_mm(d):
    ks = sorted(LEN_MM)
    if d <= ks[0]:
        return LEN_MM[ks[0]]
    for a, b in zip(ks, ks[1:]):
        if d <= b:
            return LEN_MM[a] + (LEN_MM[b] - LEN_MM[a]) * (d - a) / (b - a)
    return LEN_MM[ks[-1]]


def proc_scale(d):
    """Root scale for the procedural weeks: their DISC_L-long model → len_mm(d) in world units."""
    return len_mm(d) / MM_PER_UNIT / DISC_L


# rotation (procedural frame → scan frame): x lateral → −z, y dorsal → −x, z cranial → +y
#   matrix columns are the images of the procedural axes
R = ((0.0, -1.0, 0.0),
     (0.0, 0.0, 1.0),
     (-1.0, 0.0, 0.0))


def quat():
    """R as a quaternion (x, y, z, w)."""
    m = R
    tr = m[0][0] + m[1][1] + m[2][2]
    if tr > 0:
        s = math.sqrt(tr + 1.0) * 2
        return ((m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s, 0.25 * s)
    if m[0][0] > m[1][1] and m[0][0] > m[2][2]:
        s = math.sqrt(1.0 + m[0][0] - m[1][1] - m[2][2]) * 2
        return (0.25 * s, (m[0][1] + m[1][0]) / s, (m[0][2] + m[2][0]) / s, (m[2][1] - m[1][2]) / s)
    if m[1][1] > m[2][2]:
        s = math.sqrt(1.0 + m[1][1] - m[0][0] - m[2][2]) * 2
        return ((m[0][1] + m[1][0]) / s, 0.25 * s, (m[1][2] + m[2][1]) / s, (m[0][2] - m[2][0]) / s)
    s = math.sqrt(1.0 + m[2][2] - m[0][0] - m[1][1]) * 2
    return ((m[0][2] + m[2][0]) / s, (m[1][2] + m[2][1]) / s, 0.25 * s, (m[1][0] - m[0][1]) / s)


def apply(p):
    """Procedural-frame point → scan-frame direction (rotation only)."""
    return tuple(sum(R[i][j] * p[j] for j in range(3)) for i in range(3))


def add_root(g, tracks, days, name, centre=(0.0, 0.0, 0.0)):
    """Root node for a procedural week: rotation into the scan frame, centring, and the
    to-scale growth (animated scale). `centre` is a procedural-frame point that ends up at
    the world origin. Returns the root node index."""
    rc = apply(centre)
    nd = g.node(name, r=quat())
    keys_s, keys_t = [], []
    for d in days:
        s = proc_scale(d)
        keys_s.append((d, s))
        keys_t.append((d, tuple(-c * s for c in rc)))
    tracks.append((nd, "scale", keys_s, "LINEAR"))
    tracks.append((nd, "translation", keys_t, "LINEAR"))
    return nd
