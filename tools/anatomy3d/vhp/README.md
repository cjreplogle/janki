# Visible Human image sets (Real CT / Cryosection / MRI)
Source: NLM Visible Human Project, PNG_format (data.lhncbc.nlm.nih.gov/public/Visible-Human/{Male,Female}-Images/PNG_format).
Credit on every view: "Courtesy of the U.S. National Library of Medicine" + "may not reflect the most current data".
Scripts expect the raw PNGs in ./ct, ./fresh, ./cryo, ./full (1 mm photo stack) and headers in ./hdrall; outputs go to
assets/anatomy3d/vhm (Low, male) and vhf (High, female).
- CT: pack_vhm.py / pack_vhf.py (per-slice pixel size from px.tsv — every header; the zoom flips series to series)
- Axial cryosections: cryo_fixed.py (one fixed window per set; degel.py removes the blue gel; bad block-cut frames
  1490/1980/2330 → nearest good slice)
- Coronal/sagittal cryo planes: cryo_planes.py → planes_clean.py; 3D colour volumes: cryovol.py (4 mm) / cryovol2.py N
- Cut-face photo↔volume mapping: facemap.json (→ "faceMap" in _jk3d_vhf.json)
- MRI (female): mri/ — inv.py, stitch.py (CT anchors), pair.py (MRI↔MRI overlap alignment), build_mri2.py, fill_t1.py,
  post.py (run twice). T2 neck/pelvis series are split across NLM suffixes '1'+'t'.
- TotalSegmentator input: make_nifti.py → vhf_ct.nii.gz (HU = stored − 1024, 1 mm, RAS)
- Low (male): pack_vhm.py (needs px.tsv from his normalCT headers), planes_clean_m.py, cryovol_m.py 4 cryovol_m;
  NLM's male photos 2424-2436 are blank (13 mm gap) → treated as bad slices and blended.
