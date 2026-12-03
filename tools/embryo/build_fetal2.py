"""Fetal period (gestational weeks 10 → 40): the REAL day-56 embryo surface morphed into
sculpted fetal shapes (sculpt.py: GA 14, 20, 28, 40), same method as weeks 5–8 —
SDFs registered pairwise (demons, half resolution, cached), in-between frames by
warp + blend + marching cubes, flipbook, to-scale growth (crown–rump length), label
anchors interpolated between landmarks and snapped onto each frame.

Two sections (each to scale): weeks 9–20 and weeks 21–40.

    venv/bin/python tools/embryo/build_fetal2.py <scratch dir with w58.glb.frame35.npz + sculptn_*.npz> <out dir>
"""
import os
import sys
import time

import numpy as np
from scipy import ndimage as ndi

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import scan_morph as sm  # noqa: E402
from build_weeks5_8_real import QGLB, LANDMARKS, snap  # noqa: E402

GA = lambda w: (w - 2) * 7.0
# keyframes: (key, fertilization day, source)
KEYS = {"d56": 56.0, "ga14": GA(14), "ga20": GA(20), "ga28": GA(28), "ga40": GA(40)}
SECTIONS = [("_jk3d_weeks9_20.glb", ["d56", "ga14", "ga20"], 2.5),
            ("_jk3d_weeks21_40.glb", ["ga20", "ga28", "ga40"], 5.0)]
CRL = {56: 31, 63: 41, 70: 55, 84: 85, 98: 115, 112: 140, 126: 165, 154: 210, 182: 250,
       210: 290, 238: 320, 266: 360}
LM = {
    "d56": {k: v for k, v in LANDMARKS["cs23"].items()},
    "ga14": {"Eye": (0.42, 0.36), "Ear": (-0.21, 0.44), "Upper limb": (-0.29, -0.04), "Hand": (-0.02, 0.0),
             "Lower limb": (0.06, -0.38), "Foot": (0.13, -0.76), "Umbilical cord": (0.34, -0.8)},
    "ga20": {"Eye": (0.36, 0.38), "Ear": (-0.21, 0.48), "Upper limb": (-0.42, 0.0), "Hand": (0.06, 0.15),
             "Lower limb": (0.13, -0.34), "Foot": (0.21, -0.76), "Umbilical cord": (0.55, -0.8)},
    "ga28": {"Eye": (0.29, 0.46), "Ear": (-0.21, 0.52), "Upper limb": (-0.42, 0.04), "Hand": (0.13, 0.19),
             "Lower limb": (0.21, -0.29), "Foot": (0.21, -0.76), "Umbilical cord": (0.63, -0.8)},
    "ga40": {"Eye": (0.29, 0.48), "Ear": (-0.21, 0.55), "Upper limb": (-0.42, 0.06), "Hand": (0.21, 0.21),
             "Lower limb": (0.29, -0.25), "Foot": (0.21, -0.76), "Umbilical cord": (0.63, -0.8)},
}
LABELS = ["Eye", "Ear", "Upper limb", "Hand", "Lower limb", "Foot", "Umbilical cord", "Liver prominence"]
CHECKPOINTS = [
    (GA(10), "GA 10 wk · fetal period begins · midgut returning to the abdomen"),
    (GA(12), "GA 12 wk · ~5.5 cm · external genitalia distinguishable · NT scan (11–14 wk)"),
    (GA(14), "GA 14 wk · 2nd trimester begins · ~8.5 cm"),
    (GA(16), "GA 16 wk · ~12 cm · skeleton ossifying · sex visible on ultrasound"),
    (GA(18), "GA 18–20 wk · quickening · anatomy scan (18–22 wk) · vernix + lanugo"),
    (GA(20), "GA 20 wk · ~16.5 cm CRL · ~300 g · halfway"),
    (GA(24), "GA 24 wk · viability threshold · surfactant production begins · ~600 g"),
    (GA(26), "GA 26 wk · eyelids reopen"),
    (GA(28), "GA 28 wk · 3rd trimester · ~1 kg · fat deposition"),
    (GA(32), "GA 32 wk · ~1.7 kg · rapid weight gain"),
    (GA(35), "GA 34–36 wk · lungs mature · ~2.6 kg"),
    (GA(37), "GA 37 wk · term"),
    (GA(40), "GA 40 wk · ~3.4 kg · ~50 cm crown–heel · birth"),
]


def crl(d):
    ks = sorted(CRL)
    return float(np.interp(d, ks, [CRL[k] for k in ks]))


def main(scratch, out_dir, vox=0.012, decim=0.02):
    sm.VOX = vox
    t0 = time.time()
    meshes = {"d56": np.load(scratch + "/w58.glb.frame35.npz")}
    for k in ("ga14", "ga20", "ga28", "ga40"):
        meshes[k] = np.load(scratch + "/sculptn_%s.npz" % k)
    S = {k: sm.sdf(sm.solid(m["v"].astype(float), m["f"])).astype(np.float32) for k, m in meshes.items()}
    print("sdfs", round(time.time() - t0, 1), flush=True)
    for sec_file, keys, step in SECTIONS:
        frames = []
        for i in range(len(keys) - 1):
            a, b = keys[i], keys[i + 1]
            cache = "%s/reg_%s_%s.npz" % (scratch, a, b)
            if os.path.exists(cache):
                z = np.load(cache); u, v = z["u"], z["v"]
            else:
                A, Bv = S[a][::2, ::2, ::2] / 2, S[b][::2, ::2, ::2] / 2
                uc = sm.demons(Bv, A, iters=160); vc = sm.demons(A, Bv, iters=160)
                up = lambda w: np.array([ndi.zoom(c, 2, order=1)[:S[a].shape[0], :S[a].shape[1], :S[a].shape[2]] * 2 for c in w], np.float32)
                u, v = up(uc), up(vc)
                np.savez_compressed(cache, u=u, v=v)
            d0, d1 = KEYS[a], KEYS[b]
            n = max(2, int(round((d1 - d0) / step)))
            for k in range(n + (1 if i == len(keys) - 2 else 0)):
                t = k / n
                fld = (1 - t) * sm.warp(S[a], t * u) + t * sm.warp(S[b], (1 - t) * v)
                vv, ff = sm.surface(fld)
                vv, ff = sm.decimate(vv, ff, decim)
                frames.append((d0 + (d1 - d0) * t, vv, ff, a, b, t))
                print(sec_file, "day %.1f" % frames[-1][0], len(vv), flush=True)
        export(sec_file, keys, frames, out_dir)
    print("done", round(time.time() - t0, 1))


def export(sec_file, keys, frames, out_dir):
    d_end = KEYS[keys[-1]]
    size = lambda d: crl(d) / crl(d_end)                   # to scale within the section
    g = QGLB(extent=1.12)
    g.mm = crl(d_end) / 2.0                                 # 2 units = the section's final length
    root = g.node("Fetus")
    for k, (day, vv, ff, a, b, t) in enumerate(frames):
        m = g.mesh("Fetus", vv, ff)
        sz = 1.12 * size(day)
        nd = g.node("Fetus", m, s=sz if k == 0 else 0.0, parent=root)
        nxt = frames[k + 1][0] if k + 1 < len(frames) else day + 0.01
        if k == 0:
            g.track(nd, "scale", [day, nxt], [[sz] * 3, [0.0] * 3])
        elif k + 1 == len(frames):
            g.track(nd, "scale", [frames[0][0], day], [[0.0] * 3, [sz] * 3])
        else:
            g.track(nd, "scale", [frames[0][0], day, nxt], [[0.0] * 3, [sz] * 3, [0.0] * 3])
    for name in LABELS:
        tr, sc = [], []
        for day, vv, ff, a, b, t in frames:
            pa, pb = LM[a].get(name), LM[b].get(name)
            if pa and pb:
                xy, on = ((1 - t) * pa[0] + t * pb[0], (1 - t) * pa[1] + t * pb[1]), 1.0
            elif pa or pb:
                xy, on = pa or pb, 1.0 if (pa and t < 0.5) or (pb and t >= 0.5) else 0.0
            else:
                xy, on = (0, 0), 0.0
            p = snap(vv, *xy) * size(day)
            tr.append([float(c) for c in p]); sc.append([on] * 3)
        na = g.node(name, None, s=1.0, parent=root)
        g.track(na, "translation", [f[0] for f in frames], tr, "LINEAR")
        g.track(na, "scale", [f[0] for f in frames], sc, "STEP")
    stages = [[d, n] for d, n in CHECKPOINTS if KEYS[keys[0]] - 1e-6 <= d <= d_end + 1e-6]
    s = g.write(out_dir + "/" + sec_file, stages)
    print("wrote", sec_file, s, "bytes", len(frames), "frames")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
