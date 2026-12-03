import json, gzip, sys, numpy as np
A, O = sys.argv[1], sys.argv[2]; SH = json.loads(sys.argv[3])
mm = json.load(open(O + '/_jk3d_vhf_mri.json'))
for seq, fn in mm['seqs'].items():
    raw = np.frombuffer(gzip.open(O + '/_jk3d_vhf_' + fn).read(), np.uint8).reshape(mm['na'], mm['nz'], mm['nx'])   # (a back→front, z, x)
    v = raw.copy(); o = np.zeros_like(v)
    filled = np.zeros(mm['nz'], bool)
    for a, b, dz, dj, di in SH:
        for zi in range(max(0, (a - 1001) // 2), min(mm['nz'], (b - 1001) // 2)):
            s = zi + dz // 2
            if 0 <= s < mm['nz']: o[:, zi, :] = v[:, s, :]
    open(A + '/_jk3d_vhf_' + fn, 'wb').write(gzip.compress(o.tobytes(), 9)); print(seq, 'written')
mm['stations'] = {'note': 'z correction per MRI station, applied to the stored volumes (target rows take the MRI from z + dz, mm)', 'shifts': SH}
json.dump(mm, open(A + '/_jk3d_vhf_mri.json', 'w'))
