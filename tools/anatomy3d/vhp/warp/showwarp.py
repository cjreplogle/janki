"""Model meshes through warp.json (pieces blended along the axis, like the engine) over CT axial slices."""
import json, gzip, sys, re, numpy as np
from PIL import Image, ImageDraw
A, W, out = sys.argv[1], sys.argv[2], sys.argv[3]; levels = [int(x) for x in sys.argv[4].split(',')]; meshes = sys.argv[5].split(',')
f2 = json.load(open(A + '/vhf/_jk3d_vhf.json'))['fresh2']
ct = np.frombuffer(gzip.open(A + '/vhf/_jk3d_vhf_fresh2.bin.gz').read(), np.uint8).reshape(f2['nz'], f2['ny'], f2['nx'])
WP = {p['k']: p for p in json.load(open(A + '/vhf/_jk3d_vhf_seg.json'))['warp']['parts']}
M = {}
for g in ('lowerlimb2', 'upperlimb2', 'trunk8'):
    for k, v in json.load(open(f'{W}/{g}.json')).items(): M.setdefault(k, np.array(v).reshape(-1, 3))
def xf(q, P):
    u = (P - q['c']) @ np.array(q['ax']); pc = q['p']; us = np.array([r[0] for r in pc]); out = np.zeros_like(P)
    def ap(r, X): R = np.array(r[1:10]).reshape(3, 3); t = np.array(r[10:13]); return X @ R.T + t
    if len(pc) == 1: return ap(pc[0], P)
    for k in range(len(P)):
        uu = u[k]
        if uu <= us[0]: a = b = pc[0]; t = 0
        elif uu >= us[-1]: a = b = pc[-1]; t = 0
        else:
            i = np.searchsorted(us, uu) - 1; a, b = pc[i], pc[i + 1]; t = (uu - a[0]) / (b[0] - a[0])
        ra = ap(a, P[k:k+1])[0]; rb = ap(b, P[k:k+1])[0]; out[k] = ra + (rb - ra) * t
    return out
COL = [(255, 60, 60), (0, 200, 255), (0, 255, 120), (255, 200, 0)]
pts = []
for ci, spec in enumerate(meshes):
    name, part = spec.split(':'); P = M[name]
    pts.append((xf(WP[part + '_right'], P), COL[ci % 4]))
tiles = []
for L in levels:
    img = Image.fromarray(ct[(L - 1001) // 2]).convert('RGB').resize((480, 334)); d = ImageDraw.Draw(img)
    for X, c in pts:
        for x, y, z in X[np.abs(X[:, 2] - L) < 1.5]: d.point((x, y), fill=c)
    d.text((6, 6), str(L), fill=(255, 255, 0)); tiles.append(img.crop((60, 60, 300, 280)).resize((480, 440)))
o = Image.new('RGB', (480 * len(tiles), 440)); [o.paste(t, (i * 480, 0)) for i, t in enumerate(tiles)]; o.save(out); print(o.size)
