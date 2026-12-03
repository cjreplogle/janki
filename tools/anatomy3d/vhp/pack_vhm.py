import sys, os, json, gzip, glob, re
import numpy as np
from PIL import Image
D=sys.argv[1]; O=os.path.join(D,'proto'); os.makedirs(O+'/cryo',exist_ok=True)
for f in glob.glob(O+'/cryo/*.jpg'): os.remove(f)
def num(f): return int(re.search(r'(\d{4})',os.path.basename(f)).group(1))
def union_box(files,thr):
    m=np.zeros((512,512),bool)
    for f in files[::5]: m|=np.array(Image.open(f))>thr
    m[440:]=False   # scanner table
    ys,xs=np.where(m); y0,y1,x0,x1=max(0,ys.min()-6),min(512,ys.max()+6),max(0,xs.min()-6),min(512,xs.max()+6)
    y0-=y0%2; x0-=x0%2; y1-=(y1-y0)%2; x1-=(x1-x0)%2
    return int(y0),int(y1),int(x0),int(x1)
def pack(files, lo, hi, name, zstep=1):
    files=sorted(files,key=num)[::zstep]; y0,y1,x0,x1=union_box(files,800); out=[]
    for f in files:
        a=np.array(Image.open(f)).astype(np.float32)[y0:y1,x0:x1]
        a=a.reshape((y1-y0)//2,2,(x1-x0)//2,2).mean((1,3))
        out.append(np.clip((a-lo)/(hi-lo)*255,0,255).astype(np.uint8))
    v=np.stack(out); open(os.path.join(O,name+'.bin.gz'),'wb').write(gzip.compress(v.tobytes(),9))
    # px: mm per stored pixel; origin: source-pixel (x0,y0) of the crop in the 512 frame (0.9375 mm)
    return dict(file=name+'.bin.gz',nz=v.shape[0],ny=v.shape[1],nx=v.shape[2],lo=lo,hi=hi,
                slices=[num(f) for f in files],px=0.9375*2,crop=[x0,y0])
meta={}
PXT={int(l.split()[0]):float(l.split()[1]) for l in open(os.path.join(D,'px.tsv')) if len(l.split())==2}
def pxsize(n):   # exact, from each slice's own NLM header
    return PXT.get(n, 0.9375)
G=1.6; NG=300   # common grid: 1.6 mm pixels, 480 mm field, centred on the scanner's centre
def pack_fresh(files, lo, hi):
    files=sorted(files,key=num); out=[]
    for f in files:
        im=Image.open(f); a=np.array(im).astype(np.float32); px=pxsize(num(f))
        sz=int(round(512*px/G)); r=np.array(Image.fromarray(a).resize((sz,sz),Image.BILINEAR))
        g=np.zeros((NG,NG),np.float32); o=(NG-sz)//2
        if o>=0: g[o:o+sz,o:o+sz]=r
        else: g=r[-o:-o+NG,-o:-o+NG]
        out.append(g)
    v=np.stack(out); m=(v>800).any(0); m[int(NG*0.86):]=False   # table
    ys,xs=np.where(m); y0,y1,x0,x1=max(0,ys.min()-4),min(NG,ys.max()+4),max(0,xs.min()-4),min(NG,xs.max()+4)
    v=np.clip((v[:,y0:y1,x0:x1]-lo)/(hi-lo)*255,0,255).astype(np.uint8)
    open(os.path.join(O,'fresh.bin.gz'),'wb').write(gzip.compress(v.tobytes(),9))
    return dict(file='fresh.bin.gz',nz=v.shape[0],ny=v.shape[1],nx=v.shape[2],lo=lo,hi=hi,slices=[num(f) for f in files],px=G,crop=[int(x0),int(y0)])
meta['fresh']=pack_fresh(glob.glob(D+'/fresh/*.png'),700,1700)
cr={}
for f in sorted(glob.glob(D+'/cryo/*.png'),key=num):
    im=Image.open(f).convert('RGB'); a=np.asarray(im).astype(int)
    t=(a[...,0]>a[...,2]+25)&(a[...,0]>60)   # tissue, not gel
    rows=t.sum(1)>20; ys0=np.where(rows)[0]
    if len(ys0):   # cut below the body at the first 40-row empty gap (ruler / slice label sit below it)
        y=int(np.median(ys0)); run=0
        while y<len(rows) and run<40: run=0 if rows[y] else run+1; y+=1
        t[y-40:]=False
    H,W=t.shape; b=t[:H//8*8,:W//8*8].reshape(H//8,8,W//8,8).mean((1,3))>0.5
    ys,xs=np.where(b)
    if len(ys)==0: continue
    y0,y1,x0,x1=ys.min()*8-24,ys.max()*8+32,xs.min()*8-24,xs.max()*8+32
    y0,x0=max(0,y0),max(0,x0); y1,x1=min(H,y1),min(W,x1)
    c=im.crop((x0,y0,x1,y1)).transpose(Image.FLIP_TOP_BOTTOM)
    c=c.resize((c.width//2,c.height//2),Image.LANCZOS); n=num(f)
    c.save(f'{O}/cryo/{n}.jpg',quality=78)
    cr[n]=[int(x0),int(H-y1),c.width,c.height]   # crop origin after the flip (source px), stored size
meta['cryo']=sorted(cr); meta['cryobox']=cr; meta['cryopx']=0.33*2
json.dump(meta,open(O+'/meta.json','w'))
print({k:(v['nz'],v['ny'],v['nx']) for k,v in meta.items() if k in('fresh','frozen')}, len(cr))
