"""Offline tools for the real-embryo morph (weeks 5–8): load the Carnegie-stage surface
scans (NIH 3D, CC-BY, from the Virtual Human Embryo project), bring them into one
frame, render orthographic views with a coordinate grid (to read landmark positions
off), and look up surface points.

Needs numpy/scipy/scikit-image/trimesh (a scratch venv, not Anki's Python).
"""
import json
import struct

import numpy as np


def load_glb(path):
    """Vertices (N,3) and faces (M,3) of the first mesh in a .glb (node transform applied)."""
    d = open(path, "rb").read()
    jl = struct.unpack("<I", d[12:16])[0]
    j = json.loads(d[20:20 + jl])
    bin0 = 20 + jl + 8
    def acc(i):
        a = j["accessors"][i]; bv = j["bufferViews"][a["bufferView"]]
        nc = {"SCALAR": 1, "VEC3": 3}[a["type"]]
        dt = {5126: np.float32, 5125: np.uint32, 5123: np.uint16}[a["componentType"]]
        off = bin0 + bv.get("byteOffset", 0) + a.get("byteOffset", 0)
        return np.frombuffer(d, dtype=dt, count=a["count"] * nc, offset=off).reshape(-1, nc) if nc > 1 else \
            np.frombuffer(d, dtype=dt, count=a["count"], offset=off)
    p = j["meshes"][0]["primitives"][0]
    V = acc(p["attributes"]["POSITION"]).astype(np.float64)
    F = acc(p["indices"]).astype(np.int64).reshape(-1, 3)
    for n in j["nodes"]:
        if n.get("mesh") == 0 and "matrix" in n:
            M = np.array(n["matrix"]).reshape(4, 4).T
            V = (np.c_[V, np.ones(len(V))] @ M.T)[:, :3]
    return V, F


def rot(axis, deg):
    a = np.radians(deg); c, s = np.cos(a), np.sin(a)
    if axis == "x":
        return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])
    if axis == "y":
        return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def render(V, F, view, size=480, pad=0.06):
    """Orthographic depth-shaded render. view: 'front' (look along −z… i.e. from +z),
    'side' (from +x), 'top' (from +y). Returns (rgb uint8 image, (u0, v0, scale, axes))
    so pixel (px, py) ↔ model coords: u = u0 + px/scale, v = v0 − py/scale."""
    ax = {"front": (0, 1, 2), "side": (2, 1, 0), "top": (0, 2, 1)}[view]
    flip = {"front": 1, "side": -1, "top": -1}[view]
    U = V[:, ax[0]] * (flip if view == "side" else 1)
    W = V[:, ax[1]] if view != "top" else -V[:, ax[1]]
    Z = V[:, ax[2]] * (1 if view == "front" else (1 if view == "side" else 1))
    u0, u1, w0, w1 = U.min(), U.max(), W.min(), W.max()
    span = max(u1 - u0, w1 - w0) * (1 + 2 * pad)
    scale = size / span
    cu, cw = (u0 + u1) / 2, (w0 + w1) / 2
    px = (U - cu) * scale + size / 2
    py = size / 2 - (W - cw) * scale
    # vertex splats (2×2 px) with a z-buffer — vectorized, plenty for reading landmarks
    vn = np.zeros_like(V)
    fn = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    for k in range(3):
        np.add.at(vn, F[:, k], fn)
    vn /= np.linalg.norm(vn, axis=1, keepdims=True) + 1e-12
    vd = np.zeros(3); vd[ax[2]] = 1.0
    if view != "front":
        vd = -vd if view == "top" else vd
    lam = np.clip(np.abs(vn @ vd) * 0.75 + np.abs(vn @ np.array([0.4, 0.6, 0.3])) * 0.25, 0, 1)
    depth = np.full((size, size), -np.inf); shade = np.zeros((size, size))
    zz = Z if view == "front" else (Z if view == "side" else Z)
    order = np.argsort(zz)
    for dx in (0, 1):
        for dy in (0, 1):
            xi = np.clip(px[order].astype(int) + dx, 0, size - 1); yi = np.clip(py[order].astype(int) + dy, 0, size - 1)
            depth[yi, xi] = zz[order]; shade[yi, xi] = lam[order]
    img = np.zeros((size, size, 3), np.uint8) + 28
    hit = np.isfinite(depth)
    g = (60 + 190 * shade[hit]).astype(np.uint8)
    img[hit] = np.stack([g, g, g], -1)
    # grid every "nice" model unit, labelled by coordinate (for reading landmarks off)
    step = 10 ** np.floor(np.log10(span / 6)); step *= 2 if span / step > 12 else 1
    for k in np.arange(np.floor((cu - span / 2) / step) * step, cu + span / 2, step):
        x = int((k - cu) * scale + size / 2)
        if 0 <= x < size:
            img[:, x] = np.maximum(img[:, x], [70, 40, 40])
    for k in np.arange(np.floor((cw - span / 2) / step) * step, cw + span / 2, step):
        y = int(size / 2 - (k - cw) * scale)
        if 0 <= y < size:
            img[y, :] = np.maximum(img[y, :], [40, 40, 70])
    return img, dict(cu=cu, cw=cw, scale=scale, size=size, ax=ax, step=step, view=view)


def save_png(path, img):
    import zlib
    h, w, _ = img.shape
    raw = b"".join(b"\x00" + img[y].tobytes() for y in range(h))
    def chunk(t, data):
        return struct.pack(">I", len(data)) + t + data + struct.pack(">I", zlib.crc32(t + data) & 0xffffffff)
    open(path, "wb").write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                          + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


ALIGN = {"cs14": [], "cs16": [], "cs18": [("y", 90)], "cs20": [("y", 90)], "cs23": [("y", 90)]}


def aligned(raw_dir, stage):
    """A stage in the common frame: side-on (embryo's lateral side toward +z), back to −x,
    head up (+y), centred, longest extent = 2."""
    V, F = load_glb("%s/%s.glb" % (raw_dir, stage))
    V, _ = normalize(V)
    for a, d in ALIGN[stage]:
        V = V @ rot(a, d).T
    return V, F


def grid_render(V, F, size=560, lo=-1.05, hi=1.05):
    """Front (lateral) view on a FIXED frame [lo, hi]² with a 0.1 grid (0.5 lines brighter,
    axes brightest) so model (x, y) can be read straight off the image."""
    scale = size / (hi - lo)
    px = (V[:, 0] - lo) * scale; py = (hi - V[:, 1]) * scale
    vn = np.zeros_like(V)
    fn = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    for k in range(3):
        np.add.at(vn, F[:, k], fn)
    vn /= np.linalg.norm(vn, axis=1, keepdims=True) + 1e-12
    lam = np.clip(np.abs(vn[:, 2]) * 0.8 + 0.2 * np.abs(vn @ np.array([0.5, 0.6, 0.6])), 0, 1)
    img = np.zeros((size, size, 3), np.uint8) + 24
    for k in np.arange(lo, hi + 1e-9, 0.1):
        q = int(round((k - lo) * scale)); r = int(round((hi - k) * scale))
        c = [120, 60, 60] if abs(k) < 1e-6 else ([80, 50, 50] if abs(k * 2 - round(k * 2)) < 1e-6 else [45, 35, 35])
        if 0 <= q < size: img[:, q] = c
        if 0 <= r < size: img[r, :] = [c[2], c[1], c[0]]
    order = np.argsort(V[:, 2])
    g = (50 + 200 * lam[order]).astype(np.uint8)
    for dx in (0, 1):
        for dy in (0, 1):
            xi = np.clip(px[order].astype(int) + dx, 0, size - 1); yi = np.clip(py[order].astype(int) + dy, 0, size - 1)
            img[yi, xi] = np.stack([g, g, g], -1)
    return img


def surface_at(V, x, y, side=1, r=0.025):
    """3D point on the visible (+z if side=1) surface under model (x, y)."""
    d = np.hypot(V[:, 0] - x, V[:, 1] - y)
    m = d < r
    if not m.any():
        m = d < d.min() + 1e-9
    i = np.where(m)[0]
    j = i[np.argmax(V[i, 2] * side)]
    return V[j]


def normalize(V):
    """Centre on the bounding-box centre; scale so the longest extent = 2."""
    c = (V.min(0) + V.max(0)) / 2
    V = V - c
    return V / (np.abs(V).max()), c


def ray_render(V, F, size=640, lo=-1.05, hi=1.05, view="lateral"):
    """Ray-traced, properly shaded view (from +z for 'lateral', from +x for 'front'
    i.e. the embryo's face side) with a LABELLED 0.1 grid drawn over it — for placing
    landmarks by eye. Returns a PIL image."""
    import trimesh
    from PIL import Image, ImageDraw
    m = trimesh.Trimesh(V, F, process=False)
    n = size
    xs = lo + (np.arange(n) + 0.5) * (hi - lo) / n
    ys = hi - (np.arange(n) + 0.5) * (hi - lo) / n
    gx, gy = np.meshgrid(xs, ys)
    if view == "lateral":
        o = np.stack([gx.ravel(), gy.ravel(), np.full(gx.size, 5.0)], 1); d = np.tile([0, 0, -1.0], (gx.size, 1))
    else:   # looking at the ventral/face side from +x
        o = np.stack([np.full(gx.size, 5.0), gy.ravel(), -gx.ravel()], 1); d = np.tile([-1.0, 0, 0], (gx.size, 1))
    loc, ri, ti = m.ray.intersects_location(o, d, multiple_hits=False)
    img = np.zeros((n * n, 3)) + 22
    fn = m.face_normals[ti]
    L = np.array([0.35, 0.55, 0.75]); L /= np.linalg.norm(L)
    sh = np.clip(0.25 + 0.75 * np.abs(fn @ L), 0, 1)
    img[ri] = (np.array([235, 190, 175]) * sh[:, None])
    im = Image.fromarray(img.reshape(n, n, 3).astype(np.uint8))
    dr = ImageDraw.Draw(im)
    sc = n / (hi - lo)
    for k in np.round(np.arange(-1.0, 1.0001, 0.1), 2):
        p = (k - lo) * sc; q = (hi - k) * sc
        bold = abs(k * 2 - round(k * 2)) < 1e-6
        col = (255, 90, 90) if abs(k) < 1e-6 else ((255, 190, 80) if bold else (80, 120, 220))
        dr.line([(p, 0), (p, n)], fill=col, width=1)
        dr.line([(0, q), (n, q)], fill=col, width=1)
        if bold or abs(k) < 1e-6:
            dr.text((p + 2, 2), "%.1f" % k, fill=(255, 255, 255))
            dr.text((2, q + 1), "%.1f" % k, fill=(255, 255, 255))
    return im
