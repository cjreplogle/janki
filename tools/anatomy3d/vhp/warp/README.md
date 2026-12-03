# Model → Visible Human female CT fit ("warp") and MRI station fix (2026-11-23)

Purpose: highlight the card's *actual* structure in CT / MRI / cryosection (a landmark patch, a muscle), not a
whole TotalSegmentator label. The Z-Anatomy model is fitted onto her bones; the engine sends the card's target
through that fit into the 2 mm label grid (`buildCardMask` in engine.js).

Pipeline (scratch venv with numpy, scipy, pillow):
1. `node dumpmesh.mjs <glb> <out>_tri.json` for lowerlimb2 / upperlimb2 / trunk8 (needs @gltf-transform), then `densify.py`.
2. `fit.py` — labelled bones (femur, hip, humerus, scapula, clavicle, sacrum): symmetric similarity ICP + bounded affine.
3. `fit2.py` — unlabelled (leg, foot, forearm, hand) on thresholded CT bone (≥135 on the 8-bit CT), side of the midline only,
   claimed bone removed after each part; twist / hinge searches; scale held near the parent.
4. `fit3.py` — each part refined in 1–3 pieces along its axis → warp.json. `fit_trunk.py` adds vertebrae, sternum, good ribs.
5. `export.py` — writes `warp` (+ 60 model sample points per part) into `_jk3d_vhf_seg.json`.
Checks: `showall.py` (fitted bones over CT), typical residual 1.5–3 mm (hip wing ~5 mm: female pelvis vs male model).

MRI: the body MRI was stitched from stations with wrong heights. `mriwrite.py` shifted them
(rows ≥2150: +86 mm, 1715–2150: +14 mm, above 1715: −8 mm; landmarks: knee joint line, femoral heads, liver dome/kidneys),
written as `_jk3d_vhf_mri2_*.bin.gz` (renamed so phones don't keep the old cached files). `mriax.py` / `cryoax.py` = overlays.

## 2026-11-24 fixes (important)
- **Handedness:** model (x left, y up, z anterior) → CT (i left, j posterior, slice down) is a *mirror*. Fits are done on
  z-mirrored model points (fit.py flips M) so ICP finds a proper rotation; export.py folds the mirror back into R
  (R·diag(1,1,−1)) and mirrors c / ax / box. Before this every bone was fitted as its mirror image (front↔back swapped)
  while still hugging the surface — landmarks landed on the wrong face.
- Rotations are clamped near the anatomical position (30°; leg ≤20° from femur, foot ≤75°, forearm/hand ≤70°); no affine stage.
- Pieces may bend ≤15° but never twist about the bone axis, and keep the whole-bone fit where that matches better.
- Check orientation, not just surface distance: `showwarp.py` overlays; the export check prints each part's turn from anatomical.
Residuals now: long bones / girdle 1.3–2.5 mm, vertebrae ~1.3 mm (L1–L2 ~3.5), ribs 1.3–6 mm, forearm/hand 2–4 mm
(her forearms are partly outside the CT field).
