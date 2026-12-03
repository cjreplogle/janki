# T1 rows with no data (her T1 pelvis scan has 49 slices over 67 planes) filled from PD, scaled to T1
import numpy as np, gzip
t1=np.load('mri_T1.npy').astype(np.float32); pd=np.load('mri_PD.npy').astype(np.float32)
NA,NZ,NX=t1.shape
has1=t1.max(2)>5; hasp=pd.max(2)>5                     # [A, z] rows with data
both=has1&hasp
# brightness ratio per height band (blocks differ): median T1/PD over tissue where both exist
fill=(~has1)&hasp; n=0
for z0 in range(0,NZ,40):
    sl=slice(z0,z0+40)
    if not fill[:,sl].any(): continue
    m=both[:,sl][:,:,None]&(t1[:,sl]>20)&(pd[:,sl]>20)
    g=float(np.median(t1[:,sl][m]/pd[:,sl][m])) if m.sum()>500 else 1.0
    a,z=np.where(fill[:,sl]); t1[a,z+z0,:]=np.clip(pd[a,z+z0,:]*g,0,255); n+=len(a)
print('T1 rows filled from PD:', n)
v=t1.astype(np.uint8); np.save('mri_T1.npy',v); open('mri_T1.bin.gz','wb').write(gzip.compress(v.tobytes(),9))
