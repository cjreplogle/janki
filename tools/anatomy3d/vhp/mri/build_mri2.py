# Female MRI → T1 / T2 / PD whole-body volumes [A (4 mm), z (2 mm), x (2 mm)]; blocks placed by pair.json
# (MRI↔MRI overlap alignment), brightness matched to the block above, cross-faded over 30 mm at each join
import json, numpy as np, gzip, os
from PIL import Image
inv=json.load(open('inv.json'))['f']; R=json.load(open('stitch.json')); P=json.load(open('pair.json'))
def series(cs,suf): return sorted([r for r in inv if (r['nr'],r['na'],r['ns'])==('0','1','0') and round(float(r['cs']))==cs and r['f'][-1] in suf], key=lambda r:float(r['ca']))
SEQ={'T1':{'neck':(110,'t'),'chest':(-196,'t'),'pelvis':(-630,'t'),'legs':(-1033,'t'),'feet':(17,'t')},
     # T2 neck / pelvis: NLM split each series across two suffixes ('1' + 't'; together = the PD count)
     'T2':{'neck':(111,'1t'),'chest':(-196,'1'),'pelvis':(-601,'1t'),'legs':(-1033,'1'),'feet':(17,'1')},
     'PD':{'neck':(111,'p'),'chest':(-196,'p'),'pelvis':(-601,'p'),'legs':(-1033,'p'),'feet':(17,'p')}}
ORDER=['neck','chest','pelvis','legs','feet']
Z0,Z1,G,NX=1001,2734,2.0,260;   # 520 mm wide: room for the blocks' sideways shifts
NZ=int((Z1-Z0)/G)+1
allA=sorted({round(float(r['ca'])/4)*4+int(P[n][2]) for s in SEQ.values() for n,(cs,suf) in s.items() for r in series(cs,suf)})
A0,A1=allA[0],allA[-1]; NA=int((A1-A0)/4)+1; FE=int(50/G); FX=int(14/G)
meta={'z0':Z0,'dz':G,'nz':NZ,'nx':NX,'dx':G,'a0':A0,'da':4,'na':NA,'seqs':{}}
print('grid', NA, NZ, NX)
for seq,blocks in SEQ.items():
    acc=np.zeros((NA,NZ,NX),np.float32); wsum=np.zeros_like(acc); placed={}
    for name in ORDER:
        cs,suf=blocks[name]; rs=series(cs,suf)
        if not rs: continue
        top=P[name][0]+(R[name]['cs']-cs); dx=P[name][1]; dA=int(P[name][2])
        imgs=[np.array(Image.open(f"f/img/{r['f']}.png")).astype(np.float32) for r in rs]
        ref=np.percentile(np.stack(imgs),99.3); fl=min(0.10,float(np.percentile(np.stack(imgs),30)/ref)*2.5+0.01)
        blk=np.zeros((NA,NZ,NX),np.float32); has=np.zeros((NA,NZ,NX),bool)
        for r,m in zip(rs,imgs):
            ai=int(round((round(float(r['ca'])/4)*4+dA-A0)/4))
            if not 0<=ai<NA: continue
            fov=float(r['fov'] or 480); sz=int(round(fov/G))
            im=np.array(Image.fromarray(m/ref).resize((sz,sz),Image.BILINEAR)); im=np.clip((im-fl)/(1-fl),0,1)
            im[:3]=0; im[-3:]=0; im[:,:3]=0; im[:,-3:]=0   # field-of-view border rows / columns (often bright)
            z0=int(round((top-Z0)/G)); x0=(NX-sz)//2+int(round(dx/G))
            zs,ze=max(0,z0),min(NZ,z0+sz); xs,xe=max(0,x0),min(NX,x0+sz)
            if ze<=zs or xe<=xs: continue
            blk[ai,zs:ze,xs:xe]=im[zs-z0:ze-z0,xs-x0:xe-x0]; has[ai,zs+3:ze-3,xs+3:xe-3]=True
        # brightness: match the part already placed (the block above) where both show tissue
        ov=has&(wsum>0)&(blk>0.08)&(acc/np.maximum(wsum,1e-6)>0.08)
        if ov.sum()>2000:
            g=float(np.median((acc/np.maximum(wsum,1e-6))[ov])/np.median(blk[ov])); g=min(1.6,max(0.6,g)); blk*=g; print(seq,name,'gain %.2f'%g)
        elif wsum.max()>0:   # no overlap: compare the last ~2 cm above the join with this block's first ~2 cm
            rows_b=np.where(has.any((0,2)))[0]; rows_a=np.where(wsum.max((0,2))>0)[0]
            if len(rows_b) and len(rows_a):
                ua=acc[:, max(0,rows_a[-1]-12):rows_a[-1]+1]/np.maximum(wsum[:, max(0,rows_a[-1]-12):rows_a[-1]+1],1e-6)
                ub=blk[:, rows_b[0]:rows_b[0]+13]
                ta=ua[ua>0.08]; tb=ub[ub>0.08]
                if ta.size>2000 and tb.size>2000:
                    g=float(np.median(ta)/np.median(tb)); g=min(1.6,max(0.6,g)); blk*=g; print(seq,name,'gain (edge) %.2f'%g)
        # feather: weight ramps 0→1 over 30 mm from the block's top / bottom edge rows
        rows=np.where(has.any((0,2)))[0]
        if len(rows)==0: continue
        r0,r1=rows[0],rows[-1]; w=np.ones(NZ,np.float32)
        for z in range(NZ): w[z]=max(0.0,min(1.0,(z-r0)/FE,(r1-z)/FE))
        w[r0:r1+1]=np.maximum(w[r0:r1+1],0.03)   # a little weight right to the edge: where nothing overlaps, the block shows itself
        if name==ORDER[0]: w[:r0+FE]=1.0   # outer ends: no fade
        if name==ORDER[-1]: w[r1-FE:]=np.where(np.arange(r1-FE,NZ)<=r1,1.0,0.0)
        cols=np.where(has.any((0,1)))[0]; c0,c1=cols[0],cols[-1]
        wx=np.ones(NX,np.float32)   # (no side fade: it cut the body where a block's edge fell inside it)
        W=has*w[None,:,None]*wx[None,None,:]*(blk>0.0)
        acc+=blk*W; wsum+=W
    V=acc/np.maximum(wsum,1e-6)
    # thin head-to-foot gaps between blocks (rows nobody covers, ≤ 20 mm): blend the rows either side
    cov=np.where(wsum.max((0,2))>0)[0]
    if len(cov):
        for z in range(cov[0]+1,cov[-1]):
            if wsum[:,z,:].max()>0: continue
            lo=cov[cov<z][-1]; hi=cov[cov>z][0]
            if hi-lo>10: continue   # ≤ 20 mm (the T2 pelvis series ends 14 mm above the legs block)
            t=(z-lo)/(hi-lo); V[:,z,:]=V[:,lo,:]*(1-t)+V[:,hi,:]*t
    for z in range(NZ):   # small depth gaps (≤ 12 mm) interpolated
        rows_=V[:,z,:]; h=np.where(rows_.max(1)>0.02)[0]
        if len(h)<2: continue
        for i in range(h[0]+1,h[-1]):
            if rows_[i].max()>0.02: continue
            lo=h[h<i][-1]; hi=h[h>i][0]
            if hi-lo>3: continue
            t=(i-lo)/(hi-lo); rows_[i]=rows_[lo]*(1-t)+rows_[hi]*t
    # thin horizontal streaks (≤ 3 rows): bright pixels with dark pixels 4 rows above AND below → black
    up=np.zeros_like(V); dn=np.zeros_like(V); up[:,4:,:]=V[:,:-4,:]; dn[:,:-4,:]=V[:,4:,:]
    streak=(V>0.12)&(up<0.04)&(dn<0.04); nbad=int(streak.sum()); V[streak]=0
    print(seq,'streak pixels removed',nbad)
    v=(np.clip(V,0,1)*255).astype(np.uint8); fn=f'mri_{seq}.bin.gz'
    open(fn,'wb').write(gzip.compress(v.tobytes(),9)); np.save(f'mri_{seq}.npy',v); meta['seqs'][seq]=fn; print(seq,os.path.getsize(fn)/1e6,'MB')
json.dump(meta,open('mri_meta.json','w'))
