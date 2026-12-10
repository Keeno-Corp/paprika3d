// Compact 2D/3D Wave Function Collapse (WFC) solver + 3D village tile instantiator.
// Combines the indexed entropy Min-Heap from three-wfc (Fennec-hub/three-wfc, MIT)
// with N-dimensional / 2D+3D adjacency propagation from ndwfc (LingDong-/ndwfc, MIT),
// driven by a deterministic seeded PRNG.

import * as THREE from 'three';

// ---------------------------------------------------------------------------
// Seeded PRNG
// ---------------------------------------------------------------------------

function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// ---------------------------------------------------------------------------
// Indexed Min-Heap for O(log N) lowest-entropy lookup (ported from three-wfc)
// ---------------------------------------------------------------------------

const ROOT = 1;

export class WFCMinHeap {
  constructor(capacity) {
    this.count = 0;
    this.keys = new Uint32Array(capacity + ROOT);
    this.entropy = new Float32Array(capacity + ROOT);
    this.keyToPos = new Int32Array(capacity).fill(-1);
  }

  get size() {
    return this.count;
  }

  isEmpty() {
    return this.count === 0;
  }

  put(key, val) {
    const pos = this.keyToPos[key];
    if (pos !== -1) {
      const old = this.entropy[pos];
      this.entropy[pos] = val;
      if (val < old) this.#bubbleUp(pos);
      else this.#bubbleDown(pos);
      return;
    }
    const next = this.count + ROOT;
    this.keys[next] = key;
    this.entropy[next] = val;
    this.keyToPos[key] = next;
    this.count++;
    this.#bubbleUp(next);
  }

  pop() {
    if (this.count === 0) return -1;
    const minKey = this.keys[ROOT];
    this.keyToPos[minKey] = -1;
    if (this.count > 1) {
      const lastPos = this.count + ROOT - 1;
      const lastKey = this.keys[lastPos];
      this.keys[ROOT] = lastKey;
      this.entropy[ROOT] = this.entropy[lastPos];
      this.keyToPos[lastKey] = ROOT;
      this.count--;
      this.#bubbleDown(ROOT);
    } else {
      this.count--;
    }
    return minKey;
  }

  remove(key) {
    const pos = this.keyToPos[key];
    if (pos === -1) return false;
    this.keyToPos[key] = -1;
    const lastPos = this.count + ROOT - 1;
    if (pos === lastPos) {
      this.count--;
    } else {
      const lastKey = this.keys[lastPos];
      const lastEnt = this.entropy[lastPos];
      this.keys[pos] = lastKey;
      this.entropy[pos] = lastEnt;
      this.keyToPos[lastKey] = pos;
      this.count--;
      const parent = pos >>> 1;
      if (pos > ROOT && this.entropy[pos] < this.entropy[parent]) this.#bubbleUp(pos);
      else this.#bubbleDown(pos);
    }
    return true;
  }

  clear() {
    this.count = 0;
    this.keyToPos.fill(-1);
  }

  #swap(i, j) {
    const ki = this.keys[i];
    const kj = this.keys[j];
    const ei = this.entropy[i];
    const ej = this.entropy[j];
    this.keys[i] = kj;
    this.keys[j] = ki;
    this.entropy[i] = ej;
    this.entropy[j] = ei;
    this.keyToPos[ki] = j;
    this.keyToPos[kj] = i;
  }

  #bubbleUp(idx) {
    const val = this.entropy[idx];
    while (idx > ROOT) {
      const parent = idx >>> 1;
      if (this.entropy[parent] <= val) break;
      this.#swap(idx, parent);
      idx = parent;
    }
  }

  #bubbleDown(idx) {
    const val = this.entropy[idx];
    const limit = this.count + ROOT;
    while (true) {
      const left = idx << 1;
      const right = left + 1;
      let best = -1;
      if (left < limit && this.entropy[left] < val) best = left;
      if (right < limit) {
        const cmp = best === -1 ? val : this.entropy[best];
        if (this.entropy[right] < cmp) best = right;
      }
      if (best === -1) break;
      this.#swap(idx, best);
      idx = best;
    }
  }
}

// ---------------------------------------------------------------------------
// Socket rotation expander + 2D/3D Wave Function Collapse solver
// Directions: 0 = N (-z), 1 = E (+x), 2 = S (+z), 3 = W (-x), 4 = U (+y), 5 = D (-y)
// ---------------------------------------------------------------------------

const DIRS_3D = [
  [0, 0, -1, 2], // 0: N -> opposite S (2)
  [1, 0, 0, 3],  // 1: E -> opposite W (3)
  [0, 0, 1, 0],  // 2: S -> opposite N (0)
  [-1, 0, 0, 1], // 3: W -> opposite E (1)
  [0, 1, 0, 5],  // 4: U -> opposite D (5)
  [0, -1, 0, 4], // 5: D -> opposite U (4)
];

export function expandRotatedTiles(baseTiles) {
  const expanded = [];
  for (const tile of baseTiles) {
    const [n, e, s, w] = tile.sockets;
    const up = tile.up ?? 'air';
    const down = tile.down ?? 'ground';
    const seen = new Set();
    const rots = tile.allowRotate === false ? [0] : [0, 1, 2, 3];
    for (const r of rots) {
      // Clockwise Y rotation by r * 90 deg (in Three.js -r*PI/2 around Y maps N->E->S->W)
      const seq = [n, e, s, w];
      const rotSockets = [
        seq[(4 - r) % 4],
        seq[(5 - r) % 4],
        seq[(6 - r) % 4],
        seq[(7 - r) % 4],
        up,
        down,
      ];
      const sig = `${tile.id}:${rotSockets.join('|')}`;
      if (seen.has(sig)) continue;
      seen.add(sig);
      expanded.push({
        id: tile.id,
        rotation: r,
        weight: tile.weight ?? 1.0,
        sockets: rotSockets,
      });
    }
  }
  return expanded;
}

export class WFCSolver {
  constructor({ width, depth = 1, height, tiles, seed = 42 }) {
    this.width = width;
    this.height = height; // Z dimension
    this.depth = depth;   // Y layers (1 for 2D, >1 for 3D)
    this.tiles = tiles;
    this.nTiles = tiles.length;
    this.totalCells = width * height * depth;
    this.seed = seed >>> 0;
    this.rng = mulberry32(this.seed);
    this.dirCount = depth > 1 ? 6 : 4;

    // Precompute adjacency compatibility bit-tables (ndwfc neighborable matrix)
    this.compat = Array.from({ length: this.dirCount }, () =>
      Array.from({ length: this.nTiles }, () => new Uint8Array(this.nTiles)),
    );
    for (let d = 0; d < this.dirCount; d++) {
      const opp = DIRS_3D[d][3];
      for (let a = 0; a < this.nTiles; a++) {
        const sockA = tiles[a].sockets[d];
        for (let b = 0; b < this.nTiles; b++) {
          if (sockA === tiles[b].sockets[opp]) this.compat[d][a][b] = 1;
        }
      }
    }

    this.weights = Float64Array.from(tiles, (t) => Math.max(0.001, t.weight ?? 1));
    this.wLogW = Float64Array.from(this.weights, (w) => w * Math.log(w));

    this.wave = new Uint8Array(this.totalCells * this.nTiles);
    this.collapsed = new Int16Array(this.totalCells);
    this.optionCounts = new Uint16Array(this.totalCells);
    this.heap = new WFCMinHeap(this.totalCells);
    this.stack = [];
    this.reset(this.seed);
  }

  index(x, y, z) {
    return (y * this.height + z) * this.width + x;
  }

  coords(idx) {
    const wh = this.width * this.height;
    const y = Math.floor(idx / wh);
    const rem = idx - y * wh;
    const z = Math.floor(rem / this.width);
    const x = rem - z * this.width;
    return [x, y, z];
  }

  reset(seed = this.seed) {
    this.seed = seed >>> 0;
    this.rng = mulberry32(this.seed);
    this.wave.fill(1);
    this.collapsed.fill(-1);
    this.optionCounts.fill(this.nTiles);
    this.heap.clear();
    this.stack.length = 0;

    for (let i = 0; i < this.totalCells; i++) {
      this.heap.put(i, this.#entropy(i) + this.rng() * 1e-4);
    }
  }

  #entropy(cellIdx) {
    const off = cellIdx * this.nTiles;
    let sumW = 0;
    let sumWLogW = 0;
    for (let t = 0; t < this.nTiles; t++) {
      if (this.wave[off + t]) {
        sumW += this.weights[t];
        sumWLogW += this.wLogW[t];
      }
    }
    if (sumW <= 0) return -1;
    return Math.log(sumW) - sumWLogW / sumW;
  }

  constrainCell(cellIdx, predicate) {
    const off = cellIdx * this.nTiles;
    let changed = false;
    let count = 0;
    for (let t = 0; t < this.nTiles; t++) {
      if (this.wave[off + t]) {
        if (!predicate(this.tiles[t], t)) {
          this.wave[off + t] = 0;
          changed = true;
        } else {
          count++;
        }
      }
    }
    if (!changed) return true;
    this.optionCounts[cellIdx] = count;
    if (count === 0) return false;
    if (count === 1) {
      for (let t = 0; t < this.nTiles; t++) {
        if (this.wave[off + t]) { this.collapsed[cellIdx] = t; break; }
      }
      this.heap.remove(cellIdx);
    } else {
      this.heap.put(cellIdx, this.#entropy(cellIdx) + this.rng() * 1e-4);
    }
    this.stack.push(cellIdx);
    return this.#propagate();
  }

  #collapseCell(cellIdx) {
    const off = cellIdx * this.nTiles;
    let totalW = 0;
    for (let t = 0; t < this.nTiles; t++) {
      if (this.wave[off + t]) totalW += this.weights[t];
    }
    if (totalW <= 0) return false;

    let r = this.rng() * totalW;
    let chosen = -1;
    for (let t = 0; t < this.nTiles; t++) {
      if (!this.wave[off + t]) continue;
      r -= this.weights[t];
      chosen = t;
      if (r <= 0) break;
    }

    for (let t = 0; t < this.nTiles; t++) {
      this.wave[off + t] = t === chosen ? 1 : 0;
    }
    this.collapsed[cellIdx] = chosen;
    this.optionCounts[cellIdx] = 1;
    this.stack.push(cellIdx);
    return true;
  }

  #propagate() {
    while (this.stack.length > 0) {
      const cur = this.stack.pop();
      const [cx, cy, cz] = this.coords(cur);
      const curOff = cur * this.nTiles;

      for (let d = 0; d < this.dirCount; d++) {
        const [dx, dy, dz] = DIRS_3D[d];
        const nx = cx + dx;
        const ny = cy + dy;
        const nz = cz + dz;
        if (nx < 0 || nx >= this.width || ny < 0 || ny >= this.depth || nz < 0 || nz >= this.height) {
          continue;
        }
        const nIdx = this.index(nx, ny, nz);
        const nOff = nIdx * this.nTiles;
        let mod = false;
        let remain = 0;
        let lastTile = -1;

        for (let b = 0; b < this.nTiles; b++) {
          if (!this.wave[nOff + b]) continue;
          let supported = false;
          for (let a = 0; a < this.nTiles; a++) {
            if (this.wave[curOff + a] && this.compat[d][a][b]) {
              supported = true;
              break;
            }
          }
          if (!supported) {
            this.wave[nOff + b] = 0;
            mod = true;
          } else {
            remain++;
            lastTile = b;
          }
        }

        if (mod) {
          this.optionCounts[nIdx] = remain;
          if (remain === 0) return false;
          if (remain === 1) {
            this.collapsed[nIdx] = lastTile;
            this.heap.remove(nIdx);
          } else {
            this.heap.put(nIdx, this.#entropy(nIdx) + this.rng() * 1e-4);
          }
          this.stack.push(nIdx);
        }
      }
    }
    return true;
  }

  step() {
    if (this.heap.isEmpty()) return 'done';
    const next = this.heap.pop();
    if (next === -1) return 'done';
    if (this.collapsed[next] !== -1) return 'ok';
    if (!this.#collapseCell(next)) return 'contradiction';
    if (!this.#propagate()) return 'contradiction';
    return 'ok';
  }

  solve(maxRetries = 20, setupFn = null) {
    const t0 = performance.now();
    for (let attempt = 1; attempt <= maxRetries; attempt++) {
      this.reset((this.seed + (attempt - 1) * 7919) >>> 0);
      if (setupFn && setupFn(this) === false) continue;
      let status = 'ok';
      while (status === 'ok') status = this.step();
      if (status === 'done') {
        return {
          ok: true,
          attempts: attempt,
          solveMs: Number((performance.now() - t0).toFixed(2)),
          grid: this.collapsed,
        };
      }
    }
    return { ok: false, attempts: maxRetries, solveMs: Number((performance.now() - t0).toFixed(2)), grid: this.collapsed };
  }
}

// ---------------------------------------------------------------------------
// Procedural 3D WFC Village / Town builder
// ---------------------------------------------------------------------------

export const WFC_THEMES = {
  sunlit: {
    label: 'Sunlit Village',
    skyTop: '#3e77b8',
    skyMid: '#86b7dc',
    skyLow: '#f2dfb8',
    fog: 0xd0e2df,
    sunColor: 0xfff0d2,
    sunIntensity: 2.35,
    hemiSky: 0xd8eeff,
    hemiGround: 0x5c6e3c,
    grass: 0x678f42,
    road: 0x9c9280,
    plaster: 0xe6dcc8,
    timber: 0x5c422c,
    stone: 0x8d8d86,
    roofA: 0xb9583e,
    roofB: 0x5e707d,
    foliage: 0x4b7d38,
    water: 0x3b8ea5,
    windowGlow: 0xffd588,
  },
  autumn: {
    label: 'Autumn Hamlet',
    skyTop: '#4c6d9e',
    skyMid: '#9eb4cc',
    skyLow: '#f2cca0',
    fog: 0xdfd3c0,
    sunColor: 0xffdfa8,
    sunIntensity: 2.25,
    hemiSky: 0xe6d8c8,
    hemiGround: 0x6b5232,
    grass: 0x867d3d,
    road: 0x948676,
    plaster: 0xe8d9be,
    timber: 0x523724,
    stone: 0x857f76,
    roofA: 0x9e442c,
    roofB: 0x7a5c3c,
    foliage: 0xc96b2b,
    water: 0x3a7386,
    windowGlow: 0xffc970,
  },
  frost: {
    label: 'Alpine Frost',
    skyTop: '#42668e',
    skyMid: '#92b0cc',
    skyLow: '#e0ecf5',
    fog: 0xcfe0ec,
    sunColor: 0xe8f3ff,
    sunIntensity: 2.1,
    hemiSky: 0xd8ecff,
    hemiGround: 0x6d7f91,
    grass: 0xdbe6ee,
    road: 0x848c96,
    plaster: 0xdde3e8,
    timber: 0x4f3e34,
    stone: 0x7c8a98,
    roofA: 0x4a5e72,
    roofB: 0xb8cad8,
    foliage: 0x3c6352,
    water: 0x4e8db2,
    windowGlow: 0xffd27a,
  },
  ruins: {
    label: 'Mossy Ruins',
    skyTop: '#446870',
    skyMid: '#8ba8a2',
    skyLow: '#d7dcc8',
    fog: 0xbec9bd,
    sunColor: 0xf4ecd2,
    sunIntensity: 2.0,
    hemiSky: 0xcbe0d4,
    hemiGround: 0x45543e,
    grass: 0x567342,
    road: 0x7f8276,
    plaster: 0xbcb8a8,
    timber: 0x4b4235,
    stone: 0x767c72,
    roofA: 0x697856,
    roofB: 0x59625d,
    foliage: 0x3f6b3a,
    water: 0x366f68,
    windowGlow: 0xaef2c4,
  },
};

export const WFC_THEME_NAMES = Object.keys(WFC_THEMES);

// Socket codes: G = grass, R = cobblestone road, W = canal water
// Order: [North (-z), East (+x), South (+z), West (-x)]
export const VILLAGE_BASE_TILES = [
  { id: 'meadow', sockets: ['G', 'G', 'G', 'G'], weight: 1.4, allowRotate: false },
  { id: 'grove', sockets: ['G', 'G', 'G', 'G'], weight: 1.8 },
  { id: 'tower', sockets: ['G', 'G', 'G', 'G'], weight: 0.45 },
  { id: 'cottage', sockets: ['G', 'G', 'R', 'G'], weight: 2.2 },
  { id: 'townhouse', sockets: ['G', 'G', 'R', 'G'], weight: 1.5 },
  { id: 'road_straight', sockets: ['R', 'G', 'R', 'G'], weight: 2.4 },
  { id: 'road_corner', sockets: ['R', 'R', 'G', 'G'], weight: 1.8 },
  { id: 'road_t', sockets: ['R', 'R', 'G', 'R'], weight: 1.2 },
  { id: 'road_cross', sockets: ['R', 'R', 'R', 'R'], weight: 0.9, allowRotate: false },
  { id: 'road_end', sockets: ['G', 'G', 'R', 'G'], weight: 0.7 },
  { id: 'canal_straight', sockets: ['W', 'G', 'W', 'G'], weight: 1.4 },
  { id: 'canal_corner', sockets: ['W', 'W', 'G', 'G'], weight: 1.0 },
  { id: 'canal_pond', sockets: ['G', 'G', 'W', 'G'], weight: 0.85 },
  { id: 'bridge', sockets: ['W', 'R', 'W', 'R'], weight: 1.3 },
];

const cobbleTexCache = new Map();

function makeCobbleTexture() {
  if (cobbleTexCache.has('cobble')) return cobbleTexCache.get('cobble');
  const c = document.createElement('canvas');
  c.width = 256;
  c.height = 256;
  const g = c.getContext('2d');
  const rng = mulberry32(404);
  g.fillStyle = '#928a7c';
  g.fillRect(0, 0, 256, 256);
  for (let y = 0; y < 256; y += 16) {
    const off = ((y / 16) % 2) * 12;
    for (let x = -16; x < 272; x += 24) {
      const v = 135 + Math.floor(rng() * 52);
      g.fillStyle = `rgb(${v},${v - 4},${v - 10})`;
      g.fillRect(x + off + 2, y + 2, 20, 12);
    }
  }
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
  cobbleTexCache.set('cobble', tex);
  return tex;
}

function boxMeshPart(w, h, d, x, y, z, mat, rx = 0, ry = 0, rz = 0) {
  const geo = new THREE.BoxGeometry(w, h, d);
  if (rx) geo.rotateX(rx);
  if (ry) geo.rotateY(ry);
  if (rz) geo.rotateZ(rz);
  geo.translate(x, y, z);
  return { geometry: geo, material: mat };
}

function cylMeshPart(rt, rb, h, segs, x, y, z, mat) {
  const geo = new THREE.CylinderGeometry(rt, rb, h, segs);
  geo.translate(x, y, z);
  return { geometry: geo, material: mat };
}

function makeVillageTileParts(theme) {
  const S = 4.0; // tile size in metres
  const cobble = makeCobbleTexture();
  const mats = {
    grass: new THREE.MeshStandardMaterial({ color: theme.grass, roughness: 0.92 }),
    road: new THREE.MeshStandardMaterial({ map: cobble, color: theme.road, roughness: 0.88 }),
    plaster: new THREE.MeshStandardMaterial({ color: theme.plaster, roughness: 0.84 }),
    timber: new THREE.MeshStandardMaterial({ color: theme.timber, roughness: 0.78 }),
    stone: new THREE.MeshStandardMaterial({ map: cobble, color: theme.stone, roughness: 0.86 }),
    roofA: new THREE.MeshStandardMaterial({ color: theme.roofA, roughness: 0.76 }),
    roofB: new THREE.MeshStandardMaterial({ color: theme.roofB, roughness: 0.74 }),
    foliage: new THREE.MeshStandardMaterial({ color: theme.foliage, roughness: 0.86, flatShading: true }),
    water: new THREE.MeshStandardMaterial({ color: theme.water, roughness: 0.18, metalness: 0.15 }),
    window: new THREE.MeshStandardMaterial({
      color: theme.windowGlow,
      emissive: theme.windowGlow,
      emissiveIntensity: 0.55,
      roughness: 0.3,
    }),
  };

  const baseGrass = boxMeshPart(S, 0.4, S, 0, -0.2, 0, mats.grass);
  const roadW = 1.65;
  const roadH = 0.08;
  const canalW = 1.7;

  const pitchedRoof = (w, h, d, yBase, mat) => {
    const geo = new THREE.ConeGeometry(Math.hypot(w, d) * 0.52, h, 4);
    geo.rotateY(Math.PI * 0.25);
    geo.scale(w / (Math.hypot(w, d) * 0.72), 1, d / (Math.hypot(w, d) * 0.72));
    geo.translate(0, yBase + h * 0.5, 0);
    return { geometry: geo, material: mat };
  };

  const treeAt = (x, z, scale = 1) => [
    cylMeshPart(0.11 * scale, 0.16 * scale, 0.9 * scale, 6, x, 0.45 * scale, z, mats.timber),
    cylMeshPart(0.05, 0.72 * scale, 1.45 * scale, 7, x, 1.35 * scale, z, mats.foliage),
    cylMeshPart(0.05, 0.55 * scale, 1.15 * scale, 7, x, 2.05 * scale, z, mats.foliage),
  ];

  const parts = {
    meadow: [
      baseGrass,
      boxMeshPart(0.45, 0.28, 0.42, -0.9, 0.14, 0.7, mats.stone),
      boxMeshPart(0.32, 0.2, 0.3, -0.5, 0.1, 0.95, mats.stone),
      ...treeAt(1.0, -0.8, 0.75),
    ],
    grove: [
      baseGrass,
      ...treeAt(-0.9, -0.8, 1.15),
      ...treeAt(0.85, -0.45, 0.95),
      ...treeAt(-0.2, 0.9, 0.88),
      boxMeshPart(0.65, 0.34, 0.5, 0.95, 0.17, 1.0, mats.stone),
    ],
    tower: [
      baseGrass,
      boxMeshPart(2.2, 0.5, 2.2, 0, 0.25, 0, mats.stone),
      cylMeshPart(0.95, 1.08, 4.4, 8, 0, 2.5, 0, mats.stone),
      cylMeshPart(1.16, 1.05, 0.48, 8, 0, 4.88, 0, mats.stone),
      cylMeshPart(0.06, 1.15, 1.35, 8, 0, 5.75, 0, mats.roofB),
      boxMeshPart(0.34, 0.55, 0.2, 0, 3.3, 0.95, mats.window),
      boxMeshPart(0.34, 0.55, 0.2, 0, 3.3, -0.95, mats.window),
    ],
    cottage: [
      baseGrass,
      // Cobblestone path connecting south edge to front door
      boxMeshPart(roadW, roadH, S * 0.5, 0, 0.04, S * 0.25, mats.road),
      // Stone plinth & timber-framed walls
      boxMeshPart(2.7, 0.42, 2.15, 0, 0.21, -0.35, mats.stone),
      boxMeshPart(2.55, 1.95, 2.0, 0, 1.38, -0.35, mats.plaster),
      // Corner timber beams
      boxMeshPart(0.16, 2.0, 0.16, -1.24, 1.38, 0.62, mats.timber),
      boxMeshPart(0.16, 2.0, 0.16, 1.24, 1.38, 0.62, mats.timber),
      boxMeshPart(2.62, 0.14, 0.14, 0, 2.3, 0.62, mats.timber),
      // Front door & glowing windows
      boxMeshPart(0.54, 1.12, 0.12, -0.45, 0.92, 0.64, mats.timber),
      boxMeshPart(0.56, 0.58, 0.1, 0.52, 1.36, 0.64, mats.window),
      boxMeshPart(0.56, 0.58, 0.1, 0.0, 1.36, -1.35, mats.window),
      // Pitched roof & chimney
      pitchedRoof(2.95, 1.55, 2.45, 2.32, mats.roofA),
      boxMeshPart(0.42, 1.15, 0.42, 0.78, 3.2, -0.58, mats.stone),
    ],
    townhouse: [
      baseGrass,
      boxMeshPart(roadW, roadH, S * 0.5, 0, 0.04, S * 0.25, mats.road),
      boxMeshPart(2.85, 1.75, 2.2, 0, 0.88, -0.32, mats.stone),
      boxMeshPart(3.0, 1.85, 2.38, 0, 2.65, -0.28, mats.plaster),
      boxMeshPart(3.06, 0.16, 0.16, 0, 1.78, 0.88, mats.timber),
      boxMeshPart(0.16, 1.85, 0.16, -1.46, 2.65, 0.88, mats.timber),
      boxMeshPart(0.16, 1.85, 0.16, 1.46, 2.65, 0.88, mats.timber),
      boxMeshPart(0.16, 1.85, 0.16, 0, 2.65, 0.88, mats.timber),
      // Door & upper glowing windows
      boxMeshPart(0.62, 1.24, 0.12, 0, 0.62, 0.78, mats.timber),
      boxMeshPart(0.58, 0.68, 0.1, -0.72, 2.68, 0.9, mats.window),
      boxMeshPart(0.58, 0.68, 0.1, 0.72, 2.68, 0.9, mats.window),
      pitchedRoof(3.32, 1.72, 2.75, 3.55, mats.roofB),
    ],
    road_straight: [
      baseGrass,
      boxMeshPart(roadW, roadH, S, 0, 0.04, 0, mats.road),
      boxMeshPart(0.16, 0.14, S, -roadW * 0.5 - 0.06, 0.07, 0, mats.stone),
      boxMeshPart(0.16, 0.14, S, roadW * 0.5 + 0.06, 0.07, 0, mats.stone),
      // Wayside lantern post
      cylMeshPart(0.06, 0.08, 1.85, 6, roadW * 0.5 + 0.36, 0.92, 0.4, mats.timber),
      boxMeshPart(0.24, 0.28, 0.24, roadW * 0.5 + 0.36, 1.92, 0.4, mats.window),
    ],
    road_corner: [
      baseGrass,
      boxMeshPart(roadW, roadH, S * 0.5 + roadW * 0.5, 0, 0.04, -S * 0.25 + roadW * 0.25, mats.road),
      boxMeshPart(S * 0.5 + roadW * 0.5, roadH, roadW, S * 0.25 - roadW * 0.25, 0.04, 0, mats.road),
      ...treeAt(-1.25, 1.25, 0.85),
    ],
    road_t: [
      baseGrass,
      boxMeshPart(S, roadH, roadW, 0, 0.04, 0, mats.road),
      boxMeshPart(roadW, roadH, S * 0.5, 0, 0.04, -S * 0.25, mats.road),
      boxMeshPart(0.5, 0.38, 0.5, 0, 0.19, 1.32, mats.stone),
    ],
    road_cross: [
      baseGrass,
      boxMeshPart(S, roadH, roadW, 0, 0.04, 0, mats.road),
      boxMeshPart(roadW, roadH, S, 0, 0.04, 0, mats.road),
      boxMeshPart(2.8, roadH + 0.02, 2.8, 0, 0.05, 0, mats.road),
      // Village plaza stone fountain
      cylMeshPart(0.76, 0.84, 0.48, 8, 0, 0.28, 0, mats.stone),
      cylMeshPart(0.62, 0.62, 0.12, 8, 0, 0.48, 0, mats.water),
      cylMeshPart(0.18, 0.24, 1.05, 8, 0, 0.72, 0, mats.stone),
    ],
    road_end: [
      baseGrass,
      boxMeshPart(roadW, roadH, S * 0.55, 0, 0.04, S * 0.22, mats.road),
      cylMeshPart(1.15, 1.15, roadH, 10, 0, 0.04, 0, mats.road),
      // Little market stall canopy
      boxMeshPart(1.3, 0.68, 0.75, 0, 0.34, -0.75, mats.timber),
      boxMeshPart(1.5, 0.12, 0.95, 0, 1.48, -0.75, mats.roofA, 0.22),
      boxMeshPart(0.08, 1.45, 0.08, -0.6, 0.72, -1.05, mats.timber),
      boxMeshPart(0.08, 1.45, 0.08, 0.6, 0.72, -1.05, mats.timber),
    ],
    canal_straight: [
      boxMeshPart((S - canalW) * 0.5, 0.4, S, -(S + canalW) * 0.25, -0.2, 0, mats.grass),
      boxMeshPart((S - canalW) * 0.5, 0.4, S, (S + canalW) * 0.25, -0.2, 0, mats.grass),
      boxMeshPart(0.24, 0.48, S, -canalW * 0.5 - 0.08, -0.14, 0, mats.stone),
      boxMeshPart(0.24, 0.48, S, canalW * 0.5 + 0.08, -0.14, 0, mats.stone),
      boxMeshPart(canalW, 0.18, S, 0, -0.22, 0, mats.water),
    ],
    canal_corner: [
      baseGrass,
      boxMeshPart(canalW + 0.34, 0.24, S * 0.5 + canalW * 0.5 + 0.18, 0, 0.04, -S * 0.25 + canalW * 0.25, mats.stone),
      boxMeshPart(S * 0.5 + canalW * 0.5 + 0.18, 0.24, canalW + 0.34, S * 0.25 - canalW * 0.25, 0.04, 0, mats.stone),
      boxMeshPart(canalW, 0.28, S * 0.5 + canalW * 0.5, 0, 0.06, -S * 0.25 + canalW * 0.25, mats.water),
      boxMeshPart(S * 0.5 + canalW * 0.5, 0.28, canalW, S * 0.25 - canalW * 0.25, 0.06, 0, mats.water),
    ],
    canal_pond: [
      baseGrass,
      boxMeshPart(canalW + 0.36, 0.22, S * 0.55, 0, 0.04, S * 0.22, mats.stone),
      cylMeshPart(1.18, 1.24, 0.26, 10, 0, 0.06, -0.15, mats.stone),
      boxMeshPart(canalW, 0.26, S * 0.55, 0, 0.06, S * 0.22, mats.water),
      cylMeshPart(0.96, 0.96, 0.28, 10, 0, 0.08, -0.15, mats.water),
      ...treeAt(-1.25, -1.15, 0.85),
    ],
    bridge: [
      boxMeshPart((S - canalW) * 0.5, 0.4, S, -(S + canalW) * 0.25, -0.2, 0, mats.grass),
      boxMeshPart((S - canalW) * 0.5, 0.4, S, (S + canalW) * 0.25, -0.2, 0, mats.grass),
      boxMeshPart(canalW, 0.18, S, 0, -0.22, 0, mats.water),
      // Arched stone bridge deck & low parapets crossing East-West
      boxMeshPart(S, 0.26, roadW + 0.16, 0, 0.16, 0, mats.stone),
      boxMeshPart(S, 0.08, roadW - 0.12, 0, 0.3, 0, mats.road),
      boxMeshPart(S, 0.48, 0.16, 0, 0.5, -roadW * 0.5 - 0.04, mats.stone),
      boxMeshPart(S, 0.48, 0.16, 0, 0.5, roadW * 0.5 + 0.04, mats.stone),
    ],
  };

  return { parts, mats, tileSize: S };
}

export function buildWfcVillage(options = {}) {
  const gridSize = Math.max(5, Math.min(16, options.gridSize ?? 9));
  const seed = options.seed ?? 4201;
  const themeKey = options.theme && WFC_THEMES[options.theme] ? options.theme : 'sunlit';
  const theme = WFC_THEMES[themeKey];

  const expandedTiles = expandRotatedTiles(VILLAGE_BASE_TILES);
  const solver = new WFCSolver({
    width: gridSize,
    height: gridSize,
    depth: 1,
    tiles: expandedTiles,
    seed,
  });

  // Seed the center cell as a cobblestone market plaza so every village has a lively focal square
  const centerIdx = solver.index(Math.floor(gridSize * 0.5), 0, Math.floor(gridSize * 0.5));
  const solved = solver.solve(24, (s) =>
    s.constrainCell(centerIdx, (tile) => tile.id === 'road_cross'),
  );
  const { parts, mats, tileSize } = makeVillageTileParts(theme);

  const group = new THREE.Group();
  group.name = `WFCVillage_${themeKey}`;

  // Group placements by tileId for clean InstancedMesh batching
  const byTileId = new Map();
  const half = (gridSize - 1) * 0.5 * tileSize;
  const dummy = new THREE.Object3D();

  for (let z = 0; z < gridSize; z++) {
    for (let x = 0; x < gridSize; x++) {
      const idx = solver.index(x, 0, z);
      const tIdx = solved.grid[idx];
      if (tIdx < 0) continue;
      const tile = expandedTiles[tIdx];
      dummy.position.set(x * tileSize - half, 0, z * tileSize - half);
      dummy.rotation.set(0, -tile.rotation * (Math.PI * 0.5), 0);
      dummy.scale.set(1, 1, 1);
      dummy.updateMatrix();
      let list = byTileId.get(tile.id);
      if (!list) byTileId.set(tile.id, (list = []));
      list.push(dummy.matrix.clone());
    }
  }

  let totalTriangles = 0;
  for (const [tileId, matrices] of byTileId) {
    const meshes = parts[tileId];
    if (!meshes || matrices.length === 0) continue;
    meshes.forEach((part, pIdx) => {
      const im = new THREE.InstancedMesh(part.geometry, part.material, matrices.length);
      im.name = `wfc_${tileId}_${pIdx}`;
      im.castShadow = part.material !== mats.water && part.material !== mats.grass;
      im.receiveShadow = true;
      for (let i = 0; i < matrices.length; i++) im.setMatrixAt(i, matrices[i]);
      im.instanceMatrix.needsUpdate = true;
      group.add(im);
      const tpi = part.geometry.index
        ? part.geometry.index.count / 3
        : part.geometry.attributes.position.count / 3;
      totalTriangles += Math.round(tpi * matrices.length);
    });
  }

  // Earthy stone plinth skirt under the entire WFC diorama island
  const islandSpan = gridSize * tileSize;
  const plinth = new THREE.Mesh(
    new THREE.BoxGeometry(islandSpan + 0.6, 1.4, islandSpan + 0.6),
    new THREE.MeshStandardMaterial({ color: 0x5d574c, roughness: 0.94 }),
  );
  plinth.name = 'VillagePlinth';
  plinth.position.y = -1.1;
  plinth.receiveShadow = true;
  group.add(plinth);
  totalTriangles += 12;

  const update = (t) => {
    mats.water.roughness = 0.16 + 0.05 * Math.sin(t * 2.1);
  };

  return {
    group,
    theme,
    update,
    stats: {
      tiles: gridSize * gridSize,
      gridSize,
      tileVariants: expandedTiles.length,
      attempts: solved.attempts,
      solveMs: solved.solveMs,
      triangles: totalTriangles,
      worldSpan: islandSpan,
    },
  };
}
