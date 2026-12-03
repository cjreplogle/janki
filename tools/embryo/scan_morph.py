"""Real-embryo morph (weeks 5–8) from the Carnegie-stage surface scans.

  1. each aligned stage → solid voxel volume → signed distance field (SDF)
  2. consecutive stages registered with diffeomorphic-style "demons" (smooth
     displacement field A → B, plus B → A)
  3. in-between frame at t: warp A forward by t·u, B back by (1−t)·v, blend the
     SDFs, extract the surface (marching cubes), smooth lightly
Frames play as a flipbook (one visible per time step).

Scratch venv: numpy, scipy, scikit-image.
"""
import numpy as np
from scipy import ndimage as ndi
from skimage import measure

VOX = 0.016                                  # voxel size in normalized units
BOX = np.array([[-0.95, 0.95], [-1.08, 1.08], [-0.55, 0.55]])   # x, y, z extent of the common grid


def grid_shape():
    return tuple(int(np.ceil((b[1] - b[0]) / VOX)) for b in BOX)


def to_idx(P):
    return (P - BOX[:, 0]) / VOX


def solid(V, F, close=2):
    """Solid occupancy of a (mostly closed) surface: dense surface samples → voxels,
    closed, holes filled."""
    shp = grid_shape()
    occ = np.zeros(shp, bool)
    A, B, C = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    area = 0.5 * np.linalg.norm(np.cross(B - A, C - A), axis=1)
    n = np.maximum(1, (area / (VOX * VOX * 0.15)).astype(int))
    reps = np.repeat(np.arange(len(F)), n)
    r1 = np.sqrt(np.random.default_rng(0).random(len(reps)))
    r2 = np.random.default_rng(1).random(len(reps))
    P = (1 - r1)[:, None] * A[reps] + (r1 * (1 - r2))[:, None] * B[reps] + (r1 * r2)[:, None] * C[reps]
    P = np.vstack([P, V])
    ij = np.clip(np.round(to_idx(P)).astype(int), 0, np.array(shp) - 1)
    occ[ij[:, 0], ij[:, 1], ij[:, 2]] = True
    shell = ndi.binary_dilation(occ, iterations=close)
    filled = ndi.binary_fill_holes(shell)
    return ndi.binary_erosion(filled, iterations=close) | occ


def sdf(mask):
    """Signed distance (voxels): negative inside."""
    return ndi.distance_transform_edt(~mask) - ndi.distance_transform_edt(mask)


def warp(vol, u):
    """vol sampled at x + u(x) (u: (3, *shape) in voxels)."""
    g = np.indices(vol.shape).astype(np.float32)
    return ndi.map_coordinates(vol, g + u, order=1, mode="nearest")


def demons(fixed, moving, iters=180, sigma_fluid=1.0, sigma_diff=2.0, step=1.0):
    """Displacement u (voxels) so moving(x + u) ≈ fixed(x). Works on smoothed SDFs
    (clipped to a band) so shapes far apart still pull toward each other."""
    f = np.clip(fixed, -12, 12).astype(np.float32)
    m = np.clip(moving, -12, 12).astype(np.float32)
    u = np.zeros((3,) + f.shape, np.float32)
    gf = np.array(np.gradient(f))
    for it in range(iters):
        mw = warp(m, u)
        diff = mw - f
        gm = np.array(np.gradient(mw))
        g = 0.5 * (gf + gm)
        den = (g ** 2).sum(0) + diff ** 2 + 1e-6
        du = -step * diff * g / den
        du = np.array([ndi.gaussian_filter(c, sigma_fluid) for c in du])
        u += du
        u = np.array([ndi.gaussian_filter(c, sigma_diff) for c in u])
        if it % 30 == 0 or it == iters - 1:
            print("  demons it %d  mean|diff| %.3f" % (it, np.abs(diff).mean()), flush=True)
    return u


def surface(field, smooth_iters=10):
    """Marching cubes at 0 → (verts in model units, faces), Taubin-smoothed a little."""
    field = ndi.gaussian_filter(field.astype(np.float32), 0.8)      # removes voxel terracing
    v, f, _, _ = measure.marching_cubes(field, 0.0)
    v = v * VOX + BOX[:, 0]
    if smooth_iters:
        v = taubin(v, f, smooth_iters)
    return v, f.astype(np.int64)


def taubin(v, f, iters, lam=0.5, mu=-0.53):
    n = len(v)
    nb = [[] for _ in range(n)]
    e = np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    import scipy.sparse as sp
    A = sp.coo_matrix((np.ones(len(e) * 2), (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(n, n)).tocsr()
    A.data[:] = 1
    deg = np.asarray(A.sum(1)).ravel() + 1e-12
    for _ in range(iters):
        for k in (lam, mu):
            avg = (A @ v) / deg[:, None]
            v = v + k * (avg - v)
    return v


def decimate(v, f, cell):
    """Vertex clustering (fast, crude) to cap the triangle count per frame."""
    key = np.floor((v - v.min(0)) / cell).astype(np.int64)
    k = key[:, 0] * 1_000_003 + key[:, 1] * 1_009 + key[:, 2]
    uniq, inv = np.unique(k, return_inverse=True)
    nv = np.zeros((len(uniq), 3)); cnt = np.zeros(len(uniq))
    np.add.at(nv, inv, v); np.add.at(cnt, inv, 1)
    nv /= cnt[:, None]
    nf = inv[f]
    ok = (nf[:, 0] != nf[:, 1]) & (nf[:, 1] != nf[:, 2]) & (nf[:, 0] != nf[:, 2])
    return nv, nf[ok]
