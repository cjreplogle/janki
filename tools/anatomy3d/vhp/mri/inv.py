import os, re, sys, json, collections
def field(t, k):
    m = re.search(re.escape(k) + r'\.*:\s*(.*)', t); return m.group(1).strip() if m else ''
out = {}
for c in ('m', 'f'):
    rows = []
    for fn in sorted(os.listdir(f'{c}/hdr')):
        t = open(f'{c}/hdr/{fn}', errors='ignore').read()
        rows.append(dict(f=fn[:-4], desc=field(t, 'Series Description'), ser=field(t, 'Series number for this image'),
            nr=field(t, 'Normal R coord'), na=field(t, 'Normal A coord'), ns=field(t, 'Normal S coord'),
            cr=field(t, 'Center R coord of plane image'), ca=field(t, 'Center A coord of plane image'), cs=field(t, 'Center S coord of Plane image'),
            px=field(t, 'Image pixel size - X'), fov=field(t, 'Display Field of view - X (mm)'), th=field(t, 'Slice Thickness (mm)')))
    out[c] = rows
    g = collections.OrderedDict()
    for r in rows:
        k = (r['desc'], r['f'][-1]); g.setdefault(k, []).append(r)
    print('=====', 'MALE' if c == 'm' else 'FEMALE')
    for (d, w), rs in g.items():
        n = (rs[0]['nr'], rs[0]['na'], rs[0]['ns']); plane = {('0','0','1'):'axial',('0','1','0'):'coronal',('1','0','0'):'sagittal'}.get(n, 'n=' + ','.join(n))
        key = {'axial': 'cs', 'coronal': 'ca', 'sagittal': 'cr'}.get(plane, 'cs')
        vals = sorted(float(r[key] or 0) for r in rs)
        S = sorted(float(r['cs'] or 0) for r in rs)
        print(f"{d[:28]:28} {w} {plane:9} n={len(rs):3} pos {vals[0]:7.0f}..{vals[-1]:7.0f}  S-centre {S[0]:6.0f}..{S[-1]:6.0f}  px {rs[0]['px']} fov {rs[0]['fov']} th {rs[0]['th']}")
json.dump(out, open('inv.json', 'w'))
