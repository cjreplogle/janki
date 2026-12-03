# cryosection colour volume (1 mm stack) → 4 mm RGBA for the 3D preview: seams blended, gel / background → transparent
import numpy as np, json, gzip
v=np.load('planes_vhm_vol.npy', mmap_mode='r'); Z,H,W,_=v.shape
bad=set(json.load(open('planes_vhm/bad_slices.json')))
import sys
F=int(sys.argv[1]) if len(sys.argv)>1 else 4; OUT=sys.argv[2] if len(sys.argv)>2 else "cryovol_m"; Z4,H4,W4=Z//F,H//F,W//F
out=np.zeros((Z4,H4,W4,4),np.uint8)
good=[i for i in range(Z) if (1001+i) not in bad]
for k in range(Z4):
    idx=[i for i in range(k*F,k*F+F) if (1001+i) not in bad] or [min(good,key=lambda g:abs(g-k*F))]
    blk=np.asarray(v[idx]).astype(np.float32).mean(0)                       # H x W x 3 (1 mm)
    blk=blk[:H4*F,:W4*F].reshape(H4,F,W4,F,3).mean((1,3))
    R,G,B=blk[...,0],blk[...,1],blk[...,2]; lum=blk.mean(-1)
    tissue=((R-B)>18)&(lum>26)&~(G>R+2)
    out[k,...,:3]=np.clip(blk,0,255).astype(np.uint8); out[k,...,3]=np.where(tissue,255,0).astype(np.uint8)
# fill tiny holes / drop specks: a voxel is tissue if most of its 3x3x3 neighbourhood is
a=out[...,3]>0; n=np.zeros(a.shape,np.int16)
for dz in (-1,0,1):
    for dy in (-1,0,1):
        for dx in (-1,0,1): n+=np.roll(np.roll(np.roll(a,dz,0),dy,1),dx,2)
m=(n>=12).astype(np.float32)
# soft boundary: a 3x3x3 box blur, twice (a smooth 0..1 surface instead of on/off voxels)
for _ in range(2):
    acc_=np.zeros_like(m)
    for dz in (-1,0,1):
        for dy in (-1,0,1):
            for dx in (-1,0,1): acc_+=np.roll(np.roll(np.roll(m,dz,0),dy,1),dx,2)
    m=acc_/27.0
out[...,3]=np.clip(m*255,0,255).astype(np.uint8)
# colour bleed: transparent voxels take the colour of the nearest tissue (a few voxels out), so the
# surface doesn't blend with black (that made the skin look mottled)
rgb=out[...,:3].astype(np.float32); al=(out[...,3]>128).astype(np.float32)
c=rgb*al[...,None]; w=al.copy()
for it in range(4):
    nc=np.zeros_like(c); nw=np.zeros_like(w)
    for ax in (0,1,2):
        for sh in (-1,1): nc+=np.roll(c,sh,ax); nw+=np.roll(w,sh,ax)
    grow=(w==0)&(nw>0); c[grow]=nc[grow]/nw[grow,None]; w[grow]=1
out[...,:3]=np.clip(c,0,255).astype(np.uint8)
open(OUT+'.bin.gz','wb').write(gzip.compress(out.tobytes(),9))
json.dump({'file':OUT+'.bin.gz','w':W4,'h':H4,'d':Z4,'mm':[W4*F*0.99,H4*F*0.99,Z4*F],'z0':1001,'z1':1001+Z4*F},open(OUT+'.json','w'))
print(out.shape, round(len(open(OUT+'.bin.gz','rb').read())/1e6,2),'MB', 'tissue %.1f%%'%(100*(out[...,3]>0).mean()))
