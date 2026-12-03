"""Half-cut shapes for the cross-section models (week 2 on). Everything is cut by the
plane x = 0 and keeps the x ≥ 0 half, so the camera looks at the cut face from −x.

Every shape is built from a POINT FUNCTION over a fixed (φ, θ) grid, so the same
function with different parameters gives a mesh with identical topology — usable as a
morph target of the first. Angles: φ from +y (0 = top, π = bottom), θ around y from +z
toward +x, restricted to [0, π] so x = sin φ · sin θ ≥ 0.

Each builder returns (verts, faces). Cut faces get their own vertices (flat shading).
"""
import math


def ell_point(c, r):
    """Point function of an ellipsoid (centre c, radii r = (rx, ry, rz))."""
    def f(ph, th):
        return (c[0] + r[0] * math.sin(ph) * math.sin(th), c[1] + r[1] * math.cos(ph),
                c[2] + r[2] * math.sin(ph) * math.cos(th))
    return f


def _grid(f, ph0, ph1, nph, nth, flip=False):
    vs = [f(ph0 + (ph1 - ph0) * i / nph, math.pi * j / nth) for i in range(nph + 1) for j in range(nth + 1)]
    fs = []
    W = nth + 1
    for i in range(nph):
        for j in range(nth):
            a, b, c, d = i * W + j, i * W + j + 1, (i + 1) * W + j, (i + 1) * W + j + 1
            fs += [(a, c, b), (b, c, d)] if not flip else [(a, b, c), (b, d, c)]
    return vs, fs


def _outline(f, ph0, ph1, nph):
    """The patch's edge in the cut plane: θ = 0 side top→bottom, then θ = π back up."""
    a = [f(ph0 + (ph1 - ph0) * i / nph, 0.0) for i in range(nph + 1)]
    b = [f(ph0 + (ph1 - ph0) * i / nph, math.pi) for i in range(nph + 1)]
    return a, b


def _merge(parts):
    vs, fs = [], []
    for v, f in parts:
        o = len(vs)
        vs += v
        fs += [(a + o, b + o, c + o) for a, b, c in f]
    return vs, fs


def _strip(p, q, flip=False):
    """Quad strip between two equal-length point rows."""
    vs = list(p) + list(q)
    n = len(p)
    fs = []
    for i in range(n - 1):
        a, b, c, d = i, i + 1, n + i, n + i + 1
        fs += [(a, c, b), (b, c, d)] if not flip else [(a, b, c), (b, d, c)]
    return vs, fs


def _fan(center, ring, flip=False):
    vs = [center] + list(ring)
    fs = [(0, i + 1, i + 2) if not flip else (0, i + 2, i + 1) for i in range(len(ring) - 1)]
    return vs, fs


def solid(f, nph=24, nth=24, ph0=0.0, ph1=math.pi, cap_y=None):
    """A solid half-body: surface + its flat cut face (x = 0). For a partial body
    (ph1 < π, e.g. a dome) the open rim is closed by a flat cap at that latitude."""
    surf = _grid(f, ph0, ph1, nph, nth)
    a, b = _outline(f, ph0, ph1, nph)
    # cut face: region between the θ=0 and θ=π edges (both in the x=0 plane)
    cut = _strip(a, b, flip=True)
    parts = [surf, cut]
    if ph1 < math.pi - 1e-6:       # close the bottom rim with a fan
        ring = [f(ph1, math.pi * j / nth) for j in range(nth + 1)]
        cy = sum(p[1] for p in ring) / len(ring)
        parts.append(_fan((sum(p[0] for p in ring) / len(ring) * 0, cy, (ring[0][2] + ring[-1][2]) / 2), ring, flip=True))
    if ph0 > 1e-6:
        ring = [f(ph0, math.pi * j / nth) for j in range(nth + 1)]
        cy = sum(p[1] for p in ring) / len(ring)
        parts.append(_fan((0.0, cy, (ring[0][2] + ring[-1][2]) / 2), ring))
    return _merge(parts)


def shell(fo, fi, nph=32, nth=32, ph0=0.0, ph1=math.pi):
    """A hollow half-shell between an outer and an inner surface (point functions over
    the same grid) + the cut annulus + rims where the shell is open (ph0 > 0 / ph1 < π)."""
    outer = _grid(fo, ph0, ph1, nph, nth)
    inner = _grid(fi, ph0, ph1, nph, nth, flip=True)
    ao, bo = _outline(fo, ph0, ph1, nph)
    ai, bi = _outline(fi, ph0, ph1, nph)
    parts = [outer, inner, _strip(ao, ai), _strip(bo, bi, flip=True)]
    for ph, fl in ((ph0, True), (ph1, False)):
        if 1e-6 < ph < math.pi - 1e-6:
            ro = [fo(ph, math.pi * j / nth) for j in range(nth + 1)]
            ri = [fi(ph, math.pi * j / nth) for j in range(nth + 1)]
            parts.append(_strip(ro, ri, flip=fl))
    return _merge(parts)


def box(x0, x1, y0, y1, z0, z1, n=6):
    """An axis box (the cut face is its x0 side). Subdivided a little for lighting."""
    def face(p0, du, dv):
        vs = [tuple(p0[k] + du[k] * i / n + dv[k] * j / n for k in range(3)) for i in range(n + 1) for j in range(n + 1)]
        fs = []
        for i in range(n):
            for j in range(n):
                a, b, c, d = i * (n + 1) + j, i * (n + 1) + j + 1, (i + 1) * (n + 1) + j, (i + 1) * (n + 1) + j + 1
                fs += [(a, c, b), (b, c, d)]
        return vs, fs
    X, Y, Z = x1 - x0, y1 - y0, z1 - z0
    return _merge([
        face((x0, y0, z0), (0, Y, 0), (0, 0, Z)),          # x0 (cut face, looks −x)
        face((x1, y0, z0), (0, 0, Z), (0, Y, 0)),
        face((x0, y1, z0), (X, 0, 0), (0, 0, Z)) if False else face((x0, y1, z0), (0, 0, Z), (X, 0, 0)),
        face((x0, y0, z0), (X, 0, 0), (0, 0, Z)),
        face((x0, y0, z0), (X, 0, 0), (0, Y, 0)) if False else face((x0, y0, z0), (0, Y, 0), (X, 0, 0)),
        face((x0, y0, z1), (X, 0, 0), (0, Y, 0)),
    ])


def smoothstep(e0, e1, x):
    t = max(0.0, min(1.0, (x - e0) / (e1 - e0)))
    return t * t * (3 - 2 * t)
