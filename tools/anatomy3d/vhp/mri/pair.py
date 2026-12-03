# align each block to the one above it using their overlap (MRI ↔ MRI, T1), chained down from the neck
import json, numpy as np
from PIL import Image
inv=json.load(open('inv.json'))['f']; R=json.load(open('stitch.json'))
def series(cs,suf): return sorted([r for r in inv if (r['nr'],r['na'],r['ns'])==('0','1','0') and round(float(r['cs']))==cs and r['f'][-1]==suf], key=lambda r:float(r['ca']))
G=2.0
def stack(name):   # {A(rounded 4 mm): image on the 2 mm grid (240 x 240), normalised}
    cs,suf=R[name]['cs'],R[name]['suf']; rs=series(cs,suf); out={}
    imgs=[np.array(Image.open(f"f/img/{r['f']}.png")).astype(np.float32) for r in rs]; ref=np.percentile(np.stack(imgs),99.3)
    for r,m in zip(rs,imgs):
        fov=float(r['fov'] or 480); sz=int(round(fov/G)); out[int(round(float(r['ca'])/4)*4)]=np.array(Image.fromarray(m/ref).resize((sz,sz),Image.BILINEAR))
    return out
order=['neck','chest','pelvis','legs','feet']
S={n:stack(n) for n in order}
pos={'neck':(R['neck']['top_slice'], R['neck']['dx_mm'], 0)}   # (top, dx, dA)
def ncc(a,b):
    m=(a>0.05)|(b>0.05)
    if m.sum()<400: return -1
    a=a[m]-a[m].mean(); b=b[m]-b[m].mean(); d=np.sqrt((a*a).sum()*(b*b).sum())
    return float((a*b).sum()/d) if d>0 else -1
FIX={}   # pelvis↔legs share too little: legs stay at the knee landmark
for up,lo in zip(order,order[1:]):
    if lo in FIX: pos[lo]=FIX[lo]; print('fixed',lo,FIX[lo]); continue
    tu,dxu,dau=pos[up]; t0,dx0=R[lo]['top_slice'],R[lo]['dx_mm']
    if lo=='feet': t0,dx0=2305.0,4.0   # start from where the legs block now sits
    best=(-2,)
    for dA in ((-24,-20,-16,-12,-8,-4,0,4,8,12,16,20,24) if lo in ('legs','feet') else (-8,-4,0,4,8)):
        for dz in (range(-60,62,2) if lo=='feet' else range(-40,42,2)):
            for ddx in (range(-40,42,2) if lo in ('legs','feet') else range(-20,22,2)):
                top=t0+dz; dx=dx0+ddx; sc=[]; 
                # overlap rows on the common grid
                zu0=(tu-1001)/G; zl0=(top-1001)/G; z_lo=int(max(zu0,zl0)); z_hi=int(min(zu0+240,zl0+240))
                if z_hi-z_lo<12: continue
                for A,iu in S[up].items():
                    il=S[lo].get(A+dA+dau)
                    if il is None: continue
                    a=iu[z_lo-int(zu0):z_hi-int(zu0)]; b=il[z_lo-int(zl0):z_hi-int(zl0)]
                    sh=int(round((dx-dxu)/G)); b=np.roll(b,sh,axis=1)
                    sc.append(ncc(a,b))
                if len(sc)<5: continue
                v=float(np.mean(sorted(sc)[len(sc)//4:]))
                if v>best[0]: best=(v,top,dx,dA+dau)
    pos[lo]=best[1:]; print(up,'→',lo,'score %.3f'%best[0],'top',best[1],'(was',t0,') dx',best[2],'(was',dx0,') dA',best[3])
json.dump({k:list(map(float,v)) for k,v in pos.items()},open('pair.json','w'))
