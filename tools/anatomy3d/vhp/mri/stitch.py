import json, numpy as np, collections
from PIL import Image
inv=json.load(open('inv.json'))['f']
ct=np.load('../vhf/proto/vol.npy', mmap_mode='r')        # [slice 1001.., y (A, 334 rows, crop +81), x (480, 1 mm, centred)]
Z,NY,NX=ct.shape
ST={'neck':(110,'t'),'chest':(-196,'t'),'pelvis':(-630,'t'),'legs':(-1033,'t'),'feet':(17,'t')}
def series(cs,suf): return sorted([r for r in inv if (r['nr'],r['na'],r['ns'])==('0','1','0') and round(float(r['cs']))==cs and r['f'][-1]==suf], key=lambda r:float(r['ca']))
G=2.0   # registration grid, mm
def ctcor(arow):   # CT coronal at CT row index arow (0..NY-1): [z, x]
    return np.asarray(ct[:, int(np.clip(arow,0,NY-1)), :]).astype(np.float32)
def down(a, f):   # block-average to coarser grid
    h,w=a.shape[0]//f*f, a.shape[1]//f*f; return a[:h,:w].reshape(h//f,f,w//f,f).mean((1,3))
res={}
for name,(cs,suf) in ST.items():
    rs=series(cs,suf); mid=rs[len(rs)//2]; A=float(mid['ca'])
    m=np.array(Image.open(f"f/img/{mid['f']}.png")).astype(np.float32)
    from PIL import ImageFilter
    mu=np.clip(m/np.percentile(m,99.5)*255,0,255).astype(np.uint8); sm=np.asarray(Image.fromarray(mu).filter(ImageFilter.GaussianBlur(2))).astype(np.float32)   # body = above the noise floor, smoothed
    noise=np.percentile(sm,30); mm=(sm>noise+0.06*(np.percentile(sm,99)-noise)).astype(np.float32)
    mz=np.array(Image.fromarray(mm*255).resize((int(480/G),int(480/G)),Image.BILINEAR))/255.  # 2 mm grid
    best=None
    for arow in range(0, NY, 6):                          # depth search over the whole CT
        c=(ctcor(arow)>25).astype(np.float32); cz=down(c, int(G))   # [z/2, x/2]
        # cross-correlate (valid in x: same 480 mm field; free in z)
        H,W=cz.shape; h,w=mz.shape
        cz=np.pad(cz,((h//2,h//2),(0,0)))   # let a block hang past the head / feet
        H,W=cz.shape
        F=np.fft.rfft2(cz - cz.mean(), s=(H+h, W+w)); K=np.fft.rfft2((mz-mz.mean())[::-1,::-1], s=(H+h, W+w))
        cc=np.fft.irfft2(F*K, s=(H+h, W+w))
        cc=cc[h-1:H, w-1-35: w-1+36]                     # x shift ±35 px (±70 mm)
        i,j=np.unravel_index(np.argmax(cc), cc.shape); sc=cc[i,j]/(mz.sum()+1)
        if best is None or sc>best[0]: best=(sc, arow, i-h//2, j-35)
    sc,arow,i,dx=best
    res[name]=dict(cs=cs, suf=suf, A_mid=A, ct_row=arow, top_slice=1001+i*G, dx_mm=dx*G, score=round(float(sc),3), n=len(rs))
    print(name, res[name])
json.dump(res, open('stitch.json','w'))
