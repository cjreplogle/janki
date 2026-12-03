"""Tiny glTF 2.0 (.glb) writer for the Janki embryology models: meshes with smooth
normals, PBR materials (incl. translucent), node hierarchy, morph targets and
keyframe animation (translation / rotation / scale / weights). Pure stdlib.

Time unit in animations = days. Scene extras carry the stage list the card's
timeline shows:  scenes[0].extras.jk3d = {"unit": "day", "stages": [[t, name], ...]}
"""
import json
import math
import struct


def icosphere(subdiv=3):
    """Unit icosphere: (verts [(x,y,z)], faces [(a,b,c)]). Normals = verts."""
    t = (1 + 5 ** 0.5) / 2
    vs = [(-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0), (0, -1, t), (0, 1, t),
          (0, -1, -t), (0, 1, -t), (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1)]
    vs = [_unit(v) for v in vs]
    fs = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4),
          (11, 10, 2), (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8),
          (3, 8, 9), (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1)]
    for _ in range(subdiv):
        cache, nf = {}, []

        def mid(a, b):
            k = (a, b) if a < b else (b, a)
            if k not in cache:
                cache[k] = len(vs)
                vs.append(_unit(tuple((vs[a][i] + vs[b][i]) / 2 for i in range(3))))
            return cache[k]
        for a, b, c in fs:
            ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
            nf += [(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)]
        fs = nf
    return vs, fs


def hemisphere(rings=24, segs=64):
    """Unit hemisphere capped around +x (pole at +x, open rim in the x=0 plane):
    (verts, faces); normals = verts (outward)."""
    vs, fs = [(1.0, 0.0, 0.0)], []
    for i in range(1, rings + 1):
        ph = (math.pi / 2) * i / rings
        for j in range(segs):
            a = 2 * math.pi * j / segs
            vs.append((math.cos(ph), math.sin(ph) * math.cos(a), math.sin(ph) * math.sin(a)))
    for j in range(segs):
        fs.append((0, 1 + j, 1 + (j + 1) % segs))
    for i in range(rings - 1):
        b0, b1 = 1 + i * segs, 1 + (i + 1) * segs
        for j in range(segs):
            j1 = (j + 1) % segs
            fs += [(b0 + j, b1 + j, b1 + j1), (b0 + j, b1 + j1, b0 + j1)]
    return vs, fs


def _unit(v):
    l = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / l for c in v)


def smooth_normals(verts, faces):
    acc = [[0.0, 0.0, 0.0] for _ in verts]
    for a, b, c in faces:
        p, q, r = verts[a], verts[b], verts[c]
        u = [q[i] - p[i] for i in range(3)]
        w = [r[i] - p[i] for i in range(3)]
        n = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
        for k in (a, b, c):
            for i in range(3):
                acc[k][i] += n[i]
    return [_unit(n) for n in acc]


class GLB:
    def __init__(self):
        self.blob = bytearray()
        self.j = {"asset": {"version": "2.0", "generator": "janki embryo builder"},
                  "scene": 0, "scenes": [{"nodes": []}], "nodes": [], "meshes": [],
                  "materials": [], "accessors": [], "bufferViews": [], "animations": []}
        self._mat = {}

    # -- low level
    def _view(self, data, target=None):
        while len(self.blob) % 4:
            self.blob.append(0)
        v = {"buffer": 0, "byteOffset": len(self.blob), "byteLength": len(data)}
        if target:
            v["target"] = target
        self.j["bufferViews"].append(v)
        self.blob.extend(data)
        return len(self.j["bufferViews"]) - 1

    def _acc(self, flat, typ, comp=5126, target=None, minmax=False):
        nc = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}[typ]
        fmt = {5126: "f", 5125: "I", 5123: "H"}[comp]
        data = struct.pack("<%d%s" % (len(flat), fmt), *flat)
        a = {"bufferView": self._view(data, target), "componentType": comp,
             "count": len(flat) // nc, "type": typ}
        if minmax:
            a["min"] = [min(flat[i::nc]) for i in range(nc)]
            a["max"] = [max(flat[i::nc]) for i in range(nc)]
        self.j["accessors"].append(a)
        return len(self.j["accessors"]) - 1

    # -- materials / meshes / nodes
    def material(self, name, rgb, alpha=1.0, rough=0.55, metal=0.0, double=False):
        if name in self._mat:
            return self._mat[name]
        m = {"name": name, "pbrMetallicRoughness": {
            "baseColorFactor": [*rgb, alpha], "metallicFactor": metal, "roughnessFactor": rough}}
        if alpha < 1:
            m["alphaMode"] = "BLEND"
        if double or alpha < 1:
            m["doubleSided"] = True
        self.j["materials"].append(m)
        self._mat[name] = len(self.j["materials"]) - 1
        return self._mat[name]

    def mesh(self, name, verts, faces, material, normals=None, targets=None, weights=None):
        """targets: list of vertex lists (absolute positions); stored as deltas.
        Normal deltas are derived from the targets' own smooth normals."""
        normals = normals or smooth_normals(verts, faces)
        P = [c for v in verts for c in v]
        N = [c for n in normals for c in n]
        I = [i for f in faces for i in f]
        big = len(verts) > 65535
        prim = {"attributes": {"POSITION": self._acc(P, "VEC3", target=34962, minmax=True),
                               "NORMAL": self._acc(N, "VEC3", target=34962)},
                "indices": self._acc(I, "SCALAR", 5125 if big else 5123, target=34963),
                "material": self._mat[material] if isinstance(material, str) else material}
        if targets:
            prim["targets"] = []
            for tv in targets:
                tn = smooth_normals(tv, faces)
                dP = [tv[k][i] - verts[k][i] for k in range(len(verts)) for i in range(3)]
                dN = [tn[k][i] - normals[k][i] for k in range(len(verts)) for i in range(3)]
                prim["targets"].append({"POSITION": self._acc(dP, "VEC3", target=34962, minmax=True),
                                        "NORMAL": self._acc(dN, "VEC3", target=34962)})
        m = {"name": name, "primitives": [prim]}
        if targets:
            m["weights"] = weights or [0.0] * len(targets)
        self.j["meshes"].append(m)
        return len(self.j["meshes"]) - 1

    def node(self, name, mesh=None, t=None, r=None, s=None, parent=None):
        n = {"name": name}
        if mesh is not None:
            n["mesh"] = mesh
        if t:
            n["translation"] = list(t)
        if r:
            n["rotation"] = list(r)
        if s is not None:
            n["scale"] = list(s) if isinstance(s, (list, tuple)) else [s, s, s]
        self.j["nodes"].append(n)
        i = len(self.j["nodes"]) - 1
        if parent is None:
            self.j["scenes"][0]["nodes"].append(i)
        else:
            self.j["nodes"][parent].setdefault("children", []).append(i)
        return i

    # -- animation
    def animate(self, name, tracks):
        """tracks: [(node, path, [(time, value), ...], interp)]; value is a float
        (uniform scale / single weight) or a tuple."""
        anim = {"name": name, "channels": [], "samplers": []}
        for node, path, keys, interp in tracks:
            keys = sorted(keys, key=lambda k: k[0])
            times = [k[0] for k in keys]
            vals = []
            for _, v in keys:
                if path == "scale" and not isinstance(v, (list, tuple)):
                    v = (v, v, v)
                vals.extend(v if isinstance(v, (list, tuple)) else [v])
            typ = {"translation": "VEC3", "scale": "VEC3", "rotation": "VEC4",
                   "weights": "SCALAR"}[path]
            anim["samplers"].append({"input": self._acc(times, "SCALAR", minmax=True),
                                     "output": self._acc(vals, typ),
                                     "interpolation": interp})
            anim["channels"].append({"sampler": len(anim["samplers"]) - 1,
                                     "target": {"node": node, "path": path}})
        self.j["animations"].append(anim)

    def write(self, path, stages=None):
        if stages:
            self.j["scenes"][0]["extras"] = {"jk3d": {"unit": "day", "stages": stages}}
        if not self.j["animations"]:
            del self.j["animations"]
        while len(self.blob) % 4:
            self.blob.append(0)
        self.j["buffers"] = [{"byteLength": len(self.blob)}]
        js = json.dumps(self.j, separators=(",", ":")).encode()
        js += b" " * (-len(js) % 4)
        out = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(self.blob))
        out += struct.pack("<II", len(js), 0x4E4F534A) + js
        out += struct.pack("<II", len(self.blob), 0x004E4942) + bytes(self.blob)
        with open(path, "wb") as f:
            f.write(out)
        return len(out)
