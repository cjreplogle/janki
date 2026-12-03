// Skull (cranial + facial bones, mandible, teeth, hyoid) for the X-ray whole-skeleton view.
// Same source frame as build_trunk.mjs (node world matrices applied). Run from a folder with ../za/skeletal.glb.
import {NodeIO, Document} from '@gltf-transform/core';
import {ALL_EXTENSIONS} from '@gltf-transform/extensions';
import {weld, simplify, quantize, dedup, prune} from '@gltf-transform/functions';
import {MeshoptSimplifier} from 'meshoptimizer';
import draco3d from 'draco3dgltf';
import fs from 'fs';
const io=new NodeIO().registerExtensions(ALL_EXTENSIONS).registerDependencies({'draco3d.decoder':await draco3d.createDecoderModule()});
const KEEP=/^(frontal bone|parietal bone|temporal bone|occipital bone|sphenoid bone|ethmoid bone|maxilla|mandible|zygomatic bone|nasal bone|lacrimal bone|palatine bone|vomer|inferior nasal concha bone|hyoid bone)|(incisor|canine|premolar|molar tooth)/i;
const out=new Document(); const buf=out.createBuffer(); const scene=out.createScene('Skull'); let n=0;
const doc=await io.read('../za/skeletal.glb');
for (const node of doc.getRoot().listNodes()){
  const mesh=node.getMesh(); if(!mesh) continue; const nm=node.getName().replace(/^\((.*)\)$/,'$1').trim();
  if(!KEEP.test(nm)) continue;
  const m=node.getWorldMatrix();
  for (const prim of mesh.listPrimitives()){
    const P=prim.getAttribute('POSITION').getArray(), np=new Float32Array(P.length);
    for(let i=0;i<P.length;i+=3){const x=P[i],y=P[i+1],z=P[i+2];
      np[i]=m[0]*x+m[4]*y+m[8]*z+m[12]; np[i+1]=m[1]*x+m[5]*y+m[9]*z+m[13]; np[i+2]=m[2]*x+m[6]*y+m[10]*z+m[14];}
    const p2=out.createPrimitive().setAttribute('POSITION',out.createAccessor().setType('VEC3').setArray(np).setBuffer(buf));
    const I=prim.getIndices(); if(I) p2.setIndices(out.createAccessor().setType('SCALAR').setArray(new Uint32Array(I.getArray())).setBuffer(buf));
    scene.addChild(out.createNode(nm).setExtras({n:nm,l:'bone'}).setMesh(out.createMesh(nm).addPrimitive(p2))); n++;
  }
}
await out.transform(weld(), simplify({simplifier:MeshoptSimplifier, ratio:0.5, error:0.0004}), dedup(), prune(), quantize());
await new NodeIO().registerExtensions(ALL_EXTENSIONS).write('skull.glb', out);
console.log(n, fs.statSync('skull.glb').size);
