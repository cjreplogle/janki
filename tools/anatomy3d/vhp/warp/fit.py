"""Fit the Z-Anatomy model onto the Visible Human female CT, bone by bone (similarity transform each).
model metres (x→patient left, y up, z anterior) → CT mm (i, j, slice) of the 1 mm CT crop frame."""
import json, gzip, sys, numpy as np
from scipy.spatial import cKDTree
from scipy import ndimage as nd
A, W = sys.argv[1], sys.argv[2]
sm = json.load(open(A + '/vhf/_jk3d_vhf_seg.json'))
names = {v: int(k) for k, v in sm['names'].items()}
seg = np.frombuffer(gzip.open(A + '/vhf/_jk3d_vhf_seg.bin.gz').read(), np.uint8).reshape(sm['nz'], sm['ny'], sm['nx'])
f2 = json.load(open(A + '/vhf/_jk3d_vhf.json'))['fresh2']
ct = np.frombuffer(gzip.open(A + '/vhf/_jk3d_vhf_fresh2.bin.gz').read(), np.uint8).reshape(f2['nz'], f2['ny'], f2['nx'])
assert ct.shape == seg.shape, (ct.shape, seg.shape)
Z0 = sm['z0']
def vox2mm(idx):   # (z, j, i) 2 mm grid → (i_mm, j_mm, slice)
    idx = np.asarray(idx, float); return np.stack([idx[:, 2] * 2, idx[:, 1] * 2, Z0 + idx[:, 0] * 2], 1)
def surf(mask):
    er = nd.binary_erosion(mask); return vox2mm(np.argwhere(mask & ~er))
M = {}
for g in ('lowerlimb2', 'upperlimb2', 'trunk8'):
    for k, v in json.load(open(f'{W}/{g}.json')).items(): M.setdefault(k, np.array(v).reshape(-1, 3))
# the model frame (x left, y up, z anterior) and the CT's (i left, j posterior, slice down) differ in handedness:
# fit in a z-mirrored model frame so the mapping is a proper rotation (export folds the mirror back in)
for _k in M: M[_k] = M[_k] * np.array([1, 1, -1])
def mdl(*keys, mirror=False):
    p = np.concatenate([M[k] for k in keys]); p = p.copy()
    if mirror: p[:, 0] *= -1
    return p
# global axis map model → CT (unit: metres → mm), before the per-bone fit
G = np.array([[1000, 0, 0], [0, 0, 1000], [0, -1000, 0]], float)   # (z already mirrored: j = +z')   # rows: i, j, slice  from (x, y, z)
def clamp_rot(Rot, Rref, maxdeg):
    """limit the rotation's deviation from Rref to maxdeg (same axis): no wildly turned fits of near-symmetric bones."""
    Rrel = Rot @ Rref.T; c = np.clip((np.trace(Rrel) - 1) / 2, -1, 1); ang = np.degrees(np.arccos(c))
    if ang <= maxdeg: return Rot
    w = np.array([Rrel[2, 1] - Rrel[1, 2], Rrel[0, 2] - Rrel[2, 0], Rrel[1, 0] - Rrel[0, 1]])
    if np.linalg.norm(w) < 1e-9: return Rref.copy()
    k = w / np.linalg.norm(w); a = np.radians(maxdeg); K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return (np.eye(3) + np.sin(a) * K + (1 - np.cos(a)) * K @ K) @ Rref
G0 = G / 1000.0   # pure rotation: model axes → CT axes, supine anatomical position
def ini(P, Q):
    PQ = P @ G.T; t = Q.mean(0) - PQ.mean(0); return G.copy(), t
def icp(P, Q, R0, t0, it=80, smin=820, smax=1050, Rref=None, maxdeg=30):
    """symmetric similarity ICP (model→CT and CT→model pairs together); scale kept realistic."""
    tq = cKDTree(Q); R, t = R0.copy(), t0.copy()
    Qs = Q[np.random.default_rng(1).choice(len(Q), min(len(Q), 6000), replace=False)]
    for k in range(it):
        X = P @ R.T + t
        d, j = tq.query(X); k1 = d < np.percentile(d, 92)
        d2, j2 = cKDTree(X).query(Qs); k2 = d2 < np.percentile(d2, 92)
        a = np.concatenate([P[k1], P[j2[k2]]]); b = np.concatenate([Q[j[k1]], Qs[k2]])
        ma, mb = a.mean(0), b.mean(0); A0, B0 = a - ma, b - mb
        U, s, Vt = np.linalg.svd(B0.T @ A0); D = np.eye(3); D[2, 2] = np.sign(np.linalg.det(U @ Vt))
        Rot = U @ D @ Vt; sc = float(np.clip((s * np.diag(D)).sum() / (A0 ** 2).sum(), smin, smax))
        Rot = clamp_rot(Rot, G0 if Rref is None else Rref, maxdeg)
        R = sc * Rot; t = mb - ma @ R.T
    X = P @ R.T + t; d, _ = tq.query(X); d2, _ = cKDTree(X).query(Q)
    return R, t, float(np.median(d)), float(np.median(d2))
def affine(P, Q, R, t, it=40):
    """symmetric affine refinement (absorbs proportions — e.g. a female pelvis vs the male model); kept near the similarity."""
    tq = cKDTree(Q); Qs = Q[np.random.default_rng(2).choice(len(Q), min(len(Q), 6000), replace=False)]
    for k in range(it):
        X = P @ R.T + t
        d, j = tq.query(X); k1 = d < np.percentile(d, 92)
        d2, j2 = cKDTree(X).query(Qs); k2 = d2 < np.percentile(d2, 92)
        a = np.concatenate([P[k1], P[j2[k2]]]); b = np.concatenate([Q[j[k1]], Qs[k2]])
        Ah = np.c_[a, np.ones(len(a))]; Mx, *_ = np.linalg.lstsq(Ah, b, rcond=None)
        Rn, tn = Mx[:3].T, Mx[3]
        # stay close to a similarity: singular values within ±25 % of their mean
        U, sv, Vt = np.linalg.svd(Rn); m = sv.mean(); sv = np.clip(sv, m * 0.75, m * 1.25)
        R = U @ np.diag(sv) @ Vt; t = b.mean(0) - a.mean(0) @ R.T
    X = P @ R.T + t; d, _ = tq.query(X); d2, _ = cKDTree(X).query(Q)
    return R, t, float(np.median(d)), float(np.median(d2))
def fit(P, Q):
    R0, t0 = ini(P, Q); best = None
    c = P.mean(0)
    for ang in (0, 15, -15):   # a few starts about the long (y) axis
        a = np.radians(ang); Ry = np.array([[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]])
        Pr = (P - c) @ Ry.T + c
        R, t, e1, e2 = icp(P, Q, R0 @ Ry, t0 - (R0 @ Ry @ c) + R0 @ c)
        if best is None or e1 + e2 < best[2] + best[3]: best = (R, t, e1, e2)
    return best
out = {}
def do(key, P, Q):
    if len(Q) < 50: print(key, 'no target'); return
    sub = np.random.default_rng(0).choice(len(P), min(len(P), 4000), replace=False)
    R, t, e1, e2 = fit(P[sub], Q)
    sc = np.cbrt(abs(np.linalg.det(R)))
    lo, hi = P.min(0), P.max(0)
    out[key] = {'R': R.round(4).tolist(), 't': t.round(2).tolist(), 'lo': lo.round(4).tolist(), 'hi': hi.round(4).tolist(), 'err': [round(e1, 1), round(e2, 1)], 'scale': round(sc / 1000, 3)}
    print(f'{key:24s} n={len(Q):6d} model→CT {e1:5.1f} mm  CT→model {e2:5.1f} mm  scale {sc/1000:.3f}')
for side, mir in (('right', False), ('left', True)):
    lab = lambda n: seg == names[n]
    do('femur_' + side, mdl('Femur', mirror=mir), surf(lab('femur_' + side)))
    do('hip_' + side, mdl('Hip bone', mirror=mir), surf(lab('hip_' + side)))
    do('humerus_' + side, mdl('Humerus', mirror=mir), surf(lab('humerus_' + side)))
    do('scapula_' + side, mdl('Scapula', mirror=mir), surf(lab('scapula_' + side)))
    do('clavicula_' + side, mdl('Clavicle', mirror=mir), surf(lab('clavicula_' + side)))
do('sacrum', mdl('Sacrum'), surf(seg == names['sacrum']))
np.save(W + '/_tmp.npy', np.zeros(1))
json.dump(out, open(W + '/fit_labelled.json', 'w'))
