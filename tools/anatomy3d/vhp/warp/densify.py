import json, sys, numpy as np
W = sys.argv[1]; rng = np.random.default_rng(0)
for g in ('lowerlimb2', 'upperlimb2', 'trunk8'):
    d = json.load(open(f'{W}/{g}_tri.json')); out = {}
    for k, e in d.items():
        V = np.array(e['v']).reshape(-1, 3); Fc = np.array(e['f'], int).reshape(-1, 3)
        if not len(Fc): out[k] = V.round(5).ravel().tolist(); continue
        a, b, c = V[Fc[:, 0]], V[Fc[:, 1]], V[Fc[:, 2]]; area = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
        n = int(min(60000, max(len(V), area.sum() / (1.5e-3) ** 2)))
        tri = rng.choice(len(Fc), n, p=area / area.sum()); u, v = rng.random(n), rng.random(n); fl = u + v > 1; u[fl], v[fl] = 1 - u[fl], 1 - v[fl]
        P = a[tri] + (b[tri] - a[tri]) * u[:, None] + (c[tri] - a[tri]) * v[:, None]
        out[k] = np.concatenate([V, P]).round(5).ravel().tolist()
    json.dump(out, open(f'{W}/{g}.json', 'w')); print(g, 'done')
