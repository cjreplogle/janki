"""warp.json → 'warp' in _jk3d_vhf_seg.json (+ ~60 model sample points per part: which part a point belongs to)."""
import json, sys, re, numpy as np
A, W = sys.argv[1], sys.argv[2]
M = {}
for g in ('lowerlimb2', 'upperlimb2', 'trunk8'):
    for k, v in json.load(open(f'{W}/{g}.json')).items(): M.setdefault(k, np.array(v).reshape(-1, 3))
RX = {'femur': r'^Femur$', 'hip': r'^Hip bone$', 'humerus': r'^Humerus$', 'scapula': r'^Scapula$', 'clavicula': r'^Clavicle$', 'leg': r'^(Tibia|Fibula|Patella)$',
      'foot': r'^(Talus|Calcaneus|Navicular bone|Cuboid bone|.*cuneiform bone|.*metatarsal bone|.*phalanx of .*(toe|foot))$', 'forearm': r'^(Radius|Ulna)$',
      'hand': r'^(Scaphoid|Lunate|Triquetrum|Triquetral|Pisiform|Trapezium|Trapezoid|Capitate|Hamate)( bone)?$|^.*metacarpal bone$|^.*phalanx of .* of hand$', 'sacrum': r'^Sacrum$'}
Wj = json.load(open(W + '/warp.json')); rng = np.random.default_rng(0); out = []
for key, p in Wj['parts'].items():
    g = key.rsplit('_', 1)[0] if key.endswith(('_right', '_left')) else key
    if 'model' in p: P = np.concatenate([M[k] for k in p['model']])
    else: P = np.concatenate([M[k] for k in M if re.search(RX[g], k) and not k.endswith(('.l', '.r'))]).copy()
    if p['side'] == 'left' and 'model' not in p: P[:, 0] *= -1
    S = P[rng.choice(len(P), min(len(P), 60), replace=False)]
    pieces = sorted(p['pieces'], key=lambda q: q['u'])
    # fits were made on z-mirrored model points: fold the mirror into R, and mirror c / ax / box back
    Sm = np.diag([1, 1, -1])
    for q in pieces: q['R'] = (np.array(q['R']) @ Sm).round(5).tolist()
    p = dict(p); p['c'] = [p['c'][0], p['c'][1], -p['c'][2]]; p['ax'] = [p['ax'][0], p['ax'][1], -p['ax'][2]]
    lo, hi = p['lo'], p['hi']; p['lo'] = [lo[0], lo[1], -hi[2]]; p['hi'] = [hi[0], hi[1], -lo[2]]
    out.append({'k': key, 'side': p['side'], 'c': p['c'], 'ax': p['ax'], 'lo': p['lo'], 'hi': p['hi'],
                'p': [[q['u']] + [v for row in q['R'] for v in row] + q['t'] for q in pieces], 's': S.round(4).ravel().tolist()})
sp = A + '/vhf/_jk3d_vhf_seg.json'; m = json.load(open(sp))
m['warp'] = {'v': 1, 'note': Wj['note'], 'parts': out}
json.dump(m, open(sp, 'w'), separators=(',', ':')); print('warp parts', len(out), 'seg json', round(len(json.dumps(m)) / 1024), 'KB')
