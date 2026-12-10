// comic-pass.js: Spider-Verse / comic-book halftone, cel posterization, variable-weight ink outlines,
// radial RGB print misregistration, GlossyInkMaterial and stepped on-twos animation for three.js WebGLRenderer.
//
// Built on VelkinaStudio/inkwell (commit 8986176, 2026-06-03, MIT, LICENSE), combining its ComicEffect,
// HalftoneEffect, PosterizeEffect, InkOutlineEffect, MisregisterEffect, GlossyInkMaterial and onTwos helpers
// plus classic rotated CMYK screen angles (Three.js HalftonePass, MIT). Ported into a standalone plain three.js
// pass with direct full-screen triangle draws (no wrapper Scene, no postprocessing dependency) and upgraded
// InkOutline detection with a view-space normal buffer alongside linearized hardware depth.
//
// Usage:
//   const comic = new ComicPass(renderer, scene, camera, { preset: 'spiderverse' });
//   comic.setSize(innerWidth, innerHeight);
//   // each frame:
//   comic.render();
import * as THREE from 'three';

const VERTEX = 'varying vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }';

const COMIC_FRAGMENT = /* glsl */ `
uniform sampler2D tColor;
uniform sampler2D tNormal;
uniform sampler2D tDepth;
uniform vec2 uResolution;
uniform float uCameraNear;
uniform float uCameraFar;
uniform int uMode;            // 0 = spiderverse, 1 = manga-bw, 2 = pop-art
uniform float uLevels;        // cel posterization bands
uniform float uSaturation;
uniform float uDotScale;      // halftone cell scale
uniform float uDotStrength;   // halftone blend weight
uniform float uOutlineWidth;  // base ink outline sampling width in pixels
uniform float uOutlineThreshold;
uniform float uJitter;        // hand-inked outline boil in pixels
uniform float uRimStrength;   // crisp comic rim highlight pop
uniform vec3 uInkColor;
uniform vec3 uPaperColor;
uniform float uExposure;
varying vec2 vUv;

vec3 acesToneMap(vec3 x) {
  const float a = 2.51;
  const float b = 0.03;
  const float c = 2.43;
  const float d = 0.59;
  const float e = 0.14;
  return clamp((x * (a * x + b)) / (x * (c * x + d) + e), 0.0, 1.0);
}

float hash(vec2 p) {
  return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);
}

vec2 rot2(vec2 p, float a) {
  float c = cos(a), s = sin(a);
  return mat2(c, -s, s, c) * p;
}

// Area-correct Ben-Day / CMYK halftone dot (from VelkinaStudio/inkwell HalftoneEffect.js)
float dotChannel(vec2 fragPx, float cell, float angle, float coverage) {
  vec2 p = rot2(fragPx, angle) / cell;
  vec2 cellCenter = floor(p) + 0.5;
  vec2 nearest = rot2(cellCenter * cell, -angle);
  float d = distance(fragPx, nearest);
  float r = sqrt(clamp(coverage, 0.0, 1.0)) * (cell * 0.52);
  float aa = fwidth(d) + 1e-4;
  return 1.0 - smoothstep(r - aa, r + aa, d);
}

float linearDepth(vec2 uv) {
  float d = texture2D(tDepth, uv).r;
  float z = d * 2.0 - 1.0;
  return (2.0 * uCameraNear * uCameraFar) / max(1e-4, uCameraFar + uCameraNear - z * (uCameraFar - uCameraNear));
}

float sobelDepth(vec2 uv, vec2 o) {
  float c  = linearDepth(uv);
  float tl = linearDepth(uv + vec2(-o.x,  o.y));
  float t  = linearDepth(uv + vec2( 0.0,  o.y));
  float tr = linearDepth(uv + vec2( o.x,  o.y));
  float l  = linearDepth(uv + vec2(-o.x,  0.0));
  float r  = linearDepth(uv + vec2( o.x,  0.0));
  float bl = linearDepth(uv + vec2(-o.x, -o.y));
  float b  = linearDepth(uv + vec2( 0.0, -o.y));
  float br = linearDepth(uv + vec2( o.x, -o.y));
  float gx = (tl + 2.0 * l + bl) - (tr + 2.0 * r + br);
  float gy = (tl + 2.0 * t + tr) - (bl + 2.0 * b + br);
  return length(vec2(gx, gy)) / max(c, 0.35);
}

float sobelNormal(vec2 uv, vec2 o) {
  vec3 tl = texture2D(tNormal, uv + vec2(-o.x,  o.y)).rgb;
  vec3 t  = texture2D(tNormal, uv + vec2( 0.0,  o.y)).rgb;
  vec3 tr = texture2D(tNormal, uv + vec2( o.x,  o.y)).rgb;
  vec3 l  = texture2D(tNormal, uv + vec2(-o.x,  0.0)).rgb;
  vec3 r  = texture2D(tNormal, uv + vec2( o.x,  0.0)).rgb;
  vec3 bl = texture2D(tNormal, uv + vec2(-o.x, -o.y)).rgb;
  vec3 b  = texture2D(tNormal, uv + vec2( 0.0, -o.y)).rgb;
  vec3 br = texture2D(tNormal, uv + vec2( o.x, -o.y)).rgb;
  vec3 gx = (tl + 2.0 * l + bl) - (tr + 2.0 * r + br);
  vec3 gy = (tl + 2.0 * t + tr) - (bl + 2.0 * b + br);
  return length(sqrt(gx * gx + gy * gy));
}

void main() {
  vec2 fragPx = vUv * uResolution;
  vec2 texel = 1.0 / uResolution;

  vec3 rawLin = max(texture2D(tColor, vUv).rgb, 0.0) * uExposure;
  vec3 src = pow(acesToneMap(rawLin), vec3(1.0 / 2.2));

  float rawDepth = texture2D(tDepth, vUv).r;
  float isSky = step(0.9994, rawDepth);

  // Boost comic vibrancy before cel banding
  float rawLum = dot(src, vec3(0.299, 0.587, 0.114));
  vec3 vivid = clamp(mix(vec3(rawLum), src, uSaturation), 0.0, 1.0);

  // Stepped cel colour posterization (from PosterizeEffect / ComicEffect)
  float lv = max(2.0, uLevels);
  vec3 toon = floor(vivid * lv + 0.5) / lv;
  float lum = dot(toon, vec3(0.299, 0.587, 0.114));

  // Crisp bright comic rim highlight from view-space normal grazing angle
  vec3 nRaw = texture2D(tNormal, vUv).rgb * 2.0 - 1.0;
  vec3 viewN = length(nRaw) > 1e-4 ? normalize(nRaw) : vec3(0.0, 0.0, 1.0);
  float rimAngle = pow(clamp(1.0 - abs(viewN.z), 0.0, 1.0), 2.4);
  float rimDir = smoothstep(0.05, 0.65, dot(viewN.xy, normalize(vec2(0.45, 0.85))));
  float rimMask = step(0.42, rimAngle * rimDir) * (1.0 - isSky) * uRimStrength;

  float cell = max(2.5, uDotScale * 3.2);
  vec3 result;

  if (uMode == 1) {
    // MANGA B&W: high-contrast solid ink shadow pools + 45-degree Ben-Day screentone dots on white paper
    float toneLum = clamp((rawLum - 0.5) * 1.32 + 0.52, 0.0, 1.0);
    float screenCov = clamp((0.82 - toneLum) / 0.72, 0.0, 1.0);
    float dots = dotChannel(fragPx, cell, 0.7854, screenCov * 0.88);
    float solidBlack = step(toneLum, 0.18) * (1.0 - isSky);
    float solidWhite = step(0.84, toneLum);
    float inkMask = clamp(max(dots * (1.0 - solidWhite), solidBlack), 0.0, 1.0);
    // Clean white rim highlight carves hero silhouette against dark ink
    inkMask *= (1.0 - rimMask * 0.9);
    result = mix(uPaperColor, uInkColor, inkMask);
  } else if (uMode == 2) {
    // POP-ART: bold 4-plate subtractive CMYK halftone dots (C 15, M 75, Y 0, K 45 deg)
    float k = 1.0 - max(max(toon.r, toon.g), toon.b);
    float invK = max(1e-4, 1.0 - k);
    vec3 cmy = clamp((1.0 - toon - k) / invK, 0.0, 1.0);
    float dc = dotChannel(fragPx, cell, 0.2618, cmy.r);
    float dm = dotChannel(fragPx, cell, 1.3090, cmy.g);
    float dy = dotChannel(fragPx, cell, 0.0,    cmy.b);
    float dk = dotChannel(fragPx, cell, 0.7854, k * 0.92);
    vec3 col = uPaperColor;
    col -= vec3(1.0, 0.0, 0.0) * dc * 0.90;
    col -= vec3(0.0, 1.0, 0.0) * dm * 0.90;
    col -= vec3(0.0, 0.0, 1.0) * dy * 0.90;
    col -= vec3(1.0) * dk * 0.94;
    vec3 printed = clamp(col, 0.0, 1.0);
    result = mix(toon, printed, uDotStrength);
    result = mix(result, vec3(1.0, 0.98, 0.88), rimMask * 0.72);
  } else {
    // SPIDER-VERSE: electric cel colours + shadow-weighted rotated CMYK Ben-Day dots + crisp rim highlights
    float k = 1.0 - max(max(toon.r, toon.g), toon.b);
    float invK = max(1e-4, 1.0 - k);
    vec3 cmy = clamp((1.0 - toon - k) / invK, 0.0, 1.0);

    // Subtractive CMYK print plate dots
    float dc = dotChannel(fragPx, cell, 0.2618, cmy.r * 0.95);
    float dm = dotChannel(fragPx, cell, 1.3090, cmy.g * 0.95);
    float dy = dotChannel(fragPx, cell, 0.0,    cmy.b * 0.95);
    float dk = dotChannel(fragPx, cell, 0.7854, k * 0.96);
    vec3 printed = vec3(1.0);
    printed -= vec3(1.0, 0.0, 0.0) * dc * 0.88;
    printed -= vec3(0.0, 1.0, 0.0) * dm * 0.88;
    printed -= vec3(0.0, 0.0, 1.0) * dy * 0.88;
    printed -= vec3(1.0) * dk * 0.92;
    printed = clamp(printed, 0.0, 1.0);

    // Concentrate halftone dots in shadows & midtones while keeping lit cel areas electric
    float shadowWeight = smoothstep(0.86, 0.20, rawLum);
    float dotMix = uDotStrength * (0.34 + 0.66 * shadowWeight);
    result = mix(toon, printed, dotMix);

    // Crisp bright Ben-Day highlight dots in specular hotspots
    float hiCov = smoothstep(0.82, 0.98, rawLum) * (1.0 - isSky);
    float hiDot = dotChannel(fragPx, cell * 1.15, 0.52, hiCov * 0.85);
    result = mix(result, vec3(1.0, 0.97, 0.86), hiDot * 0.55);

    // Crisp comic cyan-white rim pop on hero & foreground edges
    result = mix(result, vec3(0.75, 0.98, 1.0), rimMask * 0.68);
  }

  // Variable-weight hand-inked Sobel outlines (depth silhouettes + normal creases)
  vec2 jitterOff = (vec2(hash(floor(fragPx * 0.5)), hash(floor(fragPx * 0.5) + 17.3)) - 0.5) * uJitter * texel;
  vec2 edgeUv = clamp(vUv + jitterOff, texel * 2.0, 1.0 - texel * 2.0);
  // Shadow-side lines thicken like a comic inker's brush pen
  float weightBoost = 1.0 + 0.45 * (1.0 - lum);
  vec2 oSil = texel * uOutlineWidth * weightBoost;
  vec2 oCrease = texel * max(0.75, uOutlineWidth * 0.82);

  float dEdge = sobelDepth(edgeUv, oSil);
  float nEdge = sobelNormal(edgeUv, oCrease);
  float edge = max(dEdge * 1.65, nEdge * 0.42);
  float ink = smoothstep(uOutlineThreshold, uOutlineThreshold + 0.12, edge);

  result = mix(result, uInkColor, ink);
  gl_FragColor = vec4(clamp(result, 0.0, 1.0), 1.0);
}
`;

// Radial RGB print misregistration (from VelkinaStudio/inkwell MisregisterEffect.js)
const MISREGISTER_FRAGMENT = /* glsl */ `
uniform sampler2D tComic;
uniform vec2 uResolution;
uniform float uStrength;
uniform vec2 uFocus;
uniform float uFalloff;
varying vec2 vUv;

void main() {
  vec2 dir = vUv - uFocus;
  float dist = length(dir);
  float amt = pow(clamp(dist * 2.0, 0.0, 1.0), uFalloff) * uStrength;
  vec2 off = (dist > 1e-5 ? normalize(dir) : vec2(0.0)) * amt / uResolution;

  float r = texture2D(tComic, clamp(vUv + off, vec2(0.0005), vec2(0.9995))).r;
  float g = texture2D(tComic, vUv).g;
  float b = texture2D(tComic, clamp(vUv - off, vec2(0.0005), vec2(0.9995))).b;

  // Subtle print frame edge darkening
  vec2 vig = (vUv - 0.5) * vec2(1.1, 0.9);
  vec3 col = vec3(r, g, b) * (1.0 - 0.10 * pow(clamp(dot(vig, vig) * 2.2, 0.0, 1.0), 2.0));
  gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
}
`;

// --- Stepped "on-twos" animation helpers (from VelkinaStudio/inkwell src/core/onTwos.js) ---
export function steppedTime(t, fps = 12) {
  return Math.floor(t * fps) / fps;
}

export function steppedFrame(t, fps = 12) {
  return Math.floor(t * fps);
}

export function steppedJitter(t, fps = 12, seed = 0) {
  const frame = Math.floor(t * fps);
  const h = Math.sin((frame + seed) * 12.9898) * 43758.5453;
  const wobble = (h - Math.floor(h)) * 2 - 1;
  return { t: frame / fps, frame, wobble };
}

// --- GlossyInkMaterial (from VelkinaStudio/inkwell src/materials/GlossyInkMaterial.js) ---
export function createGlossyInkMaterial(options = {}) {
  const {
    color = '#ff4252',
    shade,
    rim = '#7ff4ff',
    bands = 3,
    rimPower = 2.4,
    gloss = 0.65,
    lightDir = [0.55, 0.85, 0.5],
  } = options;

  const base = new THREE.Color(color);
  const shadeCol = shade ? new THREE.Color(shade) : base.clone().multiplyScalar(0.45);
  const ld = new THREE.Vector3(...lightDir).normalize();

  return new THREE.ShaderMaterial({
    uniforms: {
      uBase: { value: base },
      uShade: { value: shadeCol },
      uRim: { value: new THREE.Color(rim) },
      uBands: { value: bands },
      uRimPower: { value: rimPower },
      uGloss: { value: gloss },
      uLightDir: { value: ld },
    },
    vertexShader: /* glsl */ `
      varying vec3 vNormal;
      varying vec3 vViewDir;
      void main() {
        vec4 mv = modelViewMatrix * vec4(position, 1.0);
        vNormal = normalize(normalMatrix * normal);
        vViewDir = normalize(-mv.xyz);
        gl_Position = projectionMatrix * mv;
      }
    `,
    fragmentShader: /* glsl */ `
      uniform vec3 uBase;
      uniform vec3 uShade;
      uniform vec3 uRim;
      uniform float uBands;
      uniform float uRimPower;
      uniform float uGloss;
      uniform vec3 uLightDir;
      varying vec3 vNormal;
      varying vec3 vViewDir;
      void main() {
        vec3 N = normalize(vNormal);
        vec3 L = normalize(uLightDir);
        vec3 V = normalize(vViewDir);
        float ndl = max(dot(N, L), 0.0);
        float band = floor(ndl * uBands) / max(uBands - 1.0, 1.0);
        vec3 col = mix(uShade, uBase, clamp(band, 0.0, 1.0));
        vec3 H = normalize(L + V);
        float spec = step(0.86, pow(max(dot(N, H), 0.0), 32.0)) * uGloss;
        col += vec3(spec);
        float fres = pow(clamp(1.0 - max(dot(N, V), 0.0), 0.0, 1.0), uRimPower);
        col = mix(col, uRim, smoothstep(0.35, 0.68, fres) * 0.72);
        gl_FragColor = vec4(col, 1.0);
      }
    `,
  });
}

export const COMIC_PRESETS = {
  spiderverse: {
    mode: 0,
    levels: 5,
    saturation: 1.24,
    dotScale: 1.65,
    dotStrength: 0.76,
    outlineWidth: 1.45,
    outlineThreshold: 0.22,
    jitter: 0.55,
    rimStrength: 1.0,
    misregister: 2.6,
    misregisterFalloff: 1.45,
    inkColor: '#0c0a12',
    paperColor: '#fbf7ee',
    onTwos: true,
  },
  'manga-bw': {
    mode: 1,
    levels: 3,
    saturation: 1.0,
    dotScale: 1.45,
    dotStrength: 1.0,
    outlineWidth: 1.6,
    outlineThreshold: 0.20,
    jitter: 0.45,
    rimStrength: 0.9,
    misregister: 0.0,
    misregisterFalloff: 1.5,
    inkColor: '#0c0c0e',
    paperColor: '#faf7f0',
    onTwos: true,
  },
  'pop-art': {
    mode: 2,
    levels: 4,
    saturation: 1.42,
    dotScale: 2.15,
    dotStrength: 0.88,
    outlineWidth: 1.9,
    outlineThreshold: 0.21,
    jitter: 0.35,
    rimStrength: 0.65,
    misregister: 1.35,
    misregisterFalloff: 1.35,
    inkColor: '#0b090c',
    paperColor: '#fdf8eb',
    onTwos: false,
  },
};

export const COMIC_PRESET_NAMES = Object.keys(COMIC_PRESETS);

export const COMIC_DEFAULTS = {
  enabled: true,
  preset: 'spiderverse',
  ...COMIC_PRESETS.spiderverse,
};

export class ComicPass {
  constructor(renderer, scene, camera, opts = {}) {
    this.renderer = renderer;
    this.scene = scene;
    this.camera = camera;
    this.settings = { ...COMIC_DEFAULTS };
    this._appliedPreset = null;

    if (opts.preset && COMIC_PRESETS[opts.preset]) {
      this.setPreset(opts.preset);
    } else {
      this.setPreset(this.settings.preset);
    }
    Object.assign(this.settings, opts);

    const sz = renderer.getDrawingBufferSize(new THREE.Vector2());
    const w = Math.max(1, sz.x), h = Math.max(1, sz.y);

    this.colorRT = new THREE.WebGLRenderTarget(w, h, {
      type: THREE.HalfFloatType,
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
    });
    this.colorRT.depthTexture = new THREE.DepthTexture(w, h);

    this.normalRT = new THREE.WebGLRenderTarget(w, h, {
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
    });
    this.comicRT = new THREE.WebGLRenderTarget(w, h, {
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
      depthBuffer: false,
    });

    this.normalMat = new THREE.MeshNormalMaterial({ side: THREE.DoubleSide });
    this._normalClearColor = new THREE.Color(0.5, 0.5, 1.0);
    this._savedClearColor = new THREE.Color();

    this.comicMat = new THREE.ShaderMaterial({
      vertexShader: VERTEX,
      fragmentShader: COMIC_FRAGMENT,
      toneMapped: false,
      depthTest: false,
      depthWrite: false,
      uniforms: {
        tColor: { value: this.colorRT.texture },
        tNormal: { value: this.normalRT.texture },
        tDepth: { value: this.colorRT.depthTexture },
        uResolution: { value: new THREE.Vector2(w, h) },
        uCameraNear: { value: camera.near },
        uCameraFar: { value: camera.far },
        uMode: { value: this.settings.mode },
        uLevels: { value: this.settings.levels },
        uSaturation: { value: this.settings.saturation },
        uDotScale: { value: this.settings.dotScale },
        uDotStrength: { value: this.settings.dotStrength },
        uOutlineWidth: { value: this.settings.outlineWidth },
        uOutlineThreshold: { value: this.settings.outlineThreshold },
        uJitter: { value: this.settings.jitter },
        uRimStrength: { value: this.settings.rimStrength },
        uInkColor: { value: new THREE.Color() },
        uPaperColor: { value: new THREE.Color() },
        uExposure: { value: renderer.toneMappingExposure ?? 1.0 },
      },
    });

    this.misregisterMat = new THREE.ShaderMaterial({
      vertexShader: VERTEX,
      fragmentShader: MISREGISTER_FRAGMENT,
      toneMapped: false,
      depthTest: false,
      depthWrite: false,
      uniforms: {
        tComic: { value: this.comicRT.texture },
        uResolution: { value: new THREE.Vector2(w, h) },
        uStrength: { value: this.settings.misregister },
        uFocus: { value: new THREE.Vector2(0.5, 0.5) },
        uFalloff: { value: this.settings.misregisterFalloff },
      },
    });

    // Full-screen triangle drawn directly without a wrapper Scene
    const tri = new THREE.BufferGeometry();
    tri.setAttribute('position', new THREE.Float32BufferAttribute([-1, -1, 0, 3, -1, 0, -1, 3, 0], 3));
    tri.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 2, 0, 0, 2], 2));
    this.quad = new THREE.Mesh(tri, this.comicMat);
    this.quad.frustumCulled = false;
    this.quadCamera = new THREE.OrthographicCamera();
  }

  setPreset(name) {
    const preset = COMIC_PRESETS[name];
    if (!preset) return;
    this.settings.preset = name;
    Object.assign(this.settings, preset);
    this._appliedPreset = name;
  }

  cyclePreset() {
    const idx = COMIC_PRESET_NAMES.indexOf(this.settings.preset);
    const next = COMIC_PRESET_NAMES[(idx + 1) % COMIC_PRESET_NAMES.length];
    this.setPreset(next);
    return next;
  }

  setSize(width, height) {
    const dpr = this.renderer.getPixelRatio();
    const w = Math.max(1, Math.round(width * dpr));
    const h = Math.max(1, Math.round(height * dpr));
    this.colorRT.setSize(w, h);
    this.normalRT.setSize(w, h);
    this.comicRT.setSize(w, h);
    this.comicMat.uniforms.uResolution.value.set(w, h);
    this.misregisterMat.uniforms.uResolution.value.set(w, h);
  }

  render() {
    const s = this.settings;
    const r = this.renderer;
    if (s.preset !== this._appliedPreset && COMIC_PRESETS[s.preset]) {
      this.setPreset(s.preset);
    }
    if (!s.enabled) {
      r.setRenderTarget(null);
      r.render(this.scene, this.camera);
      return;
    }

    // 1. Scene colour + hardware depth
    r.setRenderTarget(this.colorRT);
    r.render(this.scene, this.camera);

    // 2. View-space normals (clear background so sky stays clean)
    const prevOverride = this.scene.overrideMaterial;
    const prevBg = this.scene.background;
    r.getClearColor(this._savedClearColor);
    const prevClearAlpha = r.getClearAlpha();

    this.scene.overrideMaterial = this.normalMat;
    this.scene.background = null;
    r.setClearColor(this._normalClearColor, 1);
    r.setRenderTarget(this.normalRT);
    r.clear();
    r.render(this.scene, this.camera);

    this.scene.overrideMaterial = prevOverride;
    this.scene.background = prevBg;
    r.setClearColor(this._savedClearColor, prevClearAlpha);

    // 3. Cel posterize + rotated CMYK/Ben-Day halftone + rim highlights + Sobel ink outlines
    const u = this.comicMat.uniforms;
    u.tColor.value = this.colorRT.texture;
    u.tNormal.value = this.normalRT.texture;
    u.tDepth.value = this.colorRT.depthTexture;
    u.uCameraNear.value = this.camera.near;
    u.uCameraFar.value = this.camera.far;
    u.uMode.value = s.mode;
    u.uLevels.value = s.levels;
    u.uSaturation.value = s.saturation;
    u.uDotScale.value = s.dotScale;
    u.uDotStrength.value = s.dotStrength;
    u.uOutlineWidth.value = s.outlineWidth;
    u.uOutlineThreshold.value = s.outlineThreshold;
    u.uJitter.value = s.jitter;
    u.uRimStrength.value = s.rimStrength;
    u.uInkColor.value.setStyle(s.inkColor, THREE.LinearSRGBColorSpace);
    u.uPaperColor.value.setStyle(s.paperColor, THREE.LinearSRGBColorSpace);
    u.uExposure.value = r.toneMappingExposure ?? 1.0;

    this.quad.material = this.comicMat;
    if (s.misregister > 0.01) {
      r.setRenderTarget(this.comicRT);
      r.render(this.quad, this.quadCamera);

      // 4. Radial print-registration offset
      const m = this.misregisterMat.uniforms;
      m.tComic.value = this.comicRT.texture;
      m.uStrength.value = s.misregister;
      m.uFalloff.value = s.misregisterFalloff;
      this.quad.material = this.misregisterMat;
      r.setRenderTarget(null);
      r.render(this.quad, this.quadCamera);
    } else {
      r.setRenderTarget(null);
      r.render(this.quad, this.quadCamera);
    }
  }

  dispose() {
    this.colorRT.depthTexture.dispose();
    this.colorRT.dispose();
    this.normalRT.dispose();
    this.comicRT.dispose();
    this.normalMat.dispose();
    this.comicMat.dispose();
    this.misregisterMat.dispose();
    this.quad.geometry.dispose();
  }
}
