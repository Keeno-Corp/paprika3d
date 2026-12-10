// crosshatch-pass.js: procedural pen-and-ink crosshatching, copperplate engraving and graphite
// sketch post-process for any three.js WebGLRenderer.
//
// Built on spite/sketch (commit eaf9b4a, 2026-08-02, MIT, LICENSE), combining techniques from
// post-cross-hatch-i/ii/iii, post-lines-i, shaders/sobel.js, shaders/aastep.js and shaders/blend-darken.js.
// Ported into a self-contained three.js pass with no external paper/noise PNGs and direct full-screen
// triangle draws (no wrapper Scene), using hardware depth + normal Sobel contours, 4-level directional
// tonal hatching and procedural warm sketchbook paper grain.
//
// Usage:
//   const sketch = new CrosshatchPass(renderer, scene, camera, { mode: 'pen-ink' });
//   sketch.setSize(innerWidth, innerHeight);
//   // each frame:
//   sketch.render();
import * as THREE from 'three';

const VERTEX = 'varying vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }';

const FRAGMENT = /* glsl */ `
uniform sampler2D tColor;
uniform sampler2D tNormal;
uniform sampler2D tDepth;
uniform vec2 uResolution;
uniform float uCameraNear;
uniform float uCameraFar;
uniform int uMode;           // 0 = pen-ink, 1 = engraving, 2 = graphite
uniform vec3 uInkColor;
uniform vec3 uPaperColor;
uniform float uSpacing;      // pixel spacing between hatch strokes
uniform float uLineWidth;    // stroke thickness in pixels
uniform float uContourWidth; // Sobel edge sample radius in pixels
uniform float uContourStrength;
uniform float uWobble;       // hand-drawn coordinate displacement in pixels
uniform float uGrain;        // paper tooth grain strength
uniform float uColorWash;    // optional subtle watercolour tint wash (0..1)
uniform float uContrast;
varying vec2 vUv;

float hash(vec2 p) {
  p = fract(p * vec2(127.1, 311.7));
  p += dot(p, p + 34.53);
  return fract(p.x * p.y);
}

float vnoise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x),
    mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x),
    u.y
  );
}

float fbm(vec2 p) {
  float v = 0.0;
  float a = 0.5;
  for (int i = 0; i < 3; i++) {
    v += a * vnoise(p);
    p *= 2.03;
    a *= 0.5;
  }
  return v;
}

float linearDepth(vec2 uv) {
  float d = texture2D(tDepth, uv).r;
  float z = d * 2.0 - 1.0;
  return (2.0 * uCameraNear * uCameraFar) / max(1e-4, uCameraFar + uCameraNear - z * (uCameraFar - uCameraNear));
}

// 3x3 Sobel on view-space normals (adapted from spite/sketch shaders/sobel.js)
float sobelNormal(vec2 uv, vec2 px) {
  vec3 tl = texture2D(tNormal, uv + vec2(-px.x,  px.y)).rgb;
  vec3 tc = texture2D(tNormal, uv + vec2(  0.0,  px.y)).rgb;
  vec3 tr = texture2D(tNormal, uv + vec2( px.x,  px.y)).rgb;
  vec3 ml = texture2D(tNormal, uv + vec2(-px.x,   0.0)).rgb;
  vec3 mr = texture2D(tNormal, uv + vec2( px.x,   0.0)).rgb;
  vec3 bl = texture2D(tNormal, uv + vec2(-px.x, -px.y)).rgb;
  vec3 bc = texture2D(tNormal, uv + vec2(  0.0, -px.y)).rgb;
  vec3 br = texture2D(tNormal, uv + vec2( px.x, -px.y)).rgb;
  vec3 gx = (tr + 2.0 * mr + br) - (tl + 2.0 * ml + bl);
  vec3 gy = (tl + 2.0 * tc + tr) - (bl + 2.0 * bc + br);
  return length(sqrt(gx * gx + gy * gy));
}

// 3x3 relative Sobel on linearized depth for crisp outer silhouettes at any distance
float sobelDepth(vec2 uv, vec2 px) {
  float c  = linearDepth(uv);
  float tl = linearDepth(uv + vec2(-px.x,  px.y));
  float tc = linearDepth(uv + vec2(  0.0,  px.y));
  float tr = linearDepth(uv + vec2( px.x,  px.y));
  float ml = linearDepth(uv + vec2(-px.x,   0.0));
  float mr = linearDepth(uv + vec2( px.x,   0.0));
  float bl = linearDepth(uv + vec2(-px.x, -px.y));
  float bc = linearDepth(uv + vec2(  0.0, -px.y));
  float br = linearDepth(uv + vec2( px.x, -px.y));
  float gx = (tr + 2.0 * mr + br) - (tl + 2.0 * ml + bl);
  float gy = (tl + 2.0 * tc + tr) - (bl + 2.0 * bc + br);
  return sqrt(gx * gx + gy * gy) / max(c, 0.45);
}

// Anti-aliased procedural stroke line (returns 1.0 on ink line, 0.0 on paper)
float strokeWave(float coord, float spacing, float width, float softness) {
  float m = abs(mod(coord, spacing) - spacing * 0.5);
  float halfW = max(0.25, width * 0.5);
  float aa = max(softness, fwidth(coord) * 0.85);
  return 1.0 - smoothstep(halfW - aa, halfW + aa, m);
}

// Darken blend from spite/sketch shaders/blend-darken.js
vec3 blendDarken(vec3 base, vec3 blend, float opacity) {
  vec3 dark = min(base, blend);
  return mix(base, dark, clamp(opacity, 0.0, 1.0));
}

void main() {
  vec2 px = vUv * uResolution;
  vec2 texel = 1.0 / uResolution;

  // Hand-drawn low-frequency pen wobble
  vec2 wobVec = (vec2(fbm(px * 0.017), fbm(px * 0.017 + 23.7)) - 0.5) * 2.0 * uWobble;
  vec2 sampleUv = clamp(vUv + wobVec * texel, texel, 1.0 - texel);

  // Tone-mapped sRGB scene luminance
  gl_FragColor = vec4(texture2D(tColor, sampleUv).rgb, 1.0);
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
  vec3 col = clamp(gl_FragColor.rgb, 0.0, 1.0);

  float rawDepth = texture2D(tDepth, sampleUv).r;
  float isSky = step(0.9994, rawDepth);

  float lum = dot(col, vec3(0.299, 0.587, 0.114));
  lum = clamp((lum - 0.5) * uContrast + 0.5, 0.0, 1.0);

  // Depth + normal Sobel ink contours
  vec2 edgeStep = texel * uContourWidth;
  float nEdge = sobelNormal(sampleUv, edgeStep);
  float dEdge = sobelDepth(sampleUv, edgeStep);
  float contour = max(
    smoothstep(0.32, 0.72, nEdge),
    smoothstep(0.085, 0.24, dEdge)
  );
  // Subtle pen pressure variation along contours
  float pressure = 0.82 + 0.34 * vnoise(px * 0.06);
  contour = clamp(contour * uContourStrength * pressure, 0.0, 1.0);

  // Procedural multi-scale sketchbook paper tooth & subtle horizontal rag fibre
  float fineTooth = vnoise(px * 0.42);
  float midTooth = vnoise(px * 0.11 + 5.1);
  float broadWash = vnoise(px * 0.014 + 13.4);
  float fibre = vnoise(vec2(px.x * 0.04, px.y * 0.36));
  float tooth = fineTooth * 0.48 + midTooth * 0.32 + broadWash * 0.20;
  float relief = (vnoise(px * 0.42 - 0.7) - vnoise(px * 0.42 + 0.7)) * uGrain * 0.28;
  vec3 paper = uPaperColor * (1.0 + (tooth - 0.5) * uGrain * 0.35 + (fibre - 0.5) * uGrain * 0.12 + relief);

  // Optional subtle watercolour wash tinted from scene colours on architecture/trees
  if (uColorWash > 0.001) {
    vec3 washTint = mix(vec3(1.0), mix(vec3(lum), col, 0.75), (1.0 - isSky * 0.65) * uColorWash);
    paper *= washTint;
  }

  // Hatch coordinates warped gently by hand stroke noise
  vec2 hp = px + wobVec * 1.45;
  float strokeVar = 0.78 + 0.42 * vnoise(px * 0.045 + 7.3);
  float sp = max(3.0, uSpacing);
  float hatch = 0.0;

  // Keep bright sky clean paper, allowing only delicate upper-sky engraving/sketch lines if dark
  float effLum = mix(lum, min(1.0, lum + 0.28), isSky);

  if (uMode == 1) {
    // ENGRAVING: burin lines whose thickness swells continuously with darkness + counter-cut crosshatch
    float d1 = clamp((0.86 - effLum) / 0.86, 0.0, 1.0);
    float bend = sin(hp.y * 0.015) * 4.0;
    float w1 = sp * (0.14 + 0.58 * d1) * strokeVar;
    float s1 = strokeWave(hp.x + hp.y * 0.35 + bend, sp, w1, 0.45) * smoothstep(0.86, 0.76, effLum);

    float d2 = clamp((0.52 - effLum) / 0.52, 0.0, 1.0);
    float w2 = sp * (0.12 + 0.46 * d2);
    float s2 = strokeWave(hp.x * 0.45 - hp.y, sp * 1.12, w2, 0.45) * smoothstep(0.54, 0.42, effLum);

    float s3 = strokeWave(hp.x + hp.y * 0.35 + bend + sp * 0.5, sp, w1 * 0.75, 0.45) * smoothstep(0.28, 0.16, effLum);
    hatch = max(max(s1, s2), s3);
  } else if (uMode == 2) {
    // GRAPHITE: soft pencil hatching that breaks cleanly across the paper tooth
    float w = uLineWidth * strokeVar;
    float toothMask = smoothstep(0.24, 0.78, fineTooth * 0.65 + midTooth * 0.35 + (1.0 - effLum) * 0.45);
    float l1 = strokeWave(hp.x + hp.y * 0.85, sp * 1.05, w * 1.35, 1.15) * smoothstep(0.84, 0.66, effLum);
    float l2 = strokeWave(hp.x * 0.85 - hp.y, sp * 1.1, w * 1.25, 1.15) * smoothstep(0.62, 0.44, effLum);
    float l3 = strokeWave(hp.y, sp * 0.95, w * 1.2, 1.1) * smoothstep(0.42, 0.24, effLum);
    float l4 = strokeWave((hp.x + hp.y) * 1.7, sp, w * 1.1, 1.1) * smoothstep(0.22, 0.08, effLum);
    float shadeTone = smoothstep(0.75, 0.12, effLum) * 0.32 * toothMask;
    hatch = clamp(max(max(l1, l2), max(l3, l4)) * (0.62 + 0.38 * toothMask) + shadeTone, 0.0, 1.0);
    contour *= (0.72 + 0.28 * toothMask);
  } else {
    // PEN-INK (default): 4-level directional tonal crosshatching after spite/sketch post-cross-hatch-i
    float w = uLineWidth * strokeVar;
    // Level 1: primary +45 deg diagonal hatch
    float l1 = strokeWave(hp.x + hp.y, sp, w, 0.55) * smoothstep(0.80, 0.68, effLum);
    // Level 2: counter-diagonal -45 deg crosshatch
    float l2 = strokeWave(hp.x - hp.y, sp, w * 0.95, 0.55) * smoothstep(0.58, 0.46, effLum);
    // Level 3: horizontal mid-shadow hatch
    float l3 = strokeWave(hp.y, sp * 0.92, w * 0.9, 0.55) * smoothstep(0.38, 0.26, effLum);
    // Level 4: dense 2x diagonal crosshatch in deep shadow crevices
    float l4a = strokeWave(hp.x + hp.y + sp * 0.5, sp, w * 0.95, 0.55);
    float l4b = strokeWave(hp.x - hp.y + sp * 0.5, sp, w * 0.95, 0.55);
    float l4 = max(l4a, l4b) * smoothstep(0.21, 0.10, effLum);
    hatch = max(max(l1, l2), max(l3, l4));
  }

  // Deepest occluded crevices fill gently toward ink
  float coreShadow = smoothstep(0.08, 0.015, effLum) * 0.85;
  float inkAmount = clamp(max(max(hatch * 0.88, coreShadow), contour), 0.0, 1.0);

  vec3 outCol = blendDarken(paper, uInkColor, inkAmount);

  // Subtle warm sketchbook page edge vignette
  vec2 vig = (vUv - 0.5) * vec2(1.15, 0.9);
  outCol *= 1.0 - 0.12 * pow(clamp(dot(vig, vig) * 2.2, 0.0, 1.0), 1.8);

  gl_FragColor = vec4(clamp(outCol, 0.0, 1.0), 1.0);
}
`;

export const CROSSHATCH_MODES = {
  'pen-ink': {
    inkColor: '#1d1815',
    paperColor: '#f6efe0',
    spacing: 7.5,
    lineWidth: 1.45,
    contourWidth: 1.35,
    contourStrength: 0.96,
    wobble: 1.35,
    grain: 0.22,
    colorWash: 0.14,
    contrast: 1.12,
  },
  engraving: {
    inkColor: '#11161f',
    paperColor: '#ece7da',
    spacing: 6.2,
    lineWidth: 1.25,
    contourWidth: 1.15,
    contourStrength: 1.0,
    wobble: 0.45,
    grain: 0.16,
    colorWash: 0.0,
    contrast: 1.22,
  },
  graphite: {
    inkColor: '#303338',
    paperColor: '#f4f0e6',
    spacing: 8.0,
    lineWidth: 1.85,
    contourWidth: 1.65,
    contourStrength: 0.86,
    wobble: 1.85,
    grain: 0.36,
    colorWash: 0.06,
    contrast: 1.08,
  },
};

export const CROSSHATCH_MODE_NAMES = Object.keys(CROSSHATCH_MODES);

export const CROSSHATCH_DEFAULTS = {
  enabled: true,
  mode: 'pen-ink',
  ...CROSSHATCH_MODES['pen-ink'],
};

function modeIndex(mode) {
  if (mode === 'engraving') return 1;
  if (mode === 'graphite') return 2;
  return 0;
}

export class CrosshatchPass {
  constructor(renderer, scene, camera, opts = {}) {
    this.renderer = renderer;
    this.scene = scene;
    this.camera = camera;
    this.settings = { ...CROSSHATCH_DEFAULTS };
    this._appliedMode = null;

    if (opts.mode && CROSSHATCH_MODES[opts.mode]) {
      this.setMode(opts.mode);
    } else {
      this.setMode(this.settings.mode);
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
    this.normalMat = new THREE.MeshNormalMaterial({ side: THREE.DoubleSide });
    this._normalClearColor = new THREE.Color(0.5, 0.5, 1.0);
    this._savedClearColor = new THREE.Color();

    this.material = new THREE.ShaderMaterial({
      vertexShader: VERTEX,
      fragmentShader: FRAGMENT,
      depthTest: false,
      depthWrite: false,
      uniforms: {
        tColor: { value: this.colorRT.texture },
        tNormal: { value: this.normalRT.texture },
        tDepth: { value: this.colorRT.depthTexture },
        uResolution: { value: new THREE.Vector2(w, h) },
        uCameraNear: { value: camera.near },
        uCameraFar: { value: camera.far },
        uMode: { value: modeIndex(this.settings.mode) },
        uInkColor: { value: new THREE.Color() },
        uPaperColor: { value: new THREE.Color() },
        uSpacing: { value: this.settings.spacing },
        uLineWidth: { value: this.settings.lineWidth },
        uContourWidth: { value: this.settings.contourWidth },
        uContourStrength: { value: this.settings.contourStrength },
        uWobble: { value: this.settings.wobble },
        uGrain: { value: this.settings.grain },
        uColorWash: { value: this.settings.colorWash },
        uContrast: { value: this.settings.contrast },
      },
    });

    // Full-screen triangle drawn directly without a wrapper Scene
    const tri = new THREE.BufferGeometry();
    tri.setAttribute('position', new THREE.Float32BufferAttribute([-1, -1, 0, 3, -1, 0, -1, 3, 0], 3));
    tri.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 2, 0, 0, 2], 2));
    this.quad = new THREE.Mesh(tri, this.material);
    this.quad.frustumCulled = false;
    this.quadCamera = new THREE.OrthographicCamera();
  }

  setMode(name) {
    const preset = CROSSHATCH_MODES[name];
    if (!preset) return;
    this.settings.mode = name;
    Object.assign(this.settings, preset);
    this._appliedMode = name;
  }

  cycleMode() {
    const idx = CROSSHATCH_MODE_NAMES.indexOf(this.settings.mode);
    const next = CROSSHATCH_MODE_NAMES[(idx + 1) % CROSSHATCH_MODE_NAMES.length];
    this.setMode(next);
    return next;
  }

  setSize(width, height) {
    const dpr = this.renderer.getPixelRatio();
    const w = Math.max(1, Math.round(width * dpr));
    const h = Math.max(1, Math.round(height * dpr));
    this.colorRT.setSize(w, h);
    this.normalRT.setSize(w, h);
    this.material.uniforms.uResolution.value.set(w, h);
  }

  render() {
    const s = this.settings;
    const r = this.renderer;
    if (s.mode !== this._appliedMode && CROSSHATCH_MODES[s.mode]) {
      this.setMode(s.mode);
    }
    if (!s.enabled) {
      r.setRenderTarget(null);
      r.render(this.scene, this.camera);
      return;
    }

    // 1. Scene colour + hardware depth
    r.setRenderTarget(this.colorRT);
    r.render(this.scene, this.camera);

    // 2. View-space normals (hide sky background so sky has uniform flat normals)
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

    // 3. Crosshatch + Sobel ink contour + paper composite
    const u = this.material.uniforms;
    u.tColor.value = this.colorRT.texture;
    u.tNormal.value = this.normalRT.texture;
    u.tDepth.value = this.colorRT.depthTexture;
    u.uCameraNear.value = this.camera.near;
    u.uCameraFar.value = this.camera.far;
    u.uMode.value = modeIndex(s.mode);
    u.uInkColor.value.setStyle(s.inkColor, THREE.LinearSRGBColorSpace);
    u.uPaperColor.value.setStyle(s.paperColor, THREE.LinearSRGBColorSpace);
    u.uSpacing.value = s.spacing;
    u.uLineWidth.value = s.lineWidth;
    u.uContourWidth.value = s.contourWidth;
    u.uContourStrength.value = s.contourStrength;
    u.uWobble.value = s.wobble;
    u.uGrain.value = s.grain;
    u.uColorWash.value = s.colorWash;
    u.uContrast.value = s.contrast;

    r.setRenderTarget(null);
    r.render(this.quad, this.quadCamera);
  }

  dispose() {
    this.colorRT.depthTexture.dispose();
    this.colorRT.dispose();
    this.normalRT.dispose();
    this.normalMat.dispose();
    this.material.dispose();
    this.quad.geometry.dispose();
  }
}
