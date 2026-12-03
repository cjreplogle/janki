import numpy as np, json, os, sys
from PIL import Image, ImageFilter
v=np.load('planes_vhm_vol.npy'); Z=v.shape[0]
# seams: slices much darker than their neighbours (block cut faces) → average of the nearest good ones
b=np.array([v[i].mean() for i in range(Z)]); med=np.array([np.median(b[max(0,i-6):i+7]) for i in range(Z)])
bad=np.where((b < med*0.90) | (b < 1.0))[0]   # + blank slices (NLM has a 13 mm blank run at 2424-2436)
bad=np.unique(np.clip(np.concatenate([bad+d for d in (-2,-1,0,1,2)]),0,Z-1)); print('seam slices', len(bad), bad[:20])
good=np.setdiff1d(np.arange(Z), bad)
for i in bad:   # blend linearly from the last good slice above to the first good one below
    lo=good[good<i]; hi=good[good>i]
    if not len(lo): v[i]=v[hi[0]]; continue
    if not len(hi): v[i]=v[lo[-1]]; continue
    l,h=lo[-1],hi[0]; t=(i-l)/(h-l)
    v[i]=(v[l].astype(np.float32)*(1-t)+v[h].astype(np.float32)*t).astype(np.uint8)
json.dump([int(1001+i) for i in bad],open('planes_vhm/bad_slices.json','w'))
m=json.load(open('planes_vhm/planes.json'))
def clean(img):
    a=np.asarray(img).astype(int); lum=a.mean(-1)
    t=((lum>28)&~(a[...,2]>a[...,0]+8)&~(a[...,1]>a[...,0]+2)&((a[...,0]-a[...,2]>22)|(lum<70))).astype(np.uint8)*255   # body: not near-black, not bluish, not greenish (gel)
    mk=Image.fromarray(t).filter(ImageFilter.MaxFilter(15)).filter(ImageFilter.MaxFilter(15)).filter(ImageFilter.MinFilter(15)).filter(ImageFilter.MinFilter(15))   # close: fills dark organs / air
    core=mk.filter(ImageFilter.MinFilter(21)).filter(ImageFilter.MaxFilter(25))   # open: drops streaks / specks < ~2 cm
    k=np.minimum(np.asarray(mk),np.asarray(core)); k=np.asarray(Image.fromarray(k).filter(ImageFilter.GaussianBlur(1.5))).astype(np.float32)[...,None]/255
    g=np.clip((a[...,1]-a[...,0]-2)/12,0,1)[...,None]; out=a*k*(1-g); out[:10]=0   # above the head: the first slices are only the block face
    clean.area = float(((k[...,0] > 0.5) & (a[...,0]-a[...,2] > 40)).mean())
    return Image.fromarray(out.clip(0,255).astype(np.uint8))
import glob
for f in glob.glob('planes_vhm/_jk3d_vhm_cor*.jpg')+glob.glob('planes_vhm/_jk3d_vhm_sag*.jpg'): os.remove(f)
keep={'cor':[],'sag':[]}
for y in m['cor']:
    im=clean(Image.fromarray(v[:,y,:,:]))
    if clean.area > 0.03: im.save(f'planes_vhm/_jk3d_vhm_cor{y}.jpg',quality=80); keep['cor'].append(y)
for x in m['sag']:
    im=clean(Image.fromarray(v[:,:,x,:]))
    if clean.area > 0.03: im.save(f'planes_vhm/_jk3d_vhm_sag{x}.jpg',quality=80); keep['sag'].append(x)
m.update(keep); json.dump(m,open('planes_vhm/planes.json','w')); print('kept', len(keep['cor']), 'coronal', len(keep['sag']), 'sagittal')
c=Image.open(f"planes_vhm/_jk3d_vhm_cor{m['cor'][len(m['cor'])//2]}.jpg"); c.thumbnail((500,900)); c.save('planes_prev.png')
