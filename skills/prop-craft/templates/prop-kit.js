// Parametric hard-surface 3D prop kit and procedural canvas PBR map library for Three.js.
// Copyright (c) 2026 the paprika3d authors (MIT).
// Uses LatheGeometry, ExtrudeGeometry with bevels, welded rings, procedural wood/metal/stone/fabric
// canvas PBR sets, and direct GLTFExporter .glb export.
import * as THREE from 'three';
import { GLTFExporter } from 'three/addons/exporters/GLTFExporter.js';

function makeRng(seed = 1) {
  let s = (typeof seed === 'number' ? seed : 1337) >>> 0;
  if (s === 0) s = 1;
  return () => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 4294967296;
  };
}

function createCanvasTexture(size, draw, { srgb = false, repeat = [1, 1] } = {}) {
  const c = document.createElement('canvas');
  c.width = size;
  c.height = size;
  draw(c.getContext('2d'), size);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = srgb ? THREE.SRGBColorSpace : THREE.NoColorSpace;
  tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
  tex.repeat.set(repeat[0], repeat[1]);
  tex.anisotropy = 4;
  return tex;
}

/* ============================================================================
   PROCEDURAL PBR CANVAS TEXTURE SETS (ALBEDO + ROUGHNESS + BUMP)
   ============================================================================ */

/**
 * Generate a matched { map, roughnessMap, bumpMap } PBR texture set on offscreen canvases.
 * kind: 'wood' | 'metal' | 'stone' | 'fabric'
 */
export function makePbrCanvasSet(kind = 'wood', opts = {}) {
  const size = opts.size ?? 256;
  const repeat = opts.repeat || [1, 1];
  const seed = opts.seed ?? 42;
  const rand = makeRng(seed);

  if (kind === 'metal') {
    const base = opts.color || '#2c3035';
    const hi = opts.highlight || '#4d545c';
    const map = createCanvasTexture(size, (g, s) => {
      g.fillStyle = base;
      g.fillRect(0, 0, s, s);
      // Hammered forge dimples and brushed patina
      for (let i = 0; i < 420; i++) {
        const x = rand() * s;
        const y = rand() * s;
        const r = 2 + rand() * 9;
        g.fillStyle = rand() > 0.5 ? 'rgba(255,248,235,0.06)' : 'rgba(10,12,15,0.14)';
        g.beginPath();
        g.arc(x, y, r, 0, Math.PI * 2);
        g.fill();
      }
      g.strokeStyle = hi;
      g.globalAlpha = 0.14;
      for (let i = 0; i < 180; i++) {
        const y = rand() * s;
        g.beginPath();
        g.moveTo(0, y);
        g.lineTo(s, y + (rand() - 0.5) * 4);
        g.stroke();
      }
    }, { srgb: true, repeat });

    const r2 = makeRng(seed + 11);
    const roughnessMap = createCanvasTexture(size, (g, s) => {
      g.fillStyle = '#7c7c7c';
      g.fillRect(0, 0, s, s);
      for (let i = 0; i < 480; i++) {
        const v = Math.floor(85 + r2() * 95);
        g.fillStyle = `rgba(${v},${v},${v},0.24)`;
        g.beginPath();
        g.arc(r2() * s, r2() * s, 2 + r2() * 10, 0, Math.PI * 2);
        g.fill();
      }
    }, { srgb: false, repeat });

    const r3 = makeRng(seed + 23);
    const bumpMap = createCanvasTexture(size, (g, s) => {
      g.fillStyle = '#808080';
      g.fillRect(0, 0, s, s);
      for (let i = 0; i < 380; i++) {
        const v = Math.floor(95 + r3() * 65);
        g.fillStyle = `rgba(${v},${v},${v},0.3)`;
        g.beginPath();
        g.arc(r3() * s, r3() * s, 2 + r3() * 8, 0, Math.PI * 2);
        g.fill();
      }
    }, { srgb: false, repeat });

    return { map, roughnessMap, bumpMap };
  }

  if (kind === 'stone') {
    const base = opts.color || '#a69d8f';
    const rows = opts.rows ?? 6;
    const cols = opts.cols ?? 4;
    const map = createCanvasTexture(size, (g, s) => {
      g.fillStyle = base;
      g.fillRect(0, 0, s, s);
      const rh = s / rows;
      const cw = s / cols;
      for (let r = 0; r < rows; r++) {
        const shift = (r % 2) * (cw * 0.5);
        for (let c = -1; c <= cols; c++) {
          const x = c * cw + shift;
          const y = r * rh;
          const shade = Math.floor(150 + rand() * 38);
          g.fillStyle = `rgb(${shade},${shade - 8},${shade - 19})`;
          g.fillRect(x + 2, y + 2, cw - 4, rh - 4);
        }
      }
      // Mortar seams
      g.fillStyle = 'rgba(56,50,43,0.58)';
      for (let r = 0; r < rows; r++) {
        const y = r * rh;
        g.fillRect(0, y, s, 2.5);
        const shift = (r % 2) * (cw * 0.5);
        for (let c = 0; c <= cols; c++) {
          const x = (c * cw + shift) % s;
          g.fillRect(x, y, 2.5, rh);
        }
      }
      // Mineral speckle grain
      for (let i = 0; i < 900; i++) {
        const v = Math.floor(85 + rand() * 125);
        g.fillStyle = `rgba(${v},${v - 5},${v - 10},0.2)`;
        g.fillRect(rand() * s, rand() * s, 1 + rand() * 3, 1 + rand() * 3);
      }
    }, { srgb: true, repeat });

    const r2 = makeRng(seed + 17);
    const roughnessMap = createCanvasTexture(size, (g, s) => {
      g.fillStyle = '#dadada';
      g.fillRect(0, 0, s, s);
      for (let i = 0; i < 650; i++) {
        const v = Math.floor(175 + r2() * 75);
        g.fillStyle = `rgba(${v},${v},${v},0.28)`;
        g.fillRect(r2() * s, r2() * s, 3 + r2() * 12, 3 + r2() * 12);
      }
    }, { srgb: false, repeat });

    const r3 = makeRng(seed + 31);
    const bumpMap = createCanvasTexture(size, (g, s) => {
      g.fillStyle = '#929292';
      g.fillRect(0, 0, s, s);
      const rh = s / rows;
      const cw = s / cols;
      g.fillStyle = '#383838';
      for (let r = 0; r < rows; r++) {
        const y = r * rh;
        g.fillRect(0, y, s, 3);
        const shift = (r % 2) * (cw * 0.5);
        for (let c = 0; c <= cols; c++) {
          g.fillRect((c * cw + shift) % s, y, 3, rh);
        }
      }
      for (let i = 0; i < 800; i++) {
        const v = Math.floor(100 + r3() * 90);
        g.fillStyle = `rgba(${v},${v},${v},0.22)`;
        g.fillRect(r3() * s, r3() * s, 2 + r3() * 4, 2 + r3() * 4);
      }
    }, { srgb: false, repeat });

    return { map, roughnessMap, bumpMap };
  }

  if (kind === 'fabric') {
    const base = opts.color || '#c8b392';
    const stripe = opts.stripe || '#8d4332';
    const map = createCanvasTexture(size, (g, s) => {
      g.fillStyle = base;
      g.fillRect(0, 0, s, s);
      // Woven warp and weft threads
      for (let i = 0; i < s; i += 4) {
        g.fillStyle = (i / 4) % 2 === 0 ? 'rgba(255,248,235,0.14)' : 'rgba(65,50,35,0.12)';
        g.fillRect(i, 0, 2, s);
        g.fillRect(0, i, s, 2);
      }
      // Subtle artisan border stripes
      g.fillStyle = stripe;
      g.globalAlpha = 0.55;
      g.fillRect(0, s * 0.1, s, s * 0.045);
      g.fillRect(0, s * 0.855, s, s * 0.045);
      g.globalAlpha = 1.0;
    }, { srgb: true, repeat });

    const roughnessMap = createCanvasTexture(size, (g, s) => {
      g.fillStyle = '#e8e8e8';
      g.fillRect(0, 0, s, s);
      for (let i = 0; i < s; i += 4) {
        g.fillStyle = 'rgba(200,200,200,0.4)';
        g.fillRect(i, 0, 2, s);
      }
    }, { srgb: false, repeat });

    const bumpMap = createCanvasTexture(size, (g, s) => {
      g.fillStyle = '#787878';
      g.fillRect(0, 0, s, s);
      for (let y = 0; y < s; y += 4) {
        for (let x = 0; x < s; x += 4) {
          g.fillStyle = ((x + y) / 4) % 2 === 0 ? '#a8a8a8' : '#5e5e5e';
          g.fillRect(x, y, 2, 2);
        }
      }
    }, { srgb: false, repeat });

    return { map, roughnessMap, bumpMap };
  }

  // Default: 'wood' (aged oak planks with grain fibers, knots and plank seams)
  const base = opts.color || '#8c5d37';
  const planks = opts.planks ?? 5;
  const map = createCanvasTexture(size, (g, s) => {
    g.fillStyle = base;
    g.fillRect(0, 0, s, s);
    const pw = s / planks;
    for (let p = 0; p < planks; p++) {
      const y0 = p * pw;
      const tone = (rand() - 0.5) * 24;
      g.fillStyle = `rgb(${Math.round(138 + tone)},${Math.round(92 + tone * 0.7)},${Math.round(54 + tone * 0.5)})`;
      g.fillRect(0, y0, s, pw);
      // Wavy grain lines
      for (let i = 0; i < 48; i++) {
        const gy = y0 + rand() * pw;
        g.strokeStyle = rand() > 0.45 ? 'rgba(54,32,16,0.22)' : 'rgba(205,158,108,0.14)';
        g.lineWidth = 0.8 + rand() * 1.4;
        g.beginPath();
        g.moveTo(0, gy);
        const wave = (rand() - 0.5) * 6;
        g.bezierCurveTo(s * 0.33, gy + wave, s * 0.66, gy - wave, s, gy);
        g.stroke();
      }
      // Occasional wood knot
      if (rand() > 0.45) {
        const kx = 20 + rand() * (s - 40);
        const ky = y0 + pw * (0.25 + rand() * 0.5);
        g.fillStyle = 'rgba(48,27,13,0.42)';
        g.beginPath();
        g.ellipse(kx, ky, 7 + rand() * 6, 3 + rand() * 2.5, 0, 0, Math.PI * 2);
        g.fill();
      }
      // Plank seam groove
      g.fillStyle = 'rgba(34,20,10,0.65)';
      g.fillRect(0, y0, s, 2);
    }
  }, { srgb: true, repeat });

  const r2 = makeRng(seed + 7);
  const roughnessMap = createCanvasTexture(size, (g, s) => {
    g.fillStyle = '#c8c8c8';
    g.fillRect(0, 0, s, s);
    for (let i = 0; i < 240; i++) {
      const v = Math.floor(155 + r2() * 80);
      g.fillStyle = `rgba(${v},${v},${v},0.22)`;
      g.fillRect(0, r2() * s, s, 1 + r2() * 3);
    }
  }, { srgb: false, repeat });

  const bumpMap = createCanvasTexture(size, (g, s) => {
    g.fillStyle = '#868686';
    g.fillRect(0, 0, s, s);
    const pw = s / planks;
    for (let p = 0; p < planks; p++) {
      g.fillStyle = '#363636';
      g.fillRect(0, p * pw, s, 2.5);
    }
    for (let i = 0; i < 180; i++) {
      const v = Math.floor(96 + rand() * 64);
      g.fillStyle = `rgba(${v},${v},${v},0.25)`;
      g.fillRect(0, rand() * s, s, 1.2);
    }
  }, { srgb: false, repeat });

  return { map, roughnessMap, bumpMap };
}

/* ============================================================================
   SHARED MATERIAL PALETTE & GEOMETRY HELPERS
   ============================================================================ */

export function createPropMaterials(seed = 42) {
  const oak = makePbrCanvasSet('wood', { seed, planks: 5, color: '#8d5e38' });
  const darkOak = makePbrCanvasSet('wood', { seed: seed + 5, planks: 4, color: '#5f3d23' });
  const iron = makePbrCanvasSet('metal', { seed: seed + 13, color: '#272b30', highlight: '#525962' });
  const brass = makePbrCanvasSet('metal', { seed: seed + 19, color: '#b48742', highlight: '#dfbe78' });
  const stone = makePbrCanvasSet('stone', { seed: seed + 29, rows: 6, cols: 4, repeat: [2, 2] });
  const fabric = makePbrCanvasSet('fabric', { seed: seed + 37, color: '#cbb796', stripe: '#944331' });

  return {
    oak: new THREE.MeshStandardMaterial({ ...oak, roughness: 0.78, metalness: 0.04, bumpScale: 0.018 }),
    darkOak: new THREE.MeshStandardMaterial({ ...darkOak, color: '#8f694a', roughness: 0.82, metalness: 0.04, bumpScale: 0.02 }),
    iron: new THREE.MeshStandardMaterial({ ...iron, roughness: 0.44, metalness: 0.82, bumpScale: 0.012 }),
    brass: new THREE.MeshStandardMaterial({ ...brass, roughness: 0.34, metalness: 0.88, bumpScale: 0.008 }),
    stone: new THREE.MeshStandardMaterial({ ...stone, roughness: 0.9, metalness: 0.03, bumpScale: 0.032 }),
    stoneTrim: new THREE.MeshStandardMaterial({ color: '#aba293', roughnessMap: stone.roughnessMap, bumpMap: stone.bumpMap, roughness: 0.88, metalness: 0.03, bumpScale: 0.02 }),
    fabric: new THREE.MeshStandardMaterial({ ...fabric, roughness: 0.92, metalness: 0.0, bumpScale: 0.014 }),
    glass: new THREE.MeshStandardMaterial({
      color: '#ffe3aa',
      emissive: '#ffaa3b',
      emissiveIntensity: 0.65,
      roughness: 0.18,
      metalness: 0.05,
      transparent: true,
      opacity: 0.62,
    }),
    flame: new THREE.MeshStandardMaterial({
      color: '#fff6d0',
      emissive: '#ffb838',
      emissiveIntensity: 2.8,
      roughness: 0.1,
    }),
    wax: new THREE.MeshStandardMaterial({ color: '#ece3cd', roughness: 0.65, metalness: 0.0 }),
  };
}

function addMesh(parent, geo, mat, { pos, rot, scale, name } = {}) {
  const m = new THREE.Mesh(geo, mat);
  if (name) m.name = name;
  if (pos) m.position.set(pos[0], pos[1], pos[2]);
  if (rot) m.rotation.set(rot[0], rot[1], rot[2]);
  if (scale) m.scale.set(scale[0], scale[1], scale[2]);
  m.castShadow = true;
  m.receiveShadow = true;
  parent.add(m);
  return m;
}

function roundedRectShape(w, h, r) {
  const s = new THREE.Shape();
  const hw = w * 0.5;
  const hh = h * 0.5;
  const cr = Math.min(r, hw, hh);
  s.moveTo(-hw + cr, -hh);
  s.lineTo(hw - cr, -hh);
  s.quadraticCurveTo(hw, -hh, hw, -hh + cr);
  s.lineTo(hw, hh - cr);
  s.quadraticCurveTo(hw, hh, hw - cr, hh);
  s.lineTo(-hw + cr, hh);
  s.quadraticCurveTo(-hw, hh, -hw, hh - cr);
  s.lineTo(-hw, -hh + cr);
  s.quadraticCurveTo(-hw, -hh, -hw + cr, -hh);
  return s;
}

function latheFromPairs(pairs, segments = 20) {
  const pts = pairs.map(([r, y]) => new THREE.Vector2(Math.max(0.0005, r), y));
  return new THREE.LatheGeometry(pts, segments);
}

/* ============================================================================
   1. WROUGHT-IRON & BRASS LANTERN (LATHE + WELDED RINGS + BEVELED CAGE)
   ============================================================================ */

export function buildLantern(opts = {}) {
  const mats = opts.materials || createPropMaterials();
  const g = new THREE.Group();
  g.name = opts.name || 'prop_lantern';

  // Turned stepped iron base
  const baseGeo = latheFromPairs([
    [0.145, 0.0], [0.145, 0.022], [0.125, 0.042], [0.105, 0.068], [0.12, 0.088], [0.001, 0.09],
  ], 16);
  addMesh(g, baseGeo, mats.iron);

  // Brass lower gallery ring
  addMesh(g, new THREE.TorusGeometry(0.114, 0.012, 10, 20), mats.brass, {
    pos: [0, 0.092, 0], rot: [Math.PI / 2, 0, 0],
  });

  // Glowing glass cylinder + wax candle + teardrop flame
  addMesh(g, new THREE.CylinderGeometry(0.095, 0.088, 0.25, 16, 1, false), mats.glass, {
    pos: [0, 0.22, 0],
  });
  addMesh(g, new THREE.CylinderGeometry(0.032, 0.036, 0.11, 12), mats.wax, {
    pos: [0, 0.145, 0],
  });
  const flame = addMesh(g, new THREE.SphereGeometry(0.024, 10, 8), mats.flame, {
    pos: [0, 0.225, 0], scale: [0.85, 1.55, 0.85], name: 'lantern_flame',
  });
  g.userData.flame = flame;

  // 4 forged corner stanchions + decorative cross guard rings
  for (let i = 0; i < 4; i++) {
    const a = (i / 4) * Math.PI * 2 + Math.PI / 4;
    const x = Math.cos(a) * 0.112;
    const z = Math.sin(a) * 0.112;
    addMesh(g, new THREE.CylinderGeometry(0.01, 0.011, 0.27, 8), mats.iron, { pos: [x, 0.222, z] });
    addMesh(g, new THREE.SphereGeometry(0.015, 8, 6), mats.brass, { pos: [x, 0.092, z] });
    addMesh(g, new THREE.SphereGeometry(0.015, 8, 6), mats.brass, { pos: [x, 0.352, z] });
  }
  addMesh(g, new THREE.TorusGeometry(0.112, 0.008, 8, 20), mats.iron, {
    pos: [0, 0.22, 0], rot: [Math.PI / 2, 0, 0],
  });
  addMesh(g, new THREE.TorusGeometry(0.118, 0.012, 10, 20), mats.brass, {
    pos: [0, 0.352, 0], rot: [Math.PI / 2, 0, 0],
  });

  // Turned domed hood + vented chimney cap
  const hoodGeo = latheFromPairs([
    [0.142, 0.355], [0.132, 0.382], [0.096, 0.435], [0.056, 0.475],
    [0.062, 0.505], [0.036, 0.53], [0.014, 0.548], [0.001, 0.552],
  ], 16);
  addMesh(g, hoodGeo, mats.iron);
  addMesh(g, new THREE.TorusGeometry(0.056, 0.009, 8, 16), mats.brass, {
    pos: [0, 0.48, 0], rot: [Math.PI / 2, 0, 0],
  });

  // Top carry bail ring
  addMesh(g, new THREE.TorusGeometry(0.044, 0.008, 8, 18), mats.brass, {
    pos: [0, 0.578, 0],
  });

  return g;
}

/* ============================================================================
   2. IRON-BOUND WOODEN CRATE (RECESSED PLANKS + DIAGONAL BRACES + RIVETS)
   ============================================================================ */

export function buildWoodenCrate(opts = {}) {
  const mats = opts.materials || createPropMaterials();
  const w = opts.width ?? 0.92;
  const h = opts.height ?? 0.86;
  const d = opts.depth ?? 0.92;
  const g = new THREE.Group();
  g.name = opts.name || 'prop_wooden_crate';

  // Inner recessed plank box
  addMesh(g, new THREE.BoxGeometry(w - 0.08, h - 0.08, d - 0.08), mats.oak, {
    pos: [0, h * 0.5, 0],
  });

  const frameT = 0.085;
  const frameD = 0.048;

  // Perimeter corner posts (4 vertical)
  for (const sx of [-1, 1]) {
    for (const sz of [-1, 1]) {
      addMesh(g, new THREE.BoxGeometry(frameT, h, frameT), mats.darkOak, {
        pos: [sx * (w * 0.5 - frameT * 0.5), h * 0.5, sz * (d * 0.5 - frameT * 0.5)],
      });
    }
  }

  // Horizontal top & bottom perimeter rails + diagonal face braces
  const diagLen = Math.hypot(w - frameT * 1.9, h - frameT * 1.9);
  const diagAng = Math.atan2(h - frameT * 1.9, w - frameT * 1.9);

  for (const sz of [-1, 1]) {
    const z = sz * (d * 0.5 - frameD * 0.5);
    addMesh(g, new THREE.BoxGeometry(w, frameT, frameD), mats.darkOak, { pos: [0, frameT * 0.5, z] });
    addMesh(g, new THREE.BoxGeometry(w, frameT, frameD), mats.darkOak, { pos: [0, h - frameT * 0.5, z] });
    addMesh(g, new THREE.BoxGeometry(diagLen, frameT * 0.82, frameD * 0.78), mats.oak, {
      pos: [0, h * 0.5, z], rot: [0, 0, sz * diagAng],
    });
  }
  for (const sx of [-1, 1]) {
    const x = sx * (w * 0.5 - frameD * 0.5);
    addMesh(g, new THREE.BoxGeometry(frameD, frameT, d), mats.darkOak, { pos: [x, frameT * 0.5, 0] });
    addMesh(g, new THREE.BoxGeometry(frameD, frameT, d), mats.darkOak, { pos: [x, h - frameT * 0.5, 0] });
    addMesh(g, new THREE.BoxGeometry(frameD * 0.78, frameT * 0.82, diagLen), mats.oak, {
      pos: [x, h * 0.5, 0], rot: [sx * diagAng, 0, 0],
    });
  }

  // Top lid battens
  for (const sz of [-0.26, 0.26]) {
    addMesh(g, new THREE.BoxGeometry(w - 0.04, frameD * 0.75, frameT * 0.88), mats.darkOak, {
      pos: [0, h - frameD * 0.25, sz * d],
    });
  }

  // 8 forged iron corner brackets with rivet studs
  const bracketGeo = new THREE.BoxGeometry(0.115, 0.115, 0.115);
  const rivetGeo = new THREE.SphereGeometry(0.013, 6, 6);
  for (const sx of [-1, 1]) {
    for (const sy of [0, 1]) {
      for (const sz of [-1, 1]) {
        const bx = sx * (w * 0.5 - 0.046);
        const by = sy === 0 ? 0.058 : h - 0.058;
        const bz = sz * (d * 0.5 - 0.046);
        addMesh(g, bracketGeo, mats.iron, { pos: [bx, by, bz] });
        addMesh(g, rivetGeo, mats.brass, { pos: [bx + sx * 0.06, by, bz] });
        addMesh(g, rivetGeo, mats.brass, { pos: [bx, by, bz + sz * 0.06] });
      }
    }
  }

  return g;
}

/* ============================================================================
   3. ARCHED STONE FOOTBRIDGE (EXTRUDE BEVELS + VOUSSOIRS + PARAPETS)
   ============================================================================ */

export function buildStoneBridge(opts = {}) {
  const mats = opts.materials || createPropMaterials();
  const span = opts.span ?? 3.4;
  const width = opts.width ?? 1.5;
  const archR = opts.archRadius ?? 1.05;
  const deckH = opts.deckHeight ?? 0.96;
  const g = new THREE.Group();
  g.name = opts.name || 'prop_stone_bridge';

  // Main extruded stone arch body with bevel
  const halfS = span * 0.5;
  const shape = new THREE.Shape();
  shape.moveTo(-halfS, 0);
  shape.lineTo(-archR, 0);
  shape.absarc(0, 0, archR, Math.PI, 0, true);
  shape.lineTo(halfS, 0);
  shape.lineTo(halfS, 0.42);
  shape.quadraticCurveTo(0, deckH + 0.52, -halfS, 0.42);
  shape.closePath();

  const bodyGeo = new THREE.ExtrudeGeometry(shape, {
    depth: width - 0.18,
    bevelEnabled: true,
    bevelThickness: 0.045,
    bevelSize: 0.035,
    bevelSegments: 2,
    curveSegments: 20,
  });
  bodyGeo.translate(0, 0, -(width - 0.18) * 0.5);
  addMesh(g, bodyGeo, mats.stone);

  // Radial arch voussoir stones + proud central keystone on both sides
  const voussoirCount = 11;
  for (let i = 0; i < voussoirCount; i++) {
    const t = (i + 0.5) / voussoirCount;
    const ang = Math.PI * (1 - t);
    const isKey = i === Math.floor(voussoirCount / 2);
    const r = archR + (isKey ? 0.11 : 0.09);
    const x = Math.cos(ang) * r;
    const y = Math.sin(ang) * r;
    const vw = isKey ? 0.24 : 0.21;
    const vh = isKey ? 0.30 : 0.22;
    const vd = width + (isKey ? 0.08 : 0.02);
    addMesh(g, new THREE.BoxGeometry(vw, vh, vd), mats.stoneTrim, {
      pos: [x, y, 0],
      rot: [0, 0, ang - Math.PI * 0.5],
    });
  }

  // Curved stepped deck stones + flanking parapet walls & coping
  const segs = 12;
  const deckY = (x) => {
    const u = x / halfS;
    return 0.44 + (1 - u * u) * (deckH - 0.15);
  };

  for (let i = 0; i < segs; i++) {
    const t0 = i / segs;
    const t1 = (i + 1) / segs;
    const x0 = -halfS + t0 * span;
    const x1 = -halfS + t1 * span;
    const xm = (x0 + x1) * 0.5;
    const y0 = deckY(x0);
    const y1 = deckY(x1);
    const ym = (y0 + y1) * 0.5;
    const segLen = Math.hypot(x1 - x0, y1 - y0) + 0.04;
    const slope = Math.atan2(y1 - y0, x1 - x0);

    // Cobblestone deck slab
    addMesh(g, new THREE.BoxGeometry(segLen, 0.11, width - 0.28), mats.stoneTrim, {
      pos: [xm, ym + 0.02, 0],
      rot: [0, 0, slope],
    });

    // Left and right parapet wall segments + chamfered coping stones
    for (const sz of [-1, 1]) {
      const pz = sz * (width * 0.5 - 0.09);
      addMesh(g, new THREE.BoxGeometry(segLen, 0.36, 0.16), mats.stone, {
        pos: [xm, ym + 0.2, pz],
        rot: [0, 0, slope],
      });
      addMesh(g, new THREE.BoxGeometry(segLen + 0.02, 0.085, 0.21), mats.stoneTrim, {
        pos: [xm, ym + 0.41, pz],
        rot: [0, 0, slope],
      });
    }
  }

  // 4 corner abutment bollards with pyramid caps
  for (const sx of [-1, 1]) {
    for (const sz of [-1, 1]) {
      const px = sx * (halfS - 0.08);
      const pz = sz * (width * 0.5 - 0.09);
      addMesh(g, new THREE.BoxGeometry(0.28, 0.96, 0.28), mats.stoneTrim, { pos: [px, 0.48, pz] });
      addMesh(g, new THREE.ConeGeometry(0.21, 0.14, 4), mats.stone, {
        pos: [px, 1.03, pz], rot: [0, Math.PI / 4, 0],
      });
    }
  }

  return g;
}

/* ============================================================================
   4. ARTISAN TAVERN CHAIR (LATHE LEGS + BEVELED SEAT + LINEN CUSHION)
   ============================================================================ */

export function buildChair(opts = {}) {
  const mats = opts.materials || createPropMaterials();
  const g = new THREE.Group();
  g.name = opts.name || 'prop_chair';

  const seatY = 0.46;
  const legGeo = latheFromPairs([
    [0.018, 0.0], [0.024, 0.08], [0.028, 0.16], [0.022, 0.22],
    [0.030, 0.28], [0.024, 0.36], [0.028, seatY],
  ], 12);

  const lx = 0.20;
  const lz = 0.20;
  for (const sx of [-1, 1]) {
    for (const sz of [-1, 1]) {
      addMesh(g, legGeo, mats.darkOak, { pos: [sx * lx, 0, sz * lz] });
    }
  }

  // Stretcher rails
  addMesh(g, new THREE.CylinderGeometry(0.014, 0.014, lx * 2, 8), mats.darkOak, {
    pos: [0, 0.15, lz], rot: [0, 0, Math.PI / 2],
  });
  addMesh(g, new THREE.CylinderGeometry(0.014, 0.014, lx * 2, 8), mats.darkOak, {
    pos: [0, 0.15, -lz], rot: [0, 0, Math.PI / 2],
  });
  for (const sx of [-1, 1]) {
    addMesh(g, new THREE.CylinderGeometry(0.014, 0.014, lz * 2, 8), mats.darkOak, {
      pos: [sx * lx, 0.19, 0], rot: [Math.PI / 2, 0, 0],
    });
  }

  // Beveled contoured oak seat
  const seatShape = roundedRectShape(0.48, 0.46, 0.06);
  const seatGeo = new THREE.ExtrudeGeometry(seatShape, {
    depth: 0.036,
    bevelEnabled: true,
    bevelThickness: 0.012,
    bevelSize: 0.012,
    bevelSegments: 2,
  });
  seatGeo.rotateX(Math.PI / 2);
  addMesh(g, seatGeo, mats.oak, { pos: [0, seatY + 0.044, 0] });

  // Woven linen seat cushion
  const cushShape = roundedRectShape(0.40, 0.37, 0.07);
  const cushGeo = new THREE.ExtrudeGeometry(cushShape, {
    depth: 0.026,
    bevelEnabled: true,
    bevelThickness: 0.016,
    bevelSize: 0.018,
    bevelSegments: 3,
  });
  cushGeo.rotateX(Math.PI / 2);
  addMesh(g, cushGeo, mats.fabric, { pos: [0, seatY + 0.088, 0.01] });

  // Backrest stiles (slightly canted back) + carved horizontal slats
  const backGroup = new THREE.Group();
  backGroup.position.set(0, seatY + 0.02, -lz);
  backGroup.rotation.x = -0.11;
  g.add(backGroup);

  for (const sx of [-1, 1]) {
    addMesh(backGroup, new THREE.CylinderGeometry(0.021, 0.026, 0.54, 10), mats.darkOak, {
      pos: [sx * lx, 0.27, 0],
    });
    // Turned finial knob
    addMesh(backGroup, new THREE.SphereGeometry(0.028, 10, 8), mats.brass, {
      pos: [sx * lx, 0.555, 0],
    });
  }
  for (const yOff of [0.16, 0.31, 0.46]) {
    const slatH = yOff > 0.4 ? 0.095 : 0.065;
    addMesh(backGroup, new THREE.BoxGeometry(lx * 2 - 0.02, slatH, 0.024), mats.oak, {
      pos: [0, yOff, 0],
    });
  }

  return g;
}

/* ============================================================================
   5. WORKSHOP OAK TABLE (BEVELED PLANKS + TURNED LEGS + LINEN RUNNER)
   ============================================================================ */

export function buildTable(opts = {}) {
  const mats = opts.materials || createPropMaterials();
  const w = opts.width ?? 1.82;
  const d = opts.depth ?? 0.92;
  const h = opts.height ?? 0.78;
  const g = new THREE.Group();
  g.name = opts.name || 'prop_table';

  // Multi-plank beveled oak top (4 individual chamfered boards + end cleats)
  const boardCount = 4;
  const boardD = (d - 0.015 * (boardCount - 1)) / boardCount;
  const boardShape = roundedRectShape(w - 0.14, boardD, 0.012);
  const boardGeo = new THREE.ExtrudeGeometry(boardShape, {
    depth: 0.044,
    bevelEnabled: true,
    bevelThickness: 0.008,
    bevelSize: 0.008,
    bevelSegments: 2,
  });
  boardGeo.rotateX(Math.PI / 2);

  for (let i = 0; i < boardCount; i++) {
    const z = -d * 0.5 + boardD * 0.5 + i * (boardD + 0.015);
    addMesh(g, boardGeo, mats.oak, { pos: [0, h, z] });
  }
  // End breadboard cleats
  for (const sx of [-1, 1]) {
    addMesh(g, new THREE.BoxGeometry(0.085, 0.062, d + 0.01), mats.darkOak, {
      pos: [sx * (w * 0.5 - 0.042), h - 0.024, 0],
    });
  }

  // Draped woven linen table runner across the center
  addMesh(g, new THREE.BoxGeometry(0.46, 0.012, d + 0.04), mats.fabric, { pos: [0, h + 0.012, 0] });
  for (const sz of [-1, 1]) {
    addMesh(g, new THREE.BoxGeometry(0.46, 0.18, 0.012), mats.fabric, {
      pos: [0, h - 0.08, sz * (d * 0.5 + 0.02)],
    });
  }

  // Apron frame + iron corner straps
  const apronY = h - 0.095;
  addMesh(g, new THREE.BoxGeometry(w - 0.24, 0.095, 0.04), mats.darkOak, { pos: [0, apronY, d * 0.5 - 0.1] });
  addMesh(g, new THREE.BoxGeometry(w - 0.24, 0.095, 0.04), mats.darkOak, { pos: [0, apronY, -d * 0.5 + 0.1] });
  addMesh(g, new THREE.BoxGeometry(0.04, 0.095, d - 0.22), mats.darkOak, { pos: [w * 0.5 - 0.14, apronY, 0] });
  addMesh(g, new THREE.BoxGeometry(0.04, 0.095, d - 0.22), mats.darkOak, { pos: [-w * 0.5 + 0.14, apronY, 0] });

  // 4 sturdy lathe-turned baluster legs
  const legH = h - 0.05;
  const legGeo = latheFromPairs([
    [0.036, 0.0], [0.044, 0.06], [0.034, 0.14], [0.052, 0.24],
    [0.056, 0.34], [0.038, 0.48], [0.046, 0.56], [0.048, legH],
  ], 14);
  const lx = w * 0.5 - 0.16;
  const lz = d * 0.5 - 0.13;
  for (const sx of [-1, 1]) {
    for (const sz of [-1, 1]) {
      addMesh(g, legGeo, mats.darkOak, { pos: [sx * lx, 0, sz * lz] });
      addMesh(g, new THREE.BoxGeometry(0.09, 0.07, 0.09), mats.iron, { pos: [sx * lx, apronY, sz * lz] });
    }
  }

  // Lower H-stretcher timber beam + wedged tenon keys
  for (const sx of [-1, 1]) {
    addMesh(g, new THREE.BoxGeometry(0.055, 0.06, lz * 2), mats.darkOak, { pos: [sx * lx, 0.18, 0] });
  }
  addMesh(g, new THREE.BoxGeometry(lx * 2 + 0.14, 0.055, 0.065), mats.oak, { pos: [0, 0.18, 0] });
  for (const sx of [-1, 1]) {
    addMesh(g, new THREE.BoxGeometry(0.025, 0.095, 0.032), mats.brass, {
      pos: [sx * (lx + 0.05), 0.19, 0], rot: [0, 0, sx * 0.12],
    });
  }

  return g;
}

/* ============================================================================
   6. COOPERED OAK BARREL (BILGE LATHE + WELDED IRON HOOPS + BUNG)
   ============================================================================ */

export function buildBarrel(opts = {}) {
  const mats = opts.materials || createPropMaterials();
  const h = opts.height ?? 0.92;
  const rEnd = opts.endRadius ?? 0.265;
  const rBilge = opts.bilgeRadius ?? 0.345;
  const g = new THREE.Group();
  g.name = opts.name || 'prop_barrel';

  // Curved stave bilge profile via LatheGeometry
  const pts = [];
  const steps = 16;
  pts.push(new THREE.Vector2(0.001, 0.04));
  pts.push(new THREE.Vector2(rEnd - 0.022, 0.04));
  pts.push(new THREE.Vector2(rEnd - 0.022, 0.0));
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    const y = t * h;
    const bulge = Math.sin(t * Math.PI);
    const r = rEnd + (rBilge - rEnd) * Math.pow(bulge, 0.85);
    pts.push(new THREE.Vector2(r, y));
  }
  pts.push(new THREE.Vector2(rEnd - 0.022, h));
  pts.push(new THREE.Vector2(rEnd - 0.022, h - 0.045));
  pts.push(new THREE.Vector2(0.001, h - 0.045));

  const barrelGeo = new THREE.LatheGeometry(pts, 24);
  addMesh(g, barrelGeo, mats.oak);

  // 4 forged iron cooper hoops matched to exact bilge contour + rivet overlap plates
  const hoopFracs = [0.09, 0.31, 0.69, 0.91];
  const rivetGeo = new THREE.SphereGeometry(0.009, 6, 6);
  for (const tf of hoopFracs) {
    const y0 = (tf - 0.028) * h;
    const y1 = (tf + 0.028) * h;
    const r0 = rEnd + (rBilge - rEnd) * Math.pow(Math.sin(Math.max(0.01, tf - 0.028) * Math.PI), 0.85) + 0.007;
    const r1 = rEnd + (rBilge - rEnd) * Math.pow(Math.sin(Math.min(0.99, tf + 0.028) * Math.PI), 0.85) + 0.007;
    const hoopGeo = latheFromPairs([
      [r0 - 0.005, y0], [r0, y0], [r1, y1], [r1 - 0.005, y1],
    ], 24);
    addMesh(g, hoopGeo, mats.iron);

    const rm = (r0 + r1) * 0.5 + 0.004;
    const ym = (y0 + y1) * 0.5;
    addMesh(g, new THREE.BoxGeometry(0.014, 0.058, 0.048), mats.iron, { pos: [rm, ym, 0] });
    addMesh(g, rivetGeo, mats.brass, { pos: [rm + 0.008, ym + 0.014, 0] });
    addMesh(g, rivetGeo, mats.brass, { pos: [rm + 0.008, ym - 0.014, 0] });
  }

  // Side wooden bung stopper + brass tap ring
  addMesh(g, new THREE.CylinderGeometry(0.024, 0.028, 0.036, 10), mats.darkOak, {
    pos: [0, h * 0.5, rBilge + 0.006], rot: [Math.PI / 2, 0, 0],
  });
  addMesh(g, new THREE.TorusGeometry(0.032, 0.006, 8, 14), mats.brass, {
    pos: [0, h * 0.5, rBilge + 0.012],
  });

  return g;
}

/* ============================================================================
   7. CARVED TIMBER SIGNPOST (STONE PLINTH + BEVELED ARROW BOARDS + BRACKET)
   ============================================================================ */

export function buildSignpost(opts = {}) {
  const mats = opts.materials || createPropMaterials();
  const postH = opts.height ?? 2.28;
  const g = new THREE.Group();
  g.name = opts.name || 'prop_signpost';

  // Chamfered stone footing plinth
  addMesh(g, new THREE.CylinderGeometry(0.18, 0.24, 0.24, 8), mats.stoneTrim, { pos: [0, 0.12, 0] });
  // Forged iron base shoe collar
  addMesh(g, new THREE.BoxGeometry(0.175, 0.22, 0.175), mats.iron, { pos: [0, 0.33, 0] });

  // Main chamfered timber post + pyramid finial cap
  addMesh(g, new THREE.CylinderGeometry(0.068, 0.082, postH - 0.22, 8), mats.darkOak, {
    pos: [0, 0.22 + (postH - 0.22) * 0.5, 0],
  });
  addMesh(g, new THREE.CylinderGeometry(0.095, 0.095, 0.04, 8), mats.iron, { pos: [0, postH + 0.01, 0] });
  addMesh(g, new THREE.ConeGeometry(0.09, 0.12, 8), mats.darkOak, { pos: [0, postH + 0.09, 0] });

  // Helper: extruded beveled arrow signboard
  function makeArrowBoard(len, boardH, dir = 1) {
    const s = new THREE.Shape();
    const tip = 0.16;
    if (dir > 0) {
      s.moveTo(-0.14, -boardH * 0.5);
      s.lineTo(len - tip, -boardH * 0.5);
      s.lineTo(len, 0);
      s.lineTo(len - tip, boardH * 0.5);
      s.lineTo(-0.14, boardH * 0.5);
      s.closePath();
    } else {
      s.moveTo(0.14, -boardH * 0.5);
      s.lineTo(-(len - tip), -boardH * 0.5);
      s.lineTo(-len, 0);
      s.lineTo(-(len - tip), boardH * 0.5);
      s.lineTo(0.14, boardH * 0.5);
      s.closePath();
    }
    const geo = new THREE.ExtrudeGeometry(s, {
      depth: 0.032,
      bevelEnabled: true,
      bevelThickness: 0.008,
      bevelSize: 0.008,
      bevelSegments: 2,
    });
    geo.translate(0, 0, -0.016);
    return geo;
  }

  // Upper signboard pointing +X/+Z
  const sign1 = new THREE.Group();
  sign1.position.set(0, postH - 0.42, 0);
  sign1.rotation.y = 0.28;
  addMesh(sign1, makeArrowBoard(0.76, 0.21, 1), mats.oak, { pos: [0, 0, 0.075] });
  addMesh(sign1, new THREE.BoxGeometry(0.22, 0.045, 0.19), mats.iron, { pos: [0, 0, 0.01] });
  addMesh(sign1, new THREE.SphereGeometry(0.013, 6, 6), mats.brass, { pos: [0.06, 0, 0.105] });
  addMesh(sign1, new THREE.SphereGeometry(0.013, 6, 6), mats.brass, { pos: [-0.06, 0, 0.105] });
  g.add(sign1);

  // Lower signboard pointing opposite direction
  const sign2 = new THREE.Group();
  sign2.position.set(0, postH - 0.74, 0);
  sign2.rotation.y = -0.36;
  addMesh(sign2, makeArrowBoard(0.68, 0.19, -1), mats.oak, { pos: [0, 0, -0.075] });
  addMesh(sign2, new THREE.BoxGeometry(0.22, 0.042, 0.19), mats.iron, { pos: [0, 0, -0.01] });
  addMesh(sign2, new THREE.SphereGeometry(0.013, 6, 6), mats.brass, { pos: [0.05, 0, -0.105] });
  addMesh(sign2, new THREE.SphereGeometry(0.013, 6, 6), mats.brass, { pos: [-0.05, 0, -0.105] });
  g.add(sign2);

  // Forged iron scroll bracket arm near top (ready to hang a lantern)
  addMesh(g, new THREE.BoxGeometry(0.46, 0.024, 0.024), mats.iron, { pos: [0.24, postH - 0.12, 0] });
  addMesh(g, new THREE.BoxGeometry(0.32, 0.02, 0.02), mats.iron, {
    pos: [0.14, postH - 0.22, 0], rot: [0, 0, 0.72],
  });
  addMesh(g, new THREE.TorusGeometry(0.032, 0.008, 8, 14), mats.brass, {
    pos: [0.44, postH - 0.155, 0],
  });

  return g;
}

/* ============================================================================
   GLB EXPORT HELPERS
   ============================================================================ */

export async function serializeGlb(object3d, opts = {}) {
  const exporter = new GLTFExporter();
  return exporter.parseAsync(object3d, {
    binary: true,
    onlyVisible: opts.onlyVisible ?? true,
  });
}

export async function exportGlb(object3d, filename = 'prop-craft.glb') {
  const name = filename.endsWith('.glb') ? filename : `${filename}.glb`;
  const buffer = await serializeGlb(object3d);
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
