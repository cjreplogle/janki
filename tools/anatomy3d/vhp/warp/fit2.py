"""Unlabelled bones (shank, foot, forearm, hand): from the parent's fit, swing the part about its joint, then ICP on CT bone."""
import json, gzip, sys, re, numpy as np
from scipy.spatial import cKDTree
from scipy import ndimage as nd
sys.path.insert(0, sys.argv[2]); import importlib.util
A, W = sys.argv[1], sys.argv[2]
spec = importlib.util.spec_from_file_location('fit', W + '/fit.py')
src = open(W + '/fit.py').read(); cut = src.index('out = {}\ndef do(')
ns = {'__name__': 'fitlib'}; sys.argv = [W + '/fit.py', A, W]; exec(src[:cut], ns)
icp, affine, vox2mm, seg, ct, names, M, clamp_rot, G0 = ns['icp'], ns['affine'], ns['vox2mm'], ns['seg'], ns['ct'], ns['names'], ns['M'], ns['clamp_rot'], ns['G0']
F = json.load(open(W + '/fit_labelled.json'))
BONE_LABELS = [i for n, i in names.items() if re.match(r'(femur|hip|humerus|scapula|clavicula|sacrum|vertebrae|rib|sternum|skull|costal)', n)]
bone = (ct >= 135) & ~np.isin(seg, BONE_LABELS)
bone = nd.binary_opening(bone)   # specks off
surfmask = bone & ~nd.binary_erosion(bone)
BS_ALL = vox2mm(np.argwhere(surfmask))
VERT = [i for n, i in names.items() if n.startswith('vertebrae_')]
MID = float(np.median(vox2mm(np.argwhere(np.isin(seg, VERT)))[:, 0]))   # body midline (i, mm) from the spine
print('midline i =', round(MID), 'mm')
SIDE = {'right': BS_ALL[BS_ALL[:, 0] < MID - 5], 'left': BS_ALL[BS_ALL[:, 0] > MID + 5]}
TREE = {k: cKDTree(v) for k, v in SIDE.items()}
BS, tree_all = BS_ALL, cKDTree(BS_ALL)
CUR = {'side': None}
def claim(P, T):
    """bone already explained by a fitted part (within 4 mm) is no longer a target for the next one."""
    side = CUR['side']; X = P @ np.array(T['R']).T + np.array(T['t'])
    d, _ = cKDTree(X).query(SIDE[side]); SIDE[side] = SIDE[side][d > 4]; TREE[side] = cKDTree(SIDE[side]); use(side)
def use(side):
    CUR['side'] = side   # each side's parts fit only to bone on that side of the midline
    global BS, tree_all; BS, tree_all = SIDE[side], TREE[side]
print('CT bone surface points (unlabelled):', len(BS))
def pts(rx, mirror):
    keys = [k for k in M if re.search(rx, k, re.I) and not k.endswith(('.l', '.r'))]
    P = np.concatenate([M[k] for k in keys]).copy()
    if mirror: P[:, 0] *= -1
    return P, keys
def app(T, P): return P @ np.array(T['R']).T + np.array(T['t'])
def rot(axis, deg):
    a = np.radians(deg); c, s = np.cos(a), np.sin(a); x, y, z = axis
    return np.array([[c + x*x*(1-c), x*y*(1-c) - z*s, x*z*(1-c) + y*s], [y*x*(1-c) + z*s, c + y*y*(1-c), y*z*(1-c) - x*s], [z*x*(1-c) - y*s, z*y*(1-c) + x*s, c + z*z*(1-c)]])
out = {}
def local(P, R, t, rej=(30, 20, 14, 10, 8), it=12, smin=780, smax=1100, Rref=None, maxdeg=180):
    """one-way trimmed ICP: each model point to its nearest CT bone point, far pairs dropped (only nearby bone counts)."""
    for r in rej:
        for k in range(it):
            X = P @ R.T + t; d, j = tree_all.query(X); keep = d < r
            if keep.sum() < 30: return R, t, 99.0, 0
            a, b = P[keep], BS[j[keep]]; ma, mb = a.mean(0), b.mean(0); A0, B0 = a - ma, b - mb
            U, sv, Vt = np.linalg.svd(B0.T @ A0); D = np.eye(3); D[2, 2] = np.sign(np.linalg.det(U @ Vt))
            sc = float(np.clip((sv * np.diag(D)).sum() / (A0 ** 2).sum(), smin, smax)); Rot = U @ D @ Vt
            if Rref is not None: Rot = clamp_rot(Rot, Rref, maxdeg)
            R = sc * Rot; t = mb - ma @ R.T
    X = P @ R.T + t; d, _ = tree_all.query(X)
    return R, t, float(np.median(d)), float((d < 4).mean())
def save(key, P, R, t, e, cov, note=''):
    out[key] = {'R': R.round(4).tolist(), 't': t.round(2).tolist(), 'lo': P.min(0).round(4).tolist(), 'hi': P.max(0).round(4).tolist(), 'err': [round(e, 1)], 'cover': round(cov, 2)}
    print(f'{key:16s} median {e:4.1f} mm, {cov*100:3.0f}% of model points within 4 mm of CT bone {note}')
PARENT = {'leg': 'femur', 'foot': 'leg', 'forearm': 'humerus', 'hand': 'forearm'}
LIMIT = {'leg': 20, 'foot': 75, 'forearm': 70, 'hand': 70}
def hinge(key, P, parent, pivot, angles, axes):
    T = F.get(parent) or out.get(parent); R0, t0 = np.array(T['R']), np.array(T['t'])
    sub = P[np.random.default_rng(0).choice(len(P), min(len(P), 3000), replace=False)]
    best = None
    for ax in axes:
        for ang in angles:
            Rm = rot(ax, ang); R1 = R0 @ Rm; t1 = t0 + (pivot - pivot @ Rm.T) @ R0.T
            s0 = np.cbrt(abs(np.linalg.det(R0))); R, tt, e, cov = local(sub, R1, t1, smin=s0 * 0.92, smax=s0 * 1.08, Rref=R0 / s0, maxdeg=LIMIT[key.split('_')[0]])
            drift = np.linalg.norm((pivot @ R.T + tt) - (pivot @ R0.T + t0))
            sc = e - 10 * cov + 0.05 * drift
            if best is None or sc < best[0]: best = (sc, R, tt, e, cov, ang, ax, drift)
    _, R, tt, e, cov, ang, ax, drift = best
    save(key, P, R, tt, e, cov, f'(swing {ang}° about {ax}, joint moved {drift:.0f} mm)')
def hinge2(key, P, pivot, angles, axes):
    """second pass: further rotations about the part's own fitted pivot (starting from its current fit); keep if better."""
    T = out[key]; R0, t0 = np.array(T['R']), np.array(T['t'])
    sub = P[np.random.default_rng(0).choice(len(P), min(len(P), 3000), replace=False)]
    best = (T['err'][0] - 10 * T['cover'], R0, t0, T['err'][0], T['cover'], 0, None)
    for ax in axes:
        for ang in angles:
            Rm = rot(ax, ang); R1 = R0 @ Rm; t1 = t0 + (pivot - pivot @ Rm.T) @ R0.T
            Tp = F.get(PARENT[key.split('_')[0]] + '_' + key.split('_')[1]) or out.get(PARENT[key.split('_')[0]] + '_' + key.split('_')[1]); Rp = np.array(Tp['R']); Rp = Rp / np.cbrt(abs(np.linalg.det(Rp)))
            s0 = np.cbrt(abs(np.linalg.det(R0))); R, tt, e, cov = local(sub, R1, t1, smin=s0 * 0.95, smax=s0 * 1.05, Rref=Rp, maxdeg=LIMIT[key.split('_')[0]])
            sc = e - 10 * cov
            if sc < best[0]: best = (sc, R, tt, e, cov, ang, ax)
    _, R, tt, e, cov, ang, ax = best
    if ax is not None: save(key, P, R, tt, e, cov, f'(2nd pass: {ang}° about {ax})')
def shape(key, P, parent, pivot, side):
    """a part found by its shape among the remaining (unclaimed) bone on its side near the joint:
    principal axes matched (all sign combinations), local ICP, best coverage wins."""
    T = F.get(parent) or out[parent]; R0, t0 = np.array(T['R']), np.array(T['t']); jt = pivot @ R0.T + t0
    Q = BS[np.linalg.norm(BS - jt, axis=1) < 260]
    Q = Q[np.linalg.norm(Q - jt, axis=1) < 60 + np.linalg.norm(Q - jt, axis=1).min() + 200]
    if len(Q) < 100: print(key, 'no bone'); return
    from itertools import product
    cq = Q.mean(0); _, _, vq = np.linalg.svd(Q - cq, full_matrices=False)
    cp = P.mean(0); _, _, vp = np.linalg.svd(P - cp, full_matrices=False)
    sub = P[np.random.default_rng(0).choice(len(P), min(len(P), 3000), replace=False)]
    s0 = np.cbrt(abs(np.linalg.det(R0))); best = None
    for sg in product((1, -1), repeat=2):
        A0 = np.array([vp[0], vp[1], np.cross(vp[0], vp[1])]); B0 = np.array([vq[0] * sg[0], vq[1] * sg[1], np.cross(vq[0] * sg[0], vq[1] * sg[1])])
        Rr = B0.T @ A0; R1 = s0 * Rr; t1 = cq - cp @ R1.T
        R, tt, e, cov = local(sub, R1, t1, rej=(40, 25, 15, 10, 8), smin=s0 * 0.92, smax=s0 * 1.08, Rref=R0 / s0, maxdeg=LIMIT[key.split('_')[0]])
        sc = e - 10 * cov
        if best is None or sc < best[0]: best = (sc, R, tt, e, cov, sg)
    _, R, tt, e, cov, sg = best
    save(key, P, R, tt, e, cov, f'(shape match, axes {sg})')
def longbone(key, P, parent, pivot, side):
    """forearm: CT bone pieces near the elbow; model long axis onto each piece's long axis (both ways, 8 twists), local ICP; best wins."""
    T = F.get(parent) or out[parent]; R0, t0 = np.array(T['R']), np.array(T['t']); el = pivot @ R0.T + t0
    lab, n = nd.label(bone)
    cand = []
    for ci, sl in enumerate(nd.find_objects(lab), 1):
        if sl is None: continue
        v = np.argwhere(lab[sl] == ci) + [s.start for s in sl]
        if len(v) < 150: continue
        X = vox2mm(v); X = X[(X[:, 0] < MID) if side == 'right' else (X[:, 0] > MID)]
        if len(X) < 100: continue
        dmin = np.linalg.norm(X - el, axis=1).min()
        if dmin < 60: cand.append(X)
    if not cand: print(key, 'no bone near the elbow'); return
    Q = np.concatenate(cand); cq = Q.mean(0); u, s_, vt = np.linalg.svd(Q - cq, full_matrices=False); aq = vt[0]
    if np.dot(aq, cq - el) < 0: aq = -aq   # pointing away from the elbow
    cp = P.mean(0); up, sp, vp = np.linalg.svd(P - cp, full_matrices=False); ap = vp[0]
    if np.dot(ap, cp - pivot) < 0: ap = -ap
    sub = P[np.random.default_rng(0).choice(len(P), min(len(P), 3000), replace=False)]
    best = None
    def align(a, b):   # rotation taking unit a onto b
        v = np.cross(a, b); c = np.dot(a, b)
        if np.linalg.norm(v) < 1e-8: return np.eye(3)
        vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]]); return np.eye(3) + vx + vx @ vx * (1 / (1 + c))
    sc0 = np.cbrt(abs(np.linalg.det(R0)))
    for tw in range(0, 360, 45):
        Ra = rot(aq, tw) @ align(ap, aq); R1 = sc0 * Ra
        t1 = cq - cp @ R1.T
        R, tt, e, cov = local(sub, R1, t1, rej=(40, 25, 15, 10, 8), smin=sc0 * 0.92, smax=sc0 * 1.08, Rref=R0 / sc0, maxdeg=LIMIT[key.split('_')[0]])
        drift = np.linalg.norm((pivot @ R.T + tt) - el)
        sc = e - 10 * cov + 0.05 * drift
        if best is None or sc < best[0]: best = (sc, R, tt, e, cov, tw, drift)
    _, R, tt, e, cov, tw, drift = best
    save(key, P, R, tt, e, cov, f'(twist {tw}°, elbow {drift:.0f} mm from the humerus fit; {len(cand)} CT pieces)')
X_, Y_, Z_ = (1, 0, 0), (0, 1, 0), (0, 0, 1)
LEG = r'^(Tibia|Fibula|Patella)$'
FOOT = r'^(Talus|Calcaneus|Navicular bone|Cuboid bone|.*cuneiform bone|.*metatarsal bone|.*phalanx of .*(toe|foot))$'
FORE = r'^(Radius|Ulna)$'
HAND = r'^(Scaphoid|Lunate|Triquetrum|Triquetral|Pisiform|Trapezium|Trapezoid|Capitate|Hamate)( bone)?$|^.*metacarpal bone$|^.*phalanx of .* of hand$'
for side, mir in (('right', False), ('left', True)):
    use(side)
    P, k = pts(LEG, mir); knee = np.array([P[:, 0].mean(), P[:, 1].max(), P[:, 2].mean()])
    hinge('leg_' + side, P, 'femur_' + side, knee, range(-90, 91, 15), [Y_])   # twist about the long axis (fibula must land too)
    hinge2('leg_' + side, P, knee, range(-10, 11, 5), [X_, Z_]); claim(P, out['leg_' + side])
    P, k = pts(FOOT, mir); print('  foot bones', len(k), 'y', P[:, 1].min().round(3), P[:, 1].max().round(3)); ank = np.array([P[:, 0].mean(), P[:, 1].max(), P[:, 2].mean()])
    shape('foot_' + side, P, 'leg_' + side, ank, side)
    P, k = pts(FORE, mir); elbow = np.array([P[:, 0].mean(), P[:, 1].max(), P[:, 2].mean()])
    longbone('forearm_' + side, P, 'humerus_' + side, elbow, side); claim(P, out['forearm_' + side])
    P, k = pts(HAND, mir); print('  hand bones', len(k), 'y', P[:, 1].min().round(3), P[:, 1].max().round(3)); wr = np.array([P[:, 0].mean(), P[:, 1].max(), P[:, 2].mean()])
    longbone('hand_' + side, P, 'forearm_' + side, wr, side)
json.dump(out, open(W + '/fit_unlabelled.json', 'w'))
