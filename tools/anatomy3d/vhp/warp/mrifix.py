"""Station-wise z (and in-plane) correction of the CT-gridded MRI. shifts: list of [target_from, target_to, dz, dj, di] (mm):
target rows in [from, to) take the MRI from (z + dz, j + dj, i + di)."""
import json, gzip, sys, numpy as np
from PIL import Image, ImageDraw
A, out = sys.argv[1], sys.argv[2]; SH = json.loads(sys.argv[3]); view = sys.argv[4] if len(sys.argv) > 4 else ''
mm = json.load(open(A + '/_jk3d_vhf_mri.json'))
def load(seq):
    return np.frombuffer(gzip.open(A + f'/_jk3d_vhf_mri_{seq}.bin.gz').read(), np.uint8).reshape(mm['na'], mm['nz'], mm['nx'])[::-1].transpose(1, 0, 2)
def fix(v):
    o = v.copy()
    for a, b, dz, dj, di in SH:
        z0, z1 = (a - 1001) // 2, (b - 1001) // 2
        for zi in range(max(0, z0), min(v.shape[0], z1)):
            s = zi + dz // 2
            o[zi] = 0
            if 0 <= s < v.shape[0]: o[zi] = np.roll(np.roll(v[s], -dj // 2, 0), -di // 2, 1)
    return o
if view:   # preview: CT | MRI fixed, coronal at j and sagittal at i
    f2 = json.load(open(A + '/_jk3d_vhf.json'))['fresh2']
    ct = np.frombuffer(gzip.open(A + '/_jk3d_vhf_fresh2.bin.gz').read(), np.uint8).reshape(f2['nz'], f2['ny'], f2['nx'])
    m = fix(load('T1')); kind, pos, za, zb = view.split(':'); pos, za, zb = int(pos), int(za), int(zb)
    tiles = []
    for v, red in ((ct, np.max), (m, np.mean)):
        img = (red(v[:, pos // 2 - 2:pos // 2 + 3, :], 1) if kind == 'cor' else red(v[:, :, pos // 2 - 2:pos // 2 + 3], 2)).astype(np.uint8)
        z0, z1 = (za - 1001) // 2, (zb - 1001) // 2
        im = Image.fromarray(img[z0:z1]).convert('RGB').resize((img.shape[1] * 2, (z1 - z0) * 2)); d = ImageDraw.Draw(im)
        for zz in range(za, zb, 25): y = zz - za; d.line((0, y, 12 if zz % 50 else 24, y), fill=(255, 255, 0)); (zz % 50 == 0) and d.text((26, y - 6), str(zz), fill=(255, 255, 0))
        tiles.append(im)
    o = Image.new('RGB', (tiles[0].width * 2 + 8, tiles[0].height)); o.paste(tiles[0], (0, 0)); o.paste(tiles[1], (tiles[0].width + 8, 0)); o.save(out); print(o.size)
