// painterly.js: a painted / watercolour look for any three.js WebGLRenderer, in two full-screen passes.
//
//   1. paint: the anisotropic generalized Kuwahara filter from @react-three/postprocessing v3.2.0
//      (pmndrs/react-postprocessing, src/effects/Kuwahara.tsx, commit f0c28db, MIT, LICENSE-react-postprocessing),
//      itself after Kyprianidis et al. and Maxime Heckel's "On Crafting Painterly Shaders". Its GLSL is unchanged
//      but for the wrapper: postprocessing's `mainImage(inputColor, uv, outputColor)`, `inputBuffer` and `texelSize`
//      become a plain ShaderMaterial's `main()`, `tInput` and `texel`.
//   2. finish: the watercolour on top, after claude-drawing-skill's lib/watercolor.py (cloveric/claude-drawing-skill,
//      commit 6af36dc, MIT, LICENSE-claude-drawing-skill): a white cold-press paper with a tooth, the picture laid on
//      it as a transparent glaze (img *= 1 - d * (1 - colour)), darker wet edges where strokes meet, granulation in
//      the tooth and patchy pigment density. Written for the GPU by paprika3d; the density step is Bousseau et al.'s
//      C' = C (1 - (1 - C)(d - 1)). Also a hand wobble, and the renderer's tone mapping and output colour space.
//
// Usage:  const paint = new Painterly(renderer, scene, camera);  paint.setSize(innerWidth, innerHeight);
//         each frame paint.render() instead of renderer.render(scene, camera); paint.settings.* change any time.
import * as THREE from 'three';

const KUWAHARA = /* glsl */ `
uniform sampler2D tInput;
uniform vec2 texel;
uniform float radius;
uniform int sectorCount;
varying vec2 vUv;

float luma(const in vec2 uv) {
  return dot(texture2D(tInput, uv).rgb, vec3(0.299, 0.587, 0.114));
}

// Sobel-based structure tensor (Jxx, Jyy, Jxy), sampled wider for larger radii to smooth it
vec3 structureTensor(const in vec2 uv) {
  vec2 d = texel * max(1.0, radius * 0.5);
  float tl = luma(uv + vec2(-d.x, d.y));
  float tc = luma(uv + vec2(0.0, d.y));
  float tr = luma(uv + d);
  float ml = luma(uv - vec2(d.x, 0.0));
  float mr = luma(uv + vec2(d.x, 0.0));
  float bl = luma(uv - d);
  float bc = luma(uv - vec2(0.0, d.y));
  float br = luma(uv + vec2(d.x, -d.y));
  float gx = (tr + 2.0 * mr + br) - (tl + 2.0 * ml + bl);
  float gy = (tl + 2.0 * tc + tr) - (bl + 2.0 * bc + br);
  return vec3(gx * gx, gy * gy, gx * gy);
}

void main() {
  vec2 uv = vUv;
  vec3 st = structureTensor(uv);
  float diff = st.x - st.y;
  float root = sqrt(diff * diff + 4.0 * st.z * st.z);
  float anisotropy = root / (st.x + st.y + 1e-7);
  float phi = 0.5 * atan(2.0 * st.z, diff + 1e-7);

  // Ellipse squeezed across the edge and stretched along it
  float c = cos(phi);
  float s = sin(phi);
  mat2 transform = mat2(c, s, -s, c) * mat2(1.0 / (1.0 + anisotropy), 0.0, 0.0, 1.0 + anisotropy);

  int count = clamp(sectorCount, 2, 8);
  float sectorAngle = 6.28318531 / float(count);
  vec3 center = texture2D(tInput, uv).rgb;
  vec3 colorSum = vec3(0.0);
  float weightSum = 0.0;

  for (int i = 0; i < 8; i++) {
    if (i >= count) break;

    vec3 sum = center;
    vec3 sumSq = center * center;
    float n = 1.0;

    for (float r = 1.0; r <= radius; r += 1.0) {
      for (int k = 0; k < 3; k++) {
        float a = (float(i) + (float(k) + 0.5) / 3.0) * sectorAngle;
        vec2 offset = transform * (vec2(cos(a), sin(a)) * r) * texel;
        vec3 color = texture2D(tInput, uv + offset).rgb;
        sum += color;
        sumSq += color * color;
        n += 1.0;
      }
    }

    vec3 mean = sum / n;
    vec3 variance = abs(sumSq / n - mean * mean);
    // Sectors with low variance dominate, which keeps edges sharp
    float weight = 1.0 / (1.0 + pow(255.0 * sqrt(variance.r + variance.g + variance.b), 4.0));
    colorSum += mean * weight;
    weightSum += weight;
  }

  gl_FragColor = vec4(colorSum / weightSum, 1.0);
}`;

const FINISH = /* glsl */ `
uniform sampler2D tPaint;
uniform vec2 texel;          // one texel of the painted buffer
uniform vec2 resolution;     // the canvas in pixels
uniform vec3 paperColor;
uniform float paper, edges, granulation, mottle, wobble, wash, saturation;
varying vec2 vUv;

float hash(vec2 p) { p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }
float noise(vec2 p) {
  vec2 i = floor(p), f = fract(p), u = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1, 0)), u.x), mix(hash(i + vec2(0, 1)), hash(i + 1.0), u.x), u.y);
}
float lum(vec2 uv) { return sqrt(dot(texture2D(tPaint, uv).rgb, vec3(0.299, 0.587, 0.114))); }

void main() {
  vec2 px = vUv * resolution;
  // the hand: a slow wobble of where the paint lands
  vec2 w = vec2(noise(px / 23.0), noise(px / 23.0 + 31.7)) - 0.5;
  vec2 uv = clamp(vUv + w * wobble * 2.0 / resolution, texel * 2.0, 1.0 - texel * 2.0);

  // wet edges: pigment pools where one stroke meets another (the paint's luminance steps)
  vec2 e = texel * 1.5;
  float gx = lum(uv + vec2(e.x, 0.0)) - lum(uv - vec2(e.x, 0.0));
  float gy = lum(uv + vec2(0.0, e.y)) - lum(uv - vec2(0.0, e.y));
  float edge = smoothstep(0.03, 0.14, length(vec2(gx, gy)));   // small steps (texture, dabs) stay clean

  gl_FragColor = vec4(texture2D(tPaint, uv).rgb, 1.0);
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
  vec3 c = clamp(gl_FragColor.rgb, 0.0, 1.0);

  // thin, low-contrast pigment: less saturation, lifted toward the paper
  c = mix(vec3(dot(c, vec3(0.299, 0.587, 0.114))), c, saturation);
  c = mix(c, vec3(1.0), wash);

  // the paper's tooth at three scales (fine, medium, broad), as in watercolor.py's paper()
  float tooth = 0.4 * noise(px / 2.6) + 0.35 * noise(px / 9.0) + 0.25 * noise(px / 55.0);
  float blot = noise(px / 140.0 + 7.0) * 0.6 + noise(px / 47.0) * 0.4;

  // pigment density d: 1 is the colour as rendered, above 1 darker, below 1 paler
  float d = 1.0 + edges * edge + granulation * (tooth - 0.5) * 2.2 + mottle * (blot - 0.5) * 2.0;
  c = c * (1.0 - (1.0 - c) * (d - 1.0));

  // the paper under it all: its tone, and its tooth lit from the upper left
  float relief = noise(px / 2.6 - 0.6) - noise(px / 2.6 + 0.6);
  c *= mix(vec3(1.0), paperColor * (1.0 + 0.07 * relief), paper);
  gl_FragColor = vec4(clamp(c, 0.0, 1.0), 1.0);
}`;

const VERTEX = 'varying vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }';

export const PAINT_DEFAULTS = {
  enabled: true,      // false draws the scene plainly
  radius: 5,          // brush size in pixels of the paint buffer, 3 to 8; cost grows with it
  sectors: 8,         // 4 to 8; fewer is cheaper and blockier
  scale: 1,           // paint buffer size against the canvas: 0.5 is the cheap fallback (a quarter of the pixels)
  edges: 0.6,         // wet-edge darkening, 0 to 1
  granulation: 0.15,  // pigment settling in the paper tooth, 0 to 0.4
  mottle: 0.2,        // patchy pigment density, 0 to 0.4
  paper: 1,           // paper tone and tooth, 0 to 1
  paperColor: '#fbf8f1',
  wobble: 1.5,        // hand wobble in canvas pixels, 0 to 3
  wash: 0.06,         // lift toward the paper (lower contrast), 0 to 0.2
  saturation: 0.9,    // 0.7 to 1.1
  finish: true,       // false skips the watercolour finish: the Kuwahara strokes alone (oil / gouache)
};

export class Painterly {
  constructor(renderer, scene, camera, settings = {}) {
    Object.assign(this, { renderer, scene, camera });
    this.settings = { ...PAINT_DEFAULTS, ...settings };
    const rt = () => new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType, depthBuffer: false });
    this.sceneTarget = new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType });
    this.paintTarget = rt();
    this.kuwahara = new THREE.ShaderMaterial({
      vertexShader: VERTEX, fragmentShader: KUWAHARA, toneMapped: false, depthTest: false, depthWrite: false,
      uniforms: { tInput: { value: null }, texel: { value: new THREE.Vector2() }, radius: { value: 5 }, sectorCount: { value: 8 } },
    });
    this.finish = new THREE.ShaderMaterial({
      vertexShader: VERTEX, fragmentShader: FINISH, depthTest: false, depthWrite: false,
      uniforms: Object.fromEntries(['tPaint', 'texel', 'resolution', 'paperColor', 'paper', 'edges', 'granulation', 'mottle', 'wobble', 'wash', 'saturation']
        .map((k) => [k, { value: k === 'texel' || k === 'resolution' ? new THREE.Vector2() : k === 'paperColor' ? new THREE.Color() : null }])),
    });
    // one triangle over the screen, drawn as a mesh (not a Scene) so tools that watch renderer.render see the game's scene
    const tri = new THREE.BufferGeometry();
    tri.setAttribute('position', new THREE.Float32BufferAttribute([-1, -1, 0, 3, -1, 0, -1, 3, 0], 3));
    tri.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 2, 0, 0, 2], 2));
    this.quad = new THREE.Mesh(tri, this.kuwahara);
    this.quad.frustumCulled = false;
    this.quadCamera = new THREE.OrthographicCamera();
    this.size = new THREE.Vector2(1, 1);
    this._scale = 0;
  }

  setSize(width, height) {
    this.size.set(width, height).multiplyScalar(this.renderer.getPixelRatio()).floor();
    this._scale = 0;   // resize the buffers on the next render
  }

  // the paint buffers' size in pixels: the canvas's times settings.scale
  get bufferSize() { return [this.size.x, this.size.y].map((n) => Math.max(1, Math.round(n * this.settings.scale))); }

  _resize() {
    const s = this.settings, [w, h] = this.bufferSize;
    this.sceneTarget.setSize(w, h);
    this.paintTarget.setSize(w, h);
    this.kuwahara.uniforms.texel.value.set(1 / w, 1 / h);
    this.finish.uniforms.texel.value.set(1 / w, 1 / h);
    this._scale = s.scale;
  }

  _pass(material, target) {
    this.quad.material = material;
    this.renderer.setRenderTarget(target);
    this.renderer.render(this.quad, this.quadCamera);
  }

  render() {
    const s = this.settings, r = this.renderer;
    if (!s.enabled) { r.setRenderTarget(null); r.render(this.scene, this.camera); return; }
    if (this._scale !== s.scale) this._resize();
    r.setRenderTarget(this.sceneTarget);
    r.render(this.scene, this.camera);

    const k = this.kuwahara.uniforms;
    k.tInput.value = this.sceneTarget.texture;
    k.radius.value = s.radius;
    k.sectorCount.value = s.sectors;
    this._pass(this.kuwahara, this.paintTarget);

    const f = this.finish.uniforms, on = s.finish ? 1 : 0;
    f.tPaint.value = this.paintTarget.texture;
    f.resolution.value.copy(this.size);
    f.paperColor.value.setStyle(s.paperColor, THREE.LinearSRGBColorSpace);   // used as written: the finish works on display values
    f.paper.value = s.paper * on;
    f.edges.value = s.edges * on;
    f.granulation.value = s.granulation * on;
    f.mottle.value = s.mottle * on;
    f.wobble.value = s.wobble * on;
    f.wash.value = s.wash * on;
    f.saturation.value = on ? s.saturation : 1;
    this._pass(this.finish, null);
  }

  dispose() {
    this.sceneTarget.dispose(); this.paintTarget.dispose();
    this.kuwahara.dispose(); this.finish.dispose(); this.quad.geometry.dispose();
  }
}
