// ascii-pass.js: directional ASCII post-process for any three.js WebGLRenderer.
// Wraps AsciiStrokes from yusen-dev/living-ascii (MIT, Copyright (c) 2026 Yusen)
// with a GPU Sobel structure-tensor direction pass so 5x7 stroke glyphs align
// tangent to 3D silhouettes, surface textures and motion, while smooth regions
// fall back to the 5x7 density ramp. Colour is solved per cell so exposure and
// hues match the underlying 3D render without neon blowout.
//
// Usage:
//   const ascii = new AsciiPass(renderer, scene, camera);
//   ascii.setSize(innerWidth, innerHeight);
//   // each frame:
//   ascii.render();
//   // optional: ascii.render((dirRT) => myCustomHeadingPass(dirRT));
import * as THREE from 'three';
import { AsciiStrokes } from './ascii.js';

const QUAD_VS = 'varying vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }';

// Smoothed 3x3 Sobel structure tensor on perceptual sRGB luminance.
// Outputs doubled-angle tangent vector (perpendicular to luminance gradient)
// weighted by local edge/texture strength, matching AsciiStrokes's tDir layout.
const TENSOR_FS = /* glsl */`
  uniform sampler2D tScene;
  uniform vec2 uRes;
  uniform float uEdgeThreshold;
  varying vec2 vUv;

  float lumaAt(vec2 uv) {
    vec3 lin = clamp(texture2D(tScene, uv).rgb, 0.0, 16.0);
    vec3 srgb = pow(max(lin, 0.0), vec3(1.0 / 2.2));
    return dot(srgb, vec3(0.2126, 0.7152, 0.0722));
  }

  vec3 gradTensor(vec2 uv, vec2 px) {
    float tl = lumaAt(uv + vec2(-px.x,  px.y));
    float tc = lumaAt(uv + vec2(  0.0,  px.y));
    float tr = lumaAt(uv + vec2( px.x,  px.y));
    float ml = lumaAt(uv + vec2(-px.x,   0.0));
    float mr = lumaAt(uv + vec2( px.x,   0.0));
    float bl = lumaAt(uv + vec2(-px.x, -px.y));
    float bc = lumaAt(uv + vec2(  0.0, -px.y));
    float br = lumaAt(uv + vec2( px.x, -px.y));
    float gx = (tr + 2.0 * mr + br) - (tl + 2.0 * ml + bl);
    float gy = (tl + 2.0 * tc + tr) - (bl + 2.0 * bc + br);
    return vec3(gx * gx, gy * gy, gx * gy);
  }

  void main() {
    vec2 px = 1.0 / uRes;
    vec3 J = vec3(0.0);
    // 3x3 tent smoothing so thin highlights and grass blades vote cleanly together
    for (int y = -1; y <= 1; y++) {
      for (int x = -1; x <= 1; x++) {
        float k = (x == 0 ? 2.0 : 1.0) * (y == 0 ? 2.0 : 1.0) / 16.0;
        J += gradTensor(vUv + vec2(float(x), float(y)) * px, px) * k;
      }
    }
    float tr = J.x + J.y;
    float mag = sqrt(max(tr, 0.0));
    float w = smoothstep(uEdgeThreshold * 0.4, uEdgeThreshold * 2.5, mag);
    vec2 tangent = tr > 1e-7 ? vec2(-(J.x - J.y), -2.0 * J.z) / tr : vec2(0.0);
    gl_FragColor = vec4(tangent * w, w, 1.0);
  }`;

const FLOW_FS = /* glsl */`
  uniform sampler2D tScene;
  uniform float uVignette;
  varying vec2 vUv;
  void main() {
    vec3 c = pow(max(texture2D(tScene, vUv).rgb, 0.0), vec3(1.0 / 2.2));
    float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
    c = mix(vec3(l), c, 1.2) * 1.06;
    vec2 v = (vUv - 0.5) * vec2(1.15, 0.85);
    c *= 1.0 - uVignette * pow(clamp(dot(v, v) * 2.4, 0.0, 1.0), 1.6);
    gl_FragColor = vec4(clamp(c, 0.0, 1.0), 1.0);
  }`;

export class AsciiPass {
  constructor(renderer, scene, camera, opts = {}) {
    this.renderer = renderer;
    this.scene = scene;
    this.camera = camera;
    this.settings = {
      enabled: true,
      mode: 'ascii', // 'ascii' | 'flow'
      sat: 0.97,
      glyphBoost: 2.0,
      highlightBoost: 1.3,
      lift: 1.0,
      vignette: 0.16,
      edgeThreshold: 0.045,
      samples: 4,
      ...opts,
    };

    const sz = renderer.getDrawingBufferSize(new THREE.Vector2());
    const W = Math.max(1, sz.x), H = Math.max(1, sz.y);
    this.rt = new THREE.WebGLRenderTarget(W, H, {
      type: THREE.HalfFloatType,
      samples: this.settings.samples,
    });
    this.dirRT = new THREE.WebGLRenderTarget(W, H, {
      type: THREE.HalfFloatType,
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
      depthBuffer: false,
    });
    this.ascii = new AsciiStrokes(renderer, W, H, this.settings);

    this.dirMat = new THREE.ShaderMaterial({
      uniforms: {
        tScene: { value: this.rt.texture },
        uRes: { value: new THREE.Vector2(W, H) },
        uEdgeThreshold: { value: this.settings.edgeThreshold },
      },
      vertexShader: QUAD_VS,
      fragmentShader: TENSOR_FS,
      depthTest: false,
      depthWrite: false,
    });

    this.flowMat = new THREE.ShaderMaterial({
      uniforms: {
        tScene: { value: this.rt.texture },
        uVignette: { value: this.settings.vignette },
      },
      vertexShader: QUAD_VS,
      fragmentShader: FLOW_FS,
      depthTest: false,
      depthWrite: false,
    });

    this.cam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
    this.quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2));
    this.quad.frustumCulled = false;
  }

  setSize(W, H) {
    const w = Math.max(1, Math.round(W)), h = Math.max(1, Math.round(H));
    this.rt.setSize(w, h);
    this.dirRT.setSize(w, h);
    this.dirMat.uniforms.uRes.value.set(w, h);
    this.ascii.setSize(w, h);
  }

  render(customDirRender = null) {
    const s = this.settings;
    if (!s.enabled) {
      this.renderer.setRenderTarget(null);
      this.renderer.render(this.scene, this.camera);
      return;
    }

    const prevTone = this.renderer.toneMapping;
    this.renderer.toneMapping = THREE.NoToneMapping;
    this.renderer.setRenderTarget(this.rt);
    this.renderer.clear();
    this.renderer.render(this.scene, this.camera);

    if (s.mode === 'flow') {
      this.flowMat.uniforms.uVignette.value = s.vignette;
      this.quad.material = this.flowMat;
      this.renderer.setRenderTarget(null);
      this.renderer.render(this.quad, this.cam);
      this.renderer.toneMapping = prevTone;
      return;
    }

    if (customDirRender) {
      customDirRender(this.dirRT);
    } else {
      this.dirMat.uniforms.uEdgeThreshold.value = s.edgeThreshold;
      this.quad.material = this.dirMat;
      this.renderer.setRenderTarget(this.dirRT);
      this.renderer.render(this.quad, this.cam);
    }

    this.ascii.setOptions(s);
    this.ascii.render(this.rt.texture, this.dirRT.texture, null);
    this.renderer.toneMapping = prevTone;
  }

  dispose() {
    this.rt.dispose();
    this.dirRT.dispose();
    this.ascii.dispose();
    this.dirMat.dispose();
    this.flowMat.dispose();
    this.quad.geometry.dispose();
  }
}
