import json, gzip, sys, re, numpy as np
from PIL import Image, ImageDraw
A, W, out, mode, at = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], [float(x) for x in sys.argv[5].split(',')]
F = {**json.load(open(W + '/fit_labelled.json')), **json.load(open(W + '/fit_unlabelled.json'))}
f2 = json.load(open(A + '/vhf/_jk3d_vhf.json'))['fresh2']
ct = np.frombuffer(gzip.open(A + '/vhf/_jk3d_vhf_fresh2.bin.gz').read(), np.uint8).reshape(f2['nz'], f2['ny'], f2['nx'])
M = {}
for g in ('lowerlimb2', 'upperlimb2', 'trunk8'):
    for k, v in json.load(open(f'{W}/{g}.json')).items(): M.setdefault(k, np.array(v).reshape(-1, 3))
G = {'femur': r'^Femur$', 'hip': r'^Hip bone$', 'humerus': r'^Humerus$', 'scapula': r'^Scapula$', 'clavicula': r'^Clavicle$',
     'leg': r'^(Tibia|Fibula|Patella)$', 'foot': r'^(Talus|Calcaneus|Navicular bone|Cuboid bone|.*cuneiform bone|.*metatarsal bone|.*phalanx of .*(toe|foot))$',
     'forearm': r'^(Radius|Ulna)$', 'hand': r'^(Scaphoid|Lunate|Triquetrum|Triquetral|Pisiform|Trapezium|Trapezoid|Capitate|Hamate)( bone)?$|^.*metacarpal bone$|^.*phalanx of .* of hand$'}
COL = {'femur': (255, 60, 60), 'hip': (255, 160, 0), 'humerus': (255, 60, 60), 'scapula': (255, 160, 0), 'clavicula': (255, 255, 0), 'leg': (0, 200, 255), 'foot': (0, 255, 120), 'forearm': (0, 200, 255), 'hand': (0, 255, 120)}
pts = []
for g, rx in G.items():
    P0 = np.concatenate([M[k] for k in M if re.search(rx, k) and not k.endswith(('.l', '.r'))])
    for side, mir in (('right', False), ('left', True)):
        T = F.get(g + '_' + side)
        if not T: continue
        P = P0.copy(); P[:, 0] *= (-1 if mir else 1); pts.append((P @ np.array(T['R']).T + np.array(T['t']), COL[g]))
tiles = []
for v in at:
    if mode == 'ax':
        img = ct[int((v - 1001) // 2)]; im = Image.fromarray(img).convert('RGB').resize((img.shape[1] * 2, img.shape[0] * 2)); d = ImageDraw.Draw(im)
        for X, c in pts:
            for x, y, z in X[np.abs(X[:, 2] - v) < 2.5]: d.point((x, y), fill=c)
    elif mode == 'sag':   # sagittal at i = v mm: rows = slices, cols = j
        img = ct[:, :, int(v // 2)]; im = Image.fromarray(img).convert('RGB').resize((img.shape[1] * 2, img.shape[0] * 2)); d = ImageDraw.Draw(im)
        for X, c in pts:
            for x, y, z in X[np.abs(X[:, 0] - v) < 3]: d.point((y, z - 1001), fill=c)
    else:   # coronal at j = v mm
        img = ct[:, int(v // 2), :]; im = Image.fromarray(img).convert('RGB').resize((img.shape[1] * 2, img.shape[0] * 2)); d = ImageDraw.Draw(im)
        for X, c in pts:
            for x, y, z in X[np.abs(X[:, 1] - v) < 3]: d.point((x, z - 1001), fill=c)
    d.text((6, 6), mode + ' ' + str(int(v)), fill=(255, 255, 0)); tiles.append(im)
Wt = sum(t.width for t in tiles); H = max(t.height for t in tiles); cv = Image.new('RGB', (Wt, H)); x = 0
for t in tiles: cv.paste(t, (x, 0)); x += t.width
cv.save(out); print('ok', cv.size)
