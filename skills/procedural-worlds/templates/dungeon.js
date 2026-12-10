// Procedural 3D dungeon generator ported from threejs-procedural-dungeon
// by Majid Manzarpour (majidmanzarpour/threejs-procedural-dungeon, MIT).
// Pipeline: scatter -> AABB separate -> Bowyer-Watson Delaunay -> Prim MST + loops ->
// room semantics (entrance, hall, elite, treasure, shrine, boss) -> carve + rasterize ->
// BFS verification -> instanced 3D masonry, arches, pillars, torches and room props.

import * as THREE from 'three';

export const CELL_VOID = 0;
export const CELL_FLOOR = 1;
export const CELL_WALL = 2;
export const CELL_POOL = 3;

export const ROOM_TYPES = {
  ENTRANCE: 'entrance',
  HALL: 'hall',
  ELITE: 'elite',
  TREASURE: 'treasure',
  SHRINE: 'shrine',
  BOSS: 'boss',
};

export const DUNGEON_THEMES = {
  ancient: {
    label: 'Ancient Catacombs',
    bg: 0x0b0e16,
    fog: 0x0b0e16,
    hemiSky: 0x4b5c7d,
    hemiGround: 0x161412,
    dirColor: 0xffe4be,
    dirIntensity: 0.95,
    floor: 0x868b96,
    corridor: 0x6f7480,
    wall: 0x5c626f,
    cap: 0x7b8290,
    pillar: 0x737988,
    flame: 0xffa63d,
    flameCore: 0xfff3c8,
    torchColor: 0xff8c38,
    poolColor: null,
    poolEmissive: 0x000000,
    poolAmount: 0,
  },
  molten: {
    label: 'Molten Foundry',
    bg: 0x140806,
    fog: 0x1a0b06,
    hemiSky: 0x7d3d22,
    hemiGround: 0x200804,
    dirColor: 0xffd0a0,
    dirIntensity: 0.72,
    floor: 0x78675d,
    corridor: 0x5f4e45,
    wall: 0x4d3c34,
    cap: 0x6a5548,
    pillar: 0x5e4a40,
    flame: 0xff8424,
    flameCore: 0xffe6a8,
    torchColor: 0xff6e20,
    poolColor: 0x3b1206,
    poolEmissive: 0xff5a1a,
    poolAmount: 0.16,
  },
  frost: {
    label: 'Frost Vaults',
    bg: 0x0a1320,
    fog: 0x0e1b2c,
    hemiSky: 0x6a94be,
    hemiGround: 0x142030,
    dirColor: 0xd8ecff,
    dirIntensity: 1.0,
    floor: 0x95a5b8,
    corridor: 0x7b8b9c,
    wall: 0x5f748f,
    cap: 0x8ea6c2,
    pillar: 0x758ca8,
    flame: 0x7fd8ff,
    flameCore: 0xebf8ff,
    torchColor: 0x6ec4ff,
    poolColor: 0x4b87c2,
    poolEmissive: 0x70b8f0,
    poolAmount: 0.12,
  },
  verdant: {
    label: 'Verdant Ruins',
    bg: 0x0a140f,
    fog: 0x0d1b14,
    hemiSky: 0x4e7c62,
    hemiGround: 0x142218,
    dirColor: 0xdcf0c8,
    dirIntensity: 0.96,
    floor: 0x7d8a76,
    corridor: 0x65725e,
    wall: 0x4f5c4a,
    cap: 0x6d7d64,
    pillar: 0x5d6b58,
    flame: 0x64e0a4,
    flameCore: 0xe6fff0,
    torchColor: 0x4fd98c,
    poolColor: 0x103c36,
    poolEmissive: 0x2ba88c,
    poolAmount: 0.1,
  },
};

export const DUNGEON_THEME_NAMES = Object.keys(DUNGEON_THEMES);

// ---------------------------------------------------------------------------
// Deterministic Mulberry32 PRNG
// ---------------------------------------------------------------------------

export function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function makeRng(seed) {
  const r = mulberry32(seed);
  return {
    f: (a, b) => a + r() * (b - a),
    i: (a, b) => a + Math.floor(r() * (b - a + 1)),
    pick: (arr) => arr[Math.floor(r() * arr.length)],
    chance: (p) => r() < p,
    raw: r,
  };
}

// ---------------------------------------------------------------------------
// Bowyer-Watson Delaunay triangulation
// ---------------------------------------------------------------------------

export function delaunay(pts) {
  const n = pts.length;
  if (n < 2) return [];
  if (n === 2) return [[0, 1]];

  const P = pts.map((p, i) => ({
    x: p.x + ((i * 0.618033) % 1) * 1e-3,
    y: p.y + ((i * 0.414213) % 1) * 1e-3,
    i,
  }));

  let minX = 1e18, minY = 1e18, maxX = -1e18, maxY = -1e18;
  for (const p of P) {
    if (p.x < minX) minX = p.x;
    if (p.y < minY) minY = p.y;
    if (p.x > maxX) maxX = p.x;
    if (p.y > maxY) maxY = p.y;
  }

  const dm = Math.max(maxX - minX, maxY - minY, 1);
  const mx = (minX + maxX) * 0.5;
  const my = (minY + maxY) * 0.5;
  const s1 = { x: mx - 30 * dm, y: my - dm, i: -1 };
  const s2 = { x: mx, y: my + 30 * dm, i: -2 };
  const s3 = { x: mx + 30 * dm, y: my - dm, i: -3 };

  const mkTri = (a, b, c) => {
    const t = [a, b, c];
    const d = 2 * (a.x * (b.y - c.y) + b.x * (c.y - a.y) + c.x * (a.y - b.y));
    if (Math.abs(d) < 1e-12) {
      t.ccx = 0; t.ccy = 0; t.r2 = Infinity;
      return t;
    }
    const a2 = a.x * a.x + a.y * a.y;
    const b2 = b.x * b.x + b.y * b.y;
    const c2 = c.x * c.x + c.y * c.y;
    t.ccx = (a2 * (b.y - c.y) + b2 * (c.y - a.y) + c2 * (a.y - b.y)) / d;
    t.ccy = (a2 * (c.x - b.x) + b2 * (a.x - c.x) + c2 * (b.x - a.x)) / d;
    t.r2 = (a.x - t.ccx) * (a.x - t.ccx) + (a.y - t.ccy) * (a.y - t.ccy);
    return t;
  };

  let tris = [mkTri(s1, s2, s3)];
  for (const p of P) {
    const bad = [];
    const edges = [];
    for (const t of tris) {
      if ((p.x - t.ccx) * (p.x - t.ccx) + (p.y - t.ccy) * (p.y - t.ccy) < t.r2) bad.push(t);
    }
    for (const t of bad) {
      for (let e = 0; e < 3; e++) edges.push([t[e], t[(e + 1) % 3]]);
    }
    const poly = [];
    for (let i = 0; i < edges.length; i++) {
      let shared = false;
      for (let j = 0; j < edges.length; j++) {
        if (i === j) continue;
        const a = edges[i];
        const b = edges[j];
        if ((a[0] === b[0] && a[1] === b[1]) || (a[0] === b[1] && a[1] === b[0])) {
          shared = true;
          break;
        }
      }
      if (!shared) poly.push(edges[i]);
    }
    tris = tris.filter((t) => !bad.includes(t));
    for (const e of poly) tris.push(mkTri(e[0], e[1], p));
  }

  tris = tris.filter((t) => t[0].i >= 0 && t[1].i >= 0 && t[2].i >= 0);
  const seen = new Set();
  const out = [];
  for (const t of tris) {
    for (let e = 0; e < 3; e++) {
      const a = t[e].i;
      const b = t[(e + 1) % 3].i;
      const lo = Math.min(a, b);
      const hi = Math.max(a, b);
      const k = lo * 4096 + hi;
      if (!seen.has(k)) {
        seen.add(k);
        out.push([lo, hi]);
      }
    }
  }
  return out;
}

// ---------------------------------------------------------------------------
// Dungeon graph + rasterization generator
// ---------------------------------------------------------------------------

function tryGenerateDungeon(seed, opts) {
  const rng = makeRng(seed);
  const N = opts.roomCount;
  const theme = DUNGEON_THEMES[opts.theme] || DUNGEON_THEMES.ancient;

  // 1. Scatter varied room archetypes
  const R = Math.sqrt(N) * 4.2;
  const rooms = [];
  const large = [];
  for (let i = 0; i < N; i++) {
    const t = rng.raw();
    let w, h, arch;
    if (t < 0.42) { arch = 's'; w = rng.i(5, 7); h = rng.i(5, 7); }
    else if (t < 0.84) { arch = 'm'; w = rng.i(8, 11); h = rng.i(8, 11); }
    else { arch = 'l'; w = rng.i(12, 15); h = rng.i(12, 15); large.push(i); }
    const st = rng.raw();
    const shape = st < 0.62 ? 'rect' : (st < 0.84 ? 'ellipse' : 'oct');
    const ang = rng.f(0, Math.PI * 2);
    const rad = R * Math.sqrt(rng.raw());
    rooms.push({
      id: i,
      cx: Math.cos(ang) * rad,
      cy: Math.sin(ang) * rad,
      w,
      h,
      arch,
      shape,
      type: ROOM_TYPES.HALL,
      depth: 0,
      degree: 0,
    });
  }
  while (large.length < 2 && N >= 2) {
    const j = rng.i(0, N - 1);
    if (rooms[j].arch !== 'l') {
      rooms[j].arch = 'l';
      rooms[j].w = rng.i(12, 15);
      rooms[j].h = rng.i(12, 15);
      rooms[j].shape = 'rect';
      large.push(j);
    }
  }

  // 2. Iterative AABB separation
  const PAD = 2.5;
  const CX = new Float64Array(N);
  const CY = new Float64Array(N);
  const HW = new Float64Array(N);
  const HH = new Float64Array(N);
  for (let i = 0; i < N; i++) {
    CX[i] = rooms[i].cx;
    CY[i] = rooms[i].cy;
    HW[i] = rooms[i].w * 0.5 + PAD * 0.5;
    HH[i] = rooms[i].h * 0.5 + PAD * 0.5;
  }
  for (let iter = 0; iter < 260; iter++) {
    let moved = false;
    for (let i = 0; i < N; i++) {
      for (let j = i + 1; j < N; j++) {
        const ox = HW[i] + HW[j] - Math.abs(CX[i] - CX[j]);
        if (ox <= 0) continue;
        const oy = HH[i] + HH[j] - Math.abs(CY[i] - CY[j]);
        if (oy <= 0) continue;
        moved = true;
        if (ox < oy) {
          const s = CX[i] <= CX[j] ? -1 : 1;
          CX[i] += s * ox * 0.5;
          CX[j] -= s * ox * 0.5;
        } else {
          const s = CY[i] <= CY[j] ? -1 : 1;
          CY[i] += s * oy * 0.5;
          CY[j] -= s * oy * 0.5;
        }
      }
    }
    if (!moved) break;
  }
  for (let i = 0; i < N; i++) {
    rooms[i].cx = Math.round(CX[i]);
    rooms[i].cy = Math.round(CY[i]);
  }

  // 3. Delaunay -> Prim MST -> controlled loops + leaf guard
  const centers = rooms.map((r) => ({ x: r.cx, y: r.cy }));
  let delEdges = delaunay(centers);
  if (delEdges.length === 0) {
    delEdges = [];
    for (let i = 0; i < N - 1; i++) delEdges.push([i, i + 1]);
  }
  const elen = (e) => Math.hypot(centers[e[0]].x - centers[e[1]].x, centers[e[0]].y - centers[e[1]].y);

  const adj = Array.from({ length: N }, () => []);
  delEdges.forEach((e, idx) => {
    const w = elen(e);
    adj[e[0]].push({ b: e[1], w, idx });
    adj[e[1]].push({ b: e[0], w, idx });
  });

  const inT = new Uint8Array(N);
  inT[0] = 1;
  let inCount = 1;
  const mstIdx = new Set();
  while (inCount < N) {
    let best = null;
    for (let a = 0; a < N; a++) {
      if (!inT[a]) continue;
      for (const e of adj[a]) {
        if (!inT[e.b] && (!best || e.w < best.w)) best = e;
      }
    }
    if (!best) break;
    inT[best.b] = 1;
    inCount++;
    mstIdx.add(best.idx);
  }
  if (inCount < N) return { valid: false };

  let mstLenSum = 0;
  for (const idx of mstIdx) mstLenSum += elen(delEdges[idx]);
  const mstMean = mstLenSum / Math.max(1, mstIdx.size);

  const edges = [];
  delEdges.forEach((e, idx) => {
    if (mstIdx.has(idx)) {
      edges.push({ a: e[0], b: e[1], isLoop: false, isCritical: false });
    } else if (elen(e) < mstMean * 2.1 && rng.chance(opts.loopChance)) {
      edges.push({ a: e[0], b: e[1], isLoop: true, isCritical: false });
    }
  });
  for (const e of edges) {
    rooms[e.a].degree++;
    rooms[e.b].degree++;
  }

  // Leaf guard: preserve dead-end alcoves for entrance/treasure rooms
  if (N >= 10) {
    let leaves = rooms.filter((r) => r.degree === 1).length;
    while (leaves < 3) {
      let bi = -1;
      let bs = -1;
      for (let i = 0; i < edges.length; i++) {
        const e = edges[i];
        if (!e.isLoop) continue;
        const score = (rooms[e.a].degree === 2 ? 1 : 0) + (rooms[e.b].degree === 2 ? 1 : 0);
        if (score > bs) { bs = score; bi = i; }
      }
      if (bi < 0) break;
      const e = edges[bi];
      if (--rooms[e.a].degree === 1) leaves++;
      if (--rooms[e.b].degree === 1) leaves++;
      edges.splice(bi, 1);
    }
  }

  // 4. Semantic room tagging via BFS graph distance
  const gAdj = Array.from({ length: N }, () => []);
  edges.forEach((e, i) => {
    gAdj[e.a].push({ b: e.b, i });
    gAdj[e.b].push({ b: e.a, i });
  });

  let boss = 0;
  for (let i = 1; i < N; i++) {
    if (rooms[i].w * rooms[i].h > rooms[boss].w * rooms[boss].h) boss = i;
  }

  const distFrom = (src) => {
    const D = new Int32Array(N).fill(-1);
    D[src] = 0;
    const q = [src];
    for (let h = 0; h < q.length; h++) {
      const a = q[h];
      for (const e of gAdj[a]) {
        if (D[e.b] < 0) {
          D[e.b] = D[a] + 1;
          q.push(e.b);
        }
      }
    }
    return D;
  };

  const dBoss = distFrom(boss);
  let entrance = -1;
  let bestD = -1;
  for (let i = 0; i < N; i++) {
    if (i !== boss && rooms[i].degree === 1 && dBoss[i] > bestD) { bestD = dBoss[i]; entrance = i; }
  }
  if (entrance < 0) {
    for (let i = 0; i < N; i++) {
      if (i !== boss && dBoss[i] > bestD) { bestD = dBoss[i]; entrance = i; }
    }
  }

  const dEnt = distFrom(entrance);
  let maxDepth = 1;
  for (let i = 0; i < N; i++) if (dEnt[i] > maxDepth) maxDepth = dEnt[i];
  rooms.forEach((r, i) => { r.depth = Math.max(0, dEnt[i]); });
  rooms[entrance].type = ROOM_TYPES.ENTRANCE;
  rooms[boss].type = ROOM_TYPES.BOSS;

  // Trace critical path from entrance to boss
  const par = new Int32Array(N).fill(-1);
  const pe = new Int32Array(N).fill(-1);
  const q = [entrance];
  const vis = new Uint8Array(N);
  vis[entrance] = 1;
  for (let h = 0; h < q.length; h++) {
    const a = q[h];
    for (const e of gAdj[a]) {
      if (!vis[e.b]) {
        vis[e.b] = 1;
        par[e.b] = a;
        pe[e.b] = e.i;
        q.push(e.b);
      }
    }
  }
  const critRooms = new Set();
  for (let c = boss; c !== -1; c = par[c]) {
    critRooms.add(c);
    if (pe[c] >= 0) edges[pe[c]].isCritical = true;
    if (c === entrance) break;
  }

  // Assign treasure to deep dead ends, shrine to side rooms, elite near boss
  const leafIds = [];
  for (let i = 0; i < N; i++) {
    if (i !== entrance && i !== boss && rooms[i].degree === 1) leafIds.push(i);
  }
  leafIds.sort((a, b) => rooms[b].depth - rooms[a].depth);
  leafIds.slice(0, 3).forEach((i) => { rooms[i].type = ROOM_TYPES.TREASURE; });

  const shrineCand = rooms
    .filter((r) => r.type === ROOM_TYPES.HALL && !critRooms.has(r.id))
    .map((r) => r.id);
  for (let k = 0; k < 2 && shrineCand.length > 0; k++) {
    const pick = shrineCand.splice(rng.i(0, shrineCand.length - 1), 1)[0];
    rooms[pick].type = ROOM_TYPES.SHRINE;
  }

  const eliteCand = [...critRooms].filter((i) => rooms[i].type === ROOM_TYPES.HALL && rooms[i].depth >= maxDepth * 0.5);
  if (eliteCand.length > 0) rooms[eliteCand[eliteCand.length - 1]].type = ROOM_TYPES.ELITE;

  // 5. Rasterize rooms, corridors, walls, doorways and liquid pools
  let minX = 1e9, minY = 1e9, maxX = -1e9, maxY = -1e9;
  for (const r of rooms) {
    minX = Math.min(minX, r.cx - Math.ceil(r.w * 0.5));
    maxX = Math.max(maxX, r.cx + Math.ceil(r.w * 0.5));
    minY = Math.min(minY, r.cy - Math.ceil(r.h * 0.5));
    maxY = Math.max(maxY, r.cy + Math.ceil(r.h * 0.5));
  }
  const PADG = 3;
  const offX = PADG - minX;
  const offY = PADG - minY;
  const W = maxX - minX + PADG * 2 + 1;
  const H = maxY - minY + PADG * 2 + 1;
  for (const r of rooms) {
    r.cx += offX;
    r.cy += offY;
  }

  const grid = new Uint8Array(W * H);
  const roomId = new Int16Array(W * H).fill(-1);
  const corridor = new Uint8Array(W * H);
  const idx = (x, y) => y * W + x;
  const inB = (x, y) => x >= 0 && y >= 0 && x < W && y < H;

  for (const r of rooms) {
    const rx = r.w * 0.5;
    const ry = r.h * 0.5;
    const ch = Math.min(rx, ry) * 0.55;
    const irx2 = 1 / (rx * rx);
    const iry2 = 1 / (ry * ry);
    const y0 = Math.max(1, Math.floor(r.cy - ry));
    const y1 = Math.min(H - 2, Math.ceil(r.cy + ry));
    const x0 = Math.max(1, Math.floor(r.cx - rx));
    const x1 = Math.min(W - 2, Math.ceil(r.cx + rx));
    for (let y = y0; y <= y1; y++) {
      const dy = y - r.cy;
      const ady = Math.abs(dy);
      if (ady > ry) continue;
      for (let x = x0; x <= x1; x++) {
        const dx = x - r.cx;
        const adx = Math.abs(dx);
        if (adx > rx) continue;
        let ok = true;
        if (r.shape === 'ellipse') ok = dx * dx * irx2 + dy * dy * iry2 <= 1.0;
        else if (r.shape === 'oct') ok = adx <= rx - ch || ady <= ry - ch || (adx - (rx - ch)) + (ady - (ry - ch)) <= ch;
        if (ok) {
          const c = idx(x, y);
          grid[c] = CELL_FLOOR;
          roomId[c] = r.id;
        }
      }
    }
  }

  const stamp = (x, y) => {
    if (inB(x, y) && grid[idx(x, y)] !== CELL_FLOOR) {
      grid[idx(x, y)] = CELL_FLOOR;
      corridor[idx(x, y)] = 1;
    }
  };
  const offs = (w) => (w === 1 ? [0] : (w === 2 ? [0, 1] : [-1, 0, 1]));
  const hLine = (x0, x1, y, w) => {
    const o = offs(w);
    for (let x = Math.min(x0, x1); x <= Math.max(x0, x1); x++) {
      for (const k of o) stamp(x, y + k);
    }
  };
  const vLine = (y0, y1, x, w) => {
    const o = offs(w);
    for (let y = Math.min(y0, y1); y <= Math.max(y0, y1); y++) {
      for (const k of o) stamp(x + k, y);
    }
  };

  for (const e of edges) {
    const A = rooms[e.a];
    const B = rooms[e.b];
    const w = e.isCritical ? 3 : 2;
    const ovX = Math.min(A.cx + A.w * 0.5, B.cx + B.w * 0.5) - Math.max(A.cx - A.w * 0.5, B.cx - B.w * 0.5);
    const ovY = Math.min(A.cy + A.h * 0.5, B.cy + B.h * 0.5) - Math.max(A.cy - A.h * 0.5, B.cy - B.h * 0.5);
    if (ovX >= w + 2 && Math.abs(A.cy - B.cy) > 0) {
      const x = Math.round((Math.max(A.cx - A.w * 0.5, B.cx - B.w * 0.5) + Math.min(A.cx + A.w * 0.5, B.cx + B.w * 0.5)) * 0.5);
      vLine(A.cy, B.cy, x, w);
    } else if (ovY >= w + 2 && Math.abs(A.cx - B.cx) > 0) {
      const y = Math.round((Math.max(A.cy - A.h * 0.5, B.cy - B.h * 0.5) + Math.min(A.cy + A.h * 0.5, B.cy + B.h * 0.5)) * 0.5);
      hLine(A.cx, B.cx, y, w);
    } else if (rng.chance(0.5)) {
      hLine(A.cx, B.cx, A.cy, w);
      vLine(A.cy, B.cy, B.cx, w);
    } else {
      vLine(A.cy, B.cy, A.cx, w);
      hLine(A.cx, B.cx, B.cy, w);
    }
  }

  // Surround every floor cell with stone walls
  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      if (grid[idx(x, y)] !== CELL_FLOOR) continue;
      for (let ny = Math.max(0, y - 1); ny <= Math.min(H - 1, y + 1); ny++) {
        for (let nx = Math.max(0, x - 1); nx <= Math.min(W - 1, x + 1); nx++) {
          if (grid[idx(nx, ny)] === CELL_VOID) grid[idx(nx, ny)] = CELL_WALL;
        }
      }
    }
  }

  // Detect doorway cells where corridors enter rooms
  const doorway = new Uint8Array(W * H);
  for (let y = 1; y < H - 1; y++) {
    for (let x = 1; x < W - 1; x++) {
      const c = idx(x, y);
      if (!corridor[c]) continue;
      if (roomId[c + 1] >= 0 || roomId[c - 1] >= 0 || roomId[c + W] >= 0 || roomId[c - W] >= 0) {
        doorway[c] = 1;
      }
    }
  }

  // Optional sunken theme pools carved into wall alcoves
  const pools = [];
  if (theme.poolAmount > 0) {
    const cand = [];
    for (let y = 2; y < H - 2; y++) {
      for (let x = 2; x < W - 2; x++) {
        const c = idx(x, y);
        if (grid[c] !== CELL_WALL) continue;
        let nf = 0;
        if (grid[c + 1] === CELL_FLOOR) nf++;
        if (grid[c - 1] === CELL_FLOOR) nf++;
        if (grid[c + W] === CELL_FLOOR) nf++;
        if (grid[c - W] === CELL_FLOOR) nf++;
        if (nf === 1) cand.push({ x, y });
      }
    }
    const target = Math.round(cand.length * theme.poolAmount);
    for (const s of cand) {
      if (pools.length >= target) break;
      if (pools.some((p) => Math.max(Math.abs(p.x - s.x), Math.abs(p.y - s.y)) < 4)) continue;
      const c = idx(s.x, s.y);
      grid[c] = CELL_POOL;
      for (let oy = -1; oy <= 1; oy++) {
        for (let ox = -1; ox <= 1; ox++) {
          const ni = idx(s.x + ox, s.y + oy);
          if (grid[ni] === CELL_VOID) grid[ni] = CELL_WALL;
        }
      }
      pools.push(s);
    }
  }

  // Verify BFS floor connectivity from entrance center
  const ent = rooms[entrance];
  const bfsVis = new Uint8Array(W * H);
  const startC = idx(ent.cx, ent.cy);
  const bq = [startC];
  bfsVis[startC] = 1;
  let reached = 0;
  for (let h = 0; h < bq.length; h++) {
    const c = bq[h];
    reached++;
    const cx = c % W;
    const cy = (c - cx) / W;
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const nx = cx + dx;
      const ny = cy + dy;
      if (!inB(nx, ny)) continue;
      const ni = idx(nx, ny);
      if (!bfsVis[ni] && grid[ni] === CELL_FLOOR) {
        bfsVis[ni] = 1;
        bq.push(ni);
      }
    }
  }
  const bossRoom = rooms[boss];
  const valid = bfsVis[idx(bossRoom.cx, bossRoom.cy)] === 1;

  return {
    valid,
    seed,
    width: W,
    height: H,
    grid,
    roomId,
    corridor,
    doorway,
    rooms,
    edges,
    pools,
    entrance,
    boss,
    stats: {
      rooms: rooms.length,
      floorCells: reached,
      pools: pools.length,
    },
  };
}

export function generateDungeon(options = {}) {
  const opts = {
    seed: options.seed ?? 1337,
    roomCount: Math.max(6, Math.min(28, options.roomCount ?? 14)),
    loopChance: options.loopChance ?? 0.28,
    theme: options.theme ?? 'ancient',
  };
  let seed = opts.seed >>> 0;
  let result = null;
  for (let attempt = 0; attempt < 6; attempt++) {
    result = tryGenerateDungeon(seed, opts);
    if (result.valid) break;
    seed = (Math.imul(seed, 9301) + 49297) >>> 0;
  }
  return result;
}

// ---------------------------------------------------------------------------
// Procedural stone textures and 3D instanced dungeon mesh builder
// ---------------------------------------------------------------------------

const stoneTexCache = new Map();

function makeStoneTexture(kind = 'floor', seed = 7) {
  const key = `${kind}_${seed}`;
  if (stoneTexCache.has(key)) return stoneTexCache.get(key);
  const c = document.createElement('canvas');
  c.width = 256;
  c.height = 256;
  const g = c.getContext('2d');
  const rng = makeRng(seed);

  g.fillStyle = kind === 'wall' ? '#b8b8b8' : '#cacaca';
  g.fillRect(0, 0, 256, 256);

  const rows = kind === 'wall' ? 8 : 4;
  const cols = kind === 'wall' ? 4 : 4;
  const rh = 256 / rows;
  const cw = 256 / cols;

  for (let r = 0; r < rows; r++) {
    const off = (r % 2) * (cw * 0.5);
    for (let col = -1; col <= cols; col++) {
      const v = rng.i(165, 224);
      g.fillStyle = `rgb(${v},${v},${v})`;
      g.fillRect(col * cw + off + 2, r * rh + 2, cw - 4, rh - 4);
      g.strokeStyle = 'rgba(40,42,48,0.65)';
      g.lineWidth = 3;
      g.strokeRect(col * cw + off + 1, r * rh + 1, cw - 2, rh - 2);
    }
  }

  for (let i = 0; i < 700; i++) {
    const x = rng.f(0, 256);
    const y = rng.f(0, 256);
    g.fillStyle = i % 2 === 0 ? 'rgba(255,255,255,0.08)' : 'rgba(0,0,0,0.11)';
    g.fillRect(x, y, 3, 3);
  }

  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
  stoneTexCache.set(key, tex);
  return tex;
}

export function buildDungeonMesh(dungeon, themeKey = 'ancient') {
  const theme = DUNGEON_THEMES[themeKey] || DUNGEON_THEMES.ancient;
  const group = new THREE.Group();
  group.name = `ProceduralDungeon_${themeKey}`;

  const TILE = 1.6;
  const WALL_H = 3.0;
  const W = dungeon.width;
  const H = dungeon.height;
  const ox = -W * 0.5 * TILE;
  const oz = -H * 0.5 * TILE;
  const toWorld = (x, z) => [ox + x * TILE, oz + z * TILE];
  const idx = (x, y) => y * W + x;

  const floorTex = makeStoneTexture('floor', 11);
  const wallTex = makeStoneTexture('wall', 23);

  const floorMat = new THREE.MeshStandardMaterial({ map: floorTex, color: 0xffffff, roughness: 0.9, metalness: 0.05 });
  const wallMat = new THREE.MeshStandardMaterial({ map: wallTex, color: theme.wall, roughness: 0.88, metalness: 0.06 });
  const capMat = new THREE.MeshStandardMaterial({ color: theme.cap, roughness: 0.82, metalness: 0.08 });
  const pillarMat = new THREE.MeshStandardMaterial({ map: wallTex, color: theme.pillar, roughness: 0.84, metalness: 0.08 });
  const ironMat = new THREE.MeshStandardMaterial({ color: 0x262930, roughness: 0.5, metalness: 0.72 });
  const woodMat = new THREE.MeshStandardMaterial({ color: 0x6c472c, roughness: 0.82 });
  const goldMat = new THREE.MeshStandardMaterial({ color: 0xe6b446, roughness: 0.34, metalness: 0.78 });
  const flameMat = new THREE.MeshStandardMaterial({
    color: theme.flameCore,
    emissive: theme.flame,
    emissiveIntensity: 2.2,
    roughness: 0.2,
  });

  const floorMatrices = [];
  const floorColors = [];
  const wallMatrices = [];
  const capMatrices = [];
  const poolMatrices = [];
  const archMatrices = [];
  const pillarMatrices = [];
  const torchPositions = [];

  const roomBase = new THREE.Color(theme.floor);
  const corrBase = new THREE.Color(theme.corridor);
  const roomAccents = {
    entrance: new THREE.Color(0x4cb8a8),
    hall: roomBase,
    elite: new THREE.Color(0x8864c8),
    treasure: new THREE.Color(0xd2a44c),
    shrine: new THREE.Color(0x5a8ce0),
    boss: new THREE.Color(0xc84b42),
  };

  const dummy = new THREE.Object3D();
  const rng = makeRng(dungeon.seed + 911);

  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const c = idx(x, y);
      const cell = dungeon.grid[c];
      const [wx, wz] = toWorld(x, y);

      if (cell === CELL_FLOOR) {
        dummy.position.set(wx, -0.18, wz);
        dummy.rotation.set(0, 0, 0);
        dummy.scale.set(1, 1, 1);
        dummy.updateMatrix();
        floorMatrices.push(dummy.matrix.clone());

        const rid = dungeon.roomId[c];
        const col = new THREE.Color();
        if (rid >= 0) {
          const rt = dungeon.rooms[rid].type;
          col.copy(roomBase).lerp(roomAccents[rt] || roomBase, rt === ROOM_TYPES.HALL ? 0 : 0.22);
        } else {
          col.copy(corrBase);
        }
        col.multiplyScalar(0.92 + rng.f(0, 0.14));
        floorColors.push(col);

        // Doorway arches where corridors meet room edges (thin 1-cell check)
        if (dungeon.doorway[c] && x > 1 && x < W - 2 && y > 1 && y < H - 2) {
          const wallEW = dungeon.grid[c - 1] === CELL_WALL && dungeon.grid[c + 1] === CELL_WALL;
          const wallNS = dungeon.grid[c - W] === CELL_WALL && dungeon.grid[c + W] === CELL_WALL;
          if (wallEW || wallNS) {
            dummy.position.set(wx, 0, wz);
            dummy.rotation.set(0, wallNS ? Math.PI * 0.5 : 0, 0);
            dummy.scale.set(1, 1, 1);
            dummy.updateMatrix();
            archMatrices.push(dummy.matrix.clone());
          }
        }
      } else if (cell === CELL_WALL) {
        dummy.position.set(wx, WALL_H * 0.5, wz);
        dummy.rotation.set(0, 0, 0);
        dummy.scale.set(1, 1, 1);
        dummy.updateMatrix();
        wallMatrices.push(dummy.matrix.clone());

        dummy.position.set(wx, WALL_H + 0.1, wz);
        dummy.updateMatrix();
        capMatrices.push(dummy.matrix.clone());
      } else if (cell === CELL_POOL) {
        dummy.position.set(wx, -0.1, wz);
        dummy.rotation.set(0, 0, 0);
        dummy.scale.set(1, 1, 1);
        dummy.updateMatrix();
        poolMatrices.push(dummy.matrix.clone());
      }
    }
  }

  // Room pillars, torches and semantic centerpiece props
  const propsGroup = new THREE.Group();
  propsGroup.name = 'DungeonProps';

  for (const r of dungeon.rooms) {
    const [rx, rz] = toWorld(r.cx, r.cy);

    // Fluted pillars in medium/large rooms
    if (r.w >= 9 && r.h >= 9) {
      const pxOff = Math.max(2, Math.floor(r.w * 0.28));
      const pzOff = Math.max(2, Math.floor(r.h * 0.28));
      for (const sx of [-1, 1]) {
        for (const sz of [-1, 1]) {
          const gx = r.cx + sx * pxOff;
          const gz = r.cy + sz * pzOff;
          if (gx > 0 && gz > 0 && gx < W - 1 && gz < H - 1 && dungeon.grid[idx(gx, gz)] === CELL_FLOOR) {
            const [px, pz] = toWorld(gx, gz);
            dummy.position.set(px, 0, pz);
            dummy.rotation.set(0, 0, 0);
            dummy.scale.set(1, 1, 1);
            dummy.updateMatrix();
            pillarMatrices.push(dummy.matrix.clone());
          }
        }
      }
    }

    // Place 1 to 2 sconces near room edges
    const tx = r.cx + Math.round(r.w * 0.34);
    const tz = r.cy;
    if (tx < W - 1 && dungeon.grid[idx(tx, tz)] === CELL_FLOOR) {
      const [wx, wz] = toWorld(tx, tz);
      torchPositions.push(new THREE.Vector3(wx, 1.45, wz));
    }
    if (r.type === ROOM_TYPES.BOSS || r.type === ROOM_TYPES.ENTRANCE || r.type === ROOM_TYPES.SHRINE) {
      const [wx, wz] = toWorld(r.cx - Math.round(r.w * 0.32), r.cy);
      torchPositions.push(new THREE.Vector3(wx, 1.45, wz));
    }

    // Semantic centerpieces
    if (r.type === ROOM_TYPES.TREASURE) {
      const chest = new THREE.Group();
      const body = new THREE.Mesh(new THREE.BoxGeometry(1.15, 0.72, 0.78), woodMat);
      body.position.y = 0.36;
      const lid = new THREE.Mesh(new THREE.CylinderGeometry(0.39, 0.39, 1.15, 10, 1, false, 0, Math.PI), woodMat);
      lid.rotation.z = Math.PI * 0.5;
      lid.position.y = 0.72;
      const bandL = new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.82, 0.84), goldMat);
      bandL.position.set(-0.36, 0.44, 0);
      const bandR = bandL.clone();
      bandR.position.x = 0.36;
      const clasp = new THREE.Mesh(new THREE.BoxGeometry(0.18, 0.24, 0.1), goldMat);
      clasp.position.set(0, 0.62, 0.41);
      body.castShadow = lid.castShadow = true;
      chest.add(body, lid, bandL, bandR, clasp);
      chest.position.set(rx, 0, rz);
      propsGroup.add(chest);
    } else if (r.type === ROOM_TYPES.SHRINE) {
      const shrine = new THREE.Group();
      const base = new THREE.Mesh(new THREE.CylinderGeometry(1.25, 1.48, 0.36, 8), capMat);
      base.position.y = 0.18;
      const plinth = new THREE.Mesh(new THREE.BoxGeometry(0.85, 1.15, 0.85), pillarMat);
      plinth.position.y = 0.92;
      const crystal = new THREE.Mesh(
        new THREE.OctahedronGeometry(0.46, 0),
        new THREE.MeshStandardMaterial({
          color: 0xaad6ff,
          emissive: 0x4e96ff,
          emissiveIntensity: 1.5,
          roughness: 0.2,
          metalness: 0.15,
        }),
      );
      crystal.position.y = 2.1;
      crystal.name = 'ShrineCrystal';
      base.castShadow = plinth.castShadow = true;
      shrine.add(base, plinth, crystal);
      shrine.position.set(rx, 0, rz);
      propsGroup.add(shrine);
    } else if (r.type === ROOM_TYPES.BOSS) {
      const dais = new THREE.Group();
      const step1 = new THREE.Mesh(new THREE.CylinderGeometry(3.2, 3.5, 0.35, 8), capMat);
      step1.position.y = 0.175;
      const step2 = new THREE.Mesh(new THREE.CylinderGeometry(2.3, 2.55, 0.35, 8), wallMat);
      step2.position.y = 0.525;
      const altar = new THREE.Mesh(new THREE.BoxGeometry(1.4, 1.05, 0.9), pillarMat);
      altar.position.y = 1.22;
      step1.receiveShadow = step2.receiveShadow = altar.castShadow = true;
      dais.add(step1, step2, altar);
      dais.position.set(rx, 0, rz);
      propsGroup.add(dais);
    } else if (r.type === ROOM_TYPES.ENTRANCE) {
      const portal = new THREE.Group();
      const step = new THREE.Mesh(new THREE.BoxGeometry(2.2, 0.25, 2.2), capMat);
      step.position.y = 0.125;
      const left = new THREE.Mesh(new THREE.BoxGeometry(0.36, 2.5, 0.36), pillarMat);
      left.position.set(-0.92, 1.35, 0);
      const right = left.clone();
      right.position.x = 0.92;
      const top = new THREE.Mesh(new THREE.BoxGeometry(2.35, 0.38, 0.44), capMat);
      top.position.set(0, 2.72, 0);
      left.castShadow = right.castShadow = top.castShadow = true;
      portal.add(step, left, right, top);
      portal.position.set(rx, 0, rz);
      propsGroup.add(portal);
    }
  }

  let totalTriangles = 0;
  const addInstanced = (geo, mat, matrices, colors = null, name = 'DungeonMesh', castShadow = true) => {
    if (matrices.length === 0) return null;
    const im = new THREE.InstancedMesh(geo, mat, matrices.length);
    im.name = name;
    im.castShadow = castShadow;
    im.receiveShadow = true;
    for (let i = 0; i < matrices.length; i++) {
      im.setMatrixAt(i, matrices[i]);
      if (colors) im.setColorAt(i, colors[i]);
    }
    im.instanceMatrix.needsUpdate = true;
    if (colors) im.instanceColor.needsUpdate = true;
    group.add(im);
    const tpi = geo.index ? geo.index.count / 3 : geo.attributes.position.count / 3;
    totalTriangles += Math.round(tpi * matrices.length);
    return im;
  };

  addInstanced(new THREE.BoxGeometry(TILE, 0.36, TILE), floorMat, floorMatrices, floorColors, 'DungeonFloors', false);
  addInstanced(new THREE.BoxGeometry(TILE, WALL_H, TILE), wallMat, wallMatrices, null, 'DungeonWalls', true);
  addInstanced(new THREE.BoxGeometry(TILE * 1.04, 0.22, TILE * 1.04), capMat, capMatrices, null, 'DungeonCaps', true);

  // Pillars (base + fluted shaft + capital)
  const shaftGeo = new THREE.CylinderGeometry(0.3, 0.34, WALL_H - 0.1, 8);
  shaftGeo.translate(0, (WALL_H - 0.1) * 0.5, 0);
  const plinthGeo = new THREE.BoxGeometry(0.92, 0.28, 0.92);
  plinthGeo.translate(0, 0.14, 0);
  const capitalGeo = new THREE.BoxGeometry(0.96, 0.24, 0.96);
  capitalGeo.translate(0, WALL_H - 0.12, 0);
  addInstanced(shaftGeo, pillarMat, pillarMatrices, null, 'DungeonPillars', true);
  addInstanced(plinthGeo, capMat, pillarMatrices, null, 'PillarBases', true);
  addInstanced(capitalGeo, capMat, pillarMatrices, null, 'PillarCaps', true);

  // Doorway stone arches
  const lintelGeo = new THREE.BoxGeometry(TILE * 1.15, 0.42, 0.42);
  lintelGeo.translate(0, WALL_H - 0.25, 0);
  addInstanced(lintelGeo, capMat, archMatrices, null, 'DungeonArches', true);

  // Glowing theme pools
  let poolMat = null;
  if (poolMatrices.length > 0 && theme.poolColor !== null) {
    poolMat = new THREE.MeshStandardMaterial({
      color: theme.poolColor,
      emissive: theme.poolEmissive,
      emissiveIntensity: 1.15,
      roughness: 0.24,
      metalness: 0.1,
    });
    addInstanced(new THREE.BoxGeometry(TILE * 0.94, 0.2, TILE * 0.94), poolMat, poolMatrices, null, 'DungeonPools', false);
  }

  // Torch stands, flickering flames and budgeted point lights (max 10)
  const standMatrices = [];
  const flameMatrices = [];
  const torchLights = [];
  const maxLights = 10;
  const lightStride = Math.max(1, Math.ceil(torchPositions.length / maxLights));

  torchPositions.forEach((pos, i) => {
    dummy.position.set(pos.x, pos.y * 0.5, pos.z);
    dummy.rotation.set(0, 0, 0);
    dummy.scale.set(1, 1, 1);
    dummy.updateMatrix();
    standMatrices.push(dummy.matrix.clone());

    dummy.position.set(pos.x, pos.y + 0.24, pos.z);
    dummy.updateMatrix();
    flameMatrices.push(dummy.matrix.clone());

    if (i % lightStride === 0 && torchLights.length < maxLights) {
      const pl = new THREE.PointLight(theme.torchColor, 4.6, 15, 1.5);
      pl.position.set(pos.x, pos.y + 0.55, pos.z);
      group.add(pl);
      torchLights.push({ light: pl, phase: i * 1.7, baseIntensity: 4.6 });
    }
  });

  addInstanced(new THREE.CylinderGeometry(0.08, 0.14, 1.45, 6), ironMat, standMatrices, null, 'TorchStands', true);
  const flameMesh = addInstanced(new THREE.ConeGeometry(0.18, 0.44, 6), flameMat, flameMatrices, null, 'TorchFlames', false);
  group.add(propsGroup);

  const crystals = [];
  propsGroup.traverse((o) => {
    if (o.name === 'ShrineCrystal') crystals.push(o);
  });

  const update = (t) => {
    for (const tl of torchLights) {
      const flicker = 1.0 + 0.14 * Math.sin(t * 7.5 + tl.phase) + 0.08 * Math.sin(t * 15.2 + tl.phase * 1.9);
      tl.light.intensity = tl.baseIntensity * flicker;
    }
    if (flameMesh) {
      for (let i = 0; i < torchPositions.length; i++) {
        const pos = torchPositions[i];
        const s = 0.88 + 0.22 * Math.sin(t * 9.0 + i * 2.1);
        dummy.position.set(pos.x, pos.y + 0.22 + (s - 1) * 0.08, pos.z);
        dummy.rotation.set(0, t * 1.2 + i, 0);
        dummy.scale.set(1, s, 1);
        dummy.updateMatrix();
        flameMesh.setMatrixAt(i, dummy.matrix);
      }
      flameMesh.instanceMatrix.needsUpdate = true;
    }
    for (const c of crystals) {
      c.rotation.y = t * 1.1;
      c.position.y = 2.05 + 0.12 * Math.sin(t * 2.4);
    }
    if (poolMat) {
      poolMat.emissiveIntensity = 1.05 + 0.22 * Math.sin(t * 2.6);
    }
  };

  return {
    group,
    theme,
    update,
    stats: {
      rooms: dungeon.rooms.length,
      floorCells: dungeon.stats.floorCells,
      pools: dungeon.pools.length,
      torches: torchPositions.length,
      triangles: totalTriangles,
      worldSpan: Number((Math.max(W, H) * TILE).toFixed(1)),
    },
  };
}
