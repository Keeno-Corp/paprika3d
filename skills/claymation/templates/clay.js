// clay.js: stop-motion plasticine / Wallace & Gromit / Aardman claymation toolkit for three.js.
// Copyright (c) 2026 the paprika3d authors (MIT, LICENSE).
//
// Features:
//   - createClayTextures(): procedural seamless 512x512 thumbprint normal map, waxy roughness map,
//     and subtle plasticine lint/speck albedo map (deterministic, zero external assets)
//   - steppedTime(t, fps = 12) / steppedFrame(t, fps = 12): crisp stop-motion "on twos" timing
//   - applyClayMaterial(mat, opts): patches MeshStandardMaterial with soft subsurface wrap lighting,
//     warm grazing-angle plasticine waxiness, and stepped per-frame vertex sculpt-jitter
//   - ClayStudio: shared texture & uniform controller for an entire stop-motion diorama
//   - ClayTiltShiftPass: optional miniature macro tilt-shift DoF + warm studio vignette post pass
//     (direct fullscreen triangle draw via renderer.render(quad, quadCamera), no wrapper Scene)

import * as THREE from 'three';

export function steppedTime(t, fps = 12) {
  return Math.floor(t * fps) / fps;
}

export function steppedFrame(t, fps = 12) {
  return Math.floor(t * fps);
}

// Deterministic PRNG so procedural thumbprints and specks are identical across reloads
function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/**
 * Generates seamless procedural plasticine clay textures:
 *  - normalMap: whorled thumbprint ridge clusters, finger dents, spatula streaks, tiny pits
 *  - roughnessMap: matte-satin waxy variation (glossier thumbprint crests, matte recessed specks)
 *  - speckMap: subtle off-white canvas with faint dust/lint pigment flecks (multiplies cleanly with mat.color)
 */
export function createClayTextures(opts = {}) {
  const size = opts.size || 256;
  const seed = opts.seed ?? 4219;
  const repeat = opts.repeat ?? 2.2;
  const rand = mulberry32(seed);

  const height = new Float32Array(size * size);
  const idx = (x, y) => (((y % size) + size) % size) * size + (((x % size) + size) % size);

  // 1. Broad hand-pinched clay dimples & undulations (tileable periodic waves)
  const waves = [];
  for (let i = 0; i < 14; i++) {
    waves.push({
      fx: (1 + Math.floor(rand() * 4)) * (rand() > 0.5 ? 1 : -1),
      fy: (1 + Math.floor(rand() * 4)) * (rand() > 0.5 ? 1 : -1),
      ph: rand() * Math.PI * 2,
      amp: 0.04 + rand() * 0.07,
    });
  }
  const tau = Math.PI * 2 / size;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      let h = 0.5;
      for (const w of waves) {
        h += Math.sin((x * w.fx + y * w.fy) * tau + w.ph) * w.amp;
      }
      height[y * size + x] = h;
    }
  }

  // 2. Whorled thumbprint ridge stamps (signature stop-motion plasticine texture)
  const stamps = opts.thumbprints ?? 18;
  for (let s = 0; s < stamps; s++) {
    const cx = rand() * size;
    const cy = rand() * size;
    const rx = size * (0.09 + rand() * 0.11);
    const ry = rx * (0.62 + rand() * 0.25);
    const rot = rand() * Math.PI;
    const cosR = Math.cos(rot), sinR = Math.sin(rot);
    const freq = 0.85 + rand() * 0.45;
    const swirl = (rand() - 0.5) * 1.4;
    const depth = (0.12 + rand() * 0.14) * (rand() > 0.25 ? 1 : -0.7);
    const rMax = Math.ceil(Math.max(rx, ry) * 1.25);

    for (let dy = -rMax; dy <= rMax; dy++) {
      for (let dx = -rMax; dx <= rMax; dx++) {
        const lx = dx * cosR + dy * sinR;
        const ly = -dx * sinR + dy * cosR;
        const u = lx / rx, v = ly / ry;
        const d2 = u * u + v * v;
        if (d2 >= 1.0) continue;
        const env = (1 - d2) * (1 - d2);
        // Slightly off-center thumbprint whorl radius
        const wr = Math.hypot(lx * 0.85, (ly - ry * 0.18) * 1.15);
        const angle = Math.atan2(ly, lx);
        const ridges = Math.sin(wr * freq + swirl * Math.sin(angle * 2.0));
        // Gentle thumb dent + crisp concentric ridge lines
        height[idx(Math.round(cx + dx), Math.round(cy + dy))] += env * (ridges * depth - 0.08 * depth);
      }
    }
  }

  // 3. Sculpting spatula streaks & tiny air-bubble pits
  for (let i = 0; i < 48; i++) {
    const x0 = rand() * size, y0 = rand() * size;
    const ang = rand() * Math.PI * 2;
    const len = 10 + rand() * 26;
    const sign = rand() > 0.5 ? 1 : -1;
    for (let k = 0; k < len; k++) {
      const px = Math.round(x0 + Math.cos(ang) * k);
      const py = Math.round(y0 + Math.sin(ang) * k);
      const falloff = Math.sin((k / len) * Math.PI);
      height[idx(px, py)] += sign * 0.06 * falloff;
    }
  }
  for (let i = 0; i < 90; i++) {
    const px = Math.floor(rand() * size), py = Math.floor(rand() * size);
    const pit = -(0.08 + rand() * 0.14);
    height[idx(px, py)] += pit;
    height[idx(px + 1, py)] += pit * 0.4;
    height[idx(px, py + 1)] += pit * 0.4;
  }

  // Convert heightfield to seamless tangent-space Normal Map + waxy Roughness Map
  const normCanvas = document.createElement('canvas');
  normCanvas.width = size; normCanvas.height = size;
  const nCtx = normCanvas.getContext('2d');
  const nImg = nCtx.createImageData(size, size);

  const roughCanvas = document.createElement('canvas');
  roughCanvas.width = size; roughCanvas.height = size;
  const rCtx = roughCanvas.getContext('2d');
  const rImg = rCtx.createImageData(size, size);

  const strength = opts.normalHeight ?? 2.35;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const hL = height[idx(x - 1, y)];
      const hR = height[idx(x + 1, y)];
      const hD = height[idx(x, y - 1)];
      const hU = height[idx(x, y + 1)];
      const dx = (hR - hL) * strength;
      const dy = (hU - hD) * strength;
      const dz = 1.0;
      const invLen = 1 / Math.hypot(dx, dy, dz);
      const p = (y * size + x) * 4;
      nImg.data[p] = Math.round((-dx * invLen * 0.5 + 0.5) * 255);
      nImg.data[p + 1] = Math.round((-dy * invLen * 0.5 + 0.5) * 255);
      nImg.data[p + 2] = Math.round((dz * invLen * 0.5 + 0.5) * 255);
      nImg.data[p + 3] = 255;

      // Waxy roughness: raised thumbprint crests pick up slight finger oil sheen (~0.56), crevices matte (~0.84)
      const h = height[y * size + x];
      const rough = Math.max(0.50, Math.min(0.88, 0.74 - (h - 0.5) * 0.34 + (rand() - 0.5) * 0.04));
      const rv = Math.round(rough * 255);
      rImg.data[p] = rv; rImg.data[p + 1] = rv; rImg.data[p + 2] = rv; rImg.data[p + 3] = 255;
    }
  }
  nCtx.putImageData(nImg, 0, 0);
  rCtx.putImageData(rImg, 0, 0);

  // 4. Subtle plasticine micro-speck & pigment-kneading albedo detail map
  const speckCanvas = document.createElement('canvas');
  speckCanvas.width = size; speckCanvas.height = size;
  const sCtx = speckCanvas.getContext('2d');
  sCtx.fillStyle = '#f6f4ef';
  sCtx.fillRect(0, 0, size, size);
  // Very faint hand-kneaded clay tonal mottling
  for (let i = 0; i < 65; i++) {
    const v = 234 + Math.floor(rand() * 20);
    sCtx.fillStyle = `rgba(${v},${v - 2},${v - 5},0.18)`;
    const x = rand() * size, y = rand() * size, r = 8 + rand() * 24;
    for (const ox of [-size, 0, size]) for (const oy of [-size, 0, size]) {
      sCtx.beginPath(); sCtx.arc(x + ox, y + oy, r, 0, Math.PI * 2); sCtx.fill();
    }
  }
  // Tiny studio dust specks & clay fibers
  for (let i = 0; i < 160; i++) {
    const dark = rand() > 0.35;
    sCtx.fillStyle = dark ? 'rgba(92,78,68,0.16)' : 'rgba(255,252,245,0.28)';
    sCtx.fillRect(rand() * size, rand() * size, 1 + rand() * 1.6, 1 + rand() * 1.6);
  }

  const normalMap = new THREE.CanvasTexture(normCanvas);
  const roughnessMap = new THREE.CanvasTexture(roughCanvas);
  const speckMap = new THREE.CanvasTexture(speckCanvas);
  speckMap.colorSpace = THREE.SRGBColorSpace;

  for (const t of [normalMap, roughnessMap, speckMap]) {
    t.wrapS = t.wrapT = THREE.RepeatWrapping;
    t.repeat.set(repeat, repeat);
  }

  return { normalMap, roughnessMap, speckMap };
}

/**
 * Patches a MeshStandardMaterial with authentic plasticine clay shading:
 *  - thumbprint normal + waxy roughness + optional micro-speck map
 *  - soft subsurface wrap lighting + warm grazing-angle translucency
 *  - stepped per-frame vertex sculpt-jitter (simulating animator hands re-posing clay on twos)
 */
export function applyClayMaterial(mat, opts = {}) {
  const {
    textures = null,
    normalScale = 0.72,
    roughness = 0.74,
    wrapAmount = 0.58,
    scatterStrength = 0.52,
    scatterTint = '#ffad78',
    jitterAmp = 0.011,
    jitterFreq = 5.5,
    useSpeckMap = true,
  } = opts;

  if (textures) {
    if (!mat.normalMap) mat.normalMap = textures.normalMap;
    if (!mat.roughnessMap) mat.roughnessMap = textures.roughnessMap;
    if (useSpeckMap && !mat.map) mat.map = textures.speckMap;
  }
  mat.roughness = roughness;
  mat.metalness = 0.0;
  mat.normalScale = new THREE.Vector2(normalScale, normalScale);

  const uniforms = {
    uClayFrame: { value: 0 },
    uJitterAmp: { value: jitterAmp },
    uJitterFreq: { value: jitterFreq },
    uWrapAmount: { value: wrapAmount },
    uScatterStrength: { value: scatterStrength },
    uScatterTint: { value: new THREE.Color(scatterTint) },
  };

  mat.userData.clayUniforms = uniforms;
  mat.customProgramCacheKey = () => 'paprika3d-claymation-v1';

  mat.onBeforeCompile = (shader) => {
    Object.assign(shader.uniforms, uniforms);

    shader.vertexShader = shader.vertexShader
      .replace(
        '#include <common>',
        `#include <common>
        uniform float uClayFrame;
        uniform float uJitterAmp;
        uniform float uJitterFreq;

        float clayHash(vec3 p) {
          p = fract(p * 0.3183099 + 0.1);
          p *= 17.0;
          return fract(p.x * p.y * p.z * (p.x + p.y + p.z));
        }

        float clayNoise3(vec3 x) {
          vec3 i = floor(x);
          vec3 f = fract(x);
          f = f * f * (3.0 - 2.0 * f);
          return mix(
            mix(mix(clayHash(i + vec3(0,0,0)), clayHash(i + vec3(1,0,0)), f.x),
                mix(clayHash(i + vec3(0,1,0)), clayHash(i + vec3(1,1,0)), f.x), f.y),
            mix(mix(clayHash(i + vec3(0,0,1)), clayHash(i + vec3(1,0,1)), f.x),
                mix(clayHash(i + vec3(0,1,1)), clayHash(i + vec3(1,1,1)), f.x), f.y),
            f.z
          );
        }`
      )
      .replace(
        '#include <begin_vertex>',
        `#include <begin_vertex>
        if (uJitterAmp > 0.0001) {
          // Organic hand-sculpted lumpiness + stepped per-frame stop-motion clay boil
          float baseMold = clayNoise3(position * uJitterFreq * 0.65) - 0.5;
          float frameBoil = clayNoise3(position * uJitterFreq + vec3(uClayFrame * 3.7, uClayFrame * 5.3, uClayFrame * 2.1)) - 0.5;
          transformed += normalize(normal) * ((baseMold * 0.55 + frameBoil) * uJitterAmp);
        }`
      );

    shader.fragmentShader = shader.fragmentShader
      .replace(
        '#include <common>',
        `#include <common>
        uniform float uWrapAmount;
        uniform float uScatterStrength;
        uniform vec3 uScatterTint;`
      )
      .replace(
        '#include <opaque_fragment>',
        `// Plasticine subsurface wrap lighting + warm grazing waxiness
        vec3 clayN = normalize(normal);
        vec3 clayV = normalize(vViewPosition);
        float clayFresnel = pow(1.0 - max(dot(clayN, clayV), 0.0), 2.35);
        vec3 clayWarm = mix(diffuseColor.rgb, diffuseColor.rgb * uScatterTint + vec3(0.11, 0.04, 0.015), 0.52);
        #if NUM_DIR_LIGHTS > 0
          vec3 clayL = normalize(directionalLights[0].direction);
          float clayNdL = dot(clayN, clayL);
          float clayWrap = max(0.0, (clayNdL + uWrapAmount) / (1.0 + uWrapAmount));
          float clayRaw = max(0.0, clayNdL);
          float clayTerminator = max(0.0, clayWrap - clayRaw);
          float clayBack = pow(max(0.0, dot(clayV, -clayL + clayN * 0.42)), 2.2) * 0.48;
          outgoingLight += clayWarm * directionalLights[0].color * (clayTerminator * uScatterStrength + clayBack * uScatterStrength * 0.5);
        #endif
        outgoingLight += clayWarm * clayFresnel * uScatterStrength * 0.24;
        #include <opaque_fragment>`
      );
  };

  mat.needsUpdate = true;
  return uniforms;
}

/**
 * Convenience manager for a whole stop-motion scene: shares procedural clay textures,
 * updates stepped vertex sculpt-jitter and thumbprint boiling across all clay materials.
 */
export class ClayStudio {
  constructor(opts = {}) {
    this.textures = createClayTextures(opts);
    this.materials = [];
    this.fps = opts.fps ?? 12;
    this.jitterEnabled = opts.jitterEnabled ?? true;
    this.baseJitter = opts.jitterAmp ?? 0.014;
    this._lastFrame = -1;
  }

  material(color, opts = {}) {
    const mat = new THREE.MeshStandardMaterial({ color });
    const amp = opts.jitterAmp ?? this.baseJitter;
    const uniforms = applyClayMaterial(mat, {
      textures: this.textures,
      ...opts,
      jitterAmp: this.jitterEnabled ? amp : 0,
    });
    this.materials.push({ mat, uniforms, baseAmp: amp });
    return mat;
  }

  update(t, { stepped = true, fps = this.fps, jitter = this.jitterEnabled } = {}) {
    this.fps = fps;
    this.jitterEnabled = jitter;
    const frame = stepped ? steppedFrame(t, fps) : Math.floor(t * 60);
    for (const item of this.materials) {
      item.uniforms.uClayFrame.value = frame;
      item.uniforms.uJitterAmp.value = jitter ? item.baseAmp : 0;
    }
    // Subtle thumbprint UV shift on each stepped clay frame (classic Aardman clay boil)
    if (jitter && frame !== this._lastFrame) {
      this._lastFrame = frame;
      const sx = ((frame * 0.371) % 1 + 1) % 1;
      const sy = ((frame * 0.619) % 1 + 1) % 1;
      this.textures.normalMap.offset.set(sx * 0.08, sy * 0.08);
      this.textures.roughnessMap.offset.set(sx * 0.08, sy * 0.08);
    } else if (!jitter) {
      this.textures.normalMap.offset.set(0, 0);
      this.textures.roughnessMap.offset.set(0, 0);
    }
  }

  dispose() {
    this.textures.normalMap.dispose();
    this.textures.roughnessMap.dispose();
    this.textures.speckMap.dispose();
    for (const item of this.materials) item.mat.dispose();
  }
}

// --- Optional miniature macro tilt-shift + warm studio vignette post pass ---------------------
const TILT_VERT = /* glsl */ `
varying vec2 vUv;
void main() {
  vUv = uv;
  gl_Position = vec4(position.xy, 0.0, 1.0);
}
`;

const TILT_FRAG = /* glsl */ `
uniform sampler2D tInput;
uniform vec2 uTexel;
uniform float uFocusY;
uniform float uFocusWidth;
uniform float uBlurAmount;
uniform float uVignette;
uniform float uGrain;
uniform float uFrame;
varying vec2 vUv;

float hash12(vec2 p) {
  vec3 p3 = fract(vec3(p.xyx) * 0.1031);
  p3 += dot(p3, p3.yzx + 33.33);
  return fract((p3.x + p3.y) * p3.z);
}

void main() {
  // Miniature tabletop tilt-shift focal band (sharp center subject, soft top/bottom edges)
  float dist = abs(vUv.y - uFocusY);
  float coc = smoothstep(uFocusWidth * 0.5, uFocusWidth * 0.5 + 0.34, dist) * uBlurAmount;

  vec3 col = texture2D(tInput, vUv).rgb;
  if (coc > 0.05) {
    vec3 sum = col * 0.20;
    float wSum = 0.20;
    for (int i = 0; i < 8; i++) {
      float a = float(i) * 0.78539816 + 0.35;
      vec2 off = vec2(cos(a), sin(a)) * uTexel * coc;
      sum += texture2D(tInput, clamp(vUv + off, uTexel, 1.0 - uTexel)).rgb * 0.10;
      wSum += 0.10;
    }
    col = sum / wSum;
  }

  gl_FragColor = vec4(col, 1.0);
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
  vec3 outCol = clamp(gl_FragColor.rgb, 0.0, 1.0);

  // Warm tungsten tabletop vignette
  vec2 d = (vUv - 0.5) * vec2(1.18, 1.0);
  float vig = 1.0 - smoothstep(0.32, 0.88, length(d)) * uVignette;
  outCol *= mix(vec3(0.88, 0.76, 0.66), vec3(1.0), vig);

  // Subtle stop-motion film grain (steps cleanly with uFrame)
  if (uGrain > 0.001) {
    float g = hash12(floor(gl_FragCoord.xy) + uFrame * 13.7) - 0.5;
    outCol += g * uGrain;
  }

  gl_FragColor = vec4(clamp(outCol, 0.0, 1.0), 1.0);
}
`;

export class ClayTiltShiftPass {
  constructor(renderer, scene, camera, settings = {}) {
    this.renderer = renderer;
    this.scene = scene;
    this.camera = camera;
    this.settings = {
      enabled: true,
      focusY: 0.48,
      focusWidth: 0.26,
      blurAmount: 2.6,
      vignette: 0.30,
      grain: 0.025,
      ...settings,
    };

    this.target = new THREE.WebGLRenderTarget(1, 1, {
      type: THREE.HalfFloatType,
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
    });

    this.material = new THREE.ShaderMaterial({
      vertexShader: TILT_VERT,
      fragmentShader: TILT_FRAG,
      depthTest: false,
      depthWrite: false,
      uniforms: {
        tInput: { value: this.target.texture },
        uTexel: { value: new THREE.Vector2(1, 1) },
        uFocusY: { value: this.settings.focusY },
        uFocusWidth: { value: this.settings.focusWidth },
        uBlurAmount: { value: this.settings.blurAmount },
        uVignette: { value: this.settings.vignette },
        uGrain: { value: this.settings.grain },
        uFrame: { value: 0 },
      },
    });

    // Direct fullscreen triangle draw (no wrapper Scene)
    const tri = new THREE.BufferGeometry();
    tri.setAttribute('position', new THREE.Float32BufferAttribute([-1, -1, 0, 3, -1, 0, -1, 3, 0], 3));
    tri.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 2, 0, 0, 2], 2));
    this.quad = new THREE.Mesh(tri, this.material);
    this.quad.frustumCulled = false;
    this.quadCamera = new THREE.OrthographicCamera();

    this.setSize(renderer.domElement.width || 1, renderer.domElement.height || 1);
  }

  setSize(width, height) {
    const dpr = this.renderer.getPixelRatio();
    const w = Math.max(1, Math.floor(width * dpr));
    const h = Math.max(1, Math.floor(height * dpr));
    this.target.setSize(w, h);
    this.material.uniforms.uTexel.value.set(1 / w, 1 / h);
  }

  render(frameIndex = 0) {
    const r = this.renderer;
    const s = this.settings;
    if (!s.enabled) {
      r.setRenderTarget(null);
      r.render(this.scene, this.camera);
      return;
    }
    r.setRenderTarget(this.target);
    r.render(this.scene, this.camera);

    const u = this.material.uniforms;
    u.uFocusY.value = s.focusY;
    u.uFocusWidth.value = s.focusWidth;
    u.uBlurAmount.value = s.blurAmount;
    u.uVignette.value = s.vignette;
    u.uGrain.value = s.grain;
    u.uFrame.value = frameIndex;

    r.setRenderTarget(null);
    r.render(this.quad, this.quadCamera);
  }

  dispose() {
    this.target.dispose();
    this.material.dispose();
    this.quad.geometry.dispose();
  }
}
