// moebius-pass.js: Jean Giraud (Moebius) / Sable / Journey graphic-novel WebGL2 post pass.
// Copyright (c) 2026 the paprika3d authors (MIT, LICENSE).
//
// Pipeline (direct fullscreen triangle draw via renderer.render(quad, quadCamera), no wrapper Scene):
//   1. Render scene color + DepthTexture into colorTarget.
//   2. Render scene view-space normals (override MeshNormalMaterial, alpha 0 sky) into normalTarget.
//   3. Single fullscreen triangle pass combining:
//      - organic hand-inked UV wobble (low-frequency noise displacement, not sterile CAD lines)
//      - depth + view-normal Sobel ink outlines with distance-aware crease attenuation
//      - 2-to-3 band flat sun-bleached cel shading with warm terracotta/violet shadow fills
//      - directional shadow-only hand-inked hatching in deep shadow bands
//      - dusty desert horizon haze (hugs the horizon so sky and giant planets stay luminous)
//      - subtle Bristol-board comic paper grain

import * as THREE from 'three';

export const MOEBIUS_PALETTES = {
  'desert-noon': {
    // Post pass colors
    ink: '#2d1c27',
    shadow: '#7c4c6b',
    highlight: '#fff4dc',
    haze: '#f5d9b0',
    // Scene colors (for optional world palette sync)
    skyTop: '#5ca9c4',
    skyMid: '#a7d6d9',
    skyHorizon: '#f8e3be',
    sunColor: '#fff0cc',
    hemiSky: '#b7dce8',
    hemiGround: '#c97e59',
    sand: '#ebbd7d',
    sandDark: '#d4965b',
    rock: '#d67854',
    rockLight: '#e3966b',
    ruin: '#e8d9bd',
    accent: '#2c8f99',
    banner: '#d9483b',
    planet: '#f4c8b8',
    ring: '#fae4c3',
  },
  'dusk-violet': {
    ink: '#1a1530',
    shadow: '#3e3269',
    highlight: '#ffd8ba',
    haze: '#e8997e',
    skyTop: '#312c5c',
    skyMid: '#765585',
    skyHorizon: '#f2a483',
    sunColor: '#ffc99e',
    hemiSky: '#8c6fa3',
    hemiGround: '#8c4c57',
    sand: '#de9576',
    sandDark: '#b8685c',
    rock: '#b55b66',
    rockLight: '#cf7c74',
    ruin: '#e3c7b8',
    accent: '#59b8b2',
    banner: '#f2c15a',
    planet: '#d9a4c9',
    ring: '#f7c5a3',
  },
  'chalk-oasis': {
    ink: '#222c34',
    shadow: '#4c6a7d',
    highlight: '#faf8f0',
    haze: '#ecead8',
    skyTop: '#5293bd',
    skyMid: '#9dc9d6',
    skyHorizon: '#f0efe2',
    sunColor: '#fff9e6',
    hemiSky: '#bddbe6',
    hemiGround: '#9aa896',
    sand: '#e8dfc9',
    sandDark: '#cfc2a6',
    rock: '#c9a687',
    rockLight: '#dec4a8',
    ruin: '#f2ece0',
    accent: '#3b9c94',
    banner: '#d6684f',
    planet: '#b8d9d4',
    ring: '#f2e8cc',
  },
};

export const MOEBIUS_DEFAULTS = {
  enabled: true,
  palette: 'desert-noon',
  inkWeight: 1.15,      // outline thickness in pixels (0.6 to 2.2)
  wobble: 1.35,         // hand-inked line tremor in pixels (0 to 3)
  celBands: 3,          // 2 or 3 flat graphic-novel lighting bands
  hatchStrength: 0.72,  // directional shadow-only ink hatching (0 to 1)
  hazeStrength: 0.65,   // dusty desert horizon haze (0 to 1)
  paperGrain: 0.04,     // subtle Bristol paper texture (0 to 0.12)
  depthThreshold: 0.18, // depth silhouette sensitivity
  normalThreshold: 0.42,// interior crease sensitivity
};

const VERTEX = /* glsl */ `
varying vec2 vUv;
void main() {
  vUv = uv;
  gl_Position = vec4(position.xy, 0.0, 1.0);
}
`;

const FRAGMENT = /* glsl */ `
#include <packing>

uniform sampler2D tColor;
uniform sampler2D tDepth;
uniform sampler2D tNormal;
uniform vec2 uTexel;
uniform vec2 uResolution;
uniform float uCameraNear;
uniform float uCameraFar;

uniform vec3 uInkColor;
uniform vec3 uShadowColor;
uniform vec3 uHighlightColor;
uniform vec3 uHazeColor;

uniform float uInkWeight;
uniform float uWobble;
uniform float uCelBands;
uniform float uHatchStrength;
uniform float uHazeStrength;
uniform float uPaperGrain;
uniform float uDepthThreshold;
uniform float uNormalThreshold;

varying vec2 vUv;

float hash21(vec2 p) {
  p = fract(p * vec2(127.1, 311.7));
  p += dot(p, p + 34.53);
  return fract(p.x * p.y);
}

float vnoise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(hash21(i), hash21(i + vec2(1.0, 0.0)), u.x),
    mix(hash21(i + vec2(0.0, 1.0)), hash21(i + vec2(1.0, 1.0)), u.x),
    u.y
  );
}

float linearDepth(vec2 uv) {
  float fragCoordZ = texture2D(tDepth, uv).x;
  float viewZ = perspectiveDepthToViewZ(fragCoordZ, uCameraNear, uCameraFar);
  return -viewZ;
}

vec3 sampleNormal(vec2 uv) {
  vec4 n = texture2D(tNormal, uv);
  if (n.a < 0.1) return vec3(0.0, 0.0, 1.0);
  return normalize(n.rgb * 2.0 - 1.0);
}

void main() {
  vec2 px = vUv * uResolution;

  // Two-octave organic hand-drawn pen wobble
  vec2 wob = vec2(
    vnoise(px / 19.0) * 0.65 + vnoise(px / 7.5 + 11.3) * 0.35 - 0.5,
    vnoise(px / 19.0 + 47.2) * 0.65 + vnoise(px / 7.5 + 23.1) * 0.35 - 0.5
  );
  vec2 uv = clamp(vUv + wob * uWobble * 1.45 * uTexel, uTexel * 2.0, 1.0 - uTexel * 2.0);

  float rawDepth = texture2D(tDepth, uv).x;
  bool isSky = rawDepth >= 0.99985;
  float dist = isSky ? uCameraFar : linearDepth(uv);

  // Sample scene color and apply renderer tone mapping + sRGB conversion once
  gl_FragColor = vec4(texture2D(tColor, uv).rgb, 1.0);
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
  vec3 col = clamp(gl_FragColor.rgb, 0.0, 1.0);

  float shadowMask = 0.0;
  float deepShadowMask = 0.0;

  if (!isSky) {
    // 1. Flat sun-bleached Moebius cel shading (2 or 3 crisp graphic-novel bands)
    float lum = dot(col, vec3(0.299, 0.587, 0.114));
    vec3 chroma = col / max(lum, 0.035);

    float qLum = lum;
    if (uCelBands >= 2.5) {
      // 3 crisp bands: shadow, warm midtone, sun-bleached highlight
      float bMid = smoothstep(0.30, 0.36, lum);
      float bHi  = smoothstep(0.66, 0.72, lum);
      qLum = mix(0.26, 0.59, bMid);
      qLum = mix(qLum, 0.89, bHi);
      shadowMask = 1.0 - bMid;
      deepShadowMask = 1.0 - smoothstep(0.14, 0.24, lum);
    } else {
      // 2-band graphic poster look
      float bMid = smoothstep(0.38, 0.44, lum);
      qLum = mix(0.28, 0.78, bMid);
      shadowMask = 1.0 - bMid;
      deepShadowMask = 1.0 - smoothstep(0.16, 0.26, lum);
    }

    // Recombine hue with quantized luminance, gently flattening micro-gradients
    vec3 celCol = mix(col, clamp(chroma * qLum, 0.0, 1.0), 0.78);
    // Warm terracotta / violet shadow fill inside the shadow band
    vec3 shadowFill = mix(celCol * 0.72, uShadowColor * (0.65 + 0.55 * celCol), 0.62);
    celCol = mix(celCol, shadowFill, shadowMask);
    // Subtle sun-bleached paper highlight lift in brightest band
    float hiLift = smoothstep(0.68, 0.82, lum);
    celCol = mix(celCol, mix(celCol, uHighlightColor, 0.30), hiLift);
    col = celCol;
  }

  // 2. Depth + view-normal Sobel ink outlines
  vec2 d = uTexel * max(0.75, uInkWeight);

  // Depth Sobel (relative log-depth so near & far silhouettes stay balanced)
  float dTL = log2(max(0.1, linearDepth(uv + vec2(-d.x,  d.y))));
  float dTC = log2(max(0.1, linearDepth(uv + vec2( 0.0,  d.y))));
  float dTR = log2(max(0.1, linearDepth(uv + vec2( d.x,  d.y))));
  float dML = log2(max(0.1, linearDepth(uv + vec2(-d.x,  0.0))));
  float dMR = log2(max(0.1, linearDepth(uv + vec2( d.x,  0.0))));
  float dBL = log2(max(0.1, linearDepth(uv + vec2(-d.x, -d.y))));
  float dBC = log2(max(0.1, linearDepth(uv + vec2( 0.0, -d.y))));
  float dBR = log2(max(0.1, linearDepth(uv + vec2( d.x, -d.y))));

  float gxD = (dTR + 2.0 * dMR + dBR) - (dTL + 2.0 * dML + dBL);
  float gyD = (dTL + 2.0 * dTC + dTR) - (dBL + 2.0 * dBC + dBR);
  float depthGrad = length(vec2(gxD, gyD));
  float depthEdge = smoothstep(uDepthThreshold, uDepthThreshold * 2.2, depthGrad);

  // View-normal Sobel (catches interior arch ridges, monolith steps, glider seams)
  vec3 nTL = sampleNormal(uv + vec2(-d.x,  d.y));
  vec3 nTC = sampleNormal(uv + vec2( 0.0,  d.y));
  vec3 nTR = sampleNormal(uv + vec2( d.x,  d.y));
  vec3 nML = sampleNormal(uv + vec2(-d.x,  0.0));
  vec3 nMR = sampleNormal(uv + vec2( d.x,  0.0));
  vec3 nBL = sampleNormal(uv + vec2(-d.x, -d.y));
  vec3 nBC = sampleNormal(uv + vec2( 0.0, -d.y));
  vec3 nBR = sampleNormal(uv + vec2( d.x, -d.y));

  vec3 gxN = (nTR + 2.0 * nMR + nBR) - (nTL + 2.0 * nML + nBL);
  vec3 gyN = (nTL + 2.0 * nTC + nTR) - (nBL + 2.0 * nBC + nBR);
  float normalGrad = sqrt(dot(gxN, gxN) + dot(gyN, gyN));
  // Attenuate interior normal creases gently in the far distance so distant cliffs stay clean
  float creaseDistFade = 1.0 - smoothstep(32.0, 125.0, dist);
  float normalEdge = smoothstep(uNormalThreshold, uNormalThreshold * 2.1, normalGrad) * creaseDistFade;
  if (isSky) normalEdge = 0.0;

  // Delicate ink fade on far horizon silhouettes while keeping planet/arch rims crisp
  float silhouetteFade = mix(1.0, 0.52, smoothstep(55.0, 220.0, dist));
  float inkLine = clamp(max(depthEdge * silhouetteFade, normalEdge * 0.85), 0.0, 1.0);

  // 3. Directional shadow-only hand-drawn ink hatching (only on shaded geometry, fades in far haze)
  float hatchFade = (1.0 - smoothstep(26.0, 95.0, dist)) * shadowMask * uHatchStrength;
  float hatchInk = 0.0;
  if (hatchFade > 0.01) {
    vec2 hPx = px + wob * (uWobble * 2.2);
    float diag1 = sin(dot(hPx, vec2(0.766, 0.643)) * 0.98);
    float stroke1 = smoothstep(0.74, 0.93, diag1);
    float diag2 = sin(dot(hPx, vec2(0.500, -0.866)) * 0.92);
    float stroke2 = smoothstep(0.80, 0.95, diag2) * deepShadowMask * 0.65;
    // Slight pen pressure break along hatch lines
    float breakNoise = 0.72 + 0.28 * vnoise(px / 14.0);
    hatchInk = clamp((stroke1 + stroke2) * hatchFade * breakNoise * 0.42, 0.0, 0.52);
  }

  // 4. Dusty desert horizon haze (hugs lower horizon so upper sky & ringed planet stay clear)
  if (!isSky && uHazeStrength > 0.001) {
    float distHaze = smoothstep(26.0, 145.0, dist);
    float horizonBand = 1.0 - smoothstep(0.42, 0.78, vUv.y);
    float haze = distHaze * (0.28 + 0.72 * horizonBand) * uHazeStrength;
    col = mix(col, uHazeColor, clamp(haze, 0.0, 0.78));
    // Soften ink line slightly inside dense horizon dust
    inkLine *= (1.0 - haze * 0.45);
  }

  // Composite ink hatching and ink contours over cel color
  col = mix(col, uInkColor, hatchInk);
  col = mix(col, uInkColor, inkLine * 0.88);

  // 5. Subtle warm Bristol comic-paper grain
  if (uPaperGrain > 0.001) {
    float grain = (vnoise(px / 2.4) * 0.6 + vnoise(px / 8.0) * 0.4 - 0.5) * 2.0;
    col += grain * uPaperGrain;
  }

  gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
}
`;

export class MoebiusPass {
  constructor(renderer, scene, camera, settings = {}) {
    this.renderer = renderer;
    this.scene = scene;
    this.camera = camera;
    this.settings = { ...MOEBIUS_DEFAULTS, ...settings };

    const depthTexture = new THREE.DepthTexture(1, 1);
    depthTexture.type = THREE.UnsignedIntType;
    depthTexture.minFilter = THREE.NearestFilter;
    depthTexture.magFilter = THREE.NearestFilter;

    this.colorTarget = new THREE.WebGLRenderTarget(1, 1, {
      type: THREE.HalfFloatType,
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
      depthBuffer: true,
      depthTexture,
    });

    this.normalTarget = new THREE.WebGLRenderTarget(1, 1, {
      type: THREE.HalfFloatType,
      minFilter: THREE.NearestFilter,
      magFilter: THREE.NearestFilter,
      depthBuffer: true,
    });

    this.normalMaterial = new THREE.MeshNormalMaterial({ side: THREE.DoubleSide });

    this.material = new THREE.ShaderMaterial({
      vertexShader: VERTEX,
      fragmentShader: FRAGMENT,
      depthTest: false,
      depthWrite: false,
      uniforms: {
        tColor: { value: this.colorTarget.texture },
        tDepth: { value: this.colorTarget.depthTexture },
        tNormal: { value: this.normalTarget.texture },
        uTexel: { value: new THREE.Vector2(1, 1) },
        uResolution: { value: new THREE.Vector2(1, 1) },
        uCameraNear: { value: camera.near },
        uCameraFar: { value: camera.far },
        uInkColor: { value: new THREE.Color() },
        uShadowColor: { value: new THREE.Color() },
        uHighlightColor: { value: new THREE.Color() },
        uHazeColor: { value: new THREE.Color() },
        uInkWeight: { value: this.settings.inkWeight },
        uWobble: { value: this.settings.wobble },
        uCelBands: { value: this.settings.celBands },
        uHatchStrength: { value: this.settings.hatchStrength },
        uHazeStrength: { value: this.settings.hazeStrength },
        uPaperGrain: { value: this.settings.paperGrain },
        uDepthThreshold: { value: this.settings.depthThreshold },
        uNormalThreshold: { value: this.settings.normalThreshold },
      },
    });

    // Direct fullscreen triangle (no wrapper Scene so tools inspecting renderer.render stay on the main scene)
    const tri = new THREE.BufferGeometry();
    tri.setAttribute('position', new THREE.Float32BufferAttribute([-1, -1, 0, 3, -1, 0, -1, 3, 0], 3));
    tri.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 2, 0, 0, 2], 2));
    this.quad = new THREE.Mesh(tri, this.material);
    this.quad.frustumCulled = false;
    this.quadCamera = new THREE.OrthographicCamera();

    this.size = new THREE.Vector2(1, 1);
    this._clearColor = new THREE.Color();
    this.setPalette(this.settings.palette);
    this.setSize(renderer.domElement.width || 1, renderer.domElement.height || 1);
  }

  setPalette(name) {
    const pal = MOEBIUS_PALETTES[name] || MOEBIUS_PALETTES['desert-noon'];
    this.settings.palette = name in MOEBIUS_PALETTES ? name : 'desert-noon';
    const u = this.material.uniforms;
    // Pass colors in sRGB display space because the shader composites after tone mapping + sRGB conversion
    u.uInkColor.value.setStyle(pal.ink, THREE.LinearSRGBColorSpace);
    u.uShadowColor.value.setStyle(pal.shadow, THREE.LinearSRGBColorSpace);
    u.uHighlightColor.value.setStyle(pal.highlight, THREE.LinearSRGBColorSpace);
    u.uHazeColor.value.setStyle(pal.haze, THREE.LinearSRGBColorSpace);
    return pal;
  }

  setSize(width, height) {
    const dpr = this.renderer.getPixelRatio();
    const w = Math.max(1, Math.floor(width * dpr));
    const h = Math.max(1, Math.floor(height * dpr));
    this.size.set(w, h);
    this.colorTarget.setSize(w, h);
    this.normalTarget.setSize(w, h);
    this.material.uniforms.uTexel.value.set(1 / w, 1 / h);
    this.material.uniforms.uResolution.value.set(w, h);
  }

  render() {
    const r = this.renderer;
    const s = this.settings;
    if (!s.enabled) {
      r.setRenderTarget(null);
      r.render(this.scene, this.camera);
      return;
    }

    // 1. Scene color + depth pass
    r.setRenderTarget(this.colorTarget);
    r.render(this.scene, this.camera);

    // 2. View-space normal pass (clear alpha to 0 so sky produces no false normal edges)
    const prevOverride = this.scene.overrideMaterial;
    const prevBg = this.scene.background;
    r.getClearColor(this._clearColor);
    const prevAlpha = r.getClearAlpha();

    this.scene.overrideMaterial = this.normalMaterial;
    this.scene.background = null;
    r.setClearColor(0x000000, 0);
    r.setRenderTarget(this.normalTarget);
    r.clear();
    r.render(this.scene, this.camera);

    this.scene.overrideMaterial = prevOverride;
    this.scene.background = prevBg;
    r.setClearColor(this._clearColor, prevAlpha);

    // 3. Fullscreen graphic-novel composite pass
    const u = this.material.uniforms;
    u.uCameraNear.value = this.camera.near;
    u.uCameraFar.value = this.camera.far;
    u.uInkWeight.value = s.inkWeight;
    u.uWobble.value = s.wobble;
    u.uCelBands.value = s.celBands;
    u.uHatchStrength.value = s.hatchStrength;
    u.uHazeStrength.value = s.hazeStrength;
    u.uPaperGrain.value = s.paperGrain;
    u.uDepthThreshold.value = s.depthThreshold;
    u.uNormalThreshold.value = s.normalThreshold;

    r.setRenderTarget(null);
    r.render(this.quad, this.quadCamera);
  }

  dispose() {
    this.colorTarget.depthTexture.dispose();
    this.colorTarget.dispose();
    this.normalTarget.dispose();
    this.normalMaterial.dispose();
    this.material.dispose();
    this.quad.geometry.dispose();
  }
}
