"""Builds the Janki 3D test model: a week-3 trilaminar embryonic disc cut down the
midline (so the cut face shows the three germ layers and the notochord), with the
primitive streak and node on top. Cranial = +z. Pure stdlib; writes a .glb.

    python3 tools/make_trilaminar_glb.py assets/model3d/_jk3d_trilaminar_disc.glb
"""
import json
import math
import struct
import sys

SEG = 64


def _norm(v):
    l = math.sqrt(sum(c * c for c in v)) or 1.0
    return [c / l for c in v]


def half_disc(rx, rz, y0, y1):
    """Half an elliptical slab (x >= 0) with a flat cut face at x = 0."""
    P, N, I = [], [], []

    def quad(a, b, c, d, n):
        base = len(P) // 3
        for v in (a, b, c, d):
            P.extend(v)
            N.extend(n)
        I.extend([base, base + 1, base + 2, base, base + 2, base + 3])

    ring = [(-math.pi / 2 + math.pi * i / SEG) for i in range(SEG + 1)]
    pts = [(rx * math.cos(t), rz * math.sin(t), t) for t in ring]
    # top + bottom caps (fan from the middle of the cut edge)
    for y, up in ((y1, 1), (y0, -1)):
        base = len(P) // 3
        P.extend([0, y, 0]); N.extend([0, up, 0])
        for x, z, _ in pts:
            P.extend([x, y, z]); N.extend([0, up, 0])
        for i in range(SEG):
            a, b = base + 1 + i, base + 2 + i
            I.extend([base, b, a] if up > 0 else [base, a, b])
    # curved rim
    for i in range(SEG):
        (xa, za, ta), (xb, zb, tb) = pts[i], pts[i + 1]
        na = _norm([math.cos(ta) / rx, 0, math.sin(ta) / rz])
        nb = _norm([math.cos(tb) / rx, 0, math.sin(tb) / rz])
        base = len(P) // 3
        for (x, z), n, y in (((xa, za), na, y0), ((xb, zb), nb, y0),
                             ((xb, zb), nb, y1), ((xa, za), na, y1)):
            P.extend([x, y, z]); N.extend(n)
        I.extend([base, base + 2, base + 1, base, base + 3, base + 2])
    # cut face (looks toward -x)
    quad([0, y0, rz], [0, y1, rz], [0, y1, -rz], [0, y0, -rz], [-1, 0, 0])
    return P, N, I


def cylinder(axis, c, r, a0, a1):
    """Closed cylinder along `axis` ('y' or 'z') centred at c=(x, y, z)."""
    P, N, I = [], [], []

    def at(t, s):            # t: angle, s: position along the axis
        if axis == "z":
            return [c[0] + r * math.cos(t), c[1] + r * math.sin(t), s], \
                   [math.cos(t), math.sin(t), 0]
        return [c[0] + r * math.cos(t), s, c[2] + r * math.sin(t)], \
               [math.cos(t), 0, math.sin(t)]
    for i in range(SEG):
        t0, t1 = 2 * math.pi * i / SEG, 2 * math.pi * (i + 1) / SEG
        base = len(P) // 3
        for t, s in ((t0, a0), (t1, a0), (t1, a1), (t0, a1)):
            p, n = at(t, s)
            P.extend(p); N.extend(n)
        I.extend([base, base + 1, base + 2, base, base + 2, base + 3] if axis == "z"
                 else [base, base + 2, base + 1, base, base + 3, base + 2])
    for s, sgn in ((a0, -1), (a1, 1)):
        base = len(P) // 3
        cn = [0, 0, sgn] if axis == "z" else [0, sgn, 0]
        cp = [c[0], c[1], s] if axis == "z" else [c[0], s, c[2]]
        P.extend(cp); N.extend(cn)
        for i in range(SEG + 1):
            p, _ = at(2 * math.pi * i / SEG, s)
            P.extend(p); N.extend(cn)
        for i in range(SEG):
            a, b = base + 1 + i, base + 2 + i
            flip = (sgn > 0) == (axis == "z")
            I.extend([base, a, b] if flip else [base, b, a])
    return P, N, I


PARTS = [
    # layer thickness exaggerated (~1/8 of the length) so the cut face reads
    ("Ectoderm",        (0.33, 0.55, 0.95), half_disc(0.60, 1.00, 0.12, 0.24)),
    ("Mesoderm",        (0.90, 0.36, 0.36), half_disc(0.57, 0.96, 0.00, 0.12)),
    ("Endoderm",        (0.96, 0.80, 0.30), half_disc(0.60, 1.00, -0.12, 0.00)),
    ("Notochord",       (0.55, 0.85, 0.50), cylinder("z", (0, 0.06, 0), 0.04, -0.10, 0.55)),
    ("Primitive streak", (0.62, 0.42, 0.75), cylinder("z", (0, 0.245, 0), 0.03, -0.92, -0.24)),
    ("Primitive node",  (0.75, 0.50, 0.85), cylinder("y", (0, 0, -0.17), 0.065, 0.22, 0.28)),
]


def build(path):
    blob = bytearray()
    views, accs, meshes, mats, nodes = [], [], [], [], []

    def add(data, target, comp, typ, count, mn=None, mx=None):
        while len(blob) % 4:
            blob.append(0)
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data),
                      "target": target})
        blob.extend(data)
        a = {"bufferView": len(views) - 1, "componentType": comp, "count": count,
             "type": typ}
        if mn is not None:
            a["min"], a["max"] = mn, mx
        accs.append(a)
        return len(accs) - 1

    for name, col, (P, N, I) in PARTS:
        n = len(P) // 3
        xs, ys, zs = P[0::3], P[1::3], P[2::3]
        pa = add(struct.pack("<%df" % len(P), *P), 34962, 5126, "VEC3", n,
                 [min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)])
        na = add(struct.pack("<%df" % len(N), *N), 34962, 5126, "VEC3", n)
        ia = add(struct.pack("<%dH" % len(I), *I), 34963, 5123, "SCALAR", len(I))
        mats.append({"name": name, "pbrMetallicRoughness": {
            "baseColorFactor": [*col, 1.0], "metallicFactor": 0.0, "roughnessFactor": 0.55},
            "doubleSided": True})
        meshes.append({"name": name, "primitives": [{
            "attributes": {"POSITION": pa, "NORMAL": na}, "indices": ia,
            "material": len(mats) - 1}]})
        nodes.append({"name": name, "mesh": len(meshes) - 1})
    while len(blob) % 4:
        blob.append(0)
    gltf = {"asset": {"version": "2.0", "generator": "janki make_trilaminar_glb"},
            "scene": 0, "scenes": [{"nodes": list(range(len(nodes)))}], "nodes": nodes,
            "meshes": meshes, "materials": mats, "accessors": accs, "bufferViews": views,
            "buffers": [{"byteLength": len(blob)}]}
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    out = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(blob))
    out += struct.pack("<II", len(js), 0x4E4F534A) + js
    out += struct.pack("<II", len(blob), 0x004E4942) + bytes(blob)
    with open(path, "wb") as f:
        f.write(out)


if __name__ == "__main__":
    build(sys.argv[1])
