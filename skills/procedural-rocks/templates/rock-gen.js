// Procedural rock, cliff, strata and MarchingCubes SDF formation generator for Three.js (WebGL2).
// Erosion, noise, columnar and boulder techniques ported from reed-soul/SeedRock (MIT, commit ba753d5),
// paired with Three.js MarchingCubes SDF sculpting (MIT) and direct GLTFExporter .glb export.
import * as THREE from 'three';
import { mergeGeometries, mergeVertices } from 'three/addons/utils/BufferGeometryUtils.js';
import { MarchingCubes } from 'three/addons/objects/MarchingCubes.js';
import { GLTFExporter } from 'three/addons/exporters/GLTFExporter.js';

/* ============================================================================
   DETERMINISTIC RNG, 3D GRADIENT NOISE & 3D WORLEY VORONOI FRACTURE
   ============================================================================ */

function hashSeed(input) {
  const s = String(input ?? 'seedrock');
  let h = 2166136261 >>> 0;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

export class Rng {
  constructor(seed = 1) {
    this.state = typeof seed === 'number' ? (seed >>> 0) || 1 : hashSeed(seed) || 1;
  }
  next() {
    let t = (this.state += 0x6d2b79f5);
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }
  range(min, max) {
    return min + this.next() * (max - min);
  }
  vary(base, spread) {
    return base + (this.next() * 2 - 1) * spread;
  }
  int(min, max) {
    return Math.floor(this.range(min, max + 1));
  }
  clone() {
    const c = new Rng(1);
    c.state = this.state;
    return c;
  }
}

const GRAD3 = [
  [1, 1, 0], [-1, 1, 0], [1, -1, 0], [-1, -1, 0],
  [1, 0, 1], [-1, 0, 1], [1, 0, -1], [-1, 0, -1],
  [0, 1, 1], [0, -1, 1], [0, 1, -1], [0, -1, -1],
];

const fade = (t) => t * t * t * (t * (t * 6 - 15) + 10);
const mix = (a, b, t) => a + (b - a) * t;
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const smoothstep = (e0, e1, x) => {
  const t = clamp((x - e0) / (e1 - e0), 0, 1);
  return t * t * (3 - 2 * t);
};

export function makeNoise3D(seed = 1) {
  const perm = new Uint8Array(512);
  const p = new Uint8Array(256);
  let s = (typeof seed === 'number' ? seed : hashSeed(seed)) >>> 0;
  for (let i = 0; i < 256; i++) p[i] = i;
  for (let i = 255; i > 0; i--) {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    const j = s % (i + 1);
    const tmp = p[i];
    p[i] = p[j];
    p[j] = tmp;
  }
  for (let i = 0; i < 512; i++) perm[i] = p[i & 255];

  function grad(hash, x, y, z) {
    const g = GRAD3[hash % 12];
    return g[0] * x + g[1] * y + g[2] * z;
  }

  function noise(x, y, z) {
    const X = Math.floor(x) & 255;
    const Y = Math.floor(y) & 255;
    const Z = Math.floor(z) & 255;
    x -= Math.floor(x);
    y -= Math.floor(y);
    z -= Math.floor(z);
    const u = fade(x);
    const v = fade(y);
    const w = fade(z);
    const A = perm[X] + Y;
    const AA = perm[A] + Z;
    const AB = perm[A + 1] + Z;
    const B = perm[X + 1] + Y;
    const BA = perm[B] + Z;
    const BB = perm[B + 1] + Z;
    return mix(
      mix(
        mix(grad(perm[AA], x, y, z), grad(perm[BA], x - 1, y, z), u),
        mix(grad(perm[AB], x, y - 1, z), grad(perm[BB], x - 1, y - 1, z), u),
        v
      ),
      mix(
        mix(grad(perm[AA + 1], x, y, z - 1), grad(perm[BA + 1], x - 1, y, z - 1), u),
        mix(grad(perm[AB + 1], x, y - 1, z - 1), grad(perm[BB + 1], x - 1, y - 1, z - 1), u),
        v
      ),
      w
    );
  }

  function fbm(x, y, z, octaves = 4, lacunarity = 2.05, gain = 0.5) {
    let amp = 1;
    let freq = 1;
    let sum = 0;
    let norm = 0;
    for (let i = 0; i < octaves; i++) {
      sum += noise(x * freq, y * freq, z * freq) * amp;
      norm += amp;
      amp *= gain;
      freq *= lacunarity;
    }
    return sum / norm;
  }

  function ridged(x, y, z, octaves = 4, lacunarity = 2.05, gain = 0.5) {
    let amp = 1;
    let freq = 1;
    let sum = 0;
    let norm = 0;
    for (let i = 0; i < octaves; i++) {
      const n = 1 - Math.abs(noise(x * freq, y * freq, z * freq));
      sum += n * n * amp;
      norm += amp;
      amp *= gain;
      freq *= lacunarity;
    }
    return sum / norm;
  }

  return { noise, fbm, ridged };
}

function hash3(ix, iy, iz, seed) {
  let h = Math.imul(ix | 0, 374761393) ^ Math.imul(iy | 0, 668265263) ^ Math.imul(iz | 0, 2147483647) ^ (seed >>> 0);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return (h ^ (h >>> 16)) >>> 0;
}

/** 3D Worley cellular noise returning { f1, f2, edge: f2 - f1 } for Voronoi rock fractures. */
export function worley3D(x, y, z, seed = 1) {
  const ix = Math.floor(x);
  const iy = Math.floor(y);
  const iz = Math.floor(z);
  let f1 = 1e9;
  let f2 = 1e9;
  for (let dz = -1; dz <= 1; dz++) {
    for (let dy = -1; dy <= 1; dy++) {
      for (let dx = -1; dx <= 1; dx++) {
        const cx = ix + dx;
        const cy = iy + dy;
        const cz = iz + dz;
        const jx = hash3(cx, cy, cz, seed) / 4294967296;
        const jy = hash3(cx, cy, cz, seed ^ 0x9e3779b9) / 4294967296;
        const jz = hash3(cx, cy, cz, seed ^ 0x85ebca6b) / 4294967296;
        const px = cx + jx - x;
        const py = cy + jy - y;
        const pz = cz + jz - z;
        const d2 = px * px + py * py + pz * pz;
        if (d2 < f1) {
          f2 = f1;
          f1 = d2;
        } else if (d2 < f2) {
          f2 = d2;
        }
      }
    }
  }
  const s1 = Math.sqrt(f1);
  const s2 = Math.sqrt(f2);
  return { f1: s1, f2: s2, edge: s2 - s1 };
}

/* ============================================================================
   MESH EROSION PIPELINE (PORTED FROM SEEDROCK, WEBGL2 PLAIN THREE.JS)
   ============================================================================ */

const _v = new THREE.Vector3();
const _n = new THREE.Vector3();
const _a = new THREE.Vector3();
const _b = new THREE.Vector3();

function buildAdjacency(geo) {
  const pos = geo.attributes.position;
  const count = pos.count;
  const neighbors = Array.from({ length: count }, () => []);
  const index = geo.index;
  if (index) {
    for (let i = 0; i < index.count; i += 3) {
      const a = index.getX(i);
      const b = index.getX(i + 1);
      const c = index.getX(i + 2);
      neighbors[a].push(b, c);
      neighbors[b].push(a, c);
      neighbors[c].push(a, b);
    }
  } else {
    for (let i = 0; i < count; i += 3) {
      neighbors[i].push(i + 1, i + 2);
      neighbors[i + 1].push(i, i + 2);
      neighbors[i + 2].push(i, i + 1);
    }
  }
  for (let i = 0; i < count; i++) {
    neighbors[i] = [...new Set(neighbors[i])];
  }
  return { neighbors, count };
}

/** 3D steepest-descent thermal erosion: steep faces shed material downhill. */
export function thermalErode(positions, neighbors, count, params = {}) {
  const iterations = params.iterations ?? 8;
  const talus = params.talus ?? 0.045;
  const rate = params.rate ?? 0.28;
  const deltas = new Float32Array(count * 3);

  for (let iter = 0; iter < iterations; iter++) {
    deltas.fill(0);
    for (let i = 0; i < count; i++) {
      const ix = i * 3;
      _a.set(positions[ix], positions[ix + 1], positions[ix + 2]);
      const nbrs = neighbors[i];
      for (const j of nbrs) {
        const jx = j * 3;
        _b.set(positions[jx], positions[jx + 1], positions[jx + 2]);
        const yDiff = _a.y - _b.y;
        if (yDiff <= talus) continue;
        _n.copy(_b).sub(_a);
        const segLen = _n.length();
        if (segLen < 1e-9) continue;
        _n.multiplyScalar(1 / segLen);
        const transfer = (yDiff - talus) * rate * 0.5;
        deltas[ix] += _n.x * transfer;
        deltas[ix + 1] += _n.y * transfer;
        deltas[ix + 2] += _n.z * transfer;
        deltas[jx] -= _n.x * transfer;
        deltas[jx + 1] -= _n.y * transfer;
        deltas[jx + 2] -= _n.z * transfer;
      }
    }
    for (let i = 0; i < count * 3; i++) positions[i] += deltas[i];
  }
}

/** Hydraulic erosion: water droplets carve shallow runnels downhill. */
export function hydraulicErode(positions, neighbors, count, rng, params = {}) {
  const droplets = params.droplets ?? 65;
  const steps = params.steps ?? 20;
  const erosion = params.erosion ?? 0.18;
  const deposit = params.deposit ?? 0.1;
  const sediment = new Float32Array(count);

  for (let d = 0; d < droplets; d++) {
    let idx = rng.int(0, count - 1);
    let water = 1;
    let s = 0;
    for (let step = 0; step < steps; step++) {
      const ix = idx * 3;
      const curY = positions[ix + 1];
      const nbrs = neighbors[idx];
      if (!nbrs.length) break;
      let lowest = idx;
      let lowestY = curY;
      for (const j of nbrs) {
        const y = positions[j * 3 + 1];
        if (y < lowestY) { lowestY = y; lowest = j; }
      }
      if (lowest === idx) {
        const carry = s * deposit;
        sediment[idx] += carry;
        s -= carry;
        break;
      }
      const heightDiff = curY - lowestY;
      const cap = Math.max(heightDiff, 0.001) * water;
      const erodeAmt = Math.min((cap - s) * erosion, heightDiff * 0.45);
      if (erodeAmt > 0) {
        positions[ix + 1] -= erodeAmt;
        s += erodeAmt;
      } else {
        const dep = (s - cap) * deposit;
        if (dep > 0) {
          positions[ix + 1] += dep;
          s -= dep;
        }
      }
      idx = lowest;
      water *= 0.95;
      if (water < 0.06) break;
    }
  }
  for (let i = 0; i < count; i++) {
    if (sediment[i] > 0) positions[i * 3 + 1] += sediment[i] * 0.14;
  }
}

/** Edge wear: subtly bevels high-curvature protruding ridges. */
export function edgeWear(positions, neighbors, count, strength = 0.05) {
  const deltas = new Float32Array(count * 3);
  for (let i = 0; i < count; i++) {
    const ix = i * 3;
    _v.set(positions[ix], positions[ix + 1], positions[ix + 2]);
    if (_v.lengthSq() < 1e-9) continue;
    _n.copy(_v).normalize();
    const nbrs = neighbors[i];
    if (nbrs.length < 2) continue;
    let curv = 0;
    for (const j of nbrs) {
      const jx = j * 3;
      _a.set(positions[jx], positions[jx + 1], positions[jx + 2]);
      if (_a.lengthSq() < 1e-9) continue;
      _a.normalize();
      curv += 1 - _n.dot(_a);
    }
    curv /= nbrs.length;
    const wear = curv * strength;
    deltas[ix] -= _n.x * wear;
    deltas[ix + 1] -= _n.y * wear;
    deltas[ix + 2] -= _n.z * wear;
  }
  for (let i = 0; i < count * 3; i++) positions[i] += deltas[i];
}

export function applyErosion(geo, erosionStrength = 0.5, rng = new Rng(1)) {
  if (erosionStrength <= 0.01) {
    geo.computeVertexNormals();
    return geo;
  }
  const welded = mergeVertices(geo, 1e-4);
  if (welded !== geo) geo.copy(welded);
  const { neighbors, count } = buildAdjacency(geo);
  const pos = geo.attributes.position.array;

  thermalErode(pos, neighbors, count, {
    iterations: Math.max(2, Math.round(6 * erosionStrength)),
    talus: 0.05,
    rate: 0.22 * erosionStrength,
  });
  hydraulicErode(pos, neighbors, count, rng, {
    droplets: Math.round(60 * erosionStrength),
    steps: 18,
    erosion: 0.16 * erosionStrength,
    deposit: 0.09,
  });
  edgeWear(pos, neighbors, count, 0.045 * erosionStrength);

  geo.attributes.position.needsUpdate = true;
  geo.computeVertexNormals();
  return geo;
}

/* ============================================================================
   GEOLOGICAL VERTEX COLOR BAKING (STRATA + CREVICE AO + SLOPE MOSS)
   ============================================================================ */

export const ROCK_PALETTES = {
  coastal: { base: '#7f7a71', dark: '#464542', strata: '#a6967d', moss: '#4c7138', lichen: '#8c976b' },
  basalt: { base: '#4c5157', dark: '#292c31', strata: '#63686f', moss: '#426a36', lichen: '#7c8a62' },
  sandstone: { base: '#b08660', dark: '#6d4b34', strata: '#cfa982', moss: '#5c7742', lichen: '#9b9e6c' },
  granite: { base: '#8c8a84', dark: '#54534f', strata: '#aba69c', moss: '#4c733d', lichen: '#8f9b74' },
};

export function bakeRockVertexColors(geo, opts = {}) {
  const pal = typeof opts.palette === 'string'
    ? (ROCK_PALETTES[opts.palette] || ROCK_PALETTES.coastal)
    : (opts.palette || ROCK_PALETTES.coastal);
  const strata = opts.strata ?? 0.55;
  const moss = opts.moss ?? 0.55;
  const seed = opts.seed ?? 42;
  const noise = makeNoise3D(hashSeed(`col:${seed}`));

  if (!geo.attributes.normal) geo.computeVertexNormals();
  geo.computeBoundingBox();
  const bb = geo.boundingBox;
  const heightSpan = Math.max(0.2, bb.max.y - bb.min.y);

  const pos = geo.attributes.position;
  const norm = geo.attributes.normal;
  const colors = new Float32Array(pos.count * 3);

  const cBase = new THREE.Color(pal.base);
  const cDark = new THREE.Color(pal.dark);
  const cStrata = new THREE.Color(pal.strata);
  const cMoss = new THREE.Color(pal.moss);
  const cLichen = new THREE.Color(pal.lichen);
  const col = new THREE.Color();

  for (let i = 0; i < pos.count; i++) {
    const x = pos.getX(i);
    const y = pos.getY(i);
    const z = pos.getZ(i);
    const nx = norm.getX(i);
    const ny = norm.getY(i);
    const nz = norm.getZ(i);

    const hNorm = clamp((y - bb.min.y) / heightSpan, 0, 1);
    const grain = noise.fbm(x * 1.4, y * 1.4, z * 1.4, 3, 2.1, 0.5) * 0.5 + 0.5;
    const w = worley3D(x * 1.15, y * 1.15, z * 1.15, hashSeed(`w:${seed}`));
    const crack = 1 - smoothstep(0.02, 0.24, w.edge);

    // Horizontal warped sedimentary strata bands
    const warp = noise.noise(x * 0.45, y * 0.35, z * 0.45) * 0.45;
    const band = Math.sin((y * 4.2 + warp * 2.4) * Math.PI) * 0.5 + 0.5;
    const strataMix = clamp(band * strata * 0.85, 0, 1);

    col.copy(cBase).lerp(cStrata, strataMix);
    col.lerp(cDark, clamp((1 - grain) * 0.42 + crack * 0.45 + (1 - hNorm) * 0.28, 0, 0.78));

    // Upward-facing moss and sunlit lichen cap
    if (moss > 0.01) {
      const mossNoise = noise.fbm(x * 1.1 + 7.2, y * 0.6, z * 1.1 - 3.4, 3, 2.0, 0.5) * 0.5 + 0.5;
      const slopeMask = smoothstep(0.42, 0.82, ny);
      const heightMask = smoothstep(0.14, 0.55, hNorm);
      const mossMask = clamp(slopeMask * heightMask * (0.35 + mossNoise * 0.95) * moss, 0, 0.95);
      const lichenMask = clamp(smoothstep(0.25, 0.75, ny) * smoothstep(0.55, 0.85, mossNoise) * moss * 0.45, 0, 0.5);
      col.lerp(cLichen, lichenMask);
      col.lerp(cMoss, mossMask);
    }

    // Subtle underside cavity darkening
    const ao = 0.72 + 0.28 * clamp(ny * 0.5 + 0.5, 0, 1);
    col.multiplyScalar(ao);

    colors[i * 3] = col.r;
    colors[i * 3 + 1] = col.g;
    colors[i * 3 + 2] = col.b;
  }

  geo.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  return geo;
}

/* ============================================================================
   1. EROSION-SCULPTED BOULDERS, BASALT COLUMNS & STRATIFIED CLIFFS
   ============================================================================ */

/** Create an erosion-sculpted boulder with Voronoi angularity, strata and moss. */
export function createBoulderGeometry(opts = {}) {
  const seed = opts.seed ?? 101;
  const radius = opts.radius ?? 1.6;
  const detail = opts.detail ?? 4;
  const angularity = clamp(opts.angularity ?? 0.55, 0, 1);
  const strata = clamp(opts.strata ?? 0.5, 0, 1);
  const erosion = clamp(opts.erosion ?? 0.45, 0, 1);
  const moss = clamp(opts.moss ?? 0.55, 0, 1);
  const stretch = opts.stretch || [1.18, 0.82, 1.05];

  const rng = new Rng(`boulder:${seed}`);
  const noise = makeNoise3D(rng.int(1, 999999));
  const worleySeed = rng.int(1, 999999);

  const geo = mergeVertices(new THREE.IcosahedronGeometry(radius, detail), 1e-4);
  const pos = geo.attributes.position;
  const ox = rng.range(-4, 4);
  const oy = rng.range(-4, 4);
  const oz = rng.range(-4, 4);

  for (let i = 0; i < pos.count; i++) {
    _v.set(pos.getX(i), pos.getY(i), pos.getZ(i));
    const len = _v.length() || 1e-6;
    const dx = _v.x / len;
    const dy = _v.y / len;
    const dz = _v.z / len;

    const nx = dx * 1.45 + ox;
    const ny = dy * 1.45 + oy;
    const nz = dz * 1.45 + oz;

    const fbmVal = noise.fbm(nx, ny, nz, 4, 2.05, 0.5);
    const ridgedVal = noise.ridged(nx * 1.25, ny * 1.25, nz * 1.25, 3, 2.1, 0.5) * 2 - 1;
    const w = worley3D(nx * 1.35, ny * 1.35, nz * 1.35, worleySeed);

    // Voronoi cleavage planes flatten faces when angularity is high
    const facet = (w.f2 - w.f1) * 0.45 - 0.14;
    let disp = mix(fbmVal * 0.34, ridgedVal * 0.24 + facet * 0.52, angularity);

    // Sedimentary horizontal strata shelves
    if (strata > 0.01) {
      const sy = dy * 4.5 + fbmVal * 0.55;
      const shelf = Math.sin(sy * Math.PI) * 0.075 + Math.sin(sy * Math.PI * 2.0) * 0.03;
      disp += shelf * strata * (1 - Math.abs(dy) * 0.55);
    }

    disp += noise.noise(nx * 3.8, ny * 3.8, nz * 3.8) * 0.04;
    const r = radius * (1 + disp);
    let px = dx * r * stretch[0];
    let py = dy * r * stretch[1];
    let pz = dz * r * stretch[2];

    // Gently flatten underside so boulders sit naturally on terrain
    if (py < -radius * stretch[1] * 0.52) {
      py = mix(py, -radius * stretch[1] * 0.52, 0.65);
    }
    pos.setXYZ(i, px, py, pz);
  }

  pos.needsUpdate = true;
  applyErosion(geo, erosion, rng);
  geo.computeBoundingBox();
  geo.translate(0, -geo.boundingBox.min.y, 0);
  bakeRockVertexColors(geo, { seed, strata, moss, palette: opts.palette || 'coastal' });
  geo.computeBoundingBox();
  geo.computeBoundingSphere();
  return geo;
}

/** Create a hexagonal/polygonal basalt cliff column cluster with fractured tops. */
export function createCliffColumnGeometry(opts = {}) {
  const seed = opts.seed ?? 202;
  const radius = opts.radius ?? 2.2;
  const height = opts.height ?? 4.8;
  const count = opts.columns ?? 9;
  const strata = clamp(opts.strata ?? 0.55, 0, 1);
  const moss = clamp(opts.moss ?? 0.55, 0, 1);

  const rng = new Rng(`columns:${seed}`);
  const noise = makeNoise3D(rng.int(1, 999999));
  const colR = radius * 0.26;

  // Hexagonal close-pack centres (SeedRock columnar layout)
  const centres = [[0, 0]];
  for (let i = 0; i < 6; i++) {
    const a = (i / 6) * Math.PI * 2;
    centres.push([Math.cos(a) * colR * 1.62, Math.sin(a) * colR * 1.62]);
  }
  for (let i = 0; i < 6; i++) {
    const a = (i / 6) * Math.PI * 2 + Math.PI / 6;
    centres.push([Math.cos(a) * colR * 3.05, Math.sin(a) * colR * 3.05]);
  }

  const geos = [];
  const mat4 = new THREE.Matrix4();
  const quat = new THREE.Quaternion();
  const euler = new THREE.Euler();
  const posV = new THREE.Vector3();
  const oneV = new THREE.Vector3(1, 1, 1);

  for (let c = 0; c < Math.min(count, centres.length); c++) {
    const [cx, cz] = centres[c];
    const distNorm = Math.hypot(cx, cz) / Math.max(0.1, colR * 3.2);
    const h = height * (1.08 - distNorm * 0.42) * rng.range(0.75, 1.15);
    const r = colR * rng.range(0.84, 1.12);
    const colGeo = new THREE.CylinderGeometry(r * 0.88, r * 1.04, h, 6, 10);
    colGeo.translate(0, h * 0.5, 0);

    // Subtle geological strata notches + fractured sloped top
    const p = colGeo.attributes.position;
    const tiltX = rng.vary(0, 0.14);
    const tiltZ = rng.vary(0, 0.14);
    for (let i = 0; i < p.count; i++) {
      let x = p.getX(i);
      let y = p.getY(i);
      let z = p.getZ(i);
      const fracY = y / h;
      const nVal = noise.noise(x * 1.4 + c * 2.1, y * 0.9, z * 1.4 - c * 1.3);
      const step = Math.sin(y * 3.4 + nVal * 1.4) * 0.045 * strata;
      const radMul = 1 + nVal * 0.08 + step;
      x *= radMul;
      z *= radMul;
      if (fracY > 0.92) {
        y += x * tiltX + z * tiltZ + nVal * 0.08;
      }
      p.setXYZ(i, x, y, z);
    }

    euler.set(rng.vary(0, 0.07), rng.range(0, Math.PI * 2), rng.vary(0, 0.07));
    quat.setFromEuler(euler);
    posV.set(cx + rng.vary(0, colR * 0.2), -0.1, cz + rng.vary(0, colR * 0.2));
    mat4.compose(posV, quat, oneV);
    colGeo.applyMatrix4(mat4);
    geos.push(colGeo);
  }

  const merged = mergeGeometries(geos, false);
  for (const g of geos) g.dispose();
  merged.computeBoundingBox();
  merged.translate(0, -merged.boundingBox.min.y, 0);
  merged.computeVertexNormals();
  bakeRockVertexColors(merged, { seed, strata, moss, palette: opts.palette || 'basalt' });
  merged.computeBoundingBox();
  merged.computeBoundingSphere();
  return merged;
}

/** Create a volumetric stratified coastal cliff buttress with talus base and overhangs. */
export function createStratifiedCliffGeometry(opts = {}) {
  const seed = opts.seed ?? 303;
  const width = opts.width ?? 6.2;
  const height = opts.height ?? 5.4;
  const depth = opts.depth ?? 3.8;
  const strata = clamp(opts.strata ?? 0.72, 0, 1);
  const erosion = clamp(opts.erosion ?? 0.5, 0, 1);
  const moss = clamp(opts.moss ?? 0.65, 0, 1);

  const rng = new Rng(`cliff:${seed}`);
  const noise = makeNoise3D(rng.int(1, 999999));
  const wSeed = rng.int(1, 999999);

  const geo = mergeVertices(new THREE.BoxGeometry(width, height, depth, 28, 24, 18), 1e-4);
  geo.translate(0, height * 0.5, 0);
  const pos = geo.attributes.position;

  for (let i = 0; i < pos.count; i++) {
    let x = pos.getX(i);
    let y = pos.getY(i);
    let z = pos.getZ(i);
    const v = clamp(y / height, 0, 1);
    const nx = x * 0.38;
    const ny = y * 0.44;
    const nz = z * 0.38;

    // Taper width slightly toward top while adding broad talus skirt near base
    const talus = Math.pow(1 - v, 2.4) * 0.38;
    const taper = 1 - v * 0.24 + talus;
    const fbmVal = noise.fbm(nx, ny, nz, 4, 2.05, 0.5);
    const ridgeVal = noise.ridged(nx * 1.2, ny * 0.7, nz * 1.2, 3, 2.0, 0.5);
    const w = worley3D(nx * 1.5, ny * 1.1, nz * 1.5, wSeed);

    // Distinct stepped horizontal strata ledges
    const band = Math.sin((y * 2.5 + fbmVal * 0.7) * Math.PI);
    const ledge = (band * 0.16 + (w.edge - 0.35) * 0.28) * strata;
    const overhang = (ridgeVal - 0.5) * 0.55 * v;

    x = x * taper + (fbmVal * 0.42 + ledge) * Math.sign(x || 1);
    z = z * taper + (fbmVal * 0.42 + ledge + overhang) * Math.sign(z || 1);
    // Undulate cliff plateau top
    if (v > 0.85) {
      y += fbmVal * 0.55 * ((v - 0.85) / 0.15);
    }
    pos.setXYZ(i, x, Math.max(0, y), z);
  }

  pos.needsUpdate = true;
  applyErosion(geo, erosion, rng);
  geo.computeBoundingBox();
  geo.translate(0, -geo.boundingBox.min.y, 0);
  bakeRockVertexColors(geo, { seed, strata, moss, palette: opts.palette || 'sandstone' });
  geo.computeBoundingBox();
  geo.computeBoundingSphere();
  return geo;
}

/* ============================================================================
   2. SDF MARCHING CUBES ORGANIC FORMATIONS (ARCHES, SEA STACKS, CAVES)
   ============================================================================ */

function smin(a, b, k) {
  const h = clamp(0.5 + (0.5 * (b - a)) / k, 0, 1);
  return mix(b, a, h) - k * h * (1 - h);
}

function smax(a, b, k) {
  return -smin(-a, -b, k);
}

function sdCapsule(px, py, pz, ax, ay, az, bx, by, bz, r) {
  const pax = px - ax;
  const pay = py - ay;
  const paz = pz - az;
  const bax = bx - ax;
  const bay = by - ay;
  const baz = bz - az;
  const h = clamp((pax * bax + pay * bay + paz * baz) / (bax * bax + bay * bay + baz * baz + 1e-9), 0, 1);
  const dx = pax - bax * h;
  const dy = pay - bay * h;
  const dz = paz - baz * h;
  return Math.hypot(dx, dy, dz) - r;
}

function sdEllipsoid(px, py, pz, cx, cy, cz, rx, ry, rz) {
  const qx = (px - cx) / rx;
  const qy = (py - cy) / ry;
  const qz = (pz - cz) / rz;
  const k0 = Math.hypot(qx, qy, qz);
  const k1 = Math.hypot(qx / rx, qy / ry, qz / rz) || 1e-6;
  return (k0 * (k0 - 1)) / k1;
}

function buildBuiltinSdf(type, seed, strata, angularity) {
  const noise = makeNoise3D(hashSeed(`sdf:${type}:${seed}`));
  const rng = new Rng(`sdf:${type}:${seed}`);
  const ox = rng.range(-3, 3);
  const oz = rng.range(-3, 3);
  const asym = rng.range(-0.08, 0.08);

  return function evaluateSdf(x, y, z) {
    // Coords in [-1, 1]^3 inside the MarchingCubes volume
    const fbm = noise.fbm(x * 2.5 + ox, y * 2.5, z * 2.5 + oz, 4, 2.05, 0.5);
    const ridge = noise.ridged(x * 3.1 + ox, y * 2.7, z * 3.1 + oz, 3, 2.0, 0.5) * 2 - 1;
    const strataWave = Math.sin((y * 7.5 + fbm * 0.65) * Math.PI) * 0.022 * strata;
    const rockDisp = mix(fbm * 0.075, ridge * 0.062, angularity) + strataWave;

    let d;
    if (type === 'seastack') {
      // Towering coastal sea stack with flared base, wave-cut window and flat plateau crown
      const mainPillar = sdEllipsoid(x, y, z, asym, -0.05, 0, 0.34, 0.72, 0.32);
      const baseFoot = sdEllipsoid(x, y, z, 0, -0.62, 0, 0.58, 0.26, 0.52);
      const sideButtress = sdCapsule(x, y, z, -0.26, -0.62, 0.06, -0.14, 0.12, -0.04, 0.18);
      d = smin(smin(mainPillar, baseFoot, 0.18), sideButtress, 0.14);
      // Carve a natural wave tunnel through the lower third
      const tunnel = sdCapsule(x, y, z, 0.02, -0.26, -0.55, 0.02, -0.22, 0.55, 0.155);
      d = smax(d, -tunnel, 0.06);
      // Flatten plateau top
      d = smax(d, y - 0.66, 0.08);
    } else if (type === 'cave') {
      // Sculpted coastal grotto / cavern overhang
      const dome = sdEllipsoid(x, y, z, 0, -0.08, -0.05, 0.74, 0.66, 0.64);
      const skirt = sdEllipsoid(x, y, z, 0, -0.58, 0, 0.80, 0.24, 0.72);
      d = smin(dome, skirt, 0.16);
      // Carve cavern opening from +Z face inward
      const cavern = sdEllipsoid(x, y, z, asym, -0.32, 0.26, 0.42, 0.38, 0.56);
      const rearAlcove = sdEllipsoid(x, y, z, -asym, -0.28, -0.06, 0.32, 0.28, 0.32);
      d = smax(d, -smin(cavern, rearAlcove, 0.12), 0.08);
      d = smax(d, y - 0.58, 0.1);
    } else {
      // Default: 'arch' - iconic sunlit coastal natural stone arch
      const leftLeg = sdCapsule(x, y, z, -0.52, -0.70, 0.02, -0.42, 0.14 + asym, -0.02, 0.20);
      const rightLeg = sdCapsule(x, y, z, 0.52, -0.70, -0.03, 0.40, 0.18 - asym, 0.03, 0.19);
      const leftFoot = sdEllipsoid(x, y, z, -0.54, -0.66, 0.02, 0.32, 0.18, 0.30);
      const rightFoot = sdEllipsoid(x, y, z, 0.54, -0.66, -0.03, 0.30, 0.18, 0.28);
      const spanL = sdCapsule(x, y, z, -0.44, 0.14 + asym, -0.02, 0.0, 0.46, 0.0, 0.185);
      const spanR = sdCapsule(x, y, z, 0.0, 0.46, 0.0, 0.42, 0.18 - asym, 0.03, 0.18);
      const crown = sdEllipsoid(x, y, z, asym * 0.5, 0.48, 0, 0.36, 0.17, 0.24);

      const legs = Math.min(smin(leftLeg, leftFoot, 0.16), smin(rightLeg, rightFoot, 0.16));
      const bridge = smin(smin(spanL, spanR, 0.14), crown, 0.14);
      d = smin(legs, bridge, 0.16);

      // Subtle undercut arch vault opening to keep the passage crisp and clean
      const archVoid = sdEllipsoid(x, y, z, 0, -0.24, 0, 0.27, 0.42, 0.52);
      d = smax(d, -archVoid, 0.06);
      // Flat grounded bottom
      d = smax(d, -y - 0.72, 0.04);
    }

    return d + rockDisp;
  };
}

/**
 * Extract a watertight, geological BufferGeometry from a 3D SDF via Three.js MarchingCubes.
 * type: 'arch' | 'seastack' | 'cave' (or pass a custom opts.sdf(x, y, z) function in [-1, 1]^3).
 */
export function createSdfFormationGeometry(opts = {}) {
  const type = opts.type || 'arch';
  const seed = opts.seed ?? 404;
  const scale = opts.scale ?? 4.6;
  const resolution = clamp(opts.resolution ?? 38, 20, 56);
  const strata = clamp(opts.strata ?? 0.62, 0, 1);
  const angularity = clamp(opts.angularity ?? 0.5, 0, 1);
  const moss = clamp(opts.moss ?? 0.62, 0, 1);

  const sdfFn = typeof opts.sdf === 'function'
    ? opts.sdf
    : buildBuiltinSdf(type, seed, strata, angularity);

  const tmpMat = new THREE.MeshBasicMaterial();
  const mc = new MarchingCubes(resolution, tmpMat, false, false, 65000);
  mc.isolation = 0.0;
  mc.reset();

  const size = mc.size;
  const half = mc.halfsize;
  const field = mc.field;

  for (let z = 0; z < size; z++) {
    const fz = (z - half) / half;
    const zOff = z * size * size;
    const edgeZ = z <= 1 || z >= size - 2;
    for (let y = 0; y < size; y++) {
      const fy = (y - half) / half;
      const yOff = zOff + y * size;
      const edgeY = y <= 1 || y >= size - 2;
      for (let x = 0; x < size; x++) {
        if (edgeZ || edgeY || x <= 1 || x >= size - 2) {
          // Force exterior boundary negative so MarchingCubes always closes watertight
          field[yOff + x] = -1.0;
          continue;
        }
        const fx = (x - half) / half;
        // MarchingCubes treats field > isolation as inside; negate signed distance
        field[yOff + x] = -sdfFn(fx, fy, fz);
      }
    }
  }

  mc.update();
  const vertCount = mc.count;
  const srcPos = mc.geometry.attributes.position.array;
  const slicedPos = new Float32Array(vertCount * 3);
  for (let i = 0; i < vertCount * 3; i++) {
    slicedPos[i] = srcPos[i] * scale;
  }

  let geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(slicedPos, 3));
  mc.geometry.dispose();
  tmpMat.dispose();

  if (vertCount > 0) {
    geo = mergeVertices(geo, 1e-3);
    geo.computeBoundingBox();
    geo.translate(0, -geo.boundingBox.min.y, 0);
    geo.computeVertexNormals();
    bakeRockVertexColors(geo, { seed, strata, moss, palette: opts.palette || 'coastal' });
    geo.computeBoundingBox();
    geo.computeBoundingSphere();
  }
  return geo;
}

/* ============================================================================
   3. PROCEDURAL ROCK PBR MATERIAL & DIRECT GLB EXPORT
   ============================================================================ */

export function createRockMaterial(opts = {}) {
  const seed = opts.seed ?? 77;
  const rng = new Rng(`rockmat:${seed}`);

  function makeNoiseCanvas(size, draw) {
    const c = document.createElement('canvas');
    c.width = size;
    c.height = size;
    draw(c.getContext('2d'), size);
    const t = new THREE.CanvasTexture(c);
    t.wrapS = t.wrapT = THREE.RepeatWrapping;
    t.repeat.set(3, 3);
    return t;
  }

  const bumpMap = makeNoiseCanvas(256, (g, s) => {
    g.fillStyle = '#808080';
    g.fillRect(0, 0, s, s);
    for (let i = 0; i < 900; i++) {
      const x = rng.next() * s;
      const y = rng.next() * s;
      const r = 1.5 + rng.next() * 9;
      const v = Math.floor(80 + rng.next() * 110);
      g.fillStyle = `rgba(${v},${v},${v},0.22)`;
      for (const ox of [-s, 0, s]) {
        for (const oy of [-s, 0, s]) {
          g.beginPath();
          g.arc(x + ox, y + oy, r, 0, Math.PI * 2);
          g.fill();
        }
      }
    }
    // Fine horizontal micro-strata striations
    for (let i = 0; i < 42; i++) {
      const y = rng.next() * s;
      const v = rng.next() > 0.5 ? 165 : 85;
      g.fillStyle = `rgba(${v},${v},${v},0.16)`;
      g.fillRect(0, y, s, 1 + rng.next() * 2);
    }
  });

  const roughnessMap = makeNoiseCanvas(256, (g, s) => {
    g.fillStyle = '#dcdcdc';
    g.fillRect(0, 0, s, s);
    for (let i = 0; i < 600; i++) {
      const x = rng.next() * s;
      const y = rng.next() * s;
      const r = 4 + rng.next() * 18;
      const v = Math.floor(175 + rng.next() * 75);
      g.fillStyle = `rgba(${v},${v},${v},0.25)`;
      g.beginPath();
      g.arc(x, y, r, 0, Math.PI * 2);
      g.fill();
    }
  });

  return new THREE.MeshStandardMaterial({
    vertexColors: true,
    roughness: opts.roughness ?? 0.9,
    metalness: opts.metalness ?? 0.04,
    bumpMap,
    bumpScale: opts.bumpScale ?? 0.04,
    roughnessMap,
    flatShading: !!opts.flatShading,
  });
}

/** Serialize any Three.js Mesh or Group to a binary .glb ArrayBuffer via GLTFExporter. */
export async function exportRockGlb(object3d, opts = {}) {
  const exporter = new GLTFExporter();
  return exporter.parseAsync(object3d, {
    binary: true,
    onlyVisible: opts.onlyVisible ?? true,
  });
}

/** Trigger a browser download of object3d as a .glb file and return its byte size. */
export async function downloadRockGlb(object3d, filename = 'procedural-rock.glb') {
  const name = filename.endsWith('.glb') ? filename : `${filename}.glb`;
  const buffer = await exportRockGlb(object3d);
  const blob = new Blob([buffer], { type: 'model/gltf-binary' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return blob.size;
}
