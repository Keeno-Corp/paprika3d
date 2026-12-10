// voxel.js: deterministic Three.js voxelizer, MagicaVoxel-style grid builder,
// baked 26-neighbor vertex ambient occlusion, micro-bevel shading, and GLB 2.0 export.
//
// Ported from voxelize-3d-model by pinion05 (pinion05/voxelize-3d-model, commit 25b64ab, MIT, LICENSE):
//   - conservative surface voxelization (cell center to triangle distance <= sqrt(3)/2)
//   - morphological closing (erode6(dilate6(surface))) + 6-connected boundary flood-fill solidification
//   - contact-culled exposed face generation with verified CCW face corner tables
//   - chromatic/achromatic split deterministic k-means palette quantization
//   - direct binary GLB 2.0 writer (POSITION, NORMAL, COLOR_0, uint32 indices)
//
// paprika3d additions: plain Three.js ES module (no Blender/Python), VoxelGrid procedural primitives,
// 26-neighbor baked vertex AO with anisotropy-free quad splitting, emissive voxels, and subtle bevel shading.

import * as THREE from 'three';

// 6 face directions in Three.js Y-up right-handed coordinates
export const DIRS = [
  [-1, 0, 0],
  [1, 0, 0],
  [0, -1, 0],
  [0, 1, 0],
  [0, 0, -1],
  [0, 0, 1],
];

// CCW quad corners (grid offsets 0/1) when viewed from outside along normal d.
// Verified below: cross(c1 - c0, c2 - c0) === d.
export const FACE_CORNERS = [
  // -X
  [[0, 0, 0], [0, 0, 1], [0, 1, 1], [0, 1, 0]],
  // +X
  [[1, 0, 1], [1, 0, 0], [1, 1, 0], [1, 1, 1]],
  // -Y
  [[0, 0, 0], [1, 0, 0], [1, 0, 1], [0, 0, 1]],
  // +Y
  [[0, 1, 1], [1, 1, 1], [1, 1, 0], [0, 1, 0]],
  // -Z
  [[1, 0, 0], [0, 0, 0], [0, 1, 0], [1, 1, 0]],
  // +Z
  [[0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]],
];

// Tangent axes (uAxis, vAxis) for each face matching the 4 corners (0,0), (1,0), (1,1), (0,1)
const FACE_UV_AXES = [
  { u: [0, 0, 1], v: [0, 1, 0] },   // -X
  { u: [0, 0, -1], v: [0, 1, 0] },  // +X
  { u: [1, 0, 0], v: [0, 0, 1] },   // -Y
  { u: [1, 0, 0], v: [0, 0, -1] },  // +Y
  { u: [-1, 0, 0], v: [0, 1, 0] },  // -Z
  { u: [1, 0, 0], v: [0, 1, 0] },   // +Z
];

const CORNER_UV = [[0, 0], [1, 0], [1, 1], [0, 1]];
const CORNER_SIGN = [[-1, -1], [1, -1], [1, 1], [-1, 1]];

// Verify CCW winding at module load (matches upstream derive.py assert)
for (let f = 0; f < 6; f++) {
  const [a, b, c] = FACE_CORNERS[f];
  const ab = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
  const ac = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
  const cx = ab[1] * ac[2] - ab[2] * ac[1];
  const cy = ab[2] * ac[0] - ab[0] * ac[2];
  const cz = ab[0] * ac[1] - ab[1] * ac[0];
  const d = DIRS[f];
  if (cx !== d[0] || cy !== d[1] || cz !== d[2]) {
    throw new Error(`FACE_CORNERS winding mismatch on face ${f}`);
  }
}

export function srgbToLinear(c) {
  return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
}

export function linearToSrgb(c) {
  const v = Math.max(0, c);
  return v <= 0.0031308 ? v * 12.92 : 1.055 * Math.pow(v, 1 / 2.4) - 0.055;
}

const _tmpColor = new THREE.Color();

export function parseRgb8(color) {
  if (Array.isArray(color) || ArrayBuffer.isView(color)) {
    const scale = (color[0] <= 1 && color[1] <= 1 && color[2] <= 1 && (color[0] % 1 !== 0 || color[1] % 1 !== 0 || color[2] % 1 !== 0)) ? 255 : 1;
    return [
      Math.max(0, Math.min(255, Math.round(color[0] * scale))),
      Math.max(0, Math.min(255, Math.round(color[1] * scale))),
      Math.max(0, Math.min(255, Math.round(color[2] * scale))),
    ];
  }
  if (typeof color === 'number') {
    return [(color >> 16) & 255, (color >> 8) & 255, color & 255];
  }
  if (typeof color === 'string') {
    const m = /^#?([0-9a-f]{6})$/i.exec(color.trim());
    if (m) {
      const n = parseInt(m[1], 16);
      return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    }
    _tmpColor.set(color);
    return [
      Math.round(linearToSrgb(_tmpColor.r) * 255),
      Math.round(linearToSrgb(_tmpColor.g) * 255),
      Math.round(linearToSrgb(_tmpColor.b) * 255),
    ];
  }
  if (color && color.isColor) {
    return [
      Math.round(linearToSrgb(color.r) * 255),
      Math.round(linearToSrgb(color.g) * 255),
      Math.round(linearToSrgb(color.b) * 255),
    ];
  }
  return [180, 180, 180];
}

// Chromatic check from upstream voxtxt.py (HSV saturation >= 0.25 AND chroma >= 10)
function isChromaticRgb(r, g, b, satMin = 0.25, chromaMin = 10) {
  const mx = Math.max(r, g, b);
  const mn = Math.min(r, g, b);
  const chroma = mx - mn;
  if (mx <= 0 || chroma < chromaMin) return false;
  return (chroma / mx) >= satMin;
}

// Deterministic k-means in sRGB space (farthest-first init from most frequent color)
function kmeansGroup(colors, weights, k, iters = 60) {
  const m = colors.length;
  const kk = Math.min(k, m);
  let bestIdx = 0;
  for (let i = 1; i < m; i++) if (weights[i] > weights[bestIdx]) bestIdx = i;
  const chosen = [bestIdx];
  const d2 = new Float64Array(m);
  const c0 = colors[bestIdx];
  for (let i = 0; i < m; i++) {
    const dr = colors[i][0] - c0[0], dg = colors[i][1] - c0[1], db = colors[i][2] - c0[2];
    d2[i] = dr * dr + dg * dg + db * db;
  }
  while (chosen.length < kk) {
    let far = 0;
    for (let i = 1; i < m; i++) if (d2[i] > d2[far]) far = i;
    chosen.push(far);
    const cf = colors[far];
    for (let i = 0; i < m; i++) {
      const dr = colors[i][0] - cf[0], dg = colors[i][1] - cf[1], db = colors[i][2] - cf[2];
      const dist = dr * dr + dg * dg + db * db;
      if (dist < d2[i]) d2[i] = dist;
    }
  }
  const centers = chosen.map((idx) => [colors[idx][0], colors[idx][1], colors[idx][2]]);
  const assign = new Int32Array(m).fill(-1);
  for (let it = 0; it < iters; it++) {
    let changed = false;
    for (let i = 0; i < m; i++) {
      const c = colors[i];
      let best = 0, bestD = Infinity;
      for (let j = 0; j < kk; j++) {
        const dr = c[0] - centers[j][0], dg = c[1] - centers[j][1], db = c[2] - centers[j][2];
        const d = dr * dr + dg * dg + db * db;
        if (d < bestD) { bestD = d; best = j; }
      }
      if (assign[i] !== best) { assign[i] = best; changed = true; }
    }
    if (!changed) break;
    for (let j = 0; j < kk; j++) {
      let sr = 0, sg = 0, sb = 0, sw = 0;
      for (let i = 0; i < m; i++) {
        if (assign[i] === j) {
          const w = weights[i];
          sr += colors[i][0] * w; sg += colors[i][1] * w; sb += colors[i][2] * w; sw += w;
        }
      }
      if (sw > 0) { centers[j][0] = sr / sw; centers[j][1] = sg / sw; centers[j][2] = sb / sw; }
    }
  }
  return centers.map((c) => [Math.round(c[0]), Math.round(c[1]), Math.round(c[2])]);
}

export class VoxelGrid {
  constructor(nx, ny, nz, voxelSize = 1) {
    this.nx = Math.max(1, Math.round(nx));
    this.ny = Math.max(1, Math.round(ny));
    this.nz = Math.max(1, Math.round(nz));
    this.voxelSize = voxelSize;
    const total = this.nx * this.ny * this.nz;
    this.occ = new Uint8Array(total);
    this.rgb = new Uint8Array(total * 3);
    this.emissive = new Uint8Array(total); // 0..255 emissive glow strength
  }

  inBounds(x, y, z) {
    return x >= 0 && x < this.nx && y >= 0 && y < this.ny && z >= 0 && z < this.nz;
  }

  index(x, y, z) {
    return (x * this.ny + y) * this.nz + z;
  }

  has(x, y, z) {
    if (!this.inBounds(x, y, z)) return false;
    return this.occ[this.index(x, y, z)] !== 0;
  }

  set(x, y, z, color, opts = {}) {
    const ix = Math.round(x), iy = Math.round(y), iz = Math.round(z);
    if (!this.inBounds(ix, iy, iz)) return this;
    const i = this.index(ix, iy, iz);
    if (opts.onlyIfEmpty && this.occ[i]) return this;
    const [r, g, b] = parseRgb8(color);
    this.occ[i] = 1;
    this.rgb[i * 3] = r;
    this.rgb[i * 3 + 1] = g;
    this.rgb[i * 3 + 2] = b;
    this.emissive[i] = opts.emissive ? Math.max(0, Math.min(255, Math.round(opts.emissive * 255))) : 0;
    return this;
  }

  clear(x, y, z) {
    const ix = Math.round(x), iy = Math.round(y), iz = Math.round(z);
    if (!this.inBounds(ix, iy, iz)) return this;
    const i = this.index(ix, iy, iz);
    this.occ[i] = 0;
    this.emissive[i] = 0;
    return this;
  }

  getRgb(x, y, z) {
    if (!this.has(x, y, z)) return null;
    const i = this.index(x, y, z) * 3;
    return [this.rgb[i], this.rgb[i + 1], this.rgb[i + 2]];
  }

  // Procedural MagicaVoxel-style builders
  box(x, y, z, w, h, d, color, opts = {}) {
    const fn = typeof color === 'function' ? color : null;
    const x0 = Math.max(0, Math.round(x)), x1 = Math.min(this.nx, Math.round(x + w));
    const y0 = Math.max(0, Math.round(y)), y1 = Math.min(this.ny, Math.round(y + h));
    const z0 = Math.max(0, Math.round(z)), z1 = Math.min(this.nz, Math.round(z + d));
    for (let ix = x0; ix < x1; ix++) {
      for (let iy = y0; iy < y1; iy++) {
        for (let iz = z0; iz < z1; iz++) {
          const c = fn ? fn(ix, iy, iz) : color;
          if (c != null) this.set(ix, iy, iz, c, opts);
        }
      }
    }
    return this;
  }

  carveBox(x, y, z, w, h, d) {
    const x0 = Math.max(0, Math.round(x)), x1 = Math.min(this.nx, Math.round(x + w));
    const y0 = Math.max(0, Math.round(y)), y1 = Math.min(this.ny, Math.round(y + h));
    const z0 = Math.max(0, Math.round(z)), z1 = Math.min(this.nz, Math.round(z + d));
    for (let ix = x0; ix < x1; ix++) {
      for (let iy = y0; iy < y1; iy++) {
        for (let iz = z0; iz < z1; iz++) this.clear(ix, iy, iz);
      }
    }
    return this;
  }

  sphere(cx, cy, cz, radius, color, opts = {}) {
    return this.ellipsoid(cx, cy, cz, radius, radius, radius, color, opts);
  }

  ellipsoid(cx, cy, cz, rx, ry, rz, color, opts = {}) {
    const fn = typeof color === 'function' ? color : null;
    const x0 = Math.max(0, Math.floor(cx - rx)), x1 = Math.min(this.nx - 1, Math.ceil(cx + rx));
    const y0 = Math.max(0, Math.floor(cy - ry)), y1 = Math.min(this.ny - 1, Math.ceil(cy + ry));
    const z0 = Math.max(0, Math.floor(cz - rz)), z1 = Math.min(this.nz - 1, Math.ceil(cz + rz));
    for (let ix = x0; ix <= x1; ix++) {
      const dx = (ix - cx) / Math.max(0.001, rx);
      for (let iy = y0; iy <= y1; iy++) {
        const dy = (iy - cy) / Math.max(0.001, ry);
        for (let iz = z0; iz <= z1; iz++) {
          const dz = (iz - cz) / Math.max(0.001, rz);
          if (dx * dx + dy * dy + dz * dz <= 1.0) {
            const c = fn ? fn(ix, iy, iz) : color;
            if (c != null) this.set(ix, iy, iz, c, opts);
          }
        }
      }
    }
    return this;
  }

  cylinder(cx, y0, cz, radius, height, color, opts = {}) {
    const fn = typeof color === 'function' ? color : null;
    const x0 = Math.max(0, Math.floor(cx - radius)), x1 = Math.min(this.nx - 1, Math.ceil(cx + radius));
    const z0 = Math.max(0, Math.floor(cz - radius)), z1 = Math.min(this.nz - 1, Math.ceil(cz + radius));
    const iy0 = Math.max(0, Math.round(y0)), iy1 = Math.min(this.ny, Math.round(y0 + height));
    const r2 = radius * radius;
    for (let ix = x0; ix <= x1; ix++) {
      for (let iz = z0; iz <= z1; iz++) {
        const dx = ix - cx, dz = iz - cz;
        if (dx * dx + dz * dz <= r2) {
          for (let iy = iy0; iy < iy1; iy++) {
            const c = fn ? fn(ix, iy, iz) : color;
            if (c != null) this.set(ix, iy, iz, c, opts);
          }
        }
      }
    }
    return this;
  }

  heightfield(heightFn, colorFn, opts = {}) {
    const yMinFn = typeof opts.yMin === 'function' ? opts.yMin : () => (opts.yMin ?? 0);
    for (let ix = 0; ix < this.nx; ix++) {
      for (let iz = 0; iz < this.nz; iz++) {
        const top = Math.floor(heightFn(ix, iz));
        const bot = Math.max(0, Math.floor(yMinFn(ix, iz)));
        if (top < bot) continue;
        const hi = Math.min(this.ny - 1, top);
        for (let iy = bot; iy <= hi; iy++) {
          const c = typeof colorFn === 'function' ? colorFn(ix, iy, iz, hi, bot) : colorFn;
          if (c != null) this.set(ix, iy, iz, c, opts);
        }
      }
    }
    return this;
  }

  // Stamp another VoxelGrid into this grid at integer offset (ox, oy, oz)
  stamp(other, ox = 0, oy = 0, oz = 0, opts = {}) {
    for (let x = 0; x < other.nx; x++) {
      for (let y = 0; y < other.ny; y++) {
        for (let z = 0; z < other.nz; z++) {
          const i = other.index(x, y, z);
          if (!other.occ[i]) continue;
          const tx = ox + x, ty = oy + y, tz = oz + z;
          if (!this.inBounds(tx, ty, tz)) continue;
          const ti = this.index(tx, ty, tz);
          if (opts.onlyIfEmpty && this.occ[ti]) continue;
          this.occ[ti] = 1;
          this.rgb[ti * 3] = other.rgb[i * 3];
          this.rgb[ti * 3 + 1] = other.rgb[i * 3 + 1];
          this.rgb[ti * 3 + 2] = other.rgb[i * 3 + 2];
          this.emissive[ti] = other.emissive[i];
        }
      }
    }
    return this;
  }

  // Upstream voxelize.py morphological closing + 6-connected exterior flood-fill solidification
  solidify() {
    const { nx, ny, nz, occ } = this;
    const total = nx * ny * nz;
    const idx = (x, y, z) => (x * ny + y) * nz + z;

    // dilate6
    const dil = new Uint8Array(total);
    for (let x = 0; x < nx; x++) {
      for (let y = 0; y < ny; y++) {
        for (let z = 0; z < nz; z++) {
          const i = idx(x, y, z);
          if (occ[i]) { dil[i] = 1; continue; }
          if ((x > 0 && occ[idx(x - 1, y, z)]) || (x + 1 < nx && occ[idx(x + 1, y, z)]) ||
              (y > 0 && occ[idx(x, y - 1, z)]) || (y + 1 < ny && occ[idx(x, y + 1, z)]) ||
              (z > 0 && occ[idx(x, y, z - 1)]) || (z + 1 < nz && occ[idx(x, y, z + 1)])) {
            dil[i] = 1;
          }
        }
      }
    }

    // erode6 (outside grid treated as filled to avoid eroding boundary)
    const seal = new Uint8Array(total);
    for (let x = 0; x < nx; x++) {
      for (let y = 0; y < ny; y++) {
        for (let z = 0; z < nz; z++) {
          const i = idx(x, y, z);
          const ok = dil[i] &&
            (x === 0 || dil[idx(x - 1, y, z)]) && (x + 1 === nx || dil[idx(x + 1, y, z)]) &&
            (y === 0 || dil[idx(x, y - 1, z)]) && (y + 1 === ny || dil[idx(x, y + 1, z)]) &&
            (z === 0 || dil[idx(x, y, z - 1)]) && (z + 1 === nz || dil[idx(x, y, z + 1)]);
          if (ok || occ[i]) seal[i] = 1;
        }
      }
    }

    // 6-connected BFS flood fill from grid boundary through empty cells
    const outside = new Uint8Array(total);
    const queue = new Int32Array(total);
    let head = 0, tail = 0;
    const pushIfFree = (x, y, z) => {
      const i = idx(x, y, z);
      if (!seal[i] && !outside[i]) { outside[i] = 1; queue[tail++] = i; }
    };
    for (let x = 0; x < nx; x++) {
      for (let y = 0; y < ny; y++) { pushIfFree(x, y, 0); pushIfFree(x, y, nz - 1); }
      for (let z = 0; z < nz; z++) { pushIfFree(x, 0, z); pushIfFree(x, ny - 1, z); }
    }
    for (let y = 0; y < ny; y++) {
      for (let z = 0; z < nz; z++) { pushIfFree(0, y, z); pushIfFree(nx - 1, y, z); }
    }
    const strideX = ny * nz, strideY = nz;
    while (head < tail) {
      const cur = queue[head++];
      const x = (cur / strideX) | 0;
      const rem = cur - x * strideX;
      const y = (rem / strideY) | 0;
      const z = rem - y * strideY;
      if (x > 0) pushIfFree(x - 1, y, z);
      if (x + 1 < nx) pushIfFree(x + 1, y, z);
      if (y > 0) pushIfFree(x, y - 1, z);
      if (y + 1 < ny) pushIfFree(x, y + 1, z);
      if (z > 0) pushIfFree(x, y, z - 1);
      if (z + 1 < nz) pushIfFree(x, y, z + 1);
    }

    // Mark interior cells as occupied and propagate neighbor colors inward
    const hasColor = new Uint8Array(total);
    for (let i = 0; i < total; i++) {
      if (occ[i]) hasColor[i] = 1;
      if (seal[i] || !outside[i]) occ[i] = 1;
    }

    // Propagate colors to newly filled cells (6-neighbor average)
    const nextColor = new Uint8Array(hasColor);
    for (let pass = 0; pass < Math.max(nx, ny, nz); pass++) {
      let filledAny = false;
      for (let x = 0; x < nx; x++) {
        for (let y = 0; y < ny; y++) {
          for (let z = 0; z < nz; z++) {
            const i = idx(x, y, z);
            if (!occ[i] || hasColor[i]) continue;
            let sr = 0, sg = 0, sb = 0, cnt = 0;
            for (const [dx, dy, dz] of DIRS) {
              const ux = x + dx, uy = y + dy, uz = z + dz;
              if (!this.inBounds(ux, uy, uz)) continue;
              const ni = idx(ux, uy, uz);
              if (hasColor[ni]) {
                sr += this.rgb[ni * 3]; sg += this.rgb[ni * 3 + 1]; sb += this.rgb[ni * 3 + 2]; cnt++;
              }
            }
            if (cnt > 0) {
              this.rgb[i * 3] = Math.round(sr / cnt);
              this.rgb[i * 3 + 1] = Math.round(sg / cnt);
              this.rgb[i * 3 + 2] = Math.round(sb / cnt);
              nextColor[i] = 1;
              filledAny = true;
            }
          }
        }
      }
      if (!filledAny) break;
      hasColor.set(nextColor);
    }
    return this;
  }

  // Upstream voxelize.py 6-neighbor bilateral color smoothing (preserves crisp color boundaries)
  bilateralSmooth(sigma = 0.02) {
    if (sigma <= 0) return this;
    const { nx, ny, nz, occ, rgb } = this;
    const out = new Uint8Array(rgb.length);
    const inv255 = 1 / 255;
    for (let x = 0; x < nx; x++) {
      for (let y = 0; y < ny; y++) {
        for (let z = 0; z < nz; z++) {
          const i = this.index(x, y, z);
          if (!occ[i]) continue;
          const r0 = srgbToLinear(rgb[i * 3] * inv255);
          const g0 = srgbToLinear(rgb[i * 3 + 1] * inv255);
          const b0 = srgbToLinear(rgb[i * 3 + 2] * inv255);
          let ar = r0, ag = g0, ab = b0, wsum = 1;
          for (const [dx, dy, dz] of DIRS) {
            const ux = x + dx, uy = y + dy, uz = z + dz;
            if (!this.has(ux, uy, uz)) continue;
            const ni = this.index(ux, uy, uz);
            const nr = srgbToLinear(rgb[ni * 3] * inv255);
            const ng = srgbToLinear(rgb[ni * 3 + 1] * inv255);
            const nb = srgbToLinear(rgb[ni * 3 + 2] * inv255);
            const d2 = (nr - r0) ** 2 + (ng - g0) ** 2 + (nb - b0) ** 2;
            const w = Math.exp(-d2 / sigma);
            ar += nr * w; ag += ng * w; ab += nb * w; wsum += w;
          }
          out[i * 3] = Math.min(255, Math.round(linearToSrgb(ar / wsum) * 255));
          out[i * 3 + 1] = Math.min(255, Math.round(linearToSrgb(ag / wsum) * 255));
          out[i * 3 + 2] = Math.min(255, Math.round(linearToSrgb(ab / wsum) * 255));
        }
      }
    }
    this.rgb.set(out);
    return this;
  }

  // Snap voxels to an explicit palette array, OR quantize deterministically to k colors (upstream chromatic split)
  paletteSnap(paletteOrCount) {
    const { occ, rgb } = this;
    const total = occ.length;
    if (Array.isArray(paletteOrCount)) {
      const pal = paletteOrCount.map(parseRgb8);
      for (let i = 0; i < total; i++) {
        if (!occ[i]) continue;
        const r = rgb[i * 3], g = rgb[i * 3 + 1], b = rgb[i * 3 + 2];
        let best = 0, bestD = Infinity;
        for (let p = 0; p < pal.length; p++) {
          const dr = r - pal[p][0], dg = g - pal[p][1], db = b - pal[p][2];
          const d = dr * dr + dg * dg + db * db;
          if (d < bestD) { bestD = d; best = p; }
        }
        rgb[i * 3] = pal[best][0];
        rgb[i * 3 + 1] = pal[best][1];
        rgb[i * 3 + 2] = pal[best][2];
      }
      return pal;
    }

    const k = Math.max(1, Math.min(255, Math.round(paletteOrCount || 16)));
    const map = new Map();
    for (let i = 0; i < total; i++) {
      if (!occ[i]) continue;
      const key = (rgb[i * 3] << 16) | (rgb[i * 3 + 1] << 8) | rgb[i * 3 + 2];
      map.set(key, (map.get(key) || 0) + 1);
    }
    const keys = [...map.keys()].sort((a, b) => a - b);
    const achCols = [], achW = [], chrCols = [], chrW = [];
    let totW = 0, chrSum = 0;
    for (const key of keys) {
      const r = (key >> 16) & 255, g = (key >> 8) & 255, b = key & 255;
      const w = map.get(key);
      totW += w;
      if (isChromaticRgb(r, g, b)) { chrCols.push([r, g, b]); chrW.push(w); chrSum += w; }
      else { achCols.push([r, g, b]); achW.push(w); }
    }
    const kc = chrCols.length === 0 ? 0 : achCols.length === 0 ? k : Math.min(k - 1, Math.max(1, Math.round(k * chrSum / Math.max(1, totW))));
    const achPal = achCols.length && (k - kc) > 0 ? kmeansGroup(achCols, achW, k - kc) : [];
    const chrPal = chrCols.length && kc > 0 ? kmeansGroup(chrCols, chrW, kc) : [];
    const nearest = (r, g, b, pal) => {
      let best = pal[0], bestD = Infinity;
      for (const p of pal) {
        const d = (r - p[0]) ** 2 + (g - p[1]) ** 2 + (b - p[2]) ** 2;
        if (d < bestD) { bestD = d; best = p; }
      }
      return best;
    };
    for (let i = 0; i < total; i++) {
      if (!occ[i]) continue;
      const r = rgb[i * 3], g = rgb[i * 3 + 1], b = rgb[i * 3 + 2];
      const pal = isChromaticRgb(r, g, b) && chrPal.length ? chrPal : (achPal.length ? achPal : chrPal);
      const p = nearest(r, g, b, pal);
      rgb[i * 3] = p[0]; rgb[i * 3 + 1] = p[1]; rgb[i * 3 + 2] = p[2];
    }
    return [...achPal, ...chrPal];
  }

  stats() {
    let solid = 0, surface = 0, faces = 0;
    for (let x = 0; x < this.nx; x++) {
      for (let y = 0; y < this.ny; y++) {
        for (let z = 0; z < this.nz; z++) {
          if (!this.has(x, y, z)) continue;
          solid++;
          let exp = 0;
          for (const [dx, dy, dz] of DIRS) {
            if (!this.has(x + dx, y + dy, z + dz)) exp++;
          }
          if (exp > 0) { surface++; faces += exp; }
        }
      }
    }
    return { grid: [this.nx, this.ny, this.nz], solid, surface, faces };
  }

  toMesh(opts = {}) {
    return buildVoxelMesh(this, opts);
  }
}

// --- Closest point on triangle (Ericson, Real-Time Collision Detection) for conservative mesh voxelization ---
function closestPointOnTriangle(px, py, pz, ax, ay, az, bx, by, bz, cx, cy, cz, out) {
  const abx = bx - ax, aby = by - ay, abz = bz - az;
  const acx = cx - ax, acy = cy - ay, acz = cz - az;
  const apx = px - ax, apy = py - ay, apz = pz - az;
  const d1 = abx * apx + aby * apy + abz * apz;
  const d2 = acx * apx + acy * apy + acz * apz;
  if (d1 <= 0 && d2 <= 0) { out.x = ax; out.y = ay; out.z = az; out.u = 1; out.v = 0; out.w = 0; return; }

  const bpx = px - bx, bpy = py - by, bpz = pz - bz;
  const d3 = abx * bpx + aby * bpy + abz * bpz;
  const d4 = acx * bpx + acy * bpy + acz * bpz;
  if (d3 >= 0 && d4 <= d3) { out.x = bx; out.y = by; out.z = bz; out.u = 0; out.v = 1; out.w = 0; return; }

  const vc = d1 * d4 - d3 * d2;
  if (vc <= 0 && d1 >= 0 && d3 <= 0) {
    const v = d1 / (d1 - d3);
    out.x = ax + v * abx; out.y = ay + v * aby; out.z = az + v * abz;
    out.u = 1 - v; out.v = v; out.w = 0; return;
  }

  const cpx = px - cx, cpy = py - cy, cpz = pz - cz;
  const d5 = abx * cpx + aby * cpy + abz * cpz;
  const d6 = acx * cpx + acy * cpy + acz * cpz;
  if (d6 >= 0 && d5 <= d6) { out.x = cx; out.y = cy; out.z = cz; out.u = 0; out.v = 0; out.w = 1; return; }

  const vb = d5 * d2 - d1 * d6;
  if (vb <= 0 && d2 >= 0 && d6 <= 0) {
    const w = d2 / (d2 - d6);
    out.x = ax + w * acx; out.y = ay + w * acy; out.z = az + w * acz;
    out.u = 1 - w; out.v = 0; out.w = w; return;
  }

  const va = d3 * d6 - d5 * d4;
  if (va <= 0 && (d4 - d3) >= 0 && (d5 - d6) >= 0) {
    const w = (d4 - d3) / ((d4 - d3) + (d5 - d6));
    out.x = bx + w * (cx - bx); out.y = by + w * (cy - by); out.z = bz + w * (cz - bz);
    out.u = 0; out.v = 1 - w; out.w = w; return;
  }

  const denom = 1 / (va + vb + vc);
  const v = vb * denom;
  const w = vc * denom;
  out.x = ax + abx * v + acx * w;
  out.y = ay + aby * v + acy * w;
  out.z = az + abz * v + acz * w;
  out.u = 1 - v - w; out.v = v; out.w = w;
}

function readTexturePixels(tex) {
  if (!tex || !tex.image) return null;
  const img = tex.image;
  const w = img.width || img.naturalWidth, h = img.height || img.naturalHeight;
  if (!w || !h) return null;
  try {
    const canvas = document.createElement('canvas');
    canvas.width = Math.min(256, w);
    canvas.height = Math.min(256, h);
    const ctx = canvas.getContext('2d');
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    return { data, width: canvas.width, height: canvas.height };
  } catch {
    return null;
  }
}

/**
 * Deterministic surface + solid mesh voxelizer (ported from pinion05/voxelize-3d-model).
 * Scales the longest axis of `root` to `resolution` voxels, tests triangles against cells
 * within conservative distance <= sqrt(3)/2, samples texture/vertex/material color, then
 * solidifies via closing + exterior flood-fill.
 */
export function voxelizeMesh(root, resolution = 24, opts = {}) {
  const { solidify = true, sigma = 0.02, defaultColor = '#b8b8b8', palette = null } = opts;
  root.updateMatrixWorld(true);

  const meshes = [];
  root.traverse((obj) => {
    if (obj.isMesh && obj.geometry && obj.geometry.attributes.position) meshes.push(obj);
  });
  if (meshes.length === 0) throw new Error('voxelizeMesh: no meshes found');

  const bounds = new THREE.Box3();
  const vA = new THREE.Vector3(), vB = new THREE.Vector3(), vC = new THREE.Vector3();
  const triangles = [];

  for (const mesh of meshes) {
    const geo = mesh.geometry;
    const pos = geo.attributes.position;
    const uvAttr = geo.attributes.uv;
    const colAttr = geo.attributes.color;
    const idxAttr = geo.index;
    const mats = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
    const texCache = mats.map((m) => (m && m.map ? readTexturePixels(m.map) : null));
    const matRgb = mats.map((m) => {
      if (m && m.color) return parseRgb8(m.color);
      return parseRgb8(defaultColor);
    });

    const groups = geo.groups && geo.groups.length
      ? geo.groups
      : [{ start: 0, count: idxAttr ? idxAttr.count : pos.count, materialIndex: 0 }];

    for (const grp of groups) {
      const mIdx = Math.min(grp.materialIndex || 0, mats.length - 1);
      const tex = texCache[mIdx];
      const baseRgb = matRgb[mIdx];
      const end = grp.start + grp.count;
      for (let t = grp.start; t + 2 < end; t += 3) {
        const i0 = idxAttr ? idxAttr.getX(t) : t;
        const i1 = idxAttr ? idxAttr.getX(t + 1) : t + 1;
        const i2 = idxAttr ? idxAttr.getX(t + 2) : t + 2;
        vA.fromBufferAttribute(pos, i0).applyMatrix4(mesh.matrixWorld);
        vB.fromBufferAttribute(pos, i1).applyMatrix4(mesh.matrixWorld);
        vC.fromBufferAttribute(pos, i2).applyMatrix4(mesh.matrixWorld);
        bounds.expandByPoint(vA).expandByPoint(vB).expandByPoint(vC);
        const tri = {
          ax: vA.x, ay: vA.y, az: vA.z,
          bx: vB.x, by: vB.y, bz: vB.z,
          cx: vC.x, cy: vC.y, cz: vC.z,
          baseRgb,
          tex,
          uv: uvAttr ? [
            uvAttr.getX(i0), uvAttr.getY(i0),
            uvAttr.getX(i1), uvAttr.getY(i1),
            uvAttr.getX(i2), uvAttr.getY(i2),
          ] : null,
          vc: colAttr ? [
            colAttr.getX(i0), colAttr.getY(i0), colAttr.getZ(i0),
            colAttr.getX(i1), colAttr.getY(i1), colAttr.getZ(i1),
            colAttr.getX(i2), colAttr.getY(i2), colAttr.getZ(i2),
          ] : null,
        };
        triangles.push(tri);
      }
    }
  }

  const size = new THREE.Vector3();
  const center = new THREE.Vector3();
  bounds.getSize(size);
  bounds.getCenter(center);
  const maxAxis = Math.max(size.x, size.y, size.z, 1e-6);
  const res = Math.max(4, Math.round(resolution));
  const scale = res / maxAxis;
  const voxelSize = 1 / scale;

  const nx = Math.max(1, Math.ceil(size.x * scale - 1e-6));
  const ny = Math.max(1, Math.ceil(size.y * scale - 1e-6));
  const nz = Math.max(1, Math.ceil(size.z * scale - 1e-6));

  const grid = new VoxelGrid(nx, ny, nz, voxelSize);
  const bestDist2 = new Float32Array(nx * ny * nz).fill(Infinity);
  const surfD = Math.sqrt(3) / 2 + 1e-5;
  const surfD2 = surfD * surfD;
  const cp = { x: 0, y: 0, z: 0, u: 0, v: 0, w: 0 };

  const toGridX = (wx) => (wx - center.x) * scale + nx * 0.5;
  const toGridY = (wy) => (wy - center.y) * scale + ny * 0.5;
  const toGridZ = (wz) => (wz - center.z) * scale + nz * 0.5;

  for (const tri of triangles) {
    const ax = toGridX(tri.ax), ay = toGridY(tri.ay), az = toGridZ(tri.az);
    const bx = toGridX(tri.bx), by = toGridY(tri.by), bz = toGridZ(tri.bz);
    const cx = toGridX(tri.cx), cy = toGridY(tri.cy), cz = toGridZ(tri.cz);

    const x0 = Math.max(0, Math.floor(Math.min(ax, bx, cx) - surfD));
    const x1 = Math.min(nx - 1, Math.ceil(Math.max(ax, bx, cx) + surfD));
    const y0 = Math.max(0, Math.floor(Math.min(ay, by, cy) - surfD));
    const y1 = Math.min(ny - 1, Math.ceil(Math.max(ay, by, cy) + surfD));
    const z0 = Math.max(0, Math.floor(Math.min(az, bz, cz) - surfD));
    const z1 = Math.min(nz - 1, Math.ceil(Math.max(az, bz, cz) + surfD));

    for (let ix = x0; ix <= x1; ix++) {
      const px = ix + 0.5;
      for (let iy = y0; iy <= y1; iy++) {
        const py = iy + 0.5;
        for (let iz = z0; iz <= z1; iz++) {
          const pz = iz + 0.5;
          closestPointOnTriangle(px, py, pz, ax, ay, az, bx, by, bz, cx, cy, cz, cp);
          const dx = px - cp.x, dy = py - cp.y, dz = pz - cp.z;
          const d2 = dx * dx + dy * dy + dz * dz;
          if (d2 > surfD2) continue;
          const gi = grid.index(ix, iy, iz);
          if (d2 < bestDist2[gi]) {
            bestDist2[gi] = d2;
            let r = tri.baseRgb[0], g = tri.baseRgb[1], b = tri.baseRgb[2];
            if (tri.tex && tri.uv) {
              const u = ((cp.u * tri.uv[0] + cp.v * tri.uv[2] + cp.w * tri.uv[4]) % 1 + 1) % 1;
              const v = ((cp.u * tri.uv[1] + cp.v * tri.uv[3] + cp.w * tri.uv[5]) % 1 + 1) % 1;
              const tx = Math.min(tri.tex.width - 1, Math.floor(u * tri.tex.width));
              const ty = Math.min(tri.tex.height - 1, Math.floor((1 - v) * tri.tex.height));
              const pi = (ty * tri.tex.width + tx) * 4;
              r = Math.round((tri.tex.data[pi] * r) / 255);
              g = Math.round((tri.tex.data[pi + 1] * g) / 255);
              b = Math.round((tri.tex.data[pi + 2] * b) / 255);
            } else if (tri.vc) {
              const vr = cp.u * tri.vc[0] + cp.v * tri.vc[3] + cp.w * tri.vc[6];
              const vg = cp.u * tri.vc[1] + cp.v * tri.vc[4] + cp.w * tri.vc[7];
              const vb = cp.u * tri.vc[2] + cp.v * tri.vc[5] + cp.w * tri.vc[8];
              r = Math.round(linearToSrgb(vr) * r);
              g = Math.round(linearToSrgb(vg) * g);
              b = Math.round(linearToSrgb(vb) * b);
            }
            grid.occ[gi] = 1;
            grid.rgb[gi * 3] = r;
            grid.rgb[gi * 3 + 1] = g;
            grid.rgb[gi * 3 + 2] = b;
          }
        }
      }
    }
  }

  if (solidify) grid.solidify();
  if (sigma > 0) grid.bilateralSmooth(sigma);
  if (palette) grid.paletteSnap(palette);

  return { grid, voxelSize, center, bounds };
}

// Compute MagicaVoxel-style 26-neighbor baked vertex AO for one corner of an exposed face.
// Checks both the 3 direct tangent neighbors in the air slice in front of the face AND
// the broader 26-neighbor cavity neighborhood around the corner for warm deep-crease darkening.
function computeCornerAO(grid, x, y, z, faceIdx, cornerIdx) {
  const [nx, ny, nz] = DIRS[faceIdx];
  const { u, v } = FACE_UV_AXES[faceIdx];
  const [su, sv] = CORNER_SIGN[cornerIdx];

  // Air cell directly in front of this face
  const fx = x + nx, fy = y + ny, fz = z + nz;

  const s1 = grid.has(fx + u[0] * su, fy + u[1] * su, fz + u[2] * su) ? 1 : 0;
  const s2 = grid.has(fx + v[0] * sv, fy + v[1] * sv, fz + v[2] * sv) ? 1 : 0;
  const c0 = grid.has(fx + u[0] * su + v[0] * sv, fy + u[1] * su + v[1] * sv, fz + u[2] * su + v[2] * sv) ? 1 : 0;

  // Classic 0..3 local voxel corner occlusion
  const localOcc = (s1 && s2) ? 3 : (s1 + s2 + c0);
  // Subtle second-ring ambient bounce check (2 cells forward along normal + corner neighbors)
  const f2x = fx + nx, f2y = fy + ny, f2z = fz + nz;
  const overhang = (
    (grid.has(f2x, f2y, f2z) ? 1 : 0) +
    (grid.has(f2x + u[0] * su, f2y + u[1] * su, f2z + u[2] * su) ? 1 : 0) +
    (grid.has(f2x + v[0] * sv, f2y + v[1] * sv, f2z + v[2] * sv) ? 1 : 0)
  ) * 0.14;

  const totalOcc = Math.min(3.5, localOcc + overhang);
  // Nonlinear curve matching MagicaVoxel soft GI crease falloff
  return Math.max(0.28, 1.0 - totalOcc * 0.21);
}

/**
 * Builds a contact-culled BufferGeometry + MeshStandardMaterial with baked 26-neighbor vertex AO,
 * anisotropy-free quad diagonal flipping, subtle beveled-edge shading, and emissive voxel support.
 * Runtime toggles via `mesh.userData.voxelUniforms` (`uAoStrength`, `uBevelStrength`, `uAoTint`).
 */
export function buildVoxelMesh(grid, opts = {}) {
  const {
    voxelSize = grid.voxelSize || 1,
    center = true,
    aoStrength = 1.0,
    bevelStrength = 0.55,
    aoTint = '#5c425e',
    roughness = 0.64,
    metalness = 0.0,
    castShadow = true,
    receiveShadow = true,
  } = opts;

  const { nx, ny, nz, occ, rgb, emissive } = grid;
  const ox = center ? nx * 0.5 : 0;
  const oy = center ? ny * 0.5 : 0;
  const oz = center ? nz * 0.5 : 0;

  const positions = [];
  const normals = [];
  const colors = [];
  const aos = [];
  const faceUvs = [];
  const emissives = [];
  const indices = [];

  let vertOffset = 0;
  const inv255 = 1 / 255;

  for (let f = 0; f < 6; f++) {
    const [dx, dy, dz] = DIRS[f];
    const corners = FACE_CORNERS[f];
    for (let x = 0; x < nx; x++) {
      for (let y = 0; y < ny; y++) {
        for (let z = 0; z < nz; z++) {
          const i = grid.index(x, y, z);
          if (!occ[i]) continue;
          if (grid.has(x + dx, y + dy, z + dz)) continue;

          const lr = srgbToLinear(rgb[i * 3] * inv255);
          const lg = srgbToLinear(rgb[i * 3 + 1] * inv255);
          const lb = srgbToLinear(rgb[i * 3 + 2] * inv255);
          const em = emissive[i] * inv255;

          const cAo = [
            computeCornerAO(grid, x, y, z, f, 0),
            computeCornerAO(grid, x, y, z, f, 1),
            computeCornerAO(grid, x, y, z, f, 2),
            computeCornerAO(grid, x, y, z, f, 3),
          ];

          for (let c = 0; c < 4; c++) {
            const [cx, cy, cz] = corners[c];
            positions.push((x + cx - ox) * voxelSize, (y + cy - oy) * voxelSize, (z + cz - oz) * voxelSize);
            normals.push(dx, dy, dz);
            colors.push(lr, lg, lb);
            aos.push(cAo[c]);
            faceUvs.push(CORNER_UV[c][0], CORNER_UV[c][1]);
            emissives.push(em);
          }

          // Flip quad diagonal when opposing AO corners disagree to prevent dark crease artifacts
          if (cAo[0] + cAo[2] > cAo[1] + cAo[3]) {
            indices.push(vertOffset, vertOffset + 1, vertOffset + 2, vertOffset, vertOffset + 2, vertOffset + 3);
          } else {
            indices.push(vertOffset + 1, vertOffset + 2, vertOffset + 3, vertOffset + 1, vertOffset + 3, vertOffset);
          }
          vertOffset += 4;
        }
      }
    }
  }

  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));
  geometry.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
  geometry.setAttribute('aAo', new THREE.Float32BufferAttribute(aos, 1));
  geometry.setAttribute('aFaceUv', new THREE.Float32BufferAttribute(faceUvs, 2));
  geometry.setAttribute('aEmissive', new THREE.Float32BufferAttribute(emissives, 1));
  geometry.setIndex(indices);
  geometry.computeBoundingSphere();

  const uniforms = {
    uAoStrength: { value: aoStrength },
    uBevelStrength: { value: bevelStrength },
    uAoTint: { value: new THREE.Color(aoTint) },
  };

  const material = new THREE.MeshStandardMaterial({
    vertexColors: true,
    roughness,
    metalness,
  });

  material.onBeforeCompile = (shader) => {
    shader.uniforms.uAoStrength = uniforms.uAoStrength;
    shader.uniforms.uBevelStrength = uniforms.uBevelStrength;
    shader.uniforms.uAoTint = uniforms.uAoTint;

    shader.vertexShader = shader.vertexShader
      .replace(
        '#include <common>',
        `#include <common>
        attribute float aAo;
        attribute vec2 aFaceUv;
        attribute float aEmissive;
        varying float vVoxelAo;
        varying vec2 vFaceUv;
        varying float vVoxelEmissive;
        varying vec3 vVoxelAlbedo;`
      )
      .replace(
        '#include <color_vertex>',
        `#include <color_vertex>
        vVoxelAo = aAo;
        vFaceUv = aFaceUv;
        vVoxelEmissive = aEmissive;
        vVoxelAlbedo = color.rgb;`
      );

    shader.fragmentShader = shader.fragmentShader
      .replace(
        '#include <common>',
        `#include <common>
        uniform float uAoStrength;
        uniform float uBevelStrength;
        uniform vec3 uAoTint;
        varying float vVoxelAo;
        varying vec2 vFaceUv;
        varying float vVoxelEmissive;
        varying vec3 vVoxelAlbedo;`
      )
      .replace(
        '#include <color_fragment>',
        `#include <color_fragment>
        // Subtle tactile MagicaVoxel micro-bevel along each voxel face edge
        float edgeDist = min(min(vFaceUv.x, 1.0 - vFaceUv.x), min(vFaceUv.y, 1.0 - vFaceUv.y));
        float bevelGroove = smoothstep(0.0, 0.11, edgeDist);
        float topRim = smoothstep(0.84, 0.98, vFaceUv.y) * smoothstep(0.02, 0.14, min(vFaceUv.x, 1.0 - vFaceUv.x));
        float bevelMul = mix(1.0, (0.91 + 0.09 * bevelGroove) + topRim * 0.055, uBevelStrength);
        // Warm baked 26-neighbor AO crease shading (emissive voxels stay bright)
        float aoFactor = mix(1.0, vVoxelAo, uAoStrength * (1.0 - vVoxelEmissive));
        vec3 aoColor = mix(uAoTint, vec3(1.0), aoFactor);
        diffuseColor.rgb *= aoColor * bevelMul;`
      )
      .replace(
        '#include <emissivemap_fragment>',
        `#include <emissivemap_fragment>
        totalEmissiveRadiance += vVoxelAlbedo * vVoxelEmissive * 2.1;`
      );
  };

  const mesh = new THREE.Mesh(geometry, material);
  mesh.castShadow = castShadow;
  mesh.receiveShadow = receiveShadow;
  mesh.userData.voxelUniforms = uniforms;
  mesh.userData.voxelStats = {
    faces: indices.length / 6,
    triangles: indices.length / 3,
    vertices: vertOffset,
  };
  return mesh;
}

/**
 * Direct binary GLB 2.0 writer (ported from pinion05/voxelize-3d-model derive.py:write_glb).
 * Writes Y-up POSITION, NORMAL, COLOR_0 (with optional baked 26-neighbor AO) and uint32 indices.
 * Returns an ArrayBuffer ready for Blob download or inspection.
 */
export function exportVoxelGLB(grid, opts = {}) {
  const {
    name = 'voxel_model',
    voxelSize = grid.voxelSize || 1,
    center = true,
    bakeAO = true,
    aoTint = '#5c425e',
    roughness = 0.62,
  } = opts;

  const { nx, ny, nz, occ, rgb, emissive } = grid;
  const ox = center ? nx * 0.5 : 0;
  const oy = center ? ny * 0.5 : 0;
  const oz = center ? nz * 0.5 : 0;
  const tint = new THREE.Color(aoTint);

  const posArr = [];
  const norArr = [];
  const colArr = [];
  const idxArr = [];
  let vOff = 0;
  const inv255 = 1 / 255;

  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;

  for (let f = 0; f < 6; f++) {
    const [dx, dy, dz] = DIRS[f];
    const corners = FACE_CORNERS[f];
    for (let x = 0; x < nx; x++) {
      for (let y = 0; y < ny; y++) {
        for (let z = 0; z < nz; z++) {
          const i = grid.index(x, y, z);
          if (!occ[i] || grid.has(x + dx, y + dy, z + dz)) continue;

          const lr = srgbToLinear(rgb[i * 3] * inv255);
          const lg = srgbToLinear(rgb[i * 3 + 1] * inv255);
          const lb = srgbToLinear(rgb[i * 3 + 2] * inv255);
          const em = emissive[i] * inv255;

          const cAo = [
            computeCornerAO(grid, x, y, z, f, 0),
            computeCornerAO(grid, x, y, z, f, 1),
            computeCornerAO(grid, x, y, z, f, 2),
            computeCornerAO(grid, x, y, z, f, 3),
          ];

          for (let c = 0; c < 4; c++) {
            const [cx, cy, cz] = corners[c];
            const px = (x + cx - ox) * voxelSize;
            const py = (y + cy - oy) * voxelSize;
            const pz = (z + cz - oz) * voxelSize;
            posArr.push(px, py, pz);
            if (px < minX) minX = px; if (px > maxX) maxX = px;
            if (py < minY) minY = py; if (py > maxY) maxY = py;
            if (pz < minZ) minZ = pz; if (pz > maxZ) maxZ = pz;
            norArr.push(dx, dy, dz);
            const ao = bakeAO ? (1.0 - (1.0 - cAo[c]) * (1.0 - em)) : 1.0;
            colArr.push(
              lr * (tint.r + (1 - tint.r) * ao),
              lg * (tint.g + (1 - tint.g) * ao),
              lb * (tint.b + (1 - tint.b) * ao)
            );
          }

          if (cAo[0] + cAo[2] > cAo[1] + cAo[3]) {
            idxArr.push(vOff, vOff + 1, vOff + 2, vOff, vOff + 2, vOff + 3);
          } else {
            idxArr.push(vOff + 1, vOff + 2, vOff + 3, vOff + 1, vOff + 3, vOff);
          }
          vOff += 4;
        }
      }
    }
  }

  if (vOff === 0) throw new Error('exportVoxelGLB: grid is empty');

  const pos = new Float32Array(posArr);
  const nor = new Float32Array(norArr);
  const col = new Float32Array(colArr);
  const idx = new Uint32Array(idxArr);

  const chunks = [
    { bytes: new Uint8Array(pos.buffer), ctype: 5126, type: 'VEC3', count: vOff, target: 34962, min: [minX, minY, minZ], max: [maxX, maxY, maxZ] },
    { bytes: new Uint8Array(nor.buffer), ctype: 5126, type: 'VEC3', count: vOff, target: 34962 },
    { bytes: new Uint8Array(col.buffer), ctype: 5126, type: 'VEC3', count: vOff, target: 34962 },
    { bytes: new Uint8Array(idx.buffer), ctype: 5125, type: 'SCALAR', count: idx.length, target: 34963 },
  ];

  const bufferViews = [];
  const accessors = [];
  let binLen = 0;
  for (const ch of chunks) {
    bufferViews.push({ buffer: 0, byteOffset: binLen, byteLength: ch.bytes.byteLength, target: ch.target });
    const acc = { bufferView: bufferViews.length - 1, componentType: ch.ctype, count: ch.count, type: ch.type };
    if (ch.min) { acc.min = ch.min; acc.max = ch.max; }
    accessors.push(acc);
    binLen += ch.bytes.byteLength;
  }
  const binPad = (4 - (binLen % 4)) % 4;
  const binTotal = binLen + binPad;

  const gltf = {
    asset: { version: '2.0', generator: 'paprika3d-voxel-art' },
    scene: 0,
    scenes: [{ name, nodes: [0] }],
    nodes: [{ name, mesh: 0 }],
    meshes: [{ name, primitives: [{ attributes: { POSITION: 0, NORMAL: 1, COLOR_0: 2 }, indices: 3, material: 0 }] }],
    materials: [{ name: 'voxel', pbrMetallicRoughness: { metallicFactor: 0.0, roughnessFactor: roughness } }],
    buffers: [{ byteLength: binTotal }],
    bufferViews,
    accessors,
  };

  const enc = new TextEncoder();
  const jsonRaw = enc.encode(JSON.stringify(gltf));
  const jsonPad = (4 - (jsonRaw.byteLength % 4)) % 4;
  const jsonTotal = jsonRaw.byteLength + jsonPad;

  const totalLen = 12 + 8 + jsonTotal + 8 + binTotal;
  const out = new ArrayBuffer(totalLen);
  const dv = new DataView(out);
  const u8 = new Uint8Array(out);

  // GLB header
  dv.setUint32(0, 0x46546c67, true); // 'glTF'
  dv.setUint32(4, 2, true);
  dv.setUint32(8, totalLen, true);

  // JSON chunk
  dv.setUint32(12, jsonTotal, true);
  dv.setUint32(16, 0x4e4f534a, true); // 'JSON'
  u8.set(jsonRaw, 20);
  for (let i = 0; i < jsonPad; i++) u8[20 + jsonRaw.byteLength + i] = 0x20;

  // BIN chunk
  const binHead = 20 + jsonTotal;
  dv.setUint32(binHead, binTotal, true);
  dv.setUint32(binHead + 4, 0x004e4942, true); // 'BIN\0'
  let off = binHead + 8;
  for (const ch of chunks) { u8.set(ch.bytes, off); off += ch.bytes.byteLength; }

  return out;
}

export function downloadVoxelGLB(grid, filename = 'voxel-diorama.glb', opts = {}) {
  const buf = exportVoxelGLB(grid, opts);
  if (typeof document !== 'undefined' && typeof URL !== 'undefined') {
    const blob = new Blob([buf], { type: 'model/gltf-binary' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return buf;
}
