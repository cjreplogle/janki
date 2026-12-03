"""Weeks 5–8 from REAL embryos: Carnegie stages 14, 16, 18, 20, 23 (Virtual Human Embryo
project surface models via NIH 3D, CC-BY) morphed into one continuous sequence.

Each stage → aligned → solid → SDF. Consecutive stages are registered both ways
(demons), and in-between frames are warp + blend + marching cubes. Frames play as a
flipbook. Geometry is stored quantized (KHR_mesh_quantization: int16 positions, int8
normals) to keep the file small.

    venv/bin/python tools/embryo/build_weeks5_8_real.py <raw scan dir> assets/model3d/_jk3d_weeks5_8.glb

Credit: Carnegie Collection embryos (#6502 CS14, #6517? CS16 …) via the Virtual Human
Embryo project (ehd.org / Dr. R. Gasser) and NIH 3D (CC BY). See ATTRIBUTION below.
"""
import json
import struct
import sys
import time

import numpy as np

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import scan_morph as sm  # noqa: E402
import scan_tools as st  # noqa: E402

STAGES = [("cs14", 33.0, "CS14"), ("cs16", 39.0, "CS16"), ("cs18", 44.0, "CS18"),
          ("cs20", 49.0, "CS20"), ("cs23", 56.0, "CS23")]
PER_DAY = 1.5
ATTRIBUTION = ("Embryo surfaces: Carnegie Collection via the Virtual Human Embryo project "
               "(ehd.org) and NIH 3D (3d.nih.gov, CC BY 4.0); morphed by Janki.")


# Landmarks read off the aligned lateral views (x, y in the common frame; the visible
# lateral side is +z). None = not present / not visible at that stage.
LANDMARKS = {
    "cs14": {"Eye": (0.26, 0.26), "Pharyngeal arches": (0.03, 0.44), "Heart prominence": (-0.07, 0.23),
             "Upper limb": (-0.46, -0.02), "Umbilical cord": (0.62, 0.08), "Lower limb": (0.26, -0.59),
             "Tail": (0.03, -0.9)},
    "cs16": {"Eye": (0.18, 0.31), "Ear": (-0.18, 0.38), "Pharyngeal arches": (-0.07, 0.3),
             "Heart prominence": (-0.07, 0.0), "Liver prominence": (0.07, -0.23), "Upper limb": (-0.46, -0.03),
             "Hand": (-0.4, -0.08), "Umbilical cord": (0.52, -0.26), "Lower limb": (0.0, -0.59),
             "Tail": (0.47, -0.48)},
    "cs18": {"Eye": (-0.02, 0.18), "Ear": (-0.3, 0.23), "Upper limb": (-0.3, -0.03), "Hand": (-0.08, -0.05),
             "Liver prominence": (0.0, -0.26), "Umbilical cord": (0.39, -0.49), "Lower limb": (-0.23, -0.72),
             "Foot": (0.1, -0.77)},
    "cs20": {"Eye": (0.1, 0.21), "Ear": (-0.18, 0.31), "Upper limb": (-0.07, 0.0), "Hand": (0.2, -0.03),
             "Liver prominence": (0.16, -0.33), "Umbilical cord": (0.49, -0.46), "Lower limb": (0.2, -0.72),
             "Foot": (0.39, -0.85)},
    "cs23": {"Eye": (0.12, 0.31), "Ear": (-0.15, 0.41), "Upper limb": (0.0, 0.0), "Hand": (0.18, 0.0),
             "Liver prominence": (0.1, -0.3), "Lower limb": (0.23, -0.62), "Foot": (0.39, -0.87)},
}
# greatest length (mm) per stage (Carnegie tables, mid-range) → frames shown TO SCALE:
# model units: the final stage spans 2 units = GL_MAX mm
GL = {"cs14": 6.0, "cs16": 9.5, "cs18": 15.0, "cs20": 20.0, "cs23": 29.0}
GL_MAX = 29.0
MM_PER_UNIT = GL_MAX / 2.0


def size_at(day):
    """Scale factor for a frame on `day` (interpolated greatest length / final)."""
    ds = [st_[1] for st_ in STAGES]; gs = [GL[st_[0]] for st_ in STAGES]
    return float(np.interp(day, ds, gs)) / GL_MAX


LABELS = ["Eye", "Ear", "Pharyngeal arches", "Heart prominence", "Liver prominence", "Upper limb", "Hand",
          "Lower limb", "Foot", "Umbilical cord", "Tail"]


def snap(v, x, y, r=0.035):
    """The visible (+z) surface point of a frame mesh under (x, y)."""
    d = np.hypot(v[:, 0] - x, v[:, 1] - y)
    m = d < r
    if not m.any():
        m = d <= d.min() + 1e-9
    i = np.where(m)[0]
    return v[i[np.argmax(v[i, 2])]]


def vertex_normals(v, f):
    n = np.zeros_like(v)
    fn = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    for k in range(3):
        np.add.at(n, f[:, k], fn)
    return n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-12)


class QGLB:
    """Minimal writer: quantized meshes, nodes, one animation, scene extras."""
    def __init__(self, extent):
        self.blob = bytearray(); self.ext = extent
        self.j = {"asset": {"version": "2.0", "generator": "janki real-embryo morph", "copyright": ATTRIBUTION},
                  "extensionsUsed": ["KHR_mesh_quantization"], "extensionsRequired": ["KHR_mesh_quantization"],
                  "scene": 0, "scenes": [{"nodes": []}], "nodes": [], "meshes": [], "accessors": [],
                  "bufferViews": [], "materials": [{"name": "Embryo", "doubleSided": False,
                      "pbrMetallicRoughness": {"baseColorFactor": [0.93, 0.66, 0.58, 1], "metallicFactor": 0, "roughnessFactor": 0.55}}],
                  "animations": [{"name": "Development", "channels": [], "samplers": []}]}

    def view(self, data, target=None, stride=None):
        while len(self.blob) % 4:
            self.blob.append(0)
        bv = {"buffer": 0, "byteOffset": len(self.blob), "byteLength": len(data)}
        if target: bv["target"] = target
        if stride: bv["byteStride"] = stride
        self.j["bufferViews"].append(bv); self.blob.extend(data)
        return len(self.j["bufferViews"]) - 1

    def acc(self, **a):
        self.j["accessors"].append(a); return len(self.j["accessors"]) - 1

    def mesh(self, name, v, f):
        q = np.clip(np.round(v / self.ext * 32767), -32767, 32767).astype(np.int16)
        q4 = np.zeros((len(v), 4), np.int16); q4[:, :3] = q                     # 8-byte stride
        n = np.clip(np.round(vertex_normals(v, f) * 127), -127, 127).astype(np.int8)
        n4 = np.zeros((len(v), 4), np.int8); n4[:, :3] = n
        mn = (q.min(0) / 32767.0).tolist(); mx = (q.max(0) / 32767.0).tolist()
        pa = self.acc(bufferView=self.view(q4.tobytes(), 34962, 8), componentType=5122, normalized=True,
                      count=len(v), type="VEC3", min=mn, max=mx)
        na = self.acc(bufferView=self.view(n4.tobytes(), 34962, 4), componentType=5120, normalized=True,
                      count=len(v), type="VEC3")
        big = len(v) > 65535
        ia = self.acc(bufferView=self.view(f.astype(np.uint32 if big else np.uint16).ravel().tobytes(), 34963),
                      componentType=5125 if big else 5123, count=int(f.size), type="SCALAR")
        self.j["meshes"].append({"name": name, "primitives": [{"attributes": {"POSITION": pa, "NORMAL": na},
                                                               "indices": ia, "material": 0}]})
        return len(self.j["meshes"]) - 1

    def node(self, name, mesh=None, s=1.0, t=None, parent=None):
        nd = {"name": name, "scale": [s, s, s]}
        if mesh is not None: nd["mesh"] = mesh
        if t is not None: nd["translation"] = list(t)
        self.j["nodes"].append(nd); i = len(self.j["nodes"]) - 1
        if parent is None: self.j["scenes"][0]["nodes"].append(i)
        else: self.j["nodes"][parent].setdefault("children", []).append(i)
        return i

    def track(self, node, path, times, values, interp="STEP"):
        an = self.j["animations"][0]
        ti = self.acc(bufferView=self.view(np.array(times, np.float32).tobytes()), componentType=5126,
                      count=len(times), type="SCALAR", min=[float(min(times))], max=[float(max(times))])
        vals = np.array(values, np.float32)
        # weights: one value per morph target per keyframe (count = all of them)
        vi = self.acc(bufferView=self.view(vals.tobytes()), componentType=5126,
                      count=len(times) if vals.ndim == 2 or path != "weights" else int(vals.size),
                      type=("VEC%d" % vals.shape[1]) if vals.ndim == 2 else "SCALAR")
        an["samplers"].append({"input": ti, "output": vi, "interpolation": interp})
        an["channels"].append({"sampler": len(an["samplers"]) - 1, "target": {"node": node, "path": path}})

    def write(self, path, stages):
        self.j["scenes"][0]["extras"] = {"jk3d": {"unit": "day", "stages": stages, "credit": ATTRIBUTION,
                                                  "mm": getattr(self, "mm", MM_PER_UNIT)}}
        while len(self.blob) % 4:
            self.blob.append(0)
        self.j["buffers"] = [{"byteLength": len(self.blob)}]
        js = json.dumps(self.j, separators=(",", ":")).encode(); js += b" " * (-len(js) % 4)
        out = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(self.blob))
        out += struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(self.blob), 0x004E4942) + bytes(self.blob)
        open(path, "wb").write(out)
        return len(out)


def main(raw, out, vox=0.012, decim=0.02):
    sm.VOX = vox
    t0 = time.time()
    import glob as _glob
    cached = sorted(_glob.glob(out + ".frame*.npz"))
    if cached and "--rebuild" not in sys.argv:          # re-export from cached frames (seconds)
        frames = []
        for fpath in cached:
            z = np.load(fpath)
            frames.append((float(z["day"]), z["v"], z["f"]))
        return export(frames, out, t0)
    S = []
    for key, day, cs in STAGES:
        V, F = st.aligned(raw, key)
        S.append(sm.sdf(sm.solid(V, F)).astype(np.float32))
        print("sdf", key, round(time.time() - t0, 1), flush=True)
    # registration on a 2× coarser grid (≈8× less work: the deformation is smooth anyway),
    # upsampled, and cached on disk so later re-exports skip it entirely
    import os
    from scipy import ndimage as ndi
    fields = []
    for i in range(len(S) - 1):
        cache = "%s.reg_%s_%s.npz" % (out, STAGES[i][0], STAGES[i + 1][0])
        if os.path.exists(cache):
            z = np.load(cache); u, v = z["u"], z["v"]
        else:
            a, b = S[i][::2, ::2, ::2] / 2, S[i + 1][::2, ::2, ::2] / 2
            uc = sm.demons(b, a, iters=160)          # S[i](x + u) ≈ S[i+1](x)
            vc = sm.demons(a, b, iters=160)
            up = lambda w: np.array([ndi.zoom(c, 2, order=1)[:S[i].shape[0], :S[i].shape[1], :S[i].shape[2]] * 2 for c in w], np.float32)
            u, v = up(uc), up(vc)
            np.savez_compressed(cache, u=u, v=v)
        fields.append((u, v))
        print("registered", STAGES[i][0], "→", STAGES[i + 1][0], round(time.time() - t0, 1), flush=True)
    frames = []
    for i in range(len(S) - 1):
        d0, d1 = STAGES[i][1], STAGES[i + 1][1]
        n = max(2, int(round((d1 - d0) * PER_DAY)))
        for k in range(n + (1 if i == len(S) - 2 else 0)):
            t = k / n
            u, v = fields[i]
            fld = (1 - t) * sm.warp(S[i], t * u) + t * sm.warp(S[i + 1], (1 - t) * v)
            vv, ff = sm.surface(fld)
            vv, ff = sm.decimate(vv, ff, decim)
            frames.append((d0 + (d1 - d0) * t, vv, ff))
            np.savez_compressed(out + ".frame%02d.npz" % (len(frames) - 1), day=frames[-1][0], v=vv, f=ff)
            print("frame day %.2f  verts %d tris %d" % (frames[-1][0], len(vv), len(ff)), flush=True)
    return export(frames, out, t0)


def export(frames, out, t0):
    g = QGLB(extent=1.12)
    root = g.node("Weeks 5-8")
    for k, (day, vv, ff) in enumerate(frames):
        m = g.mesh("Embryo", vv / 1.0, ff)
        # rest pose shows the first frame: model-viewer sizes its camera limits from it
        sz = 1.12 * size_at(day)                          # to scale: the embryo grows
        nd = g.node("Embryo", m, s=sz if k == 0 else 0.0, parent=root)
        nxt = frames[k + 1][0] if k + 1 < len(frames) else day + 0.01     # last frame: stays (no later key)
        # flipbook: visible from its day until the next frame's day (STEP keys)
        last = k + 1 == len(frames)
        if k == 0:
            g.track(nd, "scale", [day, nxt], [[sz] * 3, [0.0] * 3])
        elif last:
            g.track(nd, "scale", [frames[0][0], day], [[0.0] * 3, [sz] * 3])
        else:
            g.track(nd, "scale", [frames[0][0], day, nxt], [[0.0] * 3, [sz] * 3, [0.0] * 3])
    # label anchors: landmark positions blended between stages, snapped onto each frame
    keys = [STAGES[i][1] for i in range(len(STAGES))]
    for name in LABELS:
        tr, sc = [], []
        for day, vv, ff in frames:
            i = max(0, min(len(keys) - 2, int(np.searchsorted(keys, day, side="right")) - 1))
            t = (day - keys[i]) / (keys[i + 1] - keys[i])
            a = LANDMARKS[STAGES[i][0]].get(name); b = LANDMARKS[STAGES[i + 1][0]].get(name)
            if a and b:
                xy = ((1 - t) * a[0] + t * b[0], (1 - t) * a[1] + t * b[1]); on = 1.0
            elif a or b:                                  # appears / disappears halfway
                xy = a or b; on = 1.0 if (a and t < 0.5) or (b and t >= 0.5) else 0.0
            else:
                xy, on = (0.0, 0.0), 0.0
            p = snap(vv, *xy) * size_at(day)
            tr.append((day, [float(c) for c in p])); sc.append((day, [on] * 3))
        nd = g.node(name, None, s=1.0, parent=root)
        g.track(nd, "translation", [k for k, _ in tr], [v for _, v in tr], "LINEAR")
        g.track(nd, "scale", [k for k, _ in sc], [v for _, v in sc], "STEP")
    stages = [[33, "Day 33 · CS14 · 5–7 mm · arches, limb buds, lens pit"],
              [39, "Day 39 · CS16 · 8–11 mm · hand plate, auricular hillocks"],
              [44, "Day 44 · CS18 · 13–17 mm · digital rays, elbow, eyelid folds"],
              [49, "Day 49 · CS20 · 18–22 mm · fingers separating, arms bent"],
              [56, "Day 56 · CS23 · 27–31 mm · end of the embryonic period"]]
    size = g.write(out, stages)
    print("wrote", out, size, "bytes", len(frames), "frames", round(time.time() - t0, 1), "s")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
