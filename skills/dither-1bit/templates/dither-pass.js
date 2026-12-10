// dither-pass.js: ordered Bayer matrix 1-bit and retro-palette dithering post-process for three.js WebGLRenderer.
//
// Built on niccolofanton/dithering-shader (commit 805231f, 2026-09-20, MIT, LICENSE).
// Ported from postprocessing's Effect wrapper into a plain three.js ShaderMaterial drawn on a full-screen
// triangle without a wrapper Scene (so inspection tools stay on the game's main scene). Extends upstream's
// 4x4 Bayer threshold shader with an 8x8 Bayer matrix, per-channel colour quantization, subtle silhouette
// edge boost, and curated 1-bit / 4-tone retro palettes (Obra Dinn, Mac Classic, Game Boy, Amber CRT, Color 4).
//
// Usage:
//   const dither = new DitherPass(renderer, scene, camera, { palette: 'obra-dinn' });
//   dither.setSize(innerWidth, innerHeight);
//   // each frame:
//   dither.render();
import * as THREE from 'three';

const VERTEX = 'varying vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }';

const FRAGMENT = /* glsl */ `
uniform sampler2D tInput;
uniform vec2 uResolution;
uniform float uPixelSize;
uniform int uMatrixSize;     // 4 or 8
uniform int uMode;           // 0 = 1-bit duotone, 1 = 4-shade ramp, 2 = RGB colour quantized
uniform float uLevels;       // colour levels per channel in mode 2
uniform float uContrast;
uniform float uBrightness;
uniform float uEdgeBoost;
uniform float uScanlines;
uniform float uInvert;
uniform vec3 uColor0;        // darkest ink / background
uniform vec3 uColor1;        // mid-dark (ramp4)
uniform vec3 uColor2;        // mid-light (ramp4)
uniform vec3 uColor3;        // lightest paper / phosphor
varying vec2 vUv;

// 2x2 canonical Bayer kernel: [[0, 2], [3, 1]]
float bayer2(vec2 p) {
  p = floor(mod(p, 2.0));
  return mod(2.0 * p.x + 3.0 * p.y, 4.0);
}

// 4x4 ordered Bayer threshold (from niccolofanton/dithering-shader DitheringShader.ts, normalized to [0, 1])
float bayer4(vec2 p) {
  vec2 cell = floor(mod(p, 4.0));
  int x = int(cell.x);
  int y = int(cell.y);
  float v = 0.0;
  if (x == 0) {
    if (y == 0) v = 16.0;
    else if (y == 1) v = 5.0;
    else if (y == 2) v = 13.0;
    else v = 1.0;
  } else if (x == 1) {
    if (y == 0) v = 8.0;
    else if (y == 1) v = 12.0;
    else if (y == 2) v = 4.0;
    else v = 9.0;
  } else if (x == 2) {
    if (y == 0) v = 14.0;
    else if (y == 1) v = 2.0;
    else if (y == 2) v = 15.0;
    else v = 3.0;
  } else {
    if (y == 0) v = 6.0;
    else if (y == 1) v = 10.0;
    else if (y == 2) v = 7.0;
    else v = 11.0;
  }
  return v / 17.0;
}

// 8x8 recursive Bayer matrix (64 ordered thresholds for smooth monochrome gradients)
float bayer8(vec2 p) {
  vec2 c = floor(mod(p, 8.0));
  float m4 = 4.0 * bayer2(mod(c, 2.0)) + bayer2(floor(mod(c, 4.0) * 0.5));
  float m8 = 4.0 * m4 + bayer2(floor(c * 0.25));
  return (m8 + 0.5) / 64.0;
}

float sampleLuma(vec2 uv) {
  vec3 c = clamp(texture2D(tInput, uv).rgb, 0.0, 16.0);
  // approximate sRGB perceptual luma for edge detection
  c = pow(max(c, 0.0), vec3(1.0 / 2.2));
  return dot(c, vec3(0.299, 0.587, 0.114));
}

void main() {
  float px = max(1.0, floor(uPixelSize + 0.5));
  vec2 fragCoord = vUv * uResolution;
  vec2 blockCoord = floor(fragCoord / px);
  vec2 snappedUv = clamp((blockCoord + 0.5) * px / uResolution, vec2(0.0005), vec2(0.9995));

  gl_FragColor = vec4(texture2D(tInput, snappedUv).rgb, 1.0);
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
  vec3 col = clamp(gl_FragColor.rgb, 0.0, 1.0);

  // Subtle luminance contrast + brightness shaping before quantization
  col = clamp((col - 0.5) * uContrast + 0.5 + uBrightness, 0.0, 1.0);

  // Subtle luminance silhouette edge accent so thin masts, rigging and rims read sharply in 1-bit
  if (uEdgeBoost > 0.001) {
    vec2 stepUv = vec2(px) / uResolution;
    float lC = sampleLuma(snappedUv);
    float lL = sampleLuma(snappedUv - vec2(stepUv.x, 0.0));
    float lR = sampleLuma(snappedUv + vec2(stepUv.x, 0.0));
    float lU = sampleLuma(snappedUv + vec2(0.0, stepUv.y));
    float lD = sampleLuma(snappedUv - vec2(0.0, stepUv.y));
    float lap = lC * 4.0 - (lL + lR + lU + lD);
    col = clamp(col + lap * uEdgeBoost, 0.0, 1.0);
  }

  float threshold = (uMatrixSize >= 8) ? bayer8(blockCoord) : bayer4(blockCoord);
  float lum = dot(col, vec3(0.299, 0.587, 0.114));
  vec3 outCol;

  if (uMode == 0) {
    // 1-bit duotone (Obra Dinn / Mac Classic / Amber CRT)
    float bit = step(threshold, lum);
    if (uInvert > 0.5) bit = 1.0 - bit;
    outCol = mix(uColor0, uColor3, bit);
  } else if (uMode == 1) {
    // 4-shade ordered dither ramp (Game Boy DMG)
    float scaled = clamp(lum, 0.0, 1.0) * 3.0;
    float base = floor(scaled);
    float idx = clamp(base + step(threshold, fract(scaled)), 0.0, 3.0);
    if (uInvert > 0.5) idx = 3.0 - idx;
    if (idx < 0.5) outCol = uColor0;
    else if (idx < 1.5) outCol = uColor1;
    else if (idx < 2.5) outCol = uColor2;
    else outCol = uColor3;
  } else {
    // Per-channel RGB ordered Bayer quantization (retro 4-level colour)
    float n = max(1.0, uLevels - 1.0);
    vec3 scaled = clamp(col, 0.0, 1.0) * n;
    vec3 q = floor(scaled) + step(vec3(threshold), fract(scaled));
    outCol = clamp(q / n, 0.0, 1.0);
    if (uInvert > 0.5) outCol = 1.0 - outCol;
  }

  // Optional subtle CRT scanlines (used by amber-crt preset)
  if (uScanlines > 0.001) {
    float line = 0.5 + 0.5 * sin(fragCoord.y * 3.14159265);
    outCol *= mix(1.0, 0.78 + 0.22 * line, uScanlines);
  }

  gl_FragColor = vec4(clamp(outCol, 0.0, 1.0), 1.0);
}
`;

export const DITHER_PALETTES = {
  'obra-dinn': {
    mode: '1bit',
    matrixSize: 8,
    pixelSize: 2,
    contrast: 1.18,
    brightness: 0.02,
    edgeBoost: 0.35,
    scanlines: 0.0,
    colors: ['#24201b', '#5d5548', '#a39985', '#e5dec9'],
  },
  'mac-1bit': {
    mode: '1bit',
    matrixSize: 8,
    pixelSize: 2,
    contrast: 1.24,
    brightness: 0.0,
    edgeBoost: 0.3,
    scanlines: 0.0,
    colors: ['#121316', '#565960', '#a6a9b0', '#f3f2ec'],
  },
  gameboy: {
    mode: 'ramp4',
    matrixSize: 4,
    pixelSize: 3,
    contrast: 1.14,
    brightness: 0.03,
    edgeBoost: 0.2,
    scanlines: 0.0,
    colors: ['#0f380f', '#306230', '#8bac0f', '#9bbc0f'],
  },
  'amber-crt': {
    mode: '1bit',
    matrixSize: 8,
    pixelSize: 2,
    contrast: 1.2,
    brightness: 0.04,
    edgeBoost: 0.3,
    scanlines: 0.42,
    colors: ['#170c02', '#5c2f06', '#b86814', '#ffb638'],
  },
  'color-4': {
    mode: 'color',
    matrixSize: 4,
    pixelSize: 3,
    levels: 4,
    contrast: 1.12,
    brightness: 0.02,
    edgeBoost: 0.12,
    scanlines: 0.0,
    colors: ['#18141c', '#524860', '#a094a8', '#f0e8d8'],
  },
};

export const DITHER_PALETTE_NAMES = Object.keys(DITHER_PALETTES);

export const DITHER_DEFAULTS = {
  enabled: true,
  palette: 'obra-dinn',
  mode: '1bit',
  matrixSize: 8,
  pixelSize: 2,
  levels: 4,
  contrast: 1.18,
  brightness: 0.02,
  edgeBoost: 0.35,
  scanlines: 0.0,
  invert: false,
  colors: ['#24201b', '#5d5548', '#a39985', '#e5dec9'],
};

function modeIndex(mode) {
  if (mode === 'ramp4') return 1;
  if (mode === 'color') return 2;
  return 0;
}

export class DitherPass {
  constructor(renderer, scene, camera, opts = {}) {
    this.renderer = renderer;
    this.scene = scene;
    this.camera = camera;
    this.settings = { ...DITHER_DEFAULTS };
    this._appliedPalette = null;

    if (opts.palette && DITHER_PALETTES[opts.palette]) {
      this.setPalette(opts.palette);
    } else {
      this.setPalette(this.settings.palette);
    }
    Object.assign(this.settings, opts);

    const sz = renderer.getDrawingBufferSize(new THREE.Vector2());
    const w = Math.max(1, sz.x), h = Math.max(1, sz.y);
    this.rt = new THREE.WebGLRenderTarget(w, h, {
      type: THREE.HalfFloatType,
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
    });

    this.material = new THREE.ShaderMaterial({
      vertexShader: VERTEX,
      fragmentShader: FRAGMENT,
      depthTest: false,
      depthWrite: false,
      uniforms: {
        tInput: { value: this.rt.texture },
        uResolution: { value: new THREE.Vector2(w, h) },
        uPixelSize: { value: this.settings.pixelSize },
        uMatrixSize: { value: this.settings.matrixSize },
        uMode: { value: modeIndex(this.settings.mode) },
        uLevels: { value: this.settings.levels },
        uContrast: { value: this.settings.contrast },
        uBrightness: { value: this.settings.brightness },
        uEdgeBoost: { value: this.settings.edgeBoost },
        uScanlines: { value: this.settings.scanlines },
        uInvert: { value: this.settings.invert ? 1 : 0 },
        uColor0: { value: new THREE.Color() },
        uColor1: { value: new THREE.Color() },
        uColor2: { value: new THREE.Color() },
        uColor3: { value: new THREE.Color() },
      },
    });

    // Full-screen triangle mesh drawn directly without a wrapper Scene
    const tri = new THREE.BufferGeometry();
    tri.setAttribute('position', new THREE.Float32BufferAttribute([-1, -1, 0, 3, -1, 0, -1, 3, 0], 3));
    tri.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 2, 0, 0, 2], 2));
    this.quad = new THREE.Mesh(tri, this.material);
    this.quad.frustumCulled = false;
    this.quadCamera = new THREE.OrthographicCamera();
  }

  setPalette(name) {
    const preset = DITHER_PALETTES[name];
    if (!preset) return;
    this.settings.palette = name;
    this.settings.mode = preset.mode;
    this.settings.matrixSize = preset.matrixSize;
    this.settings.pixelSize = preset.pixelSize;
    if (typeof preset.levels === 'number') this.settings.levels = preset.levels;
    this.settings.contrast = preset.contrast;
    this.settings.brightness = preset.brightness;
    this.settings.edgeBoost = preset.edgeBoost;
    this.settings.scanlines = preset.scanlines;
    this.settings.colors = [...preset.colors];
    this._appliedPalette = name;
  }

  cyclePalette() {
    const idx = DITHER_PALETTE_NAMES.indexOf(this.settings.palette);
    const next = DITHER_PALETTE_NAMES[(idx + 1) % DITHER_PALETTE_NAMES.length];
    this.setPalette(next);
    return next;
  }

  setSize(width, height) {
    const dpr = this.renderer.getPixelRatio();
    const w = Math.max(1, Math.round(width * dpr));
    const h = Math.max(1, Math.round(height * dpr));
    this.rt.setSize(w, h);
    this.material.uniforms.uResolution.value.set(w, h);
  }

  render() {
    const s = this.settings;
    if (s.palette !== this._appliedPalette && DITHER_PALETTES[s.palette]) {
      this.setPalette(s.palette);
    }
    if (!s.enabled) {
      this.renderer.setRenderTarget(null);
      this.renderer.render(this.scene, this.camera);
      return;
    }

    this.renderer.setRenderTarget(this.rt);
    this.renderer.render(this.scene, this.camera);

    const u = this.material.uniforms;
    u.tInput.value = this.rt.texture;
    u.uPixelSize.value = s.pixelSize;
    u.uMatrixSize.value = s.matrixSize;
    u.uMode.value = modeIndex(s.mode);
    u.uLevels.value = s.levels;
    u.uContrast.value = s.contrast;
    u.uBrightness.value = s.brightness;
    u.uEdgeBoost.value = s.edgeBoost;
    u.uScanlines.value = s.scanlines;
    u.uInvert.value = s.invert ? 1 : 0;
    // Palette colours are display sRGB hex values; load directly in linear space because colorspace_fragment already ran
    const cols = s.colors;
    u.uColor0.value.setStyle(cols[0], THREE.LinearSRGBColorSpace);
    u.uColor1.value.setStyle(cols[1] ?? cols[0], THREE.LinearSRGBColorSpace);
    u.uColor2.value.setStyle(cols[2] ?? cols[3], THREE.LinearSRGBColorSpace);
    u.uColor3.value.setStyle(cols[3] ?? cols[1], THREE.LinearSRGBColorSpace);

    this.renderer.setRenderTarget(null);
    this.renderer.render(this.quad, this.quadCamera);
  }

  dispose() {
    this.rt.dispose();
    this.material.dispose();
    this.quad.geometry.dispose();
  }
}
