# Cryosections at ONE scale per set: a fixed-size window (the largest body extent in the set),
# centred on each slice's body, halved (0.66 mm/px), flipped anterior-up, blue gel removed.
import sys, os, glob, re, json
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from degel import degel
src, out, pre = sys.argv[1], sys.argv[2], sys.argv[3]
def num(f): return int(re.search(r'(\d{4})', os.path.basename(f)).group(1))
def body_box(f):
    im = Image.open(f).convert('RGB'); a = np.asarray(im).astype(int)
    t = (a[..., 0] > a[..., 2] + 25) & (a[..., 0] > 60)
    rows = t.sum(1) > 20; ys0 = np.where(rows)[0]
    if len(ys0):
        y = int(np.median(ys0)); run = 0
        while y < len(rows) and run < 40: run = 0 if rows[y] else run + 1; y += 1
        t[y - 40:] = False; CUT[f] = y - 40   # below this: ruler, grey card, slice-number sticker
    H, W = t.shape; b = t[:H // 8 * 8, :W // 8 * 8].reshape(H // 8, 8, W // 8, 8).mean((1, 3)) > 0.5
    yy, xx = np.where(b)
    if len(yy) == 0: return im, None
    return im, (xx.min() * 8, yy.min() * 8, xx.max() * 8 + 8, yy.max() * 8 + 8)
files = sorted(glob.glob(src + '/*.png'), key=num); boxes = {}; CUT = {}
for f in files:
    try: im, bb = body_box(f)
    except Exception: continue
    if bb: boxes[f] = bb
Wm = max(b[2] - b[0] for b in boxes.values()) + 48; Hm = max(b[3] - b[1] for b in boxes.values()) + 48
Wm += Wm % 2; Hm += Hm % 2
if os.environ.get('WIN'): Wm, Hm = map(int, os.environ['WIN'].split('x'))
print('window', Wm, 'x', Hm, 'px (', round(Wm * .33), 'x', round(Hm * .33), 'mm )')
os.makedirs(out, exist_ok=True); done = []
# one window for the whole set, at the same place in every photo (they're registered): the union of
# the body boxes — the body stays put as you scroll instead of re-centring on each slice
UX0 = min(b[0] for b in boxes.values()); UY0 = min(b[1] for b in boxes.values())
UX1 = max(b[2] for b in boxes.values()); UY1 = max(b[3] for b in boxes.values())
Wm = (UX1 - UX0 + 48) // 2 * 2; Hm = (UY1 - UY0 + 48) // 2 * 2
print('fixed window', Wm, 'x', Hm, 'px (', round(Wm * .33), 'x', round(Hm * .33), 'mm )')
FCX, FCY = (UX0 + UX1) // 2, (UY0 + UY1) // 2
for f, (x0, y0, x1, y1) in boxes.items():
    im = Image.open(f).convert('RGB'); cx, cy = FCX, FCY
    if f in CUT: im.paste((0, 0, 0), (0, CUT[f], im.width, im.height))
    canvas = Image.new('RGB', (Wm, Hm), (0, 0, 0))
    canvas.paste(im.crop((cx - Wm // 2, cy - Hm // 2, cx + Wm // 2, cy + Hm // 2)), (0, 0))
    c = canvas.transpose(Image.FLIP_TOP_BOTTOM).resize((Wm // 2, Hm // 2), Image.LANCZOS)
    c = degel(c)
    # keep only the body: tissue mask (red / yellow), closed and grown ~6 mm, everything else black
    from PIL import ImageFilter
    a = np.asarray(c).astype(int); lum = a.mean(-1)
    # body = clearly tissue-coloured pixels (red / yellow), lightly closed, specks dropped, then every
    # enclosed hole filled (dark organs, air) — grey frame / card / label patches have no tissue colour
    from PIL import ImageDraw
    t = (((a[..., 0] - a[..., 2]) > 30) & (a[..., 0] > 60)).astype(np.uint8) * 255
    m = Image.fromarray(t).filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.MinFilter(7))
    m = m.filter(ImageFilter.MinFilter(17)).filter(ImageFilter.MaxFilter(19))   # specks / threads < ~1 cm
    bg = Image.new('L', (m.width + 2, m.height + 2), 0); bg.paste(m, (1, 1)); ImageDraw.floodfill(bg, (0, 0), 128)
    B = np.asarray(bg)[1:-1, 1:-1]; m = np.where(B == 128, 0, 255).astype(np.uint8)   # holes (not reached from outside) → body
    # slice-number stickers: small, solid, rectangular blobs (body parts are never solid rectangles)
    small = np.asarray(Image.fromarray(m).resize((m.shape[1] // 4, m.shape[0] // 4), Image.NEAREST)) > 0
    seen = np.zeros_like(small); H4, W4 = small.shape
    for y0 in range(H4):
        for x0 in range(W4):
            if not small[y0, x0] or seen[y0, x0]: continue
            st = [(y0, x0)]; seen[y0, x0] = True; pts = []
            while st:
                yy, xx = st.pop(); pts.append((yy, xx))
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ny, nx = yy + dy, xx + dx
                    if 0 <= ny < H4 and 0 <= nx < W4 and small[ny, nx] and not seen[ny, nx]: seen[ny, nx] = True; st.append((ny, nx))
            P = np.array(pts); ya, xa = P[:, 0], P[:, 1]; bh, bw = np.ptp(ya) + 1, np.ptp(xa) + 1
            mm = 4 * 0.66   # mm per small pixel
            if bh * mm < 45 and bw * mm < 60 and len(P) / (bh * bw) > 0.82:
                m[ya.min() * 4:(ya.max() + 1) * 4, xa.min() * 4:(xa.max() + 1) * 4] = 0
    m = Image.fromarray(m).filter(ImageFilter.GaussianBlur(2)); k = np.asarray(m).astype(np.float32)[..., None] / 255
    c = Image.fromarray((a * k).clip(0, 255).astype(np.uint8))
    n = num(f); c.save(f'{out}/{pre}_c{n}.jpg', quality=80); done.append(n)
print(len(done), 'photos')
