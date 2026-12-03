import json, sys, re, numpy as np
from scipy.spatial import cKDTree
A, W = sys.argv[1], sys.argv[2]
src = open(W + '/fit2.py').read(); cut = src.index('X_, Y_, Z_ =')
ns = {'__name__': 'x'}; sys.argv = [W + '/fit2.py', A, W]; exec(src[:cut], ns)
M, SIDE, rot = ns['M'], ns['SIDE'], ns['rot']
U = json.load(open(W + '/fit_unlabelled.json'))
for side, mir in (('right', False), ('left', True)):
    T = U['leg_' + side]; R0, t0 = np.array(T['R']), np.array(T['t'])
    tib = M['Tibia'].copy(); fib = M['Fibula'].copy()
    if mir: tib[:, 0] *= -1; fib[:, 0] *= -1
    c = tib.mean(0); _, _, vt = np.linalg.svd(tib - c, full_matrices=False); ax = vt[0]
    B = SIDE[side]; tree = cKDTree(B)
    near = B[cKDTree(np.r_[tib, fib] @ R0.T + t0).query(B)[0] < 25]; tq = cKDTree(near)
    rows = []
    for ang in range(-90, 91, 10):
        Rm = rot(ax, ang); R1 = R0 @ Rm; t1 = t0 + (c - c @ Rm.T) @ R0.T
        X = np.r_[tib, fib] @ R1.T + t1
        for k in range(15):   # translation only
            d, j = tq.query(X); keep = d < 10; t1 = t1 + (near[j[keep]] - X[keep]).mean(0); X = np.r_[tib, fib] @ R1.T + t1
        dt, _ = tq.query(tib @ R1.T + t1); df, _ = tq.query(fib @ R1.T + t1); back = cKDTree(np.r_[tib, fib] @ R1.T + t1).query(near)[0]
        rows.append((ang, np.median(dt), np.median(df), np.median(back)))
    best = min(rows, key=lambda r: r[1] + r[2] + r[3])
    print(side, ' '.join(f'{a:+d}°:{t:.1f}/{f:.1f}/{b:.1f}' for a, t, f, b in rows))
    print('  best extra twist', best[0], '°')
