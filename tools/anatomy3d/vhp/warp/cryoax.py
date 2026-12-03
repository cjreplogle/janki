import json, gzip, sys, numpy as np
from PIL import Image, ImageDraw
A, out = sys.argv[1], sys.argv[2]; levels = [int(x) for x in sys.argv[3].split(',')]
m = json.load(open(A + '/_jk3d_vhf.json')); sm = json.load(open(A + '/_jk3d_vhf_seg.json'))
f2 = m['fresh2']; ct = np.frombuffer(gzip.open(A + '/_jk3d_vhf_fresh2.bin.gz').read(), np.uint8).reshape(f2['nz'], f2['ny'], f2['nx'])
reg = sm['reg']['cryo']
def lerp(z, a):
    t = reg
    if z <= t[0][0]: return t[0][a]
    for i in range(1, len(t)):
        if z <= t[i][0]: u = (z - t[i-1][0]) / max(1, t[i][0] - t[i-1][0]); return t[i-1][a] + (t[i][a] - t[i-1][a]) * u
    return t[-1][a]
tiles = []
for L in levels:
    n = min(m['cryo'], key=lambda c: abs(c - L))
    img = Image.fromarray(ct[(n - 1001) // 2]).convert('RGB').resize((480, 334))   # 1 px = 1 mm
    ph = Image.open(A + f'/_jk3d_vhf_c{n}.jpg').convert('RGB')
    o_row, o_col = 2 * lerp(n, 1), 2 * lerp(n, 2)
    ph = ph.resize((int(ph.width * 0.66), int(ph.height * 0.66)))
    lay = Image.new('RGB', img.size); lay.paste(ph, (int(round(o_col)), int(round(o_row))))
    bl = Image.blend(img, lay, 0.45); d = ImageDraw.Draw(bl); d.text((6, 6), f'{n}  off row {o_row:.0f} col {o_col:.0f}', fill=(255, 255, 0))
    tiles.append(bl)
o = Image.new('RGB', (480 * 2, 334 * ((len(tiles) + 1) // 2)))
for k, t in enumerate(tiles): o.paste(t, ((k % 2) * 480, (k // 2) * 334))
o.save(out); print(o.size)
