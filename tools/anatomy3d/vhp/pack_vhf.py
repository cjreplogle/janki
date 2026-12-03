# Visible Human FEMALE → High set: 1 mm clinical CT on a common G-mm grid + cryosections every 10 mm
import sys, os, json, gzip, glob, re
import numpy as np
from PIL import Image
D=sys.argv[1]; G=float(sys.argv[2]) if len(sys.argv)>2 else 1.0
O=os.path.join(D,'proto'); os.makedirs(O+'/cryo',exist_ok=True)
for f in glob.glob(O+'/cryo/*.jpg'): os.remove(f)
def num(f): return int(re.search(r'(\d{4})',os.path.basename(f)).group(1))
PX={int(l.split()[0]):float(l.split()[1]) for l in open(os.path.join(D,'px.tsv')) if len(l.split())==2}
def pxsize(n):   # exact, from each slice's own NLM header (the zoom changes back and forth near 2107-2118)
    return PX.get(n, 0.9375)
NG=int(round(480/G)); lo,hi=700,1700
files=sorted(glob.glob(D+'/ct/*.png'),key=num); out=[]
SKIPCT=os.path.exists(O+'/vol.npy') and '--cryo' in sys.argv
for f in ([] if SKIPCT else files):
    a=np.array(Image.open(f)).astype(np.float32); px=pxsize(num(f))
    sz=int(round(512*px/G)); r=np.array(Image.fromarray(a).resize((sz,sz),Image.BILINEAR))
    g=np.zeros((NG,NG),np.float32); o=(NG-sz)//2
    if o>=0: g[o:o+sz,o:o+sz]=r
    else: g=r[-o:-o+NG,-o:-o+NG]
    out.append(np.clip((g-lo)/(hi-lo)*255,0,255).astype(np.uint8))
v=np.load(O+'/vol.npy') if SKIPCT else np.stack(out); del out
if not SKIPCT:
  m=(v>int((800-lo)/(hi-lo)*255)).any(0); m[int(NG*0.86):]=False
  ys,xs=np.where(m); y0,y1,x0,x1=max(0,ys.min()-4),min(NG,ys.max()+4),max(0,xs.min()-4),min(NG,xs.max()+4)
  v=np.ascontiguousarray(v[:,y0:y1,x0:x1])
  open(O+'/fresh.bin.gz','wb').write(gzip.compress(v.tobytes(),9))
  meta={'fresh':dict(file='fresh.bin.gz',nz=v.shape[0],ny=v.shape[1],nx=v.shape[2],lo=lo,hi=hi,slices=[num(f) for f in files],px=G,crop=[int(x0),int(y0)])}
  np.save(O+'/vol.npy',v)
else:
  meta={'fresh':dict(file='fresh.bin.gz',nz=v.shape[0],ny=v.shape[1],nx=v.shape[2],lo=lo,hi=hi,slices=[num(f) for f in files],px=G)}   # for measuring anchors (not shipped)
cr=[]
for f in sorted(glob.glob(D+'/cryo/*.png'),key=num):
    im=Image.open(f).convert('RGB'); a=np.asarray(im).astype(int)
    t=(a[...,0]>a[...,2]+25)&(a[...,0]>60)
    rows=t.sum(1)>20; ys0=np.where(rows)[0]
    if len(ys0):
        y=int(np.median(ys0)); run=0
        while y<len(rows) and run<40: run=0 if rows[y] else run+1; y+=1
        t[y-40:]=False
    H,W=t.shape; b=t[:H//8*8,:W//8*8].reshape(H//8,8,W//8,8).mean((1,3))>0.5
    yy,xx=np.where(b)
    if len(yy)==0: continue
    cy0,cy1,cx0,cx1=max(0,yy.min()*8-24),min(H,yy.max()*8+32),max(0,xx.min()*8-24),min(W,xx.max()*8+32)
    c=im.crop((cx0,cy0,cx1,cy1)).transpose(Image.FLIP_TOP_BOTTOM)
    c=c.resize((c.width//2,c.height//2),Image.LANCZOS); n=num(f)
    c.save(f'{O}/cryo/{n}.jpg',quality=78); cr.append(n)
meta['cryo']=cr
json.dump(meta,open(O+'/meta.json','w'))
print(v.shape, len(cr), os.path.getsize(O+'/fresh.bin.gz')/1e6,'MB')
