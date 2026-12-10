// Procedural modular multi-story building generator ported from BuildingGeneratorThreeJS
// by mohamedachrefelouafi (achrefelouafi/BuildingGeneratorThreeJS, MIT).
// Ports the deterministic per-cell facade/roof placement engine and InstancedMesh + mirrored-geometry
// batching into zero-install Three.js procedural geometry and canvas PBR textures.

import * as THREE from 'three';
import { GLTFExporter } from 'three/addons/exporters/GLTFExporter.js';

export const BAY_W = 2.8;
export const FLOOR_H = 3.1;
export const GROUND_H = 3.8;

// ---------------------------------------------------------------------------
// Deterministic Blender-style hash RNG (ported from upstream src/rng.ts)
// ---------------------------------------------------------------------------

function hashU32(a, b) {
  let h = Math.imul(a | 0, 0x9e3779b1) ^ Math.imul((b | 0) + 0x165667b1, 0x85ebca77);
  h = Math.imul(h ^ (h >>> 16), 0x7feb352d);
  h = Math.imul(h ^ (h >>> 15), 0x846ca68b);
  h = h ^ (h >>> 16);
  return h >>> 0;
}

export function hash01(id, seed) {
  return hashU32(id, seed) / 4294967296;
}

export function hash01x(id, seed, extra) {
  return hashU32(hashU32(id, extra), seed) / 4294967296;
}

export function randBool(p, id, seed) {
  return hash01(id, seed) < p;
}

export function randInt(min, max, id, seed) {
  const v = min + Math.floor(hash01(id, seed) * (max - min + 1));
  return Math.min(v, max);
}

export function randFloat(min, max, id, seed) {
  return min + hash01(id, seed) * (max - min);
}

export function randVecComponent(min, max, id, seed, axis) {
  return min + hash01x(id, seed, 100 + axis) * (max - min);
}

function separate(arr, pred) {
  const sel = [];
  const inv = [];
  for (let i = 0; i < arr.length; i++) {
    (pred(arr[i], i) ? sel : inv).push(arr[i]);
  }
  return [sel, inv];
}

// ---------------------------------------------------------------------------
// Parameters and architectural styles
// ---------------------------------------------------------------------------

export const BUILDING_STYLES = {
  hongkong: {
    label: 'Hong Kong Tenement',
    wallPattern: 'concrete',
    wallBase: '#c8bfb0',
    wallAlt: '#b0a798',
    trimColor: '#8d867a',
    groundColor: '#767a7d',
    frameSteel: '#3a4a4e',
    frameWood: '#6d4b34',
    awningA: '#c94c38',
    awningB: '#f1e7d3',
    signPalette: ['#ff4f5e', '#38d8c8', '#ffbe3d', '#5aa4ff'],
    acUnit: 0.72,
    roofProbability: 0.45,
    balconyProbability: 0.38,
    storeSign: 0.78,
    closedOpenStore: 0.65,
    roofOnStore: 0.65,
    objectOnRoof: 0.35,
  },
  brownstone: {
    label: 'Red Brick Brownstone',
    wallPattern: 'brick',
    wallBase: '#9c523c',
    wallAlt: '#82402d',
    trimColor: '#c9b79c',
    groundColor: '#8c7d6b',
    frameSteel: '#2f3538',
    frameWood: '#4d3324',
    awningA: '#2d5a42',
    awningB: '#ebe2cc',
    signPalette: ['#e6a84c', '#d85b42', '#529b7a', '#d4c39a'],
    acUnit: 0.28,
    roofProbability: 0.22,
    balconyProbability: 0.55,
    storeSign: 0.52,
    closedOpenStore: 0.75,
    roofOnStore: 0.72,
    objectOnRoof: 0.26,
  },
  parisian: {
    label: 'Limestone Boulevard',
    wallPattern: 'ashlar',
    wallBase: '#dfd6c2',
    wallAlt: '#cfc5af',
    trimColor: '#ebe4d4',
    groundColor: '#b9b09f',
    frameSteel: '#2d3740',
    frameWood: '#524438',
    awningA: '#2c4870',
    awningB: '#f3eee2',
    signPalette: ['#d9a648', '#4674a6', '#b84b4b', '#4d8a6f'],
    acUnit: 0.1,
    roofProbability: 0.16,
    balconyProbability: 0.82,
    storeSign: 0.48,
    closedOpenStore: 0.82,
    roofOnStore: 0.76,
    objectOnRoof: 0.18,
  },
  industrial: {
    label: 'Warehouse Loft',
    wallPattern: 'loft',
    wallBase: '#7a4b3e',
    wallAlt: '#614138',
    trimColor: '#696d70',
    groundColor: '#54585c',
    frameSteel: '#292e33',
    frameWood: '#473c35',
    awningA: '#3d4c59',
    awningB: '#cfd4d8',
    signPalette: ['#f29938', '#45b5c4', '#e05348', '#90c756'],
    acUnit: 0.48,
    roofProbability: 0.15,
    balconyProbability: 0.22,
    storeSign: 0.58,
    closedOpenStore: 0.52,
    roofOnStore: 0.48,
    objectOnRoof: 0.42,
  },
};

export const STYLE_NAMES = Object.keys(BUILDING_STYLES);

export function defaultParams(overrides = {}) {
  const styleKey = overrides.style && BUILDING_STYLES[overrides.style] ? overrides.style : 'hongkong';
  const st = BUILDING_STYLES[styleKey];
  return {
    style: styleKey,
    floor: 5,
    length: 5,
    width: 3,
    acUnit: st.acUnit,
    roofProbability: st.roofProbability,
    balconyProbability: st.balconyProbability,
    windowType: 0.65,
    windowOpenAmount: 0.35,
    closedOpenStore: st.closedOpenStore,
    roofOnStore: st.roofOnStore,
    objectOnGround: 0.65,
    storeSign: st.storeSign,
    objectOnRoof: st.objectOnRoof,
    randomise: 101,
    ...overrides,
  };
}

// ---------------------------------------------------------------------------
// Procedural canvas textures (zero external files)
// ---------------------------------------------------------------------------

const styleMatCache = new Map();

function makeCanvas(w, h) {
  const c = document.createElement('canvas');
  c.width = w;
  c.height = h;
  return c;
}

function wrapTex(canvas, srgb = true, rx = 1, ry = 1) {
  const t = new THREE.CanvasTexture(canvas);
  t.colorSpace = srgb ? THREE.SRGBColorSpace : THREE.NoColorSpace;
  t.wrapS = THREE.RepeatWrapping;
  t.wrapT = THREE.RepeatWrapping;
  t.repeat.set(rx, ry);
  t.needsUpdate = true;
  return t;
}

function makeFacadeTextures(style) {
  const size = 256;
  const colC = makeCanvas(size, size);
  const bumpC = makeCanvas(size, size);
  const cg = colC.getContext('2d');
  const bg = bumpC.getContext('2d');

  cg.fillStyle = style.wallBase;
  cg.fillRect(0, 0, size, size);
  bg.fillStyle = '#909090';
  bg.fillRect(0, 0, size, size);

  if (style.wallPattern === 'brick' || style.wallPattern === 'loft') {
    const rows = style.wallPattern === 'loft' ? 14 : 16;
    const cols = 8;
    const rh = size / rows;
    const cw = size / cols;
    // Mortar lines
    cg.fillStyle = style.wallPattern === 'loft' ? '#4a4846' : '#c6bcae';
    cg.fillRect(0, 0, size, size);
    bg.fillStyle = '#383838';
    bg.fillRect(0, 0, size, size);

    const baseCol = new THREE.Color(style.wallBase);
    const altCol = new THREE.Color(style.wallAlt);
    const tmp = new THREE.Color();

    for (let r = 0; r < rows; r++) {
      const off = (r % 2) * (cw * 0.5);
      for (let c = -1; c <= cols; c++) {
        const h = hash01(r * 31 + c, 17);
        tmp.copy(baseCol).lerp(altCol, h * 0.85);
        const shade = 0.88 + hash01(r * 53 + c, 91) * 0.24;
        tmp.multiplyScalar(shade);
        cg.fillStyle = `#${tmp.getHexString()}`;
        cg.fillRect(c * cw + off + 1.4, r * rh + 1.4, cw - 2.8, rh - 2.8);
        const bv = Math.floor(155 + h * 70);
        bg.fillStyle = `rgb(${bv},${bv},${bv})`;
        bg.fillRect(c * cw + off + 1.4, r * rh + 1.4, cw - 2.8, rh - 2.8);
      }
    }
  } else if (style.wallPattern === 'ashlar') {
    const rows = 8;
    const cols = 4;
    const rh = size / rows;
    const cw = size / cols;
    const baseCol = new THREE.Color(style.wallBase);
    const altCol = new THREE.Color(style.wallAlt);
    const tmp = new THREE.Color();
    for (let r = 0; r < rows; r++) {
      const off = (r % 2) * (cw * 0.5);
      for (let c = -1; c <= cols; c++) {
        const h = hash01(r * 19 + c, 7);
        tmp.copy(baseCol).lerp(altCol, h * 0.55);
        cg.fillStyle = `#${tmp.getHexString()}`;
        cg.fillRect(c * cw + off + 1, r * rh + 1, cw - 2, rh - 2);
        bg.fillStyle = '#c8c8c8';
        bg.fillRect(c * cw + off + 1, r * rh + 1, cw - 2, rh - 2);
      }
    }
    cg.strokeStyle = 'rgba(110,102,88,0.35)';
    bg.strokeStyle = '#404040';
    cg.lineWidth = 1.6;
    bg.lineWidth = 2;
    for (let r = 0; r <= rows; r++) {
      cg.beginPath(); cg.moveTo(0, r * rh); cg.lineTo(size, r * rh); cg.stroke();
      bg.beginPath(); bg.moveTo(0, r * rh); bg.lineTo(size, r * rh); bg.stroke();
    }
  } else {
    // Weathered concrete / tiled stucco panels with subtle vertical rain streaks
    for (let i = 0; i < 64; i++) {
      const x = hash01(i, 3) * size;
      const y = hash01(i, 5) * size;
      const w = 18 + hash01(i, 9) * 48;
      const h = 18 + hash01(i, 11) * 48;
      cg.fillStyle = i % 2 === 0 ? 'rgba(255,250,240,0.08)' : 'rgba(62,56,48,0.09)';
      cg.fillRect(x, y, w, h);
    }
    // Concrete panel joints
    cg.strokeStyle = 'rgba(72,68,62,0.22)';
    bg.strokeStyle = '#555555';
    for (let y = 0; y < size; y += 64) {
      cg.beginPath(); cg.moveTo(0, y); cg.lineTo(size, y); cg.stroke();
      bg.beginPath(); bg.moveTo(0, y); bg.lineTo(size, y); bg.stroke();
    }
    // Rain drip streaks
    for (let i = 0; i < 52; i++) {
      const x = hash01(i, 21) * size;
      const y = hash01(i, 23) * size;
      const len = 18 + hash01(i, 29) * 65;
      cg.fillStyle = 'rgba(55,52,46,0.12)';
      cg.fillRect(x, y, 2.2, len);
    }
  }

  // Fine plaster/stone grain
  for (let i = 0; i < 650; i++) {
    const x = hash01(i, 131) * size;
    const y = hash01(i, 137) * size;
    const bright = i % 2 === 0;
    cg.fillStyle = bright ? 'rgba(255,255,255,0.06)' : 'rgba(0,0,0,0.07)';
    cg.fillRect(x, y, 2, 2);
    bg.fillStyle = bright ? 'rgba(220,220,220,0.15)' : 'rgba(40,40,40,0.15)';
    bg.fillRect(x, y, 2, 2);
  }

  return {
    map: wrapTex(colC, true, 1, 1),
    bumpMap: wrapTex(bumpC, false, 1, 1),
  };
}

function makeShutterTexture() {
  const c = makeCanvas(128, 128);
  const g = c.getContext('2d');
  g.fillStyle = '#6c7379';
  g.fillRect(0, 0, 128, 128);
  for (let y = 0; y < 128; y += 8) {
    g.fillStyle = '#8b939a';
    g.fillRect(0, y, 128, 3);
    g.fillStyle = '#474d52';
    g.fillRect(0, y + 5, 128, 3);
  }
  g.fillStyle = 'rgba(35,38,40,0.22)';
  g.fillRect(0, 108, 128, 20);
  return wrapTex(c, true, 1, 1);
}

function makeAwningTexture(colA, colB) {
  const c = makeCanvas(128, 128);
  const g = c.getContext('2d');
  const stripes = 8;
  const sw = 128 / stripes;
  for (let i = 0; i < stripes; i++) {
    g.fillStyle = i % 2 === 0 ? colA : colB;
    g.fillRect(i * sw, 0, sw + 0.5, 128);
  }
  const grad = g.createLinearGradient(0, 0, 0, 128);
  grad.addColorStop(0, 'rgba(0,0,0,0.14)');
  grad.addColorStop(0.7, 'rgba(0,0,0,0)');
  grad.addColorStop(1, 'rgba(0,0,0,0.25)');
  g.fillStyle = grad;
  g.fillRect(0, 0, 128, 128);
  return wrapTex(c, true, 1, 1);
}

function makeInteriorTexture(warm = true) {
  const c = makeCanvas(128, 128);
  const g = c.getContext('2d');
  const grad = g.createLinearGradient(0, 0, 0, 128);
  if (warm) {
    grad.addColorStop(0, '#ffd89a');
    grad.addColorStop(0.55, '#d69c5c');
    grad.addColorStop(1, '#5d422d');
  } else {
    grad.addColorStop(0, '#6e808f');
    grad.addColorStop(0.6, '#394652');
    grad.addColorStop(1, '#20262e');
  }
  g.fillStyle = grad;
  g.fillRect(0, 0, 128, 128);
  // Curtain folds at edges
  g.fillStyle = warm ? 'rgba(245,232,210,0.34)' : 'rgba(180,192,204,0.22)';
  g.fillRect(0, 0, 22, 128);
  g.fillRect(106, 0, 22, 128);
  // Subtle interior shelf / ceiling light band
  g.fillStyle = warm ? 'rgba(255,248,220,0.55)' : 'rgba(160,185,205,0.25)';
  g.fillRect(28, 14, 72, 10);
  return wrapTex(c, true, 1, 1);
}

function makeSignTexture(bgHex) {
  const c = makeCanvas(128, 256);
  const g = c.getContext('2d');
  g.fillStyle = '#182028';
  g.fillRect(0, 0, 128, 256);
  g.fillStyle = bgHex;
  g.fillRect(8, 8, 112, 240);
  g.strokeStyle = '#fff9eb';
  g.lineWidth = 4;
  g.strokeRect(14, 14, 100, 228);

  // Stylized graphic sign glyphs (bars, rings, blocks - crisp at any distance)
  g.fillStyle = '#fff9eb';
  g.beginPath();
  g.arc(64, 58, 22, 0, Math.PI * 2);
  g.fill();
  g.fillStyle = bgHex;
  g.beginPath();
  g.arc(64, 58, 11, 0, Math.PI * 2);
  g.fill();

  g.fillStyle = '#fff9eb';
  for (let i = 0; i < 4; i++) {
    const y = 104 + i * 32;
    g.fillRect(28, y, 72, 12);
    g.fillRect(42, y + 15, 44, 6);
  }
  return wrapTex(c, true, 1, 1);
}

function createStyleMaterials(styleKey) {
  if (styleMatCache.has(styleKey)) return styleMatCache.get(styleKey);
  const st = BUILDING_STYLES[styleKey] || BUILDING_STYLES.hongkong;
  const facadeTex = makeFacadeTextures(st);
  const warmInteriorTex = makeInteriorTexture(true);
  const coolInteriorTex = makeInteriorTexture(false);

  const mats = {
    wall: new THREE.MeshStandardMaterial({
      name: `${styleKey}_wall`,
      map: facadeTex.map,
      bumpMap: facadeTex.bumpMap,
      bumpScale: 0.04,
      roughness: 0.86,
      metalness: 0.04,
    }),
    trim: new THREE.MeshStandardMaterial({
      name: `${styleKey}_trim`,
      color: new THREE.Color(st.trimColor),
      roughness: 0.78,
      metalness: 0.08,
    }),
    ground: new THREE.MeshStandardMaterial({
      name: `${styleKey}_ground`,
      color: new THREE.Color(st.groundColor),
      bumpMap: facadeTex.bumpMap,
      bumpScale: 0.025,
      roughness: 0.82,
      metalness: 0.06,
    }),
    steel: new THREE.MeshStandardMaterial({
      name: `${styleKey}_steel`,
      color: new THREE.Color(st.frameSteel),
      roughness: 0.44,
      metalness: 0.65,
    }),
    wood: new THREE.MeshStandardMaterial({
      name: `${styleKey}_wood`,
      color: new THREE.Color(st.frameWood),
      roughness: 0.72,
      metalness: 0.05,
    }),
    iron: new THREE.MeshStandardMaterial({
      name: `${styleKey}_iron`,
      color: 0x262b30,
      roughness: 0.48,
      metalness: 0.72,
    }),
    glass: new THREE.MeshPhysicalMaterial({
      name: `${styleKey}_glass`,
      color: 0x9ec0d1,
      roughness: 0.08,
      metalness: 0.12,
      transparent: true,
      opacity: 0.36,
      depthWrite: false,
    }),
    interiorWarm: new THREE.MeshStandardMaterial({
      name: `${styleKey}_interior_warm`,
      map: warmInteriorTex,
      emissiveMap: warmInteriorTex,
      emissive: new THREE.Color(0xffc982),
      emissiveIntensity: 0.45,
      roughness: 0.9,
    }),
    interiorCool: new THREE.MeshStandardMaterial({
      name: `${styleKey}_interior_cool`,
      map: coolInteriorTex,
      roughness: 0.85,
    }),
    awning: new THREE.MeshStandardMaterial({
      name: `${styleKey}_awning`,
      map: makeAwningTexture(st.awningA, st.awningB),
      roughness: 0.82,
      metalness: 0.02,
      side: THREE.DoubleSide,
    }),
    shutter: new THREE.MeshStandardMaterial({
      name: `${styleKey}_shutter`,
      map: makeShutterTexture(),
      roughness: 0.56,
      metalness: 0.48,
    }),
    acBody: new THREE.MeshStandardMaterial({
      name: `${styleKey}_ac`,
      color: 0xd6d2c6,
      roughness: 0.64,
      metalness: 0.25,
    }),
    darkMetal: new THREE.MeshStandardMaterial({
      name: `${styleKey}_dark_metal`,
      color: 0x2a2f33,
      roughness: 0.55,
      metalness: 0.58,
    }),
    roofSlab: new THREE.MeshStandardMaterial({
      name: `${styleKey}_roof`,
      color: 0x626568,
      bumpMap: facadeTex.bumpMap,
      bumpScale: 0.03,
      roughness: 0.92,
      metalness: 0.04,
    }),
    tankWood: new THREE.MeshStandardMaterial({
      name: `${styleKey}_tank_wood`,
      color: 0x7c5a3e,
      roughness: 0.84,
      metalness: 0.05,
    }),
    foliage: new THREE.MeshStandardMaterial({
      name: `${styleKey}_foliage`,
      color: 0x4b7a3d,
      roughness: 0.85,
    }),
    signs: st.signPalette.map((hex, idx) => {
      const tex = makeSignTexture(hex);
      return new THREE.MeshStandardMaterial({
        name: `${styleKey}_sign_${idx}`,
        map: tex,
        emissiveMap: tex,
        emissive: new THREE.Color(hex),
        emissiveIntensity: 0.32,
        roughness: 0.42,
        metalness: 0.12,
      });
    }),
  };

  styleMatCache.set(styleKey, mats);
  return mats;
}

// ---------------------------------------------------------------------------
// Procedural modular kit + InstancedMesh batcher (ported from upstream kit.ts)
// ---------------------------------------------------------------------------

const MIRROR_X = new THREE.Matrix4().makeScale(-1, 1, 1);

function boxPart(w, h, d, x, y, z, mat) {
  const geo = new THREE.BoxGeometry(w, h, d);
  geo.translate(x, y, z);
  return { geometry: geo, material: mat };
}

function cylPart(rt, rb, h, segs, x, y, z, mat, rotX = 0, rotZ = 0) {
  const geo = new THREE.CylinderGeometry(rt, rb, h, segs);
  if (rotX) geo.rotateX(rotX);
  if (rotZ) geo.rotateZ(rotZ);
  geo.translate(x, y, z);
  return { geometry: geo, material: mat };
}

export class ProceduralKit {
  constructor(styleKey = 'hongkong') {
    this.styleKey = styleKey;
    this.materials = createStyleMaterials(styleKey);
    this.parts = new Map();
    this.mirrorCache = new Map();
    this.#buildParts();
  }

  #register(key, meshes) {
    this.parts.set(key, meshes);
  }

  #buildParts() {
    const m = this.materials;
    const W = BAY_W;
    const H = FLOOR_H;
    const GH = GROUND_H;

    // 1. Upper-floor recessed window wall bay (3 variants for subtle sill/mullion variety)
    for (let v = 0; v < 3; v++) {
      const winW = v === 2 ? 1.75 : 1.56;
      const winH = v === 1 ? 1.85 : 1.65;
      const sillY = 0.72;
      const topY = sillY + winH;
      const sideW = (W - winW) * 0.5;
      const topH = H - topY;
      const depth = 0.28;

      const list = [
        // Lower spandrel wall
        boxPart(W, sillY, depth, 0, sillY * 0.5, -depth * 0.5, m.wall),
        // Upper lintel wall
        boxPart(W, topH, depth, 0, topY + topH * 0.5, -depth * 0.5, m.wall),
        // Left & right piers
        boxPart(sideW, winH, depth, -(winW + sideW) * 0.5, sillY + winH * 0.5, -depth * 0.5, m.wall),
        boxPart(sideW, winH, depth, (winW + sideW) * 0.5, sillY + winH * 0.5, -depth * 0.5, m.wall),
        // Stone sill & cornice band
        boxPart(winW + 0.24, 0.11, 0.22, 0, sillY - 0.04, 0.05, m.trim),
        boxPart(winW + 0.2, 0.12, 0.16, 0, topY + 0.06, 0.03, m.trim),
        // Recessed interior room backing + reflective glass pane
        boxPart(winW - 0.04, winH - 0.04, 0.05, 0, sillY + winH * 0.5, -0.24, v === 0 ? m.interiorWarm : m.interiorCool),
        boxPart(winW - 0.06, winH - 0.06, 0.02, 0, sillY + winH * 0.5, -0.13, m.glass),
      ];
      if (v === 1) {
        // Horizontal belt course stringer
        list.push(boxPart(W, 0.12, 0.12, 0, H - 0.06, 0.04, m.trim));
      }
      this.#register(`wall_${v}`, list);
    }

    // 2. Solid wall panel (used on Side B solid column and service bays)
    this.#register('solid_wall', [
      boxPart(W, H, 0.28, 0, H * 0.5, -0.14, m.wall),
      boxPart(W, 0.12, 0.08, 0, H - 0.06, 0.02, m.trim),
    ]);

    // 3. Window frames (steel vs wood)
    for (const [key, mat] of [['frame_steel', m.steel], ['frame_wood', m.wood]]) {
      const winW = 1.56;
      const winH = 1.65;
      const sy = 0.72;
      const z = -0.11;
      const t = 0.065;
      this.#register(key, [
        boxPart(winW, t, 0.12, 0, sy + t * 0.5, z, mat),
        boxPart(winW, t, 0.12, 0, sy + winH - t * 0.5, z, mat),
        boxPart(t, winH, 0.12, -winW * 0.5 + t * 0.5, sy + winH * 0.5, z, mat),
        boxPart(t, winH, 0.12, winW * 0.5 - t * 0.5, sy + winH * 0.5, z, mat),
        // Central mullion and transom bar
        boxPart(0.05, winH, 0.09, 0, sy + winH * 0.5, z, mat),
        boxPart(winW, 0.05, 0.09, 0, sy + winH * 0.66, z, mat),
      ]);
    }

    // 4. Hinged casement sash (placed around hinge so Y-rotation opens outward)
    for (const [key, mat] of [['pane_steel', m.steel], ['pane_wood', m.wood]]) {
      const pw = 0.72;
      const ph = 1.06;
      this.#register(key, [
        boxPart(pw, 0.045, 0.04, pw * 0.5, 0.02, 0, mat),
        boxPart(pw, 0.045, 0.04, pw * 0.5, ph - 0.02, 0, mat),
        boxPart(0.045, ph, 0.04, 0.02, ph * 0.5, 0, mat),
        boxPart(0.045, ph, 0.04, pw - 0.02, ph * 0.5, 0, mat),
        boxPart(pw - 0.08, ph - 0.08, 0.015, pw * 0.5, ph * 0.5, 0, m.glass),
      ]);
    }

    // 5. Iron balcony with floor slab and pickets
    const balc = [
      boxPart(2.2, 0.14, 0.72, 0, 0.07, 0.36, m.trim),
      // Top rail & side rails
      boxPart(2.2, 0.05, 0.05, 0, 1.02, 0.68, m.iron),
      boxPart(0.05, 0.05, 0.7, -1.08, 1.02, 0.35, m.iron),
      boxPart(0.05, 0.05, 0.7, 1.08, 1.02, 0.35, m.iron),
      // Bottom rail
      boxPart(2.2, 0.04, 0.04, 0, 0.22, 0.68, m.iron),
    ];
    for (let i = -5; i <= 5; i++) {
      balc.push(boxPart(0.032, 0.88, 0.032, i * 0.21, 0.58, 0.68, m.iron));
    }
    this.#register('balcony', balc);

    // 6. Window awning (sloped striped fabric canopy)
    const awningGeo = new THREE.BoxGeometry(1.9, 0.06, 0.86);
    awningGeo.rotateX(0.38);
    awningGeo.translate(0, 2.52, 0.38);
    this.#register('window_awning', [
      { geometry: awningGeo, material: m.awning },
      boxPart(1.9, 0.14, 0.04, 0, 2.33, 0.78, m.awning),
      boxPart(0.04, 0.04, 0.78, -0.88, 2.38, 0.38, m.iron),
      boxPart(0.04, 0.04, 0.78, 0.88, 2.38, 0.38, m.iron),
    ]);

    // 7. Outdoor AC unit with mounting brackets and dark fan grille
    this.#register('ac_unit', [
      boxPart(0.78, 0.52, 0.36, 0, 0.26, 0.22, m.acBody),
      cylPart(0.18, 0.18, 0.04, 14, -0.12, 0.26, 0.4, m.darkMetal, Math.PI / 2),
      boxPart(0.24, 0.32, 0.03, 0.22, 0.26, 0.4, m.darkMetal),
      boxPart(0.05, 0.05, 0.42, -0.28, -0.02, 0.2, m.iron),
      boxPart(0.05, 0.05, 0.42, 0.28, -0.02, 0.2, m.iron),
      boxPart(0.05, 0.28, 0.05, -0.28, -0.14, 0.03, m.iron),
      boxPart(0.05, 0.28, 0.05, 0.28, -0.14, 0.03, m.iron),
    ]);

    // 8. Ground floor open storefront bay (warm lit window + inset door + transom)
    this.#register('store_open', [
      boxPart(0.32, GH, 0.32, -W * 0.5 + 0.16, GH * 0.5, -0.16, m.ground),
      boxPart(0.32, GH, 0.32, W * 0.5 - 0.16, GH * 0.5, -0.16, m.ground),
      boxPart(W, 0.68, 0.34, 0, GH - 0.34, -0.14, m.ground),
      boxPart(W, 0.16, 0.24, 0, GH - 0.08, 0.05, m.trim),
      // Kickplate under display window
      boxPart(W - 0.64, 0.46, 0.22, 0, 0.23, -0.14, m.ground),
      // Warm illuminated interior backdrop
      boxPart(W - 0.66, GH - 1.16, 0.08, 0, 0.46 + (GH - 1.16) * 0.5, -0.42, m.interiorWarm),
      // Shopfront glass and mullions
      boxPart(W - 0.66, GH - 1.16, 0.03, 0, 0.46 + (GH - 1.16) * 0.5, -0.16, m.glass),
      boxPart(0.07, GH - 0.72, 0.12, 0.28, (GH - 0.72) * 0.5, -0.14, m.steel),
      boxPart(W - 0.64, 0.07, 0.12, 0, 2.52, -0.14, m.steel),
    ]);

    // 9. Ground floor closed corrugated shutter bay
    this.#register('store_closed', [
      boxPart(0.32, GH, 0.32, -W * 0.5 + 0.16, GH * 0.5, -0.16, m.ground),
      boxPart(0.32, GH, 0.32, W * 0.5 - 0.16, GH * 0.5, -0.16, m.ground),
      boxPart(W, 0.68, 0.34, 0, GH - 0.34, -0.14, m.ground),
      boxPart(W, 0.16, 0.24, 0, GH - 0.08, 0.05, m.trim),
      boxPart(W - 0.62, GH - 0.68, 0.09, 0, (GH - 0.68) * 0.5, -0.12, m.shutter),
      // Shutter housing box
      boxPart(W - 0.56, 0.28, 0.24, 0, GH - 0.64, 0.04, m.darkMetal),
    ]);

    // 10. Ground floor side/back masonry wall
    this.#register('ground_side', [
      boxPart(W, GH, 0.32, 0, GH * 0.5, -0.16, m.ground),
      boxPart(W, 0.18, 0.2, 0, GH - 0.09, 0.04, m.trim),
      boxPart(W, 0.38, 0.08, 0, 0.19, 0.03, m.trim),
    ]);

    // 11. Storefront wide striped awning
    const storeAwnGeo = new THREE.BoxGeometry(W - 0.18, 0.08, 1.35);
    storeAwnGeo.rotateX(0.34);
    storeAwnGeo.translate(0, GH - 0.62, 0.64);
    this.#register('store_awning', [
      { geometry: storeAwnGeo, material: m.awning },
      boxPart(W - 0.18, 0.22, 0.05, 0, GH - 0.94, 1.26, m.awning),
      boxPart(0.05, 0.05, 1.24, -(W * 0.5 - 0.18), GH - 0.82, 0.62, m.iron),
      boxPart(0.05, 0.05, 1.24, W * 0.5 - 0.18, GH - 0.82, 0.62, m.iron),
    ]);

    // 12. Vertical hanging signs (4 color variants)
    m.signs.forEach((sMat, idx) => {
      this.#register(`sign_${idx}`, [
        boxPart(0.14, 1.85, 0.82, 0, 0, 0.62, sMat),
        boxPart(0.06, 0.06, 0.62, 0, 0.68, 0.3, m.iron),
        boxPart(0.06, 0.06, 0.62, 0, -0.68, 0.3, m.iron),
      ]);
    });

    // 13. Street-level ground props (planter box with shrub, stacked utility crates)
    this.#register('ground_prop_0', [
      boxPart(0.86, 0.52, 0.52, 0, 0.26, 0.48, m.trim),
      boxPart(0.76, 0.44, 0.42, 0, 0.68, 0.48, m.foliage),
    ]);
    this.#register('ground_prop_1', [
      boxPart(0.56, 0.56, 0.52, -0.35, 0.28, 0.45, m.wood),
      boxPart(0.44, 0.42, 0.44, 0.25, 0.21, 0.42, m.darkMetal),
    ]);

    // 14. Corner pilaster & cornice parapet
    this.#register('corner_ground', [
      boxPart(0.36, GH, 0.36, 0, GH * 0.5, 0, m.trim),
    ]);
    this.#register('corner_upper', [
      boxPart(0.32, H, 0.32, 0, H * 0.5, 0, m.trim),
    ]);
    this.#register('parapet', [
      boxPart(W, 0.96, 0.26, 0, 0.48, -0.13, m.wall),
      boxPart(W + 0.08, 0.16, 0.38, 0, 1.0, -0.08, m.trim),
      // Projecting cornice molding under roof line
      boxPart(W + 0.08, 0.18, 0.26, 0, 0.04, 0.06, m.trim),
    ]);

    // 15. Roof slab tile
    this.#register('roof_tile', [
      boxPart(W + 0.04, 0.24, W + 0.04, 0, -0.12, 0, m.roofSlab),
    ]);

    // 16. Rooftop props (water tower, HVAC chiller, stairwell bulkhead, twin vents)
    this.#register('roof_prop_0', [
      // Classic rooftop wooden water tower on 4 steel stilts
      cylPart(0.86, 0.9, 1.85, 14, 0, 2.35, 0, m.tankWood),
      cylPart(0.05, 1.02, 0.65, 14, 0, 3.6, 0, m.darkMetal),
      cylPart(0.92, 0.92, 0.06, 14, 0, 1.8, 0, m.iron),
      cylPart(0.91, 0.91, 0.06, 14, 0, 2.4, 0, m.iron),
      cylPart(0.9, 0.9, 0.06, 14, 0, 2.95, 0, m.iron),
      boxPart(0.1, 1.5, 0.1, -0.52, 0.75, -0.52, m.iron),
      boxPart(0.1, 1.5, 0.1, 0.52, 0.75, -0.52, m.iron),
      boxPart(0.1, 1.5, 0.1, -0.52, 0.75, 0.52, m.iron),
      boxPart(0.1, 1.5, 0.1, 0.52, 0.75, 0.52, m.iron),
      boxPart(1.3, 0.12, 1.3, 0, 1.44, 0, m.iron),
    ]);
    this.#register('roof_prop_1', [
      // Industrial HVAC unit with twin top fans
      boxPart(1.75, 0.92, 1.15, 0, 0.46, 0, m.acBody),
      cylPart(0.32, 0.32, 0.1, 12, -0.44, 0.96, 0, m.darkMetal),
      cylPart(0.32, 0.32, 0.1, 12, 0.44, 0.96, 0, m.darkMetal),
      boxPart(0.45, 0.38, 0.65, 1.08, 0.36, 0, m.trim),
    ]);
    this.#register('roof_prop_2', [
      // Rooftop stair bulkhead with metal door
      boxPart(2.05, 2.15, 1.85, 0, 1.075, 0, m.wall),
      boxPart(2.22, 0.16, 2.02, 0, 2.2, 0, m.trim),
      boxPart(0.86, 1.72, 0.08, 0, 0.86, 0.94, m.darkMetal),
    ]);
    this.#register('roof_prop_3', [
      // Galvanized roof vents and pipe stack
      cylPart(0.16, 0.16, 1.15, 10, -0.35, 0.58, 0.15, m.darkMetal),
      cylPart(0.28, 0.28, 0.18, 10, -0.35, 1.18, 0.15, m.trim),
      cylPart(0.12, 0.12, 0.85, 10, 0.32, 0.42, -0.18, m.darkMetal),
      boxPart(0.75, 0.5, 0.6, 0.25, 0.25, 0.35, m.acBody),
    ]);
  }

  // Bake negative-X mirror into geometry so InstancedMesh keeps positive determinant and valid normals
  #mirroredGeometry(src) {
    let g = this.mirrorCache.get(src);
    if (g) return g;
    g = src.clone();
    for (const name of ['position', 'normal']) {
      const attr = g.getAttribute(name);
      if (!attr) continue;
      for (let i = 0; i < attr.count; i++) attr.setX(i, -attr.getX(i));
      attr.needsUpdate = true;
    }
    if (!g.index) {
      const n = g.getAttribute('position').count;
      const arr = n > 65535 ? new Uint32Array(n) : new Uint16Array(n);
      for (let i = 0; i < n; i++) arr[i] = i;
      g.setIndex(new THREE.BufferAttribute(arr, 1));
    }
    const idx = g.index;
    for (let i = 0; i + 2 < idx.count; i += 3) {
      const b = idx.getX(i + 1);
      idx.setX(i + 1, idx.getX(i + 2));
      idx.setX(i + 2, b);
    }
    idx.needsUpdate = true;
    g.computeBoundingSphere();
    this.mirrorCache.set(src, g);
    return g;
  }

  buildGroup(placements) {
    const group = new THREE.Group();
    group.name = `ProceduralBuilding_${this.styleKey}`;

    const byKey = new Map();
    for (const pl of placements) {
      let arr = byKey.get(pl.key);
      if (!arr) byKey.set(pl.key, (arr = []));
      arr.push(pl.matrix);
    }

    let instanceCount = 0;
    let triangleCount = 0;

    for (const [key, matrices] of byKey) {
      const partMeshes = this.parts.get(key);
      if (!partMeshes) continue;

      const plain = [];
      const mirrored = [];
      for (const mat of matrices) {
        if (mat.determinant() < 0) mirrored.push(mat.clone().multiply(MIRROR_X));
        else plain.push(mat);
      }

      for (let pIdx = 0; pIdx < partMeshes.length; pIdx++) {
        const { geometry, material } = partMeshes[pIdx];
        const trisPerInst = geometry.index
          ? geometry.index.count / 3
          : geometry.attributes.position.count / 3;

        for (const [geom, list] of [
          [geometry, plain],
          [mirrored.length ? this.#mirroredGeometry(geometry) : null, mirrored],
        ]) {
          if (!geom || list.length === 0) continue;
          const im = new THREE.InstancedMesh(geom, material, list.length);
          im.name = `${key}_${pIdx}`;
          im.castShadow = material !== this.materials.glass;
          im.receiveShadow = true;
          for (let i = 0; i < list.length; i++) im.setMatrixAt(i, list[i]);
          im.instanceMatrix.needsUpdate = true;
          group.add(im);
          instanceCount += list.length;
          triangleCount += Math.round(trisPerInst * list.length);
        }
      }
    }

    return { group, instances: instanceCount, triangles: triangleCount };
  }
}

// ---------------------------------------------------------------------------
// Facade-grid and roof placement generator (ported from upstream generator.ts)
// ---------------------------------------------------------------------------

const _q = new THREE.Quaternion();
const _e = new THREE.Euler();
const _v = new THREE.Vector3();
const _s = new THREE.Vector3();

function localY(x, y, z, ry = 0, sx = 1, sy = 1, sz = 1) {
  _e.set(0, ry, 0);
  _q.setFromEuler(_e);
  return new THREE.Matrix4().compose(_v.set(x, y, z), _q, _s.set(sx, sy, sz));
}

function generateWindowCells(p, n, isFrontOrBack, sideOffsetSeed) {
  const out = [];
  const seed = (p.randomise | 0) + sideOffsetSeed;
  const cells = [];

  for (let iy = 1; iy < p.floor; iy++) {
    const y = GROUND_H + (iy - 1) * FLOOR_H;
    for (let ix = 0; ix < n; ix++) {
      const x = (-(n - 1) * 0.5 + ix) * BAY_W;
      cells.push({ x, y, ix, iy });
    }
  }
  if (cells.length === 0) return out;

  const emit = (key, c, dx = 0, dy = 0, dz = 0, ry = 0, sx = 1, sy = 1, sz = 1) => {
    out.push({ key, local: localY(c.x + dx, c.y + dy, dz, ry, sx, sy, sz), ix: c.ix });
  };

  // Wall panels
  cells.forEach((c, i) => {
    const wallIdx = randInt(0, 2, i, seed);
    emit(`wall_${wallIdx}`, c);
  });

  // Balconies
  const [balcCells] = separate(cells, (_c, i) => randBool(p.balconyProbability, i, seed + 19));
  balcCells.forEach((c) => emit('balcony', c, 0, 0.04, 0));

  // Window awnings
  const [awningCells] = separate(cells, (_c, i) => randBool(p.roofProbability, i, seed + 37));
  awningCells.forEach((c) => emit('window_awning', c));

  // AC units (skip lowest upper floor on front/back, mirroring upstream acFirstFloorCut)
  const [acEligible] = isFrontOrBack
    ? separate(cells, (c) => c.iy >= 2)
    : [cells];
  const [acCells] = separate(acEligible, (_c, j) => randBool(p.acUnit, j, seed + 53));
  acCells.forEach((c, k) => {
    const jitterX = randVecComponent(-0.42, 0.42, k, seed + 71, 0);
    emit('ac_unit', c, jitterX, 0.1, 0);
  });

  // Steel vs wood window frames and hinged casement panes
  const [steel, wood] = separate(cells, (_c, i) => randBool(p.windowType, i, 0));
  const addPanes = (subset, frameKey, paneKey) => {
    subset.forEach((c, j) => {
      emit(frameKey, c);
      const openLeft = randVecComponent(0, p.windowOpenAmount * 0.9, j, seed + 101, 1);
      const openRight = randVecComponent(0, p.windowOpenAmount * 0.9, j, seed + 107, 2);
      // Left casement hinged at left jamb, right casement mirrored & hinged at right jamb
      emit(paneKey, c, -0.73, 0.76, -0.07, -openLeft, 1, 1, 1);
      emit(paneKey, c, 0.73, 0.76, -0.07, openRight, -1, 1, 1);
    });
  };
  addPanes(steel, 'frame_steel', 'pane_steel');
  addPanes(wood, 'frame_wood', 'pane_wood');

  // Vertical hanging neon/shop signs on upper floors of front facade
  if (isFrontOrBack && sideOffsetSeed === 0) {
    const signCells = cells.filter((c) => c.iy <= Math.min(3, p.floor - 1));
    signCells.forEach((c, j) => {
      if (randBool(p.storeSign * 0.42, j, seed + 211)) {
        const signIdx = randInt(0, 3, j, seed + 223);
        const side = j % 2 === 0 ? -BAY_W * 0.44 : BAY_W * 0.44;
        emit(`sign_${signIdx}`, c, side, 1.55, 0.04);
      }
    });
  }

  return out;
}

function generateFrontGround(p) {
  const out = [];
  const seed = p.randomise | 0;
  const row = [];
  for (let ix = 0; ix < p.length; ix++) {
    row.push({ x: (-(p.length - 1) * 0.5 + ix) * BAY_W, ix });
  }
  const put = (key, c, dx = 0, dy = 0, dz = 0) =>
    out.push({ key, local: localY(c.x + dx, dy, dz), ix: c.ix });

  const openFlags = row.map((_c, i) => randBool(p.closedOpenStore, i, seed));
  row.forEach((c, i) => {
    if (openFlags[i]) {
      put('store_open', c);
      if (randBool(p.roofOnStore, i, seed + 13)) put('store_awning', c);
      if (randBool(p.storeSign * 0.55, i, seed + 29)) {
        put(`sign_${randInt(0, 3, i, seed + 31)}`, c, BAY_W * 0.46, GROUND_H - 0.9, 0.06);
      }
    } else {
      put('store_closed', c);
    }
    if (randBool(p.objectOnGround, i, seed + 47)) {
      put(`ground_prop_${randInt(0, 1, i, seed + 61)}`, c, randFloat(-0.55, 0.55, i, seed + 67), 0, 0);
    }
  });
  return out;
}

function generateSideGround(p, n, offsetSeed) {
  const out = [];
  const seed = (p.randomise | 0) + offsetSeed;
  for (let ix = 0; ix < n; ix++) {
    const x = (-(n - 1) * 0.5 + ix) * BAY_W;
    out.push({ key: 'ground_side', local: localY(x, 0, 0), ix });
    if (randBool(p.objectOnGround * 0.5, ix, seed + 83)) {
      out.push({ key: `ground_prop_${randInt(0, 1, ix, seed + 89)}`, local: localY(x, 0, 0), ix });
    }
  }
  return out;
}

function generateFacadeFrame(p, n) {
  const out = [];
  const topY = GROUND_H + Math.max(0, p.floor - 1) * FLOOR_H;
  for (let ix = 0; ix < n; ix++) {
    const x = (-(n - 1) * 0.5 + ix) * BAY_W;
    out.push({ key: 'parapet', local: localY(x, topY, 0), ix });
  }
  const rightX = (n * BAY_W) * 0.5;
  out.push({ key: 'corner_ground', local: localY(rightX, 0, 0), ix: n });
  for (let iy = 1; iy < p.floor; iy++) {
    out.push({ key: 'corner_upper', local: localY(rightX, GROUND_H + (iy - 1) * FLOOR_H, 0), ix: n });
  }
  return out;
}

export function generateBuildingPlacements(params) {
  const p = defaultParams(params);
  const out = [];
  const halfL = (p.length * BAY_W) * 0.5;
  const halfW = (p.width * BAY_W) * 0.5;
  const seed = p.randomise | 0;

  const M_FRONT = localY(0, 0, halfW, 0);
  const M_BACK = localY(0, 0, -halfW, Math.PI);
  const M_SIDE_A = localY(halfL, 0, 0, Math.PI * 0.5);
  const M_SIDE_B = localY(-halfL, 0, 0, -Math.PI * 0.5);

  const push = (facadeM, items) => {
    for (const it of items) {
      out.push({ key: it.key, matrix: facadeM.clone().multiply(it.local) });
    }
  };

  // Front & back facades
  push(M_FRONT, generateWindowCells(p, p.length, true, 0));
  push(M_FRONT, generateFacadeFrame(p, p.length));
  push(M_FRONT, generateFrontGround(p));

  push(M_BACK, generateWindowCells(p, p.length, true, 300));
  push(M_BACK, generateFacadeFrame(p, p.length));
  push(M_BACK, generateSideGround(p, p.length, 350));

  // Side A (all windows)
  push(M_SIDE_A, generateWindowCells(p, p.width, false, 600));
  push(M_SIDE_A, generateFacadeFrame(p, p.width));
  push(M_SIDE_A, generateSideGround(p, p.width, 650));

  // Side B (column 0 replaced with solid masonry panels, matching upstream side-B filter)
  const sideBWindows = generateWindowCells(p, p.width, false, 900).filter((it) => it.ix > 0);
  push(M_SIDE_B, sideBWindows);
  for (let iy = 1; iy < p.floor; iy++) {
    const x0 = (-(p.width - 1) * 0.5) * BAY_W;
    const y = GROUND_H + (iy - 1) * FLOOR_H;
    push(M_SIDE_B, [{ key: 'solid_wall', local: localY(x0, y, 0), ix: 0 }]);
  }
  push(M_SIDE_B, generateFacadeFrame(p, p.width));
  push(M_SIDE_B, generateSideGround(p, p.width, 950));

  // Roof slab tiles + rooftop water tower, stairwell bulkhead, HVAC and vents
  const roofY = GROUND_H + Math.max(0, p.floor - 1) * FLOOR_H;
  const roofCells = [];
  for (let j = 0; j < p.width; j++) {
    for (let i = 0; i < p.length; i++) {
      const x = (-(p.length - 1) * 0.5 + i) * BAY_W;
      const z = (-(p.width - 1) * 0.5 + j) * BAY_W;
      roofCells.push({ x, z, i, j });
      out.push({ key: 'roof_tile', matrix: localY(x, roofY, z) });
    }
  }

  // Guarantee at least one hero rooftop landmark (water tower or stair bulkhead) on larger roofs
  let placedTower = false;
  let placedBulkhead = false;
  roofCells.forEach((c, idx) => {
    const rot = randInt(0, 3, idx, seed + 409) * (Math.PI * 0.5);
    if (!placedTower && idx === Math.floor(roofCells.length * 0.25)) {
      out.push({ key: 'roof_prop_0', matrix: localY(c.x, roofY, c.z, rot) });
      placedTower = true;
      return;
    }
    if (!placedBulkhead && roofCells.length >= 6 && idx === Math.floor(roofCells.length * 0.72)) {
      out.push({ key: 'roof_prop_2', matrix: localY(c.x, roofY, c.z, rot) });
      placedBulkhead = true;
      return;
    }
    if (randBool(p.objectOnRoof, idx, seed + 421)) {
      const propIdx = randBool(0.55, idx, seed + 433) ? 1 : 3;
      out.push({ key: `roof_prop_${propIdx}`, matrix: localY(c.x, roofY, c.z, rot) });
    }
  });

  return out;
}

export function createBuilding(params = {}) {
  const full = defaultParams(params);
  const kit = new ProceduralKit(full.style);
  const placements = generateBuildingPlacements(full);
  const built = kit.buildGroup(placements);
  return {
    group: built.group,
    params: full,
    stats: {
      placements: placements.length,
      instances: built.instances,
      triangles: built.triangles,
      floors: full.floor,
      length: full.length,
      width: full.width,
      heightMetres: Number((GROUND_H + Math.max(0, full.floor - 1) * FLOOR_H + 1.0).toFixed(2)),
    },
  };
}

export async function exportBuildingGLB(object, filename = 'procedural-building.glb') {
  const exporter = new GLTFExporter();
  const buffer = await exporter.parseAsync(object, { binary: true });
  if (typeof document !== 'undefined') {
    const blob = new Blob([buffer], { type: 'model/gltf-binary' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return buffer;
}
