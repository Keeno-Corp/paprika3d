// Ink outlines and movement on twos (from Jasbenben/cel-toon-3d's shading.js and animation reference).
// Outlines go round characters, houses and props, never round foliage or terrain (ghibli-threejs tried an ink line
// on trunks and canopies and judged it not worth it). Ink is a very dark, slightly coloured tone, not pure black:
// warm brown for storybook worlds.
import * as THREE from 'three';
import { mergeVertices } from 'three/addons/utils/BufferGeometryUtils.js';

export const INK = new THREE.Color(0x2a1d17);

// Outline shell for any mesh (skinned or not): back faces pushed out along the normals.
export function inkShellMaterial(thickness = .03, color = INK){
  const m = new THREE.MeshBasicMaterial({ color, side:THREE.BackSide, fog:true });
  m.userData.ink = { value:thickness };
  m.onBeforeCompile = sh => {
    sh.uniforms.uInk = m.userData.ink;
    sh.vertexShader = sh.vertexShader.replace('#include <common>', '#include <common>\nuniform float uInk;').replace(
      '#include <project_vertex>',
      `#ifdef USE_SKINNING
        transformed += normalize(objectNormal)*uInk;
      #else
        transformed += normalize(normal)*uInk;
      #endif
      #include <project_vertex>`);
  };
  return m;
}

// Adds an outline shell to every mesh under root. Widths that worked: characters about 2 % of their height
// (0.03 on a 1.4 m child), props 0.045, eyes and decals 0. paprika3d: the shell gets welded, averaged normals, so
// boxes and other split-normal shapes have no gaps at the corners.
export function addInk(root, thickness = .03, { skip = () => false } = {}){
  const meshes = [];
  root.traverse(o => o.isMesh && !o.userData.inkShell && !skip(o) && meshes.push(o));
  for (const mesh of meshes){
    const g = mesh.geometry.clone();
    for (const k of Object.keys(g.attributes)) if (k !== 'position' && !k.startsWith('skin')) g.deleteAttribute(k);
    const welded = mergeVertices(g); welded.computeVertexNormals(); g.dispose();
    const shell = mesh.isSkinnedMesh ? new THREE.SkinnedMesh(welded, inkShellMaterial(thickness)) : new THREE.Mesh(welded, inkShellMaterial(thickness));
    if (mesh.isSkinnedMesh) shell.bind(mesh.skeleton, mesh.bindMatrix);
    shell.userData.inkShell = true; shell.name = `${mesh.name || 'mesh'}-ink`;
    shell.castShadow = false; shell.frustumCulled = mesh.frustumCulled;
    mesh.add(shell);
  }
  return root;
}

export function setInk(root, visible){ root.traverse(o => { if (o.userData.inkShell) o.visible = visible; }); }

// On twos: limbs hold each pose for two frames (12 new poses a second) while position, facing, camera and physics
// stay smooth at the full frame rate. Run the pose function every frame; it returns early unless the 12 fps tick
// changed, and all pose maths uses the stepped time. `phase` de-syncs a crowd.
export const POSE_FPS = 12;
export function onTwos(actor, seconds, phase = 0){
  const tick = Math.floor(seconds*POSE_FPS + phase*.5);
  if (tick === actor.poseClock) return null;      // hold the current pose
  actor.poseClock = tick;
  return tick/POSE_FPS;                           // stepped time
}
// Imported clips: keep the AnimationMixer, feed it stepped time.
//   const t = onTwos(a, seconds); if (t !== null) mixer.setTime(t);
