# Visible Human female clinical CT → NIfTI (int16 HU, 1 x 1 x 1 mm, RAS affine) for TotalSegmentator
import struct, gzip, glob, re, numpy as np
from PIL import Image
PX={int(l.split()[0]):float(l.split()[1]) for l in open('px.tsv') if len(l.split())==2}
files=sorted(glob.glob('ct/cvf*f.png'), key=lambda f:int(re.search(r'(\d{4})',f).group(1)))
N=480; G=1.0; Z=len(files)
hdr=bytearray(352)
struct.pack_into('<i',hdr,0,348)
struct.pack_into('<8h',hdr,40,3,N,N,Z,1,1,1,1)          # dim
struct.pack_into('<h',hdr,70,4); struct.pack_into('<h',hdr,72,16)   # int16
struct.pack_into('<8f',hdr,76,1.0,G,G,1.0,0,0,0,0)     # pixdim (qfac 1)
struct.pack_into('<f',hdr,108,352.0)                    # vox_offset
struct.pack_into('<f',hdr,112,1.0); struct.pack_into('<f',hdr,116,0.0)   # scl
struct.pack_into('<h',hdr,252,0); struct.pack_into('<h',hdr,254,2)       # qform 0, sform aligned
# voxel (i: col → patient left, j: row → posterior, k: slice → inferior) → RAS mm
struct.pack_into('<4f',hdr,280,-G,0,0, (N-1)/2*G)
struct.pack_into('<4f',hdr,296,0,-G,0, (N-1)/2*G)
struct.pack_into('<4f',hdr,312,0,0,-1.0, 0.0)
hdr[344:348]=b'n+1\0'
with gzip.open('../handoff/vhf_ct.nii.gz','wb',compresslevel=6) as out:
    out.write(bytes(hdr))
    for f in files:
        n=int(re.search(r'(\d{4})',f).group(1)); a=np.array(Image.open(f)).astype(np.float32)
        sz=int(round(512*PX.get(n,0.9375)/G)); r=np.array(Image.fromarray(a).resize((sz,sz),Image.BILINEAR))
        g=np.full((N,N),0,np.float32); o=(N-sz)//2
        if o>=0: g[o:o+sz,o:o+sz]=r
        else: g=r[-o:-o+N,-o:-o+N]
        hu=np.clip(g-1024,-1024,3071).astype('<i2')       # stored values ≈ HU + 1024 (air ≈ 20, fat ≈ 915, muscle ≈ 1060)
        out.write(hu.T.copy(order='C').tobytes(order='F') if False else hu.tobytes(order='C'))
print('slices',Z)
