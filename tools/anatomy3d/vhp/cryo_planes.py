# Female cryosection stack (1 mm) → colour volume at ~1 mm → coronal + sagittal planes every STEP mm.
# One FIXED window for every slice (the photos are registered), so the stack lines up.
import sys, os, glob, re, json
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from degel import degel
src, out, pre = sys.argv[1], sys.argv[2], sys.argv[3]; STEP = int(sys.argv[4]) if len(sys.argv) > 4 else 10
F = 3   # 0.33 mm → ~1 mm pixels
def num(f): return int(re.search(r'(\d{4})', os.path.basename(f)).group(1))
files = sorted(glob.glob(src + '/*.png'), key=num)
# window: union of tissue over a sample of slices
U = None
for f in files[::15]:
    try: a = np.asarray(Image.open(f).convert('RGB')).astype(int)
    except Exception: continue
    t = (a[..., 0] > a[..., 2] + 25) & (a[..., 0] > 60); t[int(a.shape[0] * 0.80):] = False
    U = t if U is None else (U | t)
ys, xs = np.where(U); x0, x1, y0, y1 = max(0, xs.min() - 30), min(U.shape[1], xs.max() + 30), max(0, ys.min() - 30), min(U.shape[0], ys.max() + 30)
x1 -= (x1 - x0) % F; y1 -= (y1 - y0) % F
W, H = (x1 - x0) // F, (y1 - y0) // F
print('window', x0, y0, x1, y1, '->', W, 'x', H, 'px at ~1 mm')
zs = [num(f) for f in files]; Z = len(files)
vol = np.zeros((Z, H, W, 3), np.uint8)
for i, f in enumerate(files):
    try: im = Image.open(f).convert('RGB')
    except Exception:
        if i: vol[i] = vol[i - 1]
        continue
    c = im.crop((x0, y0, x1, y1)).transpose(Image.FLIP_TOP_BOTTOM).resize((W, H), Image.BOX)
    vol[i] = np.asarray(degel(c))
    if i % 200 == 0: print(i, '/', Z, flush=True)
np.save(out + '_vol.npy', vol)
os.makedirs(out, exist_ok=True)
cor = list(range(STEP // 2, H, STEP)); sag = list(range(STEP // 2, W, STEP))
for y in cor: Image.fromarray(vol[:, y, :, :]).save(f'{out}/{pre}_cor{y}.jpg', quality=80)
for x in sag: Image.fromarray(vol[:, :, x, :]).save(f'{out}/{pre}_sag{x}.jpg', quality=80)   # columns = front to back: anterior on the left
json.dump({'z0': zs[0], 'z1': zs[-1], 'nz': Z, 'w': W, 'h': H, 'px': 0.33 * F, 'cor': cor, 'sag': sag}, open(out + '/planes.json', 'w'))
print(len(cor), 'coronal,', len(sag), 'sagittal')
