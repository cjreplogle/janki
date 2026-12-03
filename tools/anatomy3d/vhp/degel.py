import sys, numpy as np
from PIL import Image, ImageFilter
def degel(im):
    a=np.asarray(im.convert('RGB')).astype(np.float32); R,G,B=a[...,0],a[...,1],a[...,2]
    blue=np.clip((B-R-8)/28,0,1)                       # gel: clearly bluer than red
    dark=np.clip((60-(R+G+B)/3)/40,0,1)*np.clip((B-R+10)/20,0,1)   # dim bluish shadows in the gel
    cyan=np.clip((G-R-6)/24,0,1)                        # pale green / cyan gel edges (tissue is never greener than red)
    k=np.maximum(np.maximum(blue,dark),cyan)
    k=np.asarray(Image.fromarray((k*255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2))).astype(np.float32)/255
    out=a*(1-k[...,None])
    return Image.fromarray(out.clip(0,255).astype(np.uint8))
if __name__=='__main__':
    for src,dst in zip(sys.argv[1::2],sys.argv[2::2]): degel(Image.open(src)).save(dst,quality=80)
