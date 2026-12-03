# MRI (stitched) → CT label grid (2 mm, CT crop frame): per-level translation + small rotation; legs registered separately
import numpy as np, json, gzip, sys
from PIL import Image
A=sys.argv[1]
f=json.load(open(A+'/_jk3d_vhf.json'))['fresh']
ct=np.frombuffer(gzip.open(A+'/_jk3d_vhf_fresh.bin.gz').read(),np.uint8).reshape(f['nz'],f['ny'],f['nx'])
M=json.load(open('mri_meta.json')); T1=np.load('mri_T1.npy'); PD=np.load('mri_PD.npy')
NA,NZ,NX=T1.shape; GY,GX=167,240
def fill(m):   # fill enclosed holes (lungs, gut gas): flood the outside from the border
    from PIL import ImageDraw
    b=(m>0.5).astype(np.uint8)*255; H,W=b.shape; im=Image.new('L',(W+2,H+2),0); im.paste(Image.fromarray(b),(1,1))
    ImageDraw.floodfill(im,(0,0),128); a=np.asarray(im)[1:-1,1:-1]; return (a!=128).astype(np.float32)
def ct2(k):   # CT body mask at 2 mm (rows anterior-first)
    c=(ct[k]>40).astype(np.float32); c=c[:GY*2,:GX*2].reshape(GY,2,GX,2).mean((1,3)); return c
def mr2(zi):  # MRI body mask, anterior-first, 2 mm rows (from 4 mm)
    a=np.maximum(T1[::-1,zi,:],PD[::-1,zi,:]).astype(np.float32); a=(a>25).astype(np.float32); return np.repeat(a,2,0)
def rot(img,deg):
    if not deg: return img
    return np.asarray(Image.fromarray((img*255).astype(np.uint8)).rotate(deg,resample=Image.BILINEAR))/255.
def xc(c,q):
    H=c.shape[0]+q.shape[0]; W=c.shape[1]+q.shape[1]
    cc=np.fft.irfft2(np.fft.rfft2(c-c.mean(),s=(H,W))*np.fft.rfft2((q-q.mean())[::-1,::-1],s=(H,W)),s=(H,W))
    i,j=np.unravel_index(np.argmax(cc),cc.shape); return cc[i,j]/np.sqrt((c**2).sum()*(q**2).sum()+1e-9), i-(q.shape[0]-1), j-(q.shape[1]-1)
def largest(m):   # biggest connected blob (drops arms / stray bits)
    b=m>0.5; lab=np.zeros(b.shape,np.int32); n=0; best=(0,0); H,W=b.shape
    for y0 in range(H):
        for x0 in range(W):
            if b[y0,x0] and not lab[y0,x0]:
                n+=1; st=[(y0,x0)]; lab[y0,x0]=n; c=0
                while st:
                    y,x=st.pop(); c+=1
                    for dy,dx in ((1,0),(-1,0),(0,1),(0,-1)):
                        yy,xx=y+dy,x+dx
                        if 0<=yy<H and 0<=xx<W and b[yy,xx] and not lab[yy,xx]: lab[yy,xx]=n; st.append((yy,xx))
                if c>best[0]: best=(c,n)
    return (lab==best[1]).astype(np.float32) if best[0] else m
def reg(c,q):
    best=None
    for d in (0,):
        s,dy,dx=xc(c,rot(q,d))
        if best is None or s>best[0]: best=(s,dy,dx,d)
    return best
def split_col(c):   # legs: the empty gap between them (CT), else None
    colsum=c.sum(0); mid=GX//2; lo,hi=mid-40,mid+40
    g=np.where(colsum[lo:hi]<0.5)[0]
    return lo+int(np.median(g)) if len(g)>=2 else None
out=[]
for lvl in range(1003,2733,4):
    k=lvl-1001; zi=(lvl-M['z0'])//2
    if zi<0 or zi>=NZ: continue
    c=fill(ct2(k)); q=fill(mr2(zi))
    if c.sum()<40 or q.sum()<40: continue
    sc=split_col(c) if lvl>1870 else None
    if sc is None:
        s,dy,dx,d=reg(largest(c),largest(q)); out.append({'z':lvl,'whole':[float(s),int(dy),int(dx),d]})
    else:   # each leg: CT half vs MRI half (MRI split at its own gap)
        qs=split_col(q[:, :GX] if q.shape[1]>=GX else q) or (q.shape[1]//2)
        r={'z':lvl,'split':sc}
        for side,(cs,qsl) in (('R',(slice(0,sc),slice(0,qs))),('L',(slice(sc,GX),slice(qs,q.shape[1])))):
            cc=np.zeros_like(c); cc[:,cs]=c[:,cs]; qq=np.zeros_like(q); qq[:,qsl]=q[:,qsl]
            s,dy,dx,d=reg(cc,qq); r[side]=[float(s),int(dy),int(dx),d]
        out.append(r)
json.dump(out,open('reg_mri_raw.json','w'))
for r in out[::25]: print(r)
