# smooth the per-level offsets, then resample T1/T2/PD into the CT label grid: [A' 167 (2 mm, back→front), z 867, x 240]
import numpy as np, json, gzip
raw=json.load(open('reg_mri_raw.json')); M=json.load(open('mri_meta.json'))
Z=np.array([r['z'] for r in raw],float)
def series(side):
    v=[]; 
    for r in raw:
        e=r['whole'] if 'whole' in r else r[side]
        ok=e[0]>=0.2 and abs(e[1])<30 and abs(e[2])<40
        v.append((e[1],e[2]) if ok else (np.nan,np.nan))
    return np.array(v,float)
def smooth(a,w=4):
    out=np.copy(a)
    for i in range(len(a)):
        seg=a[max(0,i-w):i+w+1]; good=~np.isnan(seg).any(1)
        out[i]=np.median(seg[good],0) if good.any() else np.nan
    for c in range(2):   # fill gaps by interpolation
        g=~np.isnan(out[:,c]); out[:,c]=np.interp(Z,Z[g],out[g,c])
    return out
R=smooth(series('R')); L=smooth(series('L'))
SC=np.array([r.get('split',np.nan) for r in raw],float); g=~np.isnan(SC)
NA,NZ,NX=json.load(open('mri_meta.json'))['na'],M['nz'],M['nx']
GY,GX=167,240; zs=M['z0']+np.arange(NZ)*M['dz']
dyR=np.interp(zs,Z,R[:,0]); dxR=np.interp(zs,Z,R[:,1]); dyL=np.interp(zs,Z,L[:,0]); dxL=np.interp(zs,Z,L[:,1])
first_split=Z[g].min() if g.any() else 9e9
sc=np.where(zs>=first_split-8, np.interp(zs,Z[g],SC[g]) if g.any() else GX/2, GX)   # above the legs: one offset (R) for all
jj,ii=np.mgrid[0:GY,0:GX].astype(np.float32)
json.dump({'z':zs.tolist(),'dyR':dyR.tolist(),'dxR':dxR.tolist(),'dyL':dyL.tolist(),'dxL':dxL.tolist(),'split':sc.tolist()},open('reg_mri_smooth.json','w'))
for seq in ('T1','T2','PD'):
    V=np.load(f'mri_{seq}.npy').astype(np.float32); out=np.zeros((GY,NZ,GX),np.uint8)
    for z in range(NZ):
        right=ii<sc[z]; dy=np.where(right,dyR[z],dyL[z]); dx=np.where(right,dxR[z],dxL[z])
        r2=jj-dy; x=ii-dx; a=(NA-1)-r2/2.0                    # fractional stored A index (4 mm, back→front)
        a0=np.floor(a).astype(int); x0=np.floor(x).astype(int); fa=a-a0; fx=x-x0
        def g_(aa,xx):
            ok=(aa>=0)&(aa<NA)&(xx>=0)&(xx<NX); res=np.zeros(aa.shape,np.float32); res[ok]=V[aa[ok],z,xx[ok]]; return res
        val=(g_(a0,x0)*(1-fa)*(1-fx)+g_(a0+1,x0)*fa*(1-fx)+g_(a0,x0+1)*(1-fa)*fx+g_(a0+1,x0+1)*fa*fx)
        out[GY-1-jj.astype(int), z, ii.astype(int)]=np.clip(val,0,255).astype(np.uint8)   # stored A' = back→front
    np.save(f'mrict_{seq}.npy',out); open(f'mrict_{seq}.bin.gz','wb').write(gzip.compress(out.tobytes(),9))
    import os; print(seq, out.shape, round(os.path.getsize(f'mrict_{seq}.bin.gz')/1e6,2),'MB')
json.dump({'z0':M['z0'],'dz':M['dz'],'nz':NZ,'nx':GX,'dx':2,'na':GY,'da':2,'frame':'ct','seqs':{s:f'mri_{s}.bin.gz' for s in ('T1','T2','PD')},
  'src':'Visible Human Project (female) MRI, U.S. National Library of Medicine; registered to the CT'},open('mrict_meta.json','w'))
