// Procedural 3D tree generator ported from ez-tree by Daniel Greenheck (dgreenheck/ez-tree, MIT).
// Includes deterministic skeleton + branch/leaf meshing, LOD builder, wind sway shader,
// procedural canvas bark/leaf textures (zero external image files), species presets, and GLB export.

import * as THREE from 'three';
import { GLTFExporter } from 'three/addons/exporters/GLTFExporter.js';

export const Billboard = {
  Single: 'single',
  Double: 'double',
};

export const TreeType = {
  Deciduous: 'deciduous',
  Evergreen: 'evergreen',
};

export class RNG {
  constructor(seed = 0) {
    this.mask = 0xffffffff;
    this.m_w = (123456789 + (seed | 0)) & this.mask;
    this.m_z = (987654321 - (seed | 0)) & this.mask;
  }

  random(max = 1, min = 0) {
    this.m_z = (36969 * (this.m_z & 65535) + (this.m_z >> 16)) & this.mask;
    this.m_w = (18000 * (this.m_w & 65535) + (this.m_w >> 16)) & this.mask;
    let result = ((this.m_z << 16) + (this.m_w & 65535)) >>> 0;
    result /= 4294967296;
    return (max - min) * result + min;
  }
}

export class Branch {
  constructor(
    origin = new THREE.Vector3(),
    orientation = new THREE.Euler(),
    length = 0,
    radius = 0,
    level = 0,
    sectionCount = 0,
    segmentCount = 0,
  ) {
    this.origin = origin.clone();
    this.orientation = orientation.clone();
    this.length = length;
    this.radius = radius;
    this.level = level;
    this.sectionCount = sectionCount;
    this.segmentCount = segmentCount;
  }
}

export class TreeOptions {
  constructor() {
    this.seed = 35729;
    this.type = TreeType.Deciduous;

    this.bark = {
      type: 'oak',
      maps: { color: null, ao: null, normal: null, roughness: null },
      tint: 0xffffff,
      flatShading: false,
      textured: true,
      textureScale: { x: 1, y: 1 },
    };

    this.branch = {
      levels: 3,
      angle: { 1: 70, 2: 60, 3: 60 },
      children: { 0: 7, 1: 7, 2: 5 },
      force: { direction: { x: 0, y: 1, z: 0 }, strength: 0.01 },
      gnarliness: { 0: 0.15, 1: 0.2, 2: 0.3, 3: 0.02 },
      length: { 0: 20, 1: 20, 2: 10, 3: 1 },
      radius: { 0: 1.5, 1: 0.7, 2: 0.7, 3: 0.7 },
      sections: { 0: 12, 1: 10, 2: 8, 3: 6 },
      segments: { 0: 8, 1: 6, 2: 4, 3: 3 },
      start: { 1: 0.4, 2: 0.3, 3: 0.3 },
      taper: { 0: 0.7, 1: 0.7, 2: 0.7, 3: 0.7 },
      twist: { 0: 0, 1: 0, 2: 0, 3: 0 },
    };

    this.leaves = {
      type: 'oak',
      map: null,
      billboard: Billboard.Double,
      angle: 10,
      count: 1,
      start: 0,
      size: 2.5,
      sizeVariance: 0.7,
      tint: 0xffffff,
      alphaTest: 0.42,
      roundedNormals: true,
    };
  }

  copy(source, target = this) {
    for (const key in source) {
      if (Object.prototype.hasOwnProperty.call(source, key) && Object.prototype.hasOwnProperty.call(target, key)) {
        const value = source[key];
        // Assign THREE.Texture and non-plain objects by reference instead of recursing.
        if (value !== null && typeof value === 'object' && value.constructor === Object) {
          this.copy(value, target[key]);
        } else {
          target[key] = value;
        }
      }
    }
  }
}

// Built-in species presets (oak, pine, aspen, willow, ash, bush)
export const PRESETS = {
  oak: {
    label: 'Oak',
    seed: 35729,
    type: TreeType.Deciduous,
    bark: { type: 'oak', tint: 0xeedcc8, flatShading: false, textured: true, textureScale: { x: 1, y: 4 } },
    branch: {
      levels: 3,
      angle: { 1: 54, 2: 58, 3: 34 },
      children: { 0: 6, 1: 4, 2: 3 },
      force: { direction: { x: 0, y: 1, z: 0 }, strength: 0.018 },
      gnarliness: { 0: 0.04, 1: 0.11, 2: 0.14, 3: 0.08 },
      length: { 0: 32, 1: 12.5, 2: 11.5, 3: 6.5 },
      radius: { 0: 1.55, 1: 0.85, 2: 0.68, 3: 0.85 },
      sections: { 0: 9, 1: 6, 2: 4, 3: 2 },
      segments: { 0: 8, 1: 5, 2: 4, 3: 3 },
      start: { 1: 0.46, 2: 0.1, 3: 0.12 },
      taper: { 0: 0.72, 1: 0.46, 2: 0.68, 3: 0.75 },
      twist: { 0: -0.18, 1: 0.35, 2: 0, 3: 0 },
    },
    leaves: {
      type: 'oak',
      billboard: Billboard.Double,
      angle: 42,
      count: 16,
      start: 0.12,
      size: 3.1,
      sizeVariance: 0.55,
      tint: 0xd6e8a8,
      alphaTest: 0.38,
      roundedNormals: true,
    },
  },
  pine: {
    label: 'Pine',
    seed: 13977,
    type: TreeType.Evergreen,
    bark: { type: 'pine', tint: 0xe6cbb2, flatShading: false, textured: true, textureScale: { x: 1, y: 2 } },
    branch: {
      levels: 1,
      angle: { 1: 106, 2: 16, 3: 60 },
      children: { 0: 68, 1: 3, 2: 5 },
      force: { direction: { x: 0, y: 1, z: 0 }, strength: -0.0025 },
      gnarliness: { 0: 0.04, 1: 0.07, 2: 0, 3: 0 },
      length: { 0: 46, 1: 21.5, 2: 12, 3: 1 },
      radius: { 0: 1.05, 1: 0.36, 2: 0.7, 3: 0.7 },
      sections: { 0: 12, 1: 8, 2: 6, 3: 4 },
      segments: { 0: 8, 1: 5, 2: 4, 3: 3 },
      start: { 1: 0.24, 2: 0.14, 3: 0.3 },
      taper: { 0: 0.7, 1: 0.7, 2: 0.7, 3: 0.7 },
      twist: { 0: 0, 1: 0, 2: 0, 3: 0 },
    },
    leaves: {
      type: 'pine',
      billboard: Billboard.Double,
      angle: 39,
      count: 24,
      start: 0.08,
      size: 2.05,
      sizeVariance: 0.25,
      tint: 0xc2deb8,
      alphaTest: 0.32,
      roundedNormals: true,
    },
  },
  aspen: {
    label: 'Aspen',
    seed: 18020,
    type: TreeType.Deciduous,
    bark: { type: 'aspen', tint: 0xf6f3ea, flatShading: false, textured: true, textureScale: { x: 1, y: 2 } },
    branch: {
      levels: 2,
      angle: { 1: 68, 2: 34, 3: 10 },
      children: { 0: 12, 1: 4, 2: 3 },
      force: { direction: { x: 0, y: 1, z: 0 }, strength: 0.015 },
      gnarliness: { 0: 0.045, 1: 0.11, 2: 0.12, 3: 0.02 },
      length: { 0: 44, 1: 7.5, 2: 10.5, 3: 1 },
      radius: { 0: 0.74, 1: 0.42, 2: 0.68, 3: 0.7 },
      sections: { 0: 12, 1: 8, 2: 6, 3: 4 },
      segments: { 0: 8, 1: 5, 2: 4, 3: 3 },
      start: { 1: 0.46, 2: 0.28, 3: 0 },
      taper: { 0: 0.42, 1: 0.22, 2: 0.7, 3: 0.7 },
      twist: { 0: 0, 1: 0, 2: 0, 3: 0 },
    },
    leaves: {
      type: 'aspen',
      billboard: Billboard.Double,
      angle: 32,
      count: 14,
      start: 0.1,
      size: 2.9,
      sizeVariance: 0.55,
      tint: 0xf5e08e,
      alphaTest: 0.38,
      roundedNormals: true,
    },
  },
  willow: {
    label: 'Willow',
    seed: 51409,
    type: TreeType.Deciduous,
    bark: { type: 'willow', tint: 0xdccbb8, flatShading: false, textured: true, textureScale: { x: 1, y: 4 } },
    branch: {
      levels: 3,
      angle: { 1: 52, 2: 56, 3: 42 },
      children: { 0: 7, 1: 5, 2: 4 },
      force: { direction: { x: 0, y: -1, z: 0 }, strength: 0.022 },
      gnarliness: { 0: 0.08, 1: 0.12, 2: 0.09, 3: 0.05 },
      length: { 0: 22, 1: 15, 2: 14, 3: 11 },
      radius: { 0: 1.5, 1: 0.62, 2: 0.5, 3: 0.45 },
      sections: { 0: 9, 1: 8, 2: 7, 3: 6 },
      segments: { 0: 8, 1: 5, 2: 4, 3: 3 },
      start: { 1: 0.58, 2: 0.25, 3: 0.15 },
      taper: { 0: 0.55, 1: 0.65, 2: 0.72, 3: 0.85 },
      twist: { 0: 0.12, 1: -0.1, 2: 0, 3: 0 },
    },
    leaves: {
      type: 'willow',
      billboard: Billboard.Double,
      angle: 22,
      count: 16,
      start: 0.05,
      size: 3.2,
      sizeVariance: 0.4,
      tint: 0xcbe49a,
      alphaTest: 0.35,
      roundedNormals: true,
    },
  },
  bush: {
    label: 'Bush',
    seed: 45590,
    type: TreeType.Deciduous,
    bark: { type: 'oak', tint: 0xcfbba6, flatShading: false, textured: true, textureScale: { x: 0.5, y: 4 } },
    branch: {
      levels: 3,
      angle: { 1: 24, 2: 60, 3: 58 },
      children: { 0: 7, 1: 3, 2: 2 },
      force: { direction: { x: 0, y: 1, z: 0 }, strength: 0.002 },
      gnarliness: { 0: 0.1, 1: 0.09, 2: 0.06, 3: 0.08 },
      length: { 0: 0.4, 1: 13.5, 2: 5.5, 3: 4.5 },
      radius: { 0: 0.58, 1: 0.88, 2: 0.74, 3: 0.7 },
      sections: { 0: 5, 1: 6, 2: 7, 3: 6 },
      segments: { 0: 5, 1: 4, 2: 4, 3: 3 },
      start: { 1: 0.5, 2: 0.3, 3: 0.05 },
      taper: { 0: 0.7, 1: 0.7, 2: 0.7, 3: 0.7 },
      twist: { 0: 0.25, 1: -0.07, 2: 0, 3: 0 },
    },
    leaves: {
      type: 'oak',
      billboard: Billboard.Double,
      angle: 54,
      count: 14,
      start: 0,
      size: 2.75,
      sizeVariance: 0.55,
      tint: 0xc7e29a,
      alphaTest: 0.38,
      roundedNormals: true,
    },
  },
};

export const PRESET_NAMES = Object.keys(PRESETS);

// ---------------------------------------------------------------------------
// Procedural canvas bark and leaf textures (zero external image downloads)
// ---------------------------------------------------------------------------

const barkCache = new Map();
const leafCache = new Map();

function makeCanvas(w, h) {
  const c = document.createElement('canvas');
  c.width = w;
  c.height = h;
  return c;
}

function heightToNormalCanvas(heightCanvas, strength = 2.6) {
  const w = heightCanvas.width;
  const h = heightCanvas.height;
  const src = heightCanvas.getContext('2d').getImageData(0, 0, w, h).data;
  const out = makeCanvas(w, h);
  const ctx = out.getContext('2d');
  const dst = ctx.createImageData(w, h);
  const sample = (x, y) => src[(((y + h) % h) * w + ((x + w) % w)) * 4] / 255;

  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const dx = (sample(x + 1, y) - sample(x - 1, y)) * strength;
      const dy = (sample(x, y + 1) - sample(x, y - 1)) * strength;
      const nx = -dx;
      const ny = -dy;
      const nz = 1.0;
      const inv = 1 / Math.hypot(nx, ny, nz);
      const i = (y * w + x) * 4;
      dst.data[i] = Math.round((nx * inv * 0.5 + 0.5) * 255);
      dst.data[i + 1] = Math.round((ny * inv * 0.5 + 0.5) * 255);
      dst.data[i + 2] = Math.round((nz * inv * 0.5 + 0.5) * 255);
      dst.data[i + 3] = 255;
    }
  }
  ctx.putImageData(dst, 0, 0);
  return out;
}

export function createBarkTextures(kind = 'oak') {
  if (barkCache.has(kind)) return barkCache.get(kind);

  const size = 256;
  const colorC = makeCanvas(size, size);
  const heightC = makeCanvas(size, size);
  const roughC = makeCanvas(size, size);
  const cg = colorC.getContext('2d');
  const hg = heightC.getContext('2d');
  const rg = roughC.getContext('2d');
  const rng = new RNG(kind.split('').reduce((a, ch) => a * 31 + ch.charCodeAt(0), 7));

  if (kind === 'aspen') {
    cg.fillStyle = '#ddd8cc';
    cg.fillRect(0, 0, size, size);
    hg.fillStyle = '#909090';
    hg.fillRect(0, 0, size, size);
    rg.fillStyle = '#c8c8c8';
    rg.fillRect(0, 0, size, size);

    // Subtle papery horizontal bands
    for (let i = 0; i < 90; i++) {
      const y = rng.random(size);
      const h = rng.random(5, 1.5);
      const v = Math.floor(rng.random(232, 198));
      cg.fillStyle = `rgba(${v},${v - 3},${v - 10},0.45)`;
      cg.fillRect(0, y, size, h);
    }
    // Dark birch/aspen lenticels and knot scars
    for (let i = 0; i < 140; i++) {
      const x = rng.random(size);
      const y = rng.random(size);
      const w = rng.random(28, 6);
      const h = rng.random(3.2, 1.1);
      const dark = Math.floor(rng.random(72, 34));
      cg.fillStyle = `rgba(${dark},${dark - 4},${dark - 8},0.85)`;
      hg.fillStyle = '#383838';
      rg.fillStyle = '#eaeaea';
      for (const ox of [-size, 0, size]) {
        cg.fillRect(x + ox, y, w, h);
        hg.fillRect(x + ox, y, w, h);
        rg.fillRect(x + ox, y, w, h);
      }
    }
  } else {
    const palettes = {
      oak: { base: '#5d4a3a', ridge: '#7a6450', furrow: '#34281e', moss: '#4a5738' },
      pine: { base: '#6e4934', ridge: '#8f6043', furrow: '#3d2519', moss: '#50422e' },
      willow: { base: '#63594a', ridge: '#807462', furrow: '#373026', moss: '#526142' },
    };
    const pal = palettes[kind] || palettes.oak;
    cg.fillStyle = pal.base;
    cg.fillRect(0, 0, size, size);
    hg.fillStyle = '#808080';
    hg.fillRect(0, 0, size, size);
    rg.fillStyle = '#d8d8d8';
    rg.fillRect(0, 0, size, size);

    const furrowCount = kind === 'pine' ? 56 : 78;
    for (let i = 0; i < furrowCount; i++) {
      const x0 = rng.random(size);
      const w = rng.random(kind === 'pine' ? 14 : 9, 3);
      const drift = rng.random(12, -12);
      const isRidge = i % 2 === 0;
      cg.strokeStyle = isRidge ? pal.ridge : pal.furrow;
      cg.lineWidth = w;
      hg.strokeStyle = isRidge ? '#c6c6c6' : '#303030';
      hg.lineWidth = w;
      rg.strokeStyle = isRidge ? '#c4c4c4' : '#f0f0f0';
      rg.lineWidth = w;

      for (const ox of [-size, 0, size]) {
        for (const g of [cg, hg, rg]) {
          g.beginPath();
          g.moveTo(x0 + ox, -10);
          g.bezierCurveTo(
            x0 + ox + drift, size * 0.33,
            x0 + ox - drift, size * 0.66,
            x0 + ox, size + 10,
          );
          g.stroke();
        }
      }
    }

    // Horizontal bark plates (stronger on pine)
    const plates = kind === 'pine' ? 110 : 45;
    for (let i = 0; i < plates; i++) {
      const x = rng.random(size);
      const y = rng.random(size);
      const w = rng.random(24, 6);
      const h = rng.random(4, 1.5);
      cg.fillStyle = 'rgba(28,18,12,0.45)';
      hg.fillStyle = '#252525';
      for (const ox of [-size, 0, size]) {
        cg.fillRect(x + ox, y, w, h);
        hg.fillRect(x + ox, y, w, h);
      }
    }

    // Subtle lichen / moss dabs
    for (let i = 0; i < 24; i++) {
      const x = rng.random(size);
      const y = rng.random(size);
      const rx = rng.random(14, 5);
      const ry = rng.random(9, 4);
      cg.fillStyle = pal.moss;
      cg.globalAlpha = 0.22;
      cg.beginPath();
      cg.ellipse(x, y, rx, ry, rng.random(Math.PI), 0, Math.PI * 2);
      cg.fill();
      cg.globalAlpha = 1;
    }
  }

  const normalC = heightToNormalCanvas(heightC, kind === 'aspen' ? 1.5 : 3.0);

  const wrap = (canvas, srgb = false) => {
    const t = new THREE.CanvasTexture(canvas);
    t.wrapS = THREE.RepeatWrapping;
    t.wrapT = THREE.RepeatWrapping;
    t.colorSpace = srgb ? THREE.SRGBColorSpace : THREE.NoColorSpace;
    t.needsUpdate = true;
    return t;
  };

  const maps = {
    color: wrap(colorC, true),
    normal: wrap(normalC, false),
    roughness: wrap(roughC, false),
    ao: null,
  };
  barkCache.set(kind, maps);
  return maps;
}

export function createLeafTexture(kind = 'oak') {
  if (leafCache.has(kind)) return leafCache.get(kind);

  const size = 256;
  const c = makeCanvas(size, size);
  const g = c.getContext('2d');
  g.clearRect(0, 0, size, size);
  const rng = new RNG(kind.split('').reduce((a, ch) => a * 41 + ch.charCodeAt(0), 19));

  const drawSingleLeaf = (cx, cy, len, wid, ang, colDark, colLight, lobed = false) => {
    g.save();
    g.translate(cx, cy);
    g.rotate(ang);

    const grad = g.createLinearGradient(0, 0, 0, -len);
    grad.addColorStop(0, colDark);
    grad.addColorStop(1, colLight);
    g.fillStyle = grad;

    g.beginPath();
    if (lobed) {
      g.moveTo(0, 0);
      const lobes = 4;
      for (let i = 1; i <= lobes; i++) {
        const t = i / (lobes + 0.5);
        const w = Math.sin(t * Math.PI) * wid;
        g.quadraticCurveTo(w * 1.18, -len * (t - 0.08), w * 0.65, -len * (t + 0.04));
      }
      g.quadraticCurveTo(wid * 0.25, -len * 0.96, 0, -len);
      for (let i = lobes; i >= 1; i--) {
        const t = i / (lobes + 0.5);
        const w = Math.sin(t * Math.PI) * wid;
        g.quadraticCurveTo(-w * 1.18, -len * (t - 0.08), -w * 0.65, -len * (t + 0.04));
      }
      g.closePath();
    } else {
      g.moveTo(0, 0);
      g.bezierCurveTo(wid, -len * 0.28, wid * 0.85, -len * 0.78, 0, -len);
      g.bezierCurveTo(-wid * 0.85, -len * 0.78, -wid, -len * 0.28, 0, 0);
    }
    g.fill();

    // Central vein
    g.strokeStyle = 'rgba(235,245,195,0.34)';
    g.lineWidth = Math.max(1, wid * 0.08);
    g.beginPath();
    g.moveTo(0, -len * 0.04);
    g.lineTo(0, -len * 0.88);
    g.stroke();

    g.restore();
  };

  if (kind === 'pine') {
    // Woody twig spine
    g.strokeStyle = '#5c422c';
    g.lineWidth = 5;
    g.beginPath();
    g.moveTo(size * 0.5, size * 0.96);
    g.quadraticCurveTo(size * 0.48, size * 0.55, size * 0.5, size * 0.14);
    g.stroke();

    // Layered pine needle fans
    for (let i = 0; i < 190; i++) {
      const t = rng.random(0.92, 0.1);
      const sx = size * 0.5 + (rng.random(1, -1) * 10 * (1 - t * 0.5));
      const sy = size * (0.94 - t * 0.8);
      const side = i % 2 === 0 ? 1 : -1;
      const spread = (0.35 + rng.random(0.85)) * side;
      const len = (24 + rng.random(44)) * (0.45 + 0.75 * Math.sin(t * Math.PI));
      const ex = sx + Math.sin(spread) * len;
      const ey = sy - Math.cos(spread) * len;
      const tone = Math.floor(rng.random(46, 0));
      g.strokeStyle = `rgb(${32 + tone},${82 + tone},${38 + Math.floor(tone * 0.7)})`;
      g.lineWidth = rng.random(3.4, 1.8);
      g.lineCap = 'round';
      g.beginPath();
      g.moveTo(sx, sy);
      g.lineTo(ex, ey);
      g.stroke();
    }
  } else if (kind === 'willow') {
    // Slender weeping fronds hanging along fine stems
    g.strokeStyle = '#6f6440';
    g.lineWidth = 3;
    for (const sx of [0.36, 0.5, 0.64]) {
      g.beginPath();
      g.moveTo(size * 0.5, size * 0.96);
      g.quadraticCurveTo(size * sx, size * 0.5, size * sx, size * 0.08);
      g.stroke();
    }
    for (let i = 0; i < 42; i++) {
      const t = rng.random(0.92, 0.08);
      const branchX = size * (0.35 + (i % 3) * 0.15) + rng.random(10, -10);
      const y = size * (0.92 - t * 0.8);
      const side = i % 2 === 0 ? 1 : -1;
      const ang = side * rng.random(0.75, 0.25);
      const shade = Math.floor(rng.random(36, 0));
      drawSingleLeaf(
        branchX, y,
        rng.random(58, 34),
        rng.random(9, 5.5),
        ang,
        `rgb(${78 + shade},${112 + shade},${52 + shade})`,
        `rgb(${124 + shade},${166 + shade},${78 + shade})`,
        false,
      );
    }
  } else if (kind === 'aspen') {
    // Thin stem + quivering rounded/heart-shaped golden-green leaves
    g.strokeStyle = '#6c5a3c';
    g.lineWidth = 3.5;
    g.beginPath();
    g.moveTo(size * 0.5, size * 0.96);
    g.quadraticCurveTo(size * 0.54, size * 0.52, size * 0.49, size * 0.14);
    g.stroke();

    for (let i = 0; i < 24; i++) {
      const t = rng.random(0.9, 0.12);
      const cx = size * 0.5 + rng.random(52, -52) * Math.sin(t * Math.PI);
      const cy = size * (0.9 - t * 0.76);
      const ang = rng.random(1.3, -1.3);
      const shade = Math.floor(rng.random(38, 0));
      drawSingleLeaf(
        cx, cy,
        rng.random(44, 26),
        rng.random(28, 17),
        ang,
        `rgb(${112 + shade},${138 + shade},${44 + Math.floor(shade * 0.5)})`,
        `rgb(${168 + shade},${194 + shade},${68 + Math.floor(shade * 0.5)})`,
        false,
      );
    }
  } else {
    // Oak / deciduous multi-leaf sprig with lobed foliage
    g.strokeStyle = '#5c4630';
    g.lineWidth = 4;
    g.beginPath();
    g.moveTo(size * 0.5, size * 0.96);
    g.quadraticCurveTo(size * 0.47, size * 0.54, size * 0.5, size * 0.16);
    g.stroke();

    const cluster = [
      [0.5, 0.84, 0.78], [0.5, 0.82, -0.78],
      [0.48, 0.68, 0.95], [0.52, 0.66, -0.95],
      [0.49, 0.52, 0.68], [0.51, 0.5, -0.68],
      [0.48, 0.36, 0.48], [0.52, 0.34, -0.48],
      [0.5, 0.24, 0.06],
      [0.36, 0.58, 0.4], [0.64, 0.56, -0.4],
      [0.38, 0.42, 0.22], [0.62, 0.4, -0.22],
    ];
    for (const [nx, ny, baseAng] of cluster) {
      const shade = Math.floor(rng.random(34, 0));
      drawSingleLeaf(
        size * nx + rng.random(8, -8),
        size * ny + rng.random(8, -8),
        rng.random(66, 46),
        rng.random(30, 20),
        baseAng + rng.random(0.22, -0.22),
        `rgb(${56 + shade},${98 + shade},${38 + Math.floor(shade * 0.5)})`,
        `rgb(${98 + shade},${146 + shade},${54 + Math.floor(shade * 0.6)})`,
        true,
      );
    }
  }

  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.needsUpdate = true;
  leafCache.set(kind, tex);
  return tex;
}

// ---------------------------------------------------------------------------
// Tree generator (ported from ez-tree/src/lib/tree.js)
// ---------------------------------------------------------------------------

export class Tree extends THREE.Group {
  static defaultLODLevels = [
    { distance: 0, detail: {} },
    {
      distance: 100,
      hysteresis: 0.05,
      detail: { sectionStride: 3, segmentFactor: 0.75, leafStride: 2, leafScale: 1.25 },
    },
    {
      distance: 250,
      hysteresis: 0.05,
      detail: {
        sectionStride: 6,
        segmentFactor: 0.4,
        leafStride: 2,
        leafScale: 1.3,
        billboard: Billboard.Single,
      },
    },
  ];

  constructor(options = new TreeOptions()) {
    super();
    this.name = 'Tree';
    this.branchQueue = [];
    this.branchesMesh = new THREE.Mesh();
    this.branchesMesh.name = 'TreeBranches';
    this.leavesMesh = new THREE.Mesh();
    this.leavesMesh.name = 'TreeLeaves';
    this.lod = null;
    this.skeleton = null;
    this.branches = { verts: [], normals: [], indices: [], uvs: [] };
    this.leaves = { verts: [], normals: [], indices: [], uvs: [] };
    this.windStrength = 0.65;
    this.add(this.branchesMesh);
    this.add(this.leavesMesh);
    this.options = options;
  }

  update(elapsedTime, windStrength = this.windStrength) {
    this.windStrength = windStrength;
    const leafShader = this.leavesMesh.material?.userData?.shader;
    if (leafShader) {
      leafShader.uniforms.uTime.value = elapsedTime;
      leafShader.uniforms.uWindStrength.value.set(0.55 * windStrength, 0.1 * windStrength, 0.45 * windStrength);
    }
  }

  loadPreset(name, overrides = null) {
    const preset = PRESETS[name] || PRESETS.oak;
    this.options.copy(preset);
    if (overrides) this.options.copy(overrides);
    this.options.bark.maps = createBarkTextures(this.options.bark.type);
    this.options.leaves.map = createLeafTexture(this.options.leaves.type);
    this.generate();
  }

  loadFromJson(json) {
    this.options.copy(json);
    if (!this.options.bark.maps.color) {
      this.options.bark.maps = createBarkTextures(this.options.bark.type);
    }
    if (!this.options.leaves.map) {
      this.options.leaves.map = createLeafTexture(this.options.leaves.type);
    }
    this.generate();
  }

  generate() {
    this.#clearLOD();
    this.#generateSkeleton();
    const buffers = this.#meshSkeleton();
    this.branches = buffers.branches;
    this.leaves = buffers.leaves;
    this.createBranchesGeometry();
    this.createLeavesGeometry();
  }

  generateLODs(levels = Tree.defaultLODLevels) {
    this.#clearLOD();
    this.#generateSkeleton();

    const barkMaterial = this.#createBarkMaterial();
    const leafMaterial = this.#createLeafMaterial();

    this.lod = new THREE.LOD();
    this.lod.name = 'TreeLOD';

    const ordered = [...levels].sort((a, b) => (a.distance ?? 0) - (b.distance ?? 0));

    ordered.forEach((level, index) => {
      const buffers = this.#meshSkeleton(level.detail ?? {});
      let branchesMesh, leavesMesh;
      if (index === 0) {
        this.branches = buffers.branches;
        this.leaves = buffers.leaves;
        branchesMesh = this.branchesMesh;
        leavesMesh = this.leavesMesh;
        branchesMesh.geometry.dispose();
        branchesMesh.material.dispose();
        leavesMesh.geometry.dispose();
        leavesMesh.material.dispose();
      } else {
        branchesMesh = new THREE.Mesh();
        leavesMesh = new THREE.Mesh();
      }

      branchesMesh.geometry = this.#buildBufferGeometry(buffers.branches);
      branchesMesh.material = barkMaterial;
      leavesMesh.geometry = this.#buildBufferGeometry(buffers.leaves);
      leavesMesh.material = leafMaterial;

      for (const mesh of [branchesMesh, leavesMesh]) {
        mesh.castShadow = true;
        mesh.receiveShadow = true;
      }

      const group = new THREE.Group();
      group.add(branchesMesh, leavesMesh);
      this.lod.addLevel(group, level.distance ?? 0, level.hysteresis ?? 0);
    });

    this.add(this.lod);
  }

  createGeometry(detail = {}) {
    if (!this.skeleton) this.#generateSkeleton();
    const buffers = this.#meshSkeleton(detail);
    return {
      branches: this.#buildBufferGeometry(buffers.branches),
      leaves: this.#buildBufferGeometry(buffers.leaves),
    };
  }

  dispose() {
    this.#clearLOD();
    this.branchesMesh.geometry?.dispose();
    this.branchesMesh.material?.dispose();
    this.leavesMesh.geometry?.dispose();
    this.leavesMesh.material?.dispose();
  }

  #clearLOD() {
    if (!this.lod) return;
    this.lod.levels.forEach((level) => {
      for (const mesh of level.object.children) {
        if (mesh === this.branchesMesh || mesh === this.leavesMesh) continue;
        mesh.geometry.dispose();
      }
    });
    this.remove(this.lod);
    this.lod = null;
    this.add(this.branchesMesh, this.leavesMesh);
  }

  #generateSkeleton() {
    this.skeleton = { branches: [], leaves: [] };
    this.branchQueue.length = 0;
    this.rng = new RNG(this.options.seed);

    this.branchQueue.push(
      new Branch(
        new THREE.Vector3(),
        new THREE.Euler(),
        this.options.branch.length[0],
        this.options.branch.radius[0],
        0,
        this.options.branch.sections[0],
        this.options.branch.segments[0],
      ),
    );

    while (this.branchQueue.length > 0) {
      const branch = this.branchQueue.shift();
      this.#growBranch(branch);
    }
  }

  #meshSkeleton(detail = {}) {
    const sectionStride = Math.max(1, Math.floor(detail.sectionStride ?? 1));
    const segmentFactor = detail.segmentFactor ?? 1;
    const leafStride = Math.max(1, Math.floor(detail.leafStride ?? 1));
    const leafScale = detail.leafScale ?? 1;
    const billboard = detail.billboard ?? this.options.leaves.billboard;

    const branches = { verts: [], normals: [], indices: [], uvs: [] };
    const leaves = { verts: [], normals: [], indices: [], uvs: [] };

    for (const skeletonBranch of this.skeleton.branches) {
      this.#meshBranch(branches, skeletonBranch, sectionStride, segmentFactor);
    }
    for (let i = 0; i < this.skeleton.leaves.length; i += leafStride) {
      this.#meshLeaf(leaves, this.skeleton.leaves[i], leafScale, billboard);
    }
    return { branches, leaves };
  }

  #growBranch(branch) {
    const sectionOrientation = branch.orientation.clone();
    const sectionOrigin = branch.origin.clone();
    const sectionLength = branch.length / branch.sectionCount;
    const sections = [];

    for (let i = 0; i <= branch.sectionCount; i++) {
      let sectionRadius = branch.radius;
      if (i === branch.sectionCount && branch.level === this.options.branch.levels) {
        sectionRadius = 0.001;
      } else if (this.options.type === TreeType.Deciduous) {
        sectionRadius *= 1 - this.options.branch.taper[branch.level] * (i / branch.sectionCount);
      } else if (this.options.type === TreeType.Evergreen) {
        sectionRadius *= 1 - i / branch.sectionCount;
      }

      sections.push({
        origin: sectionOrigin.clone(),
        orientation: sectionOrientation.clone(),
        radius: Math.max(0.001, sectionRadius),
      });

      sectionOrigin.add(new THREE.Vector3(0, sectionLength, 0).applyEuler(sectionOrientation));

      const gnarliness =
        Math.max(1, 1 / Math.sqrt(Math.max(0.01, sectionRadius))) *
        this.options.branch.gnarliness[branch.level];

      sectionOrientation.x += this.rng.random(gnarliness, -gnarliness);
      sectionOrientation.z += this.rng.random(gnarliness, -gnarliness);

      const qSection = new THREE.Quaternion().setFromEuler(sectionOrientation);
      const qTwist = new THREE.Quaternion().setFromAxisAngle(
        new THREE.Vector3(0, 1, 0),
        this.options.branch.twist[branch.level],
      );
      qSection.multiply(qTwist);

      const sectionUp = new THREE.Vector3(0, 1, 0).applyQuaternion(qSection);
      const target = new THREE.Vector3()
        .copy(this.options.branch.force.direction)
        .normalize();
      const axis = new THREE.Vector3().crossVectors(sectionUp, target);
      const sinFull = axis.length();
      if (sinFull > 1e-6) {
        axis.divideScalar(sinFull);
        const fullAngle = Math.atan2(sinFull, sectionUp.dot(target));
        const step = this.options.branch.force.strength / Math.max(0.05, sectionRadius);
        const clamped = Math.max(-fullAngle, Math.min(fullAngle, step));
        qSection.premultiply(new THREE.Quaternion().setFromAxisAngle(axis, clamped));
      }

      sectionOrientation.setFromQuaternion(qSection);
    }

    this.skeleton.branches.push({
      sections,
      segmentCount: branch.segmentCount,
      baseRadius: branch.radius,
    });

    if (this.options.type === TreeType.Deciduous) {
      const lastSection = sections[sections.length - 1];
      if (branch.level < this.options.branch.levels) {
        this.branchQueue.push(
          new Branch(
            lastSection.origin,
            lastSection.orientation,
            this.options.branch.length[branch.level + 1],
            lastSection.radius,
            branch.level + 1,
            branch.sectionCount,
            branch.segmentCount,
          ),
        );
      } else {
        this.#recordLeaf(lastSection.origin, lastSection.orientation);
      }
    }

    if (branch.level === this.options.branch.levels) {
      this.generateLeaves(sections);
    } else if (branch.level < this.options.branch.levels) {
      this.generateChildBranches(this.options.branch.children[branch.level], branch.level + 1, sections);
    }
  }

  generateChildBranches(count, level, sections) {
    const radialOffset = this.rng.random();
    const startMin = this.options.branch.start[level];
    const heightStep = (1.0 - startMin) / count;
    const angleSlots = this.shuffledIndices(count);

    for (let i = 0; i < count; i++) {
      const childBranchStart = startMin + (i + this.rng.random()) * heightStep;
      const sectionIndex = Math.floor(childBranchStart * (sections.length - 1));
      const sectionA = sections[sectionIndex];
      const sectionB = sectionIndex === sections.length - 1 ? sectionA : sections[sectionIndex + 1];
      const alpha = (childBranchStart - sectionIndex / (sections.length - 1)) / (1 / (sections.length - 1));

      const childBranchOrigin = new THREE.Vector3().lerpVectors(sectionA.origin, sectionB.origin, alpha);
      const childBranchRadius =
        this.options.branch.radius[level] * ((1 - alpha) * sectionA.radius + alpha * sectionB.radius);

      const qA = new THREE.Quaternion().setFromEuler(sectionA.orientation);
      const qB = new THREE.Quaternion().setFromEuler(sectionB.orientation);
      const parentOrientation = new THREE.Euler().setFromQuaternion(qB.slerp(qA, alpha));

      const radialJitter = this.rng.random(0.5, -0.5);
      const radialAngle = 2.0 * Math.PI * (radialOffset + (angleSlots[i] + radialJitter) / count);
      const q1 = new THREE.Quaternion().setFromAxisAngle(
        new THREE.Vector3(1, 0, 0),
        (this.options.branch.angle[level] * Math.PI) / 180,
      );
      const q2 = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), radialAngle);
      const q3 = new THREE.Quaternion().setFromEuler(parentOrientation);
      const childBranchOrientation = new THREE.Euler().setFromQuaternion(q3.multiply(q2.multiply(q1)));

      const childBranchLength =
        this.options.branch.length[level] *
        (this.options.type === TreeType.Evergreen ? 1.0 - childBranchStart : 1.0);

      this.branchQueue.push(
        new Branch(
          childBranchOrigin,
          childBranchOrientation,
          childBranchLength,
          childBranchRadius,
          level,
          this.options.branch.sections[level],
          this.options.branch.segments[level],
        ),
      );
    }
  }

  generateLeaves(sections) {
    const radialOffset = this.rng.random();
    const count = this.options.leaves.count;
    const startMin = this.options.leaves.start;
    const heightStep = (1.0 - startMin) / count;
    const angleSlots = this.shuffledIndices(count);

    for (let i = 0; i < count; i++) {
      const leafStart = startMin + (i + this.rng.random()) * heightStep;
      const sectionIndex = Math.floor(leafStart * (sections.length - 1));
      const sectionA = sections[sectionIndex];
      const sectionB = sectionIndex === sections.length - 1 ? sectionA : sections[sectionIndex + 1];
      const alpha = (leafStart - sectionIndex / (sections.length - 1)) / (1 / (sections.length - 1));

      const leafOrigin = new THREE.Vector3().lerpVectors(sectionA.origin, sectionB.origin, alpha);
      const qA = new THREE.Quaternion().setFromEuler(sectionA.orientation);
      const qB = new THREE.Quaternion().setFromEuler(sectionB.orientation);
      const parentOrientation = new THREE.Euler().setFromQuaternion(qB.slerp(qA, alpha));

      const radialJitter = this.rng.random(0.5, -0.5);
      const radialAngle = 2.0 * Math.PI * (radialOffset + (angleSlots[i] + radialJitter) / count);
      const q1 = new THREE.Quaternion().setFromAxisAngle(
        new THREE.Vector3(1, 0, 0),
        (this.options.leaves.angle * Math.PI) / 180,
      );
      const q2 = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), radialAngle);
      const q3 = new THREE.Quaternion().setFromEuler(parentOrientation);
      const leafOrientation = new THREE.Euler().setFromQuaternion(q3.multiply(q2.multiply(q1)));

      this.#recordLeaf(leafOrigin, leafOrientation);
    }
  }

  #recordLeaf(origin, orientation) {
    const size =
      this.options.leaves.size *
      (1 + this.rng.random(this.options.leaves.sizeVariance, -this.options.leaves.sizeVariance));
    this.skeleton.leaves.push({
      origin: origin.clone(),
      orientation: orientation.clone(),
      size,
    });
  }

  #meshLeaf(buffers, leaf, scale, billboard) {
    let i = buffers.verts.length / 3;
    const { origin, orientation } = leaf;
    const leafSize = leaf.size * scale;
    const W = leafSize;
    const L = leafSize;

    const createLeaf = (rotation) => {
      const rotEuler = new THREE.Euler(0, rotation, 0);
      const v = [
        new THREE.Vector3(-W / 2, L, 0),
        new THREE.Vector3(-W / 2, 0, 0),
        new THREE.Vector3(W / 2, 0, 0),
        new THREE.Vector3(W / 2, L, 0),
      ].map((p) => p.applyEuler(rotEuler).applyEuler(orientation).add(origin));

      buffers.verts.push(
        v[0].x, v[0].y, v[0].z,
        v[1].x, v[1].y, v[1].z,
        v[2].x, v[2].y, v[2].z,
        v[3].x, v[3].y, v[3].z,
      );

      const n = new THREE.Vector3(0, 0, 1).applyEuler(orientation);
      const rounded = this.options.leaves.roundedNormals;
      const n1 = rounded ? new THREE.Vector3().copy(n).add(v[0]).sub(origin).normalize() : n;
      const n2 = rounded ? new THREE.Vector3().copy(n).add(v[1]).sub(origin).normalize() : n;
      const n3 = rounded ? new THREE.Vector3().copy(n).add(v[2]).sub(origin).normalize() : n;
      const n4 = rounded ? new THREE.Vector3().copy(n).add(v[3]).sub(origin).normalize() : n;

      buffers.normals.push(
        n1.x, n1.y, n1.z,
        n2.x, n2.y, n2.z,
        n3.x, n3.y, n3.z,
        n4.x, n4.y, n4.z,
      );
      buffers.uvs.push(0, 1, 0, 0, 1, 0, 1, 1);
      buffers.indices.push(i, i + 1, i + 2, i, i + 2, i + 3);
      i += 4;
    };

    createLeaf(0);
    if (billboard === Billboard.Double) createLeaf(Math.PI / 2);
  }

  shuffledIndices(count) {
    const arr = Array.from({ length: count }, (_, k) => k);
    for (let k = count - 1; k > 0; k--) {
      const r = Math.floor(this.rng.random() * (k + 1));
      [arr[k], arr[r]] = [arr[r], arr[k]];
    }
    return arr;
  }

  #meshBranch(buffers, skeletonBranch, sectionStride, segmentFactor) {
    const { sections, segmentCount, baseRadius } = skeletonBranch;
    const segments = Math.max(3, Math.round(segmentCount * segmentFactor));
    const wrapsX = Math.max(1, Math.round(baseRadius * this.options.bark.textureScale.x));

    const sampled = [];
    for (let i = 0; i < sections.length; i += sectionStride) sampled.push(sections[i]);
    if ((sections.length - 1) % sectionStride !== 0) sampled.push(sections[sections.length - 1]);

    const indexOffset = buffers.verts.length / 3;

    for (let k = 0; k < sampled.length; k++) {
      const section = sampled[k];
      let first;
      for (let j = 0; j < segments; j++) {
        const angle = (2.0 * Math.PI * j) / segments;
        const vertex = new THREE.Vector3(Math.cos(angle), 0, Math.sin(angle))
          .multiplyScalar(section.radius)
          .applyEuler(section.orientation)
          .add(section.origin);
        const normal = new THREE.Vector3(Math.cos(angle), 0, Math.sin(angle))
          .applyEuler(section.orientation)
          .normalize();
        const u = (j / segments) * wrapsX;
        const v = k % 2 === 0 ? 0 : 1;

        buffers.verts.push(vertex.x, vertex.y, vertex.z);
        buffers.normals.push(normal.x, normal.y, normal.z);
        buffers.uvs.push(u, v);

        if (j === 0) first = { vertex, normal, v };
      }
      buffers.verts.push(first.vertex.x, first.vertex.y, first.vertex.z);
      buffers.normals.push(first.normal.x, first.normal.y, first.normal.z);
      buffers.uvs.push(wrapsX, first.v);
    }

    const N = segments + 1;
    for (let i = 0; i < sampled.length - 1; i++) {
      for (let j = 0; j < segments; j++) {
        const v1 = indexOffset + i * N + j;
        const v2 = indexOffset + i * N + (j + 1);
        const v3 = v1 + N;
        const v4 = v2 + N;
        buffers.indices.push(v1, v3, v2, v2, v3, v4);
      }
    }
  }

  #buildBufferGeometry(buffers) {
    const g = new THREE.BufferGeometry();
    const vertCount = buffers.verts.length / 3;
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(buffers.verts), 3));
    g.setAttribute('normal', new THREE.BufferAttribute(new Float32Array(buffers.normals), 3));
    g.setAttribute('uv', new THREE.BufferAttribute(new Float32Array(buffers.uvs), 2));
    const IndexArray = vertCount > 65535 ? Uint32Array : Uint16Array;
    g.setIndex(new THREE.BufferAttribute(new IndexArray(buffers.indices), 1));
    g.computeBoundingSphere();
    return g;
  }

  #createBarkMaterial() {
    const mat = new THREE.MeshStandardMaterial({
      name: 'branches',
      flatShading: this.options.bark.flatShading,
      color: new THREE.Color(this.options.bark.tint),
      metalness: 0.0,
      roughness: 0.92,
    });

    if (this.options.bark.textured) {
      const scale = this.options.bark.textureScale;
      const maps = this.options.bark.maps;
      const apply = (texture) => {
        if (!texture) return null;
        texture.wrapS = THREE.RepeatWrapping;
        texture.wrapT = THREE.RepeatWrapping;
        texture.repeat.x = 1;
        texture.repeat.y = 1 / scale.y;
        return texture;
      };
      if (maps.color) mat.map = apply(maps.color);
      if (maps.ao) mat.aoMap = apply(maps.ao);
      if (maps.normal) mat.normalMap = apply(maps.normal);
      if (maps.roughness) {
        mat.roughnessMap = apply(maps.roughness);
        mat.metalnessMap = mat.roughnessMap;
      }
    }
    return mat;
  }

  createBranchesGeometry() {
    this.branchesMesh.geometry.dispose();
    this.branchesMesh.geometry = this.#buildBufferGeometry(this.branches);
    this.branchesMesh.material.dispose();
    this.branchesMesh.material = this.#createBarkMaterial();
    this.branchesMesh.castShadow = true;
    this.branchesMesh.receiveShadow = true;
  }

  #createLeafMaterial() {
    const mat = new THREE.MeshStandardMaterial({
      name: 'leaves',
      map: this.options.leaves.map ?? null,
      color: new THREE.Color(this.options.leaves.tint),
      side: THREE.DoubleSide,
      alphaTest: this.options.leaves.alphaTest,
      metalness: 0.0,
      roughness: 0.84,
      dithering: true,
    });

    const initialWind = this.windStrength;
    mat.onBeforeCompile = (shader) => {
      shader.uniforms.uTime = { value: 0 };
      shader.uniforms.uWindStrength = {
        value: new THREE.Vector3(0.55 * initialWind, 0.1 * initialWind, 0.45 * initialWind),
      };
      shader.uniforms.uWindFrequency = { value: 1.1 };
      shader.uniforms.uWindScale = { value: 45 };
      shader.uniforms.uCustomNormals = { value: this.options.leaves.roundedNormals };

      shader.vertexShader =
        `
        uniform float uTime;
        uniform vec3 uWindStrength;
        uniform float uWindFrequency;
        uniform float uWindScale;
        ` + shader.vertexShader;

      shader.vertexShader = shader.vertexShader.replace(
        `void main() {`,
        `
        vec3 ezMod289(vec3 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
        vec4 ezMod289(vec4 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
        vec4 ezPermute(vec4 x) { return ezMod289(((x * 34.0) + 1.0) * x); }
        vec4 ezTaylorInvSqrt(vec4 r) { return 1.79284291400159 - 0.85373472095314 * r; }

        float ezSimplex3(vec3 v) {
          const vec2 C = vec2(1.0 / 6.0, 1.0 / 3.0);
          const vec4 D = vec4(0.0, 0.5, 1.0, 2.0);
          vec3 i  = floor(v + dot(v, C.yyy));
          vec3 x0 = v - i + dot(i, C.xxx);
          vec3 g = step(x0.yzx, x0.xyz);
          vec3 l = 1.0 - g;
          vec3 i1 = min(g.xyz, l.zxy);
          vec3 i2 = max(g.xyz, l.zxy);
          vec3 x1 = x0 - i1 + C.xxx;
          vec3 x2 = x0 - i2 + C.yyy;
          vec3 x3 = x0 - D.yyy;
          i = ezMod289(i);
          vec4 p = ezPermute(ezPermute(ezPermute(
            i.z + vec4(0.0, i1.z, i2.z, 1.0))
            + i.y + vec4(0.0, i1.y, i2.y, 1.0))
            + i.x + vec4(0.0, i1.x, i2.x, 1.0));
          float n_ = 0.142857142857;
          vec3 ns = n_ * D.wyz - D.xzx;
          vec4 j = p - 49.0 * floor(p * ns.z * ns.z);
          vec4 x_ = floor(j * ns.z);
          vec4 y_ = floor(j - 7.0 * x_);
          vec4 x = x_ * ns.x + ns.yyyy;
          vec4 y = y_ * ns.x + ns.yyyy;
          vec4 h = 1.0 - abs(x) - abs(y);
          vec4 b0 = vec4(x.xy, y.xy);
          vec4 b1 = vec4(x.zw, y.zw);
          vec4 s0 = floor(b0) * 2.0 + 1.0;
          vec4 s1 = floor(b1) * 2.0 + 1.0;
          vec4 sh = -step(h, vec4(0.0));
          vec4 a0 = b0.xzyw + s0.xzyw * sh.xxyy;
          vec4 a1 = b1.xzyw + s1.xzyw * sh.zzww;
          vec3 g0 = vec3(a0.xy, h.x);
          vec3 g1 = vec3(a0.zw, h.y);
          vec3 g2 = vec3(a1.xy, h.z);
          vec3 g3 = vec3(a1.zw, h.w);
          vec4 norm = ezTaylorInvSqrt(vec4(dot(g0, g0), dot(g1, g1), dot(g2, g2), dot(g3, g3)));
          g0 *= norm.x; g1 *= norm.y; g2 *= norm.z; g3 *= norm.w;
          vec4 m = max(0.6 - vec4(dot(x0, x0), dot(x1, x1), dot(x2, x2), dot(x3, x3)), 0.0);
          m = m * m;
          return 42.0 * dot(m * m, vec4(dot(g0, x0), dot(g1, x1), dot(g2, x2), dot(g3, x3)));
        }

        void main() {`,
      );

      shader.vertexShader = shader.vertexShader.replace(
        `#include <project_vertex>`,
        `
        vec4 mvPosition = vec4(transformed, 1.0);
        float windOffset = 6.2831853 * ezSimplex3(mvPosition.xyz / uWindScale);
        vec3 windSway = uv.y * uWindStrength * (
          0.5 * sin(uTime * uWindFrequency + windOffset) +
          0.3 * sin(2.0 * uTime * uWindFrequency + 1.3 * windOffset) +
          0.2 * sin(5.0 * uTime * uWindFrequency + 1.5 * windOffset)
        );
        mvPosition.xyz += windSway;
        mvPosition = modelViewMatrix * mvPosition;
        gl_Position = projectionMatrix * mvPosition;
        `,
      );

      shader.fragmentShader =
        `uniform bool uCustomNormals;\n` +
        shader.fragmentShader.replace(
          '#include <normal_fragment_begin>',
          THREE.ShaderChunk.normal_fragment_begin.replace(
            'normal *= faceDirection;',
            'if (!uCustomNormals) { normal *= faceDirection; }',
          ),
        );

      // Non-enumerable so GLTFExporter JSON serialization skips the live shader object.
      Object.defineProperty(mat.userData, 'shader', {
        value: shader,
        configurable: true,
        enumerable: false,
      });
    };

    return mat;
  }

  createLeavesGeometry() {
    this.leavesMesh.geometry.dispose();
    this.leavesMesh.geometry = this.#buildBufferGeometry(this.leaves);
    this.leavesMesh.material.dispose();
    this.leavesMesh.material = this.#createLeafMaterial();
    this.leavesMesh.castShadow = true;
    this.leavesMesh.receiveShadow = true;
  }

  get vertexCount() {
    return (this.branches.verts.length + this.leaves.verts.length) / 3;
  }

  get triangleCount() {
    return (this.branches.indices.length + this.leaves.indices.length) / 3;
  }
}

export function createPresetTree(presetName = 'oak', overrides = null) {
  const tree = new Tree();
  tree.loadPreset(presetName, overrides);
  return tree;
}

export async function exportTreeGLB(tree, filename = 'ez-tree.glb') {
  const exporter = new GLTFExporter();
  const buffer = await exporter.parseAsync(tree, { binary: true });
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
