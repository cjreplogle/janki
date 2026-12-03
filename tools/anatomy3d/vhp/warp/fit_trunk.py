"""Spine, ribs, sternum: one transform per bone (TotalSegmentator labels), appended to warp.json as one-piece parts."""
import json, sys, numpy as np
from scipy.spatial import cKDTree
from scipy import ndimage as nd
A, W = sys.argv[1], sys.argv[2]
src = open(W + '/fit.py').read(); cut = src.index('out = {}\ndef do(')
ns = {'__name__': 'x'}; sys.argv = [W + '/fit.py', A, W]; exec(src[:cut], ns)
fit, affine, seg, names, vox2mm, M = ns['fit'], ns['affine'], ns['seg'], ns['names'], ns['vox2mm'], ns['M']
ORD = ['first', 'second', 'third', 'fourth', 'fifth', 'sixth', 'seventh', 'eighth', 'ninth', 'tenth', 'eleventh', 'twelfth']
pairs = [('Atlas (C1)', 'vertebrae_C1'), ('Axis (C2)', 'vertebrae_C2')]
pairs += [(f'Vertebra {r}{n}', f'vertebrae_{r}{n}') for r, rng in (('C', range(3, 8)), ('T', range(1, 13)), ('L', range(1, 6)))  for n in rng]
pairs += [(f'{ORD[n-1].capitalize()} rib.{s[0]}', f'rib_{s}_{n}') for s in ('right', 'left') for n in range(1, 13)]
pairs += [(('Manubrium of sternum', 'Body of sternum'), 'sternum')]
W2 = json.load(open(W + '/warp.json'))
for mk, lab in pairs:
    keys = mk if isinstance(mk, tuple) else (mk,)
    if any(k not in M for k in keys) or lab not in names: print('skip', mk, lab); continue
    P = np.concatenate([M[k] for k in keys]); m = seg == names[lab]
    Q = vox2mm(np.argwhere(m & ~nd.binary_erosion(m)))
    if len(Q) < 60: print('skip (small label)', lab); continue
    sub = P[np.random.default_rng(0).choice(len(P), min(len(P), 3000), replace=False)]
    R, t, e1, e2 = fit(sub, Q)
    side = 'right' if lab.startswith('rib_right') else 'left' if lab.startswith('rib_left') else 'mid'
    W2['parts'][lab] = {'side': side, 'c': P.mean(0).round(4).tolist(), 'ax': [0, 1, 0], 'pieces': [{'u': 0, 'R': R.round(5).tolist(), 't': t.round(2).tolist()}],
                        'lo': P.min(0).round(4).tolist(), 'hi': P.max(0).round(4).tolist(), 'model': list(keys)}
    print(f'{lab:16s} {e1:4.1f} / {e2:4.1f} mm')
json.dump(W2, open(W + '/warp.json', 'w')); print('parts', len(W2['parts']))
