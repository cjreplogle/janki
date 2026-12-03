// world-space vertices of every mesh (metres, as the engine places them), subsampled → JSON
import {NodeIO} from '@gltf-transform/core';
import {KHRMeshQuantization} from '@gltf-transform/extensions';
import fs from 'fs';
const [,, inp, out, step = '1'] = process.argv;
const io = new NodeIO().registerExtensions([KHRMeshQuantization]);
const doc = await io.read(inp);
const res = {};
for (const node of doc.getRoot().listNodes()) {
  const mesh = node.getMesh(); if (!mesh) continue;
  const M = node.getWorldMatrix(), name = mesh.getName() || node.getName();
  const E = res[name] || (res[name] = {v: [], f: []});
  for (const prim of mesh.listPrimitives()) {
    const pos = prim.getAttribute('POSITION'); const n = pos.getCount(), v = [0, 0, 0], base = E.v.length / 3;
    for (let i = 0; i < n; i++) { pos.getElement(i, v);
      const x = M[0]*v[0]+M[4]*v[1]+M[8]*v[2]+M[12], y = M[1]*v[0]+M[5]*v[1]+M[9]*v[2]+M[13], z = M[2]*v[0]+M[6]*v[1]+M[10]*v[2]+M[14];
      E.v.push(+x.toFixed(5), +y.toFixed(5), +z.toFixed(5)); }
    const ix = prim.getIndices(); if (ix) { const a = ix.getArray(); for (let i = 0; i < a.length; i++) E.f.push(a[i] + base); }
  }
}
fs.writeFileSync(out, JSON.stringify(res));
console.log(inp.split('/').pop(), Object.keys(res).length, 'meshes');
