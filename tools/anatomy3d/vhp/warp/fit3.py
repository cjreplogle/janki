"""Piecewise refinement → warp.json. Each part is cut into K overlapping pieces along its long axis; each piece gets
its own similarity transform (local ICP against the part's own bone), and the engine blends neighbours along the axis."""
import json, sys, re, numpy as np
from scipy.spatial import cKDTree
A, W = sys.argv[1], sys.argv[2]
src = open(W + '/fit2.py').read(); cut = src.index('X_, Y_, Z_ =')
ns = {'__name__': 'x'}; sys.argv = [W + '/fit2.py', A, W]; exec(src[:cut], ns)
vox2mm, seg, names, M, SIDE0 = ns['vox2mm'], ns['seg'], ns['names'], ns['M'], ns['SIDE']
from scipy import ndimage as nd
F = {**json.load(open(W + '/fit_labelled.json')), **json.load(open(W + '/fit_unlabelled.json'))}
GROUPS = {   # part: (model mesh regex, CT target, pieces)
    'femur': (r'^Femur$', 'label', 3), 'hip': (r'^Hip bone$', 'label', 2), 'humerus': (r'^Humerus$', 'label', 3),
    'scapula': (r'^Scapula$', 'label', 1), 'clavicula': (r'^Clavicle$', 'label', 1),
    'leg': (r'^(Tibia|Fibula|Patella)$', 'bone', 3),
    'foot': (r'^(Talus|Calcaneus|Navicular bone|Cuboid bone|.*cuneiform bone|.*metatarsal bone|.*phalanx of .*(toe|foot))$', 'bone', 3),
    'forearm': (r'^(Radius|Ulna)$', 'bone', 3),
    'hand': (r'^(Scaphoid|Lunate|Triquetrum|Triquetral|Pisiform|Trapezium|Trapezoid|Capitate|Hamate)( bone)?$|^.*metacarpal bone$|^.*phalanx of .* of hand$', 'bone', 2)}
def model_pts(rx, mir):
    P = np.concatenate([M[k] for k in M if re.search(rx, k) and not k.endswith(('.l', '.r'))]).copy()
    if mir: P[:, 0] *= -1
    return P
def surf_label(n):
    m = seg == names[n]; return vox2mm(np.argwhere(m & ~nd.binary_erosion(m)))
def sim(a, b, s0):
    ma, mb = a.mean(0), b.mean(0); A0, B0 = a - ma, b - mb
    U, sv, Vt = np.linalg.svd(B0.T @ A0); D = np.eye(3); D[2, 2] = np.sign(np.linalg.det(U @ Vt))
    sc = float(np.clip((sv * np.diag(D)).sum() / (A0 ** 2).sum(), s0 * 0.94, s0 * 1.06)); R = sc * (U @ D @ Vt); return R, mb - ma @ R.T
def _q(Rm):   # rotation matrix → unit quaternion (w, x, y, z)
    w = np.sqrt(max(0, 1 + Rm[0, 0] + Rm[1, 1] + Rm[2, 2])) / 2
    x = np.sqrt(max(0, 1 + Rm[0, 0] - Rm[1, 1] - Rm[2, 2])) / 2 * np.sign(Rm[2, 1] - Rm[1, 2] or 1)
    y = np.sqrt(max(0, 1 - Rm[0, 0] + Rm[1, 1] - Rm[2, 2])) / 2 * np.sign(Rm[0, 2] - Rm[2, 0] or 1)
    z = np.sqrt(max(0, 1 - Rm[0, 0] - Rm[1, 1] + Rm[2, 2])) / 2 * np.sign(Rm[1, 0] - Rm[0, 1] or 1)
    q = np.array([w, x, y, z]); return q / np.linalg.norm(q)
def _R(q):
    w, x, y, z = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)], [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)], [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
def no_twist(Rrel, axis):
    """swing–twist: keep the swing (bending), drop the twist about axis."""
    q = _q(Rrel); a = axis / np.linalg.norm(axis); p = np.dot(q[1:], a) * a
    tw = np.array([q[0], *p]); n = np.linalg.norm(tw)
    if n < 1e-9: return Rrel
    tw /= n; twc = np.array([tw[0], -tw[1], -tw[2], -tw[3]])
    w1, v1 = q[0], q[1:]; w2, v2 = twc[0], twc[1:]   # swing = q * twist⁻¹
    sw = np.array([w1 * w2 - v1 @ v2, *(w1 * v2 + w2 * v1 + np.cross(v1, v2))])
    return _R(sw / np.linalg.norm(sw))
def refine(P, Q, R, t, axis_model=None, rej=(10, 7, 5, 4), maxdeg=15):
    """a piece may bend (rotate across the bone, ≤ maxdeg) and shift, but never twist about the bone's own axis —
    a shaft is nearly a cylinder, so a free twist would carry tubercles / tuberosities around the bone unnoticed."""
    tq = cKDTree(Q); R0 = R.copy(); s0 = np.cbrt(abs(np.linalg.det(R0))); Rot0 = R0 / s0
    ax_ct = Rot0 @ axis_model if axis_model is not None else None
    for r in rej:
        for k in range(10):
            X = P @ R.T + t; d, j = tq.query(X); keep = d < r
            if keep.sum() < 40: return R, t
            a, b = X[keep], Q[j[keep]]; ma, mb = a.mean(0), b.mean(0)
            U, sv, Vt = np.linalg.svd((b - mb).T @ (a - ma)); D = np.eye(3); D[2, 2] = np.sign(np.linalg.det(U @ Vt)); dR = U @ D @ Vt
            Rn = dR @ (R / s0); Rrel = Rn @ Rot0.T
            if ax_ct is not None: Rrel = no_twist(Rrel, ax_ct)
            ang = np.degrees(np.arccos(np.clip((np.trace(Rrel) - 1) / 2, -1, 1)))
            if ang > maxdeg: qq = _q(Rrel); half = np.radians(maxdeg) / 2; v = qq[1:] / (np.linalg.norm(qq[1:]) + 1e-12); Rrel = _R(np.array([np.cos(half), *(v * np.sin(half))]))
            R = s0 * (Rrel @ Rot0)
            c = P[keep].mean(0) @ R.T; t = mb - c   # re-centre on the matched points
    return R, t
out = {'note': 'Z-Anatomy model (metres; x→patient left, y up, z anterior; left side = x mirrored) → VHF CT crop (mm: i, j, slice)', 'parts': {}}
for g, (rx, kind, K) in GROUPS.items():
    for side, mir in (('right', False), ('left', True)):
        key = g + '_' + side; T = F.get(key)
        if not T: continue
        P = model_pts(rx, mir); R0, t0 = np.array(T['R']), np.array(T['t'])
        X0 = P @ R0.T + t0
        if kind == 'label': Q = surf_label({'clavicula': 'clavicula_', 'hip': 'hip_'}.get(g, g + '_') + side)
        else:   # its own bone: CT bone within 10 mm of the whole-part fit
            B = SIDE0[side]; d, _ = cKDTree(X0).query(B); Q = B[d < 10]
        c = P.mean(0); _, _, vt = np.linalg.svd(P - c, full_matrices=False); ax = vt[0]
        u = (P - c) @ ax; lo, hi = np.percentile(u, 1), np.percentile(u, 99)
        cents = [lo + (hi - lo) * (k + 0.5) / K for k in range(K)]; half = (hi - lo) / K
        pieces = []; errs = []
        for uc in cents:
            sel = np.abs(u - uc) < half * 0.9 if K > 1 else np.ones(len(P), bool)   # overlapping pieces
            dw, _ = cKDTree(Q).query(P[sel] @ R0.T + t0)
            if K > 1:
                R, t = refine(P[sel], Q, R0, t0, axis_model=ax); d, _ = cKDTree(Q).query(P[sel] @ R.T + t)
                if np.median(d) >= np.median(dw): R, t, d = R0, t0, dw   # the whole-bone fit is better here: keep it
            else: R, t, d = R0, t0, dw
            errs.append(np.median(d))
            pieces.append({'u': round(float(uc), 4), 'R': R.round(5).tolist(), 't': t.round(2).tolist()})
        out['parts'][key] = {'side': side, 'c': c.round(4).tolist(), 'ax': ax.round(4).tolist(), 'pieces': pieces,
                             'lo': P.min(0).round(4).tolist(), 'hi': P.max(0).round(4).tolist()}
        print(f'{key:16s} pieces {K}: median {", ".join(f"{e:.1f}" for e in errs)} mm (whole fit {T["err"][0]})')
# the axial skeleton (spine, sacrum, ribs, sternum) for the trunk: one piece per labelled bone
for nm, rx in (('sacrum', r'^Sacrum$'),):
    T = F[nm]; P = model_pts(rx, False); c = P.mean(0)
    out['parts'][nm] = {'side': 'mid', 'c': c.round(4).tolist(), 'ax': [0, 1, 0], 'pieces': [{'u': 0, 'R': np.array(T['R']).round(5).tolist(), 't': T['t']}],
                        'lo': P.min(0).round(4).tolist(), 'hi': P.max(0).round(4).tolist()}
json.dump(out, open(W + '/warp.json', 'w')); print('parts', len(out['parts']))
