# clean-up along depth (A), all sequences: (1) near-empty depth rows between full ones → blended from
# either side (≤ 3 planes); (2) pixels bright in one depth plane only (dark in the planes either side) → black
import numpy as np, gzip
for seq in ('T1','T2','PD'):
    v=np.load(f'mri_{seq}.npy').astype(np.float32); NA,NZ,NX=v.shape
    amt=(v>25).sum(2).astype(np.float32)          # tissue per [A, z] row
    nfill=0
    for z in range(NZ):
        a_=amt[:,z]
        for a in range(1,NA-1):
            nb=[q for q in range(max(0,a-4),min(NA,a+5)) if q!=a and a_[q]>0]
            if not nb: continue
            ref=np.median(a_[nb])
            if ref>15 and a_[a]<0.2*ref:
                lo=[q for q in range(a-1,max(-1,a-5),-1) if a_[q]>=0.5*ref]; hi=[q for q in range(a+1,min(NA,a+5)) if a_[q]>=0.5*ref]
                if lo and hi and hi[0]-lo[0]<=4:
                    t=(a-lo[0])/(hi[0]-lo[0]); v[a,z]=v[lo[0],z]*(1-t)+v[hi[0],z]*t; nfill+=1
    up=np.zeros_like(v); dn=np.zeros_like(v); up[1:]=v[:-1]; dn[:-1]=v[1:]
    iso=(v>30)&(up<12)&(dn<12); v[iso]=0
    print(seq,'rows filled',nfill,'isolated px removed',int(iso.sum()))
    u=np.clip(v,0,255).astype(np.uint8); np.save(f'mri_{seq}.npy',u); open(f'mri_{seq}.bin.gz','wb').write(gzip.compress(u.tobytes(),9))
