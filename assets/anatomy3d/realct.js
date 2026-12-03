// Janki: NLM Visible Human CT slices (plain 16-bit PNGs, as NLM publishes them) → the packed CT volume the 3D
// cards read (_jk3d_vhm_fresh.bin.gz / _jk3d_vhf_fresh.bin.gz). Runs inside Anki's web view (no numpy there).
// Same maths as tools/anatomy3d/vhp/pack_vhm.py / pack_vhf.py: each slice is scaled to a common G-mm grid with
// Pillow's bilinear resize (reproduced exactly, float32), centred on the scanner, windowed 700–1700, cropped.
(function (G) {
  'use strict';
  const f32 = Math.fround;

  async function inflate(bytes) {
    const s = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate'));
    return new Uint8Array(await new Response(s).arrayBuffer());
  }

  // 8- or 16-bit greyscale PNG → Float32Array of raw sample values
  async function decodePNG(buf) {
    const b = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
    const dv = new DataView(b.buffer, b.byteOffset, b.byteLength);
    if (dv.getUint32(0) !== 0x89504e47) throw new Error('not a PNG');
    let p = 8, w = 0, h = 0, depth = 0, ctype = 0, inter = 0; const idat = [];
    while (p < b.length) {
      const len = dv.getUint32(p), type = String.fromCharCode(b[p + 4], b[p + 5], b[p + 6], b[p + 7]);
      const d = b.subarray(p + 8, p + 8 + len);
      if (type === 'IHDR') { w = dv.getUint32(p + 8); h = dv.getUint32(p + 12); depth = b[p + 16]; ctype = b[p + 17]; inter = b[p + 20]; }
      else if (type === 'IDAT') idat.push(d);
      else if (type === 'IEND') break;
      p += 12 + len;
    }
    if (ctype !== 0 || inter !== 0 || (depth !== 16 && depth !== 8)) throw new Error('unsupported PNG (need plain greyscale)');
    let n = 0; idat.forEach(c => { n += c.length; });
    const z = new Uint8Array(n); n = 0; idat.forEach(c => { z.set(c, n); n += c.length; });
    const raw = await inflate(z), bpp = depth / 8, stride = w * bpp;
    const cur = new Uint8Array(stride), prev = new Uint8Array(stride), out = new Float32Array(w * h);
    for (let y = 0; y < h; y++) {
      const ft = raw[y * (stride + 1)], row = raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1));
      for (let i = 0; i < stride; i++) {
        const a = i >= bpp ? cur[i - bpp] : 0, up = prev[i], c = i >= bpp ? prev[i - bpp] : 0, x = row[i];
        let v;
        if (ft === 0) v = x;
        else if (ft === 1) v = x + a;
        else if (ft === 2) v = x + up;
        else if (ft === 3) v = x + ((a + up) >> 1);
        else if (ft === 4) { const pp = a + up - c, pa = Math.abs(pp - a), pb = Math.abs(pp - up), pc = Math.abs(pp - c);
          v = x + (pa <= pb && pa <= pc ? a : pb <= pc ? up : c); }
        else throw new Error('bad PNG filter');
        cur[i] = v & 255;
      }
      for (let x = 0; x < w; x++) out[y * w + x] = depth === 16 ? (cur[2 * x] << 8) | cur[2 * x + 1] : cur[x];
      prev.set(cur);
    }
    return {w, h, px: out};
  }

  // Pillow precompute_coeffs (bilinear, support 1), double precision
  function coeffs(inSize, outSize) {
    const scale = inSize / outSize, fs = Math.max(scale, 1), support = fs, ss = 1 / fs, list = [];
    for (let xx = 0; xx < outSize; xx++) {
      const center = (xx + 0.5) * scale;
      let xmin = Math.trunc(center - support + 0.5); if (xmin < 0) xmin = 0;
      let xmax = Math.trunc(center + support + 0.5); if (xmax > inSize) xmax = inSize;
      xmax -= xmin;
      const k = new Float64Array(xmax); let ww = 0;
      for (let x = 0; x < xmax; x++) { let t = Math.abs((x + xmin - center + 0.5) * ss); t = t < 1 ? 1 - t : 0; k[x] = t; ww += t; }
      if (ww !== 0) for (let x = 0; x < xmax; x++) k[x] /= ww;
      list.push([xmin, k]);
    }
    return list;
  }

  // Pillow 'F' resize: horizontal pass, then vertical; float32 between passes
  function resize(img, w, h, ow, oh) {
    const cx = coeffs(w, ow), cy = coeffs(h, oh), tmp = new Float32Array(ow * h), out = new Float32Array(ow * oh);
    for (let y = 0; y < h; y++) for (let xx = 0; xx < ow; xx++) {
      const [x0, k] = cx[xx]; let s = 0; const base = y * w + x0;
      for (let i = 0; i < k.length; i++) s += img[base + i] * k[i];
      tmp[y * ow + xx] = s;
    }
    for (let yy = 0; yy < oh; yy++) { const [y0, k] = cy[yy];
      for (let x = 0; x < ow; x++) { let s = 0;
        for (let i = 0; i < k.length; i++) s += tmp[(y0 + i) * ow + x] * k[i];
        out[yy * ow + x] = s; } }
    return out;
  }

  function gzipSink() {
    const cs = new CompressionStream('gzip'), wr = cs.writable.getWriter(), parts = [];
    const drained = (async () => { const r = cs.readable.getReader();
      for (;;) { const {value, done} = await r.read(); if (done) break; parts.push(value); } })();
    return {
      write: async a => { await wr.ready; wr.write(a); },
      close: async () => { await wr.close(); await drained;
        let n = 0; parts.forEach(c => { n += c.length; });
        const o = new Uint8Array(n); n = 0; parts.forEach(c => { o.set(c, n); n += c.length; }); return o; }
    };
  }

  // cfg: {G, NG, lo, hi, crop:[x0,y0], nx, ny, half}
  function Builder(cfg) {
    const full = gzipSink(), half = cfg.half ? gzipSink() : null; let idx = 0;
    this.slice = async (pngBytes, px) => {
      const im = await decodePNG(pngBytes);
      const sz = Math.round(im.w * px / cfg.G), r = resize(im.px, im.w, im.h, sz, sz);
      const o = Math.floor((cfg.NG - sz) / 2), [x0, y0] = cfg.crop, nx = cfg.nx, ny = cfg.ny;
      const sl = new Uint8Array(nx * ny), lo = cfg.lo, span = cfg.hi - cfg.lo;
      for (let y = 0; y < ny; y++) { const ry = y + y0 - o;
        for (let x = 0; x < nx; x++) { const rx = x + x0 - o;
          const g = (ry >= 0 && ry < sz && rx >= 0 && rx < sz) ? r[ry * sz + rx] : 0;
          let t = f32(f32(f32(g - lo) / span) * 255);
          t = t < 0 ? 0 : t > 255 ? 255 : t;
          sl[y * nx + x] = t | 0; } }
      await full.write(sl);
      if (half && idx % 2 === 0) {   // phones: every other voxel (v[::2, ::2, ::2])
        const hx = Math.ceil(nx / 2), hy = Math.ceil(ny / 2), hs = new Uint8Array(hx * hy);
        for (let y = 0; y < hy; y++) for (let x = 0; x < hx; x++) hs[y * hx + x] = sl[2 * y * nx + 2 * x];
        await half.write(hs);
      }
      idx++;
    };
    this.finish = async () => ({full: await full.close(), half: half ? await half.close() : null});
  }

  G.JKRealCT = {decodePNG, resize, Builder};
})(typeof window !== 'undefined' ? window : globalThis);
