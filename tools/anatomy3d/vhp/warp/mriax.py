import json, gzip, sys, numpy as np
from PIL import Image, ImageDraw
A, out = sys.argv[1], sys.argv[2]; levels = [int(x) for x in sys.argv[3].split(',')]
m = json.load(open(A + '/_jk3d_vhf.json')); mm = json.load(open(A + '/_jk3d_vhf_mri.json'))
f2 = m['fresh2']; ct = np.frombuffer(gzip.open(A + '/_jk3d_vhf_fresh2.bin.gz').read(), np.uint8).reshape(f2['nz'], f2['ny'], f2['nx'])
mr = np.frombuffer(gzip.open(A + '/_jk3d_vhf_mri_T1.bin.gz').read(), np.uint8).reshape(mm['na'], mm['nz'], mm['nx'])[::-1].transpose(1, 0, 2)
tiles = []
for L in levels:
    zi = (L - 1001) // 2
    a = Image.fromarray(ct[zi]).convert('RGB'); b = Image.fromarray(mr[zi]).convert('RGB')
    b = Image.merge('RGB', (b.split()[0], Image.new('L', b.size), Image.new('L', b.size)))   # MRI in red
    a = Image.merge('RGB', (Image.new('L', a.size), a.split()[1], a.split()[2]))           # CT in cyan
    bl = Image.blend(a, b, 0.5).resize((480, 334)); d = ImageDraw.Draw(bl); d.text((6, 6), str(L), fill=(255, 255, 0)); tiles.append(bl)
o = Image.new('RGB', (480 * 2, 334 * ((len(tiles) + 1) // 2)))
for k, t in enumerate(tiles): o.paste(t, ((k % 2) * 480, (k // 2) * 334))
o.save(out); print(o.size)
