# refine cryo→CT per photo level using internal anatomy: NCC of CT soft tissue vs inverted photo luminance (1 mm),
# search ±15 mm in-plane and ±6 mm in height around the body-outline fit
import numpy as np, json, gzip, sys
from PIL import Image
A=sys.argv[1]; m=json.load(open(A+'/_jk3d_vhf.json')); f=m['fresh']; sj=json.load(open(A+'/_jk3d_vhf_seg.json'))
ct=np.frombuffer(gzip.open(A+'/_jk3d_vhf_fresh.bin.gz').read(),np.uint8).reshape(f['nz'],f['ny'],f['nx']).astype(np.float32)
lo,hi=f['lo'],f['hi']; HU=lambda v: lo+v/255*(hi-lo)-1024
Q={r[0]:r for r in sj['reg']['cryo']}
def ctsoft(k): c=HU(ct[k]); return np.clip((c+150)/250,0,1), (c>-500)
res=[]
for n in m['cryo']:
    if n not in Q or not (1004<=n<=2725): continue
    _,dy,dx=Q[n][:3]
    p=np.asarray(Image.open(f"{A}/_jk3d_vhf_c{n}.jpg").convert('RGB')).astype(np.float32)
    lum=p.mean(-1)/255.; tis=((p[...,0]-p[...,2])>25)&(p[...,0]>60)
    s=0.66; W,H=int(p.shape[1]*s),int(p.shape[0]*s)
    L=np.asarray(Image.fromarray((lum*255).astype(np.uint8)).resize((W,H),Image.BILINEAR))/255.
    T=np.asarray(Image.fromarray((tis*255).astype(np.uint8)).resize((W,H),Image.BILINEAR))/255.>0.5
    oy,ox=int(round(2*dy)),int(round(2*dx))            # photo 1 mm → CT crop 1 mm
    best=None
    for dz in range(-6,7,2):
        k=n-1001+dz
        if not (0<=k<f['nz']): continue
        C,B=ctsoft(k)
        for ey in range(-15,16,1):
            for ex in range(-15,16,1):
                y0,x0=oy+ey,ox+ex
                ys,xs=max(0,y0),max(0,x0); ye,xe=min(C.shape[0],y0+H),min(C.shape[1],x0+W)
                if ye-ys<40 or xe-xs<40: continue
                c=C[ys:ye,xs:xe]; b=B[ys:ye,xs:xe]; l=1-L[ys-y0:ye-y0,xs-x0:xe-x0]; t=T[ys-y0:ye-y0,xs-x0:xe-x0]
                mk=b&t
                if mk.sum()<500: continue
                a1=c[mk]-c[mk].mean(); a2=l[mk]-l[mk].mean(); sc=float((a1*a2).sum()/np.sqrt((a1*a1).sum()*(a2*a2).sum()+1e-9))
                if best is None or sc>best[0]: best=(sc,ey,ex,dz)
    if best: res.append([n,dy+best[1]/2,dx+best[2]/2,best[3],round(best[0],3)]); 
    if n%100==0 and best: print(n,'shift mm (row,col)',best[1],best[2],'height',best[3],'ncc %.2f'%best[0],flush=True)
json.dump(res,open('reg_cryo_refined.json','w'))
