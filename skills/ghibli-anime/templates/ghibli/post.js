// Anime post chain (from ghibli-threejs's threejs-postprocessing-anime-grade): RenderPass -> half-res GTAO
// (additive/transparent things hidden) -> UnrealBloom (linear-HDR threshold) -> split-tone grade (linear, before
// tone mapping) -> OutputPass -> SMAA LAST. All stock three.js addons.
// Set renderer.toneMapping = THREE.ACESFilmicToneMapping, exposure about .9, and antialias: false (SMAA is the AA).
import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { GTAOPass } from 'three/addons/postprocessing/GTAOPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { SMAAPass } from 'three/addons/postprocessing/SMAAPass.js';

export const POST = {
  bloomStrength:.42, bloomRadius:.55, bloomThreshold:1.05,   // about .85 on screen: bloom reads LINEAR HDR before ACES
  saturation:1.18, warmth:.05, vignette:.28,
  hiTint:0xffe2bf, shTint:0x8ec6cf, midTint:0xffffff, split:.35, splitAmt:.42,
};
export const aoHidden = [];   // hidden from AO: clouds, mist, petals, motes, any transparent sheet (else dark panels)

// Ghibli split-tone grade: gold/peach highlights over teal/cyan mid-shadows, saturation, warmth, vignette.
// Night: saturation about 1.28, mid tint cool blue, shadows toward deep teal/purple, highlights toward silver.
export const GRADE_FRAG = /* glsl */`
  uniform sampler2D tDiffuse;
  uniform float uSat, uWarm, uVig, uSplit, uSplitAmt;
  uniform vec3 uHiTint, uShTint, uMidTint;
  varying vec2 vUv;
  void main(){
    vec4 c = texture2D(tDiffuse, vUv); vec3 col = c.rgb;
    float l = dot(col, vec3(.2126, .7152, .0722));
    col = mix(vec3(l), col, uSat);                                   // saturation
    col *= vec3(1. + uWarm, 1. + uWarm*.3, 1. - uWarm*.7);           // overall warmth
    float sh = 1. - smoothstep(0., uSplit, l), hi = smoothstep(uSplit, 1.1, l);
    col *= mix(vec3(1.), uShTint, sh*uSplitAmt);
    col *= mix(vec3(1.), uMidTint, (1. - sh - hi)*uSplitAmt);
    col *= mix(vec3(1.), uHiTint, hi*uSplitAmt);
    float v = smoothstep(1.05, .3, length((vUv - .5)*vec2(1.15, 1.)));
    col *= mix(1. - uVig, 1., v);                                   // vignette
    gl_FragColor = vec4(col, c.a);
  }`;

// tier: strong { ao:true, smaa:true }, weak (phones, old integrated GPUs) { ao:false, smaa:false }: keep bloom + grade.
export function buildPost(renderer, scene, camera, { ao = true, smaa = true } = {}){
  const composer = new EffectComposer(renderer, new THREE.WebGLRenderTarget(1, 1, { type:THREE.HalfFloatType }));
  composer.addPass(new RenderPass(scene, camera));

  const gtao = new GTAOPass(scene, camera, 2, 2);
  gtao.enabled = ao;
  gtao.blendIntensity = .85;
  gtao.updateGtaoMaterial({ radius:.35, distanceExponent:1.2, thickness:1.2, scale:1, samples:8 });
  gtao.updatePdMaterial({ samples:8, rings:2, radius:6 });
  const setSize = gtao.setSize.bind(gtao);
  gtao.setSize = (w, h) => setSize(Math.ceil(w/2), Math.ceil(h/2));       // half-res: soft contact shadows don't need more
  const render = gtao.render.bind(gtao);
  gtao.render = (...args) => {                                          // AO must only see solid surfaces
    aoHidden.forEach(o => o.visible = false);
    render(...args);
    aoHidden.forEach(o => o.visible = true);
  };
  composer.addPass(gtao);

  const bloom = new UnrealBloomPass(new THREE.Vector2(2, 2), POST.bloomStrength, POST.bloomRadius, POST.bloomThreshold);
  composer.addPass(bloom);

  const grade = new ShaderPass({
    uniforms:{ tDiffuse:{ value:null }, uSat:{ value:POST.saturation }, uWarm:{ value:POST.warmth }, uVig:{ value:POST.vignette },
      uHiTint:{ value:new THREE.Color(POST.hiTint) }, uShTint:{ value:new THREE.Color(POST.shTint) }, uMidTint:{ value:new THREE.Color(POST.midTint) },
      uSplit:{ value:POST.split }, uSplitAmt:{ value:POST.splitAmt } },
    vertexShader:'varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix*modelViewMatrix*vec4(position,1.); }',
    fragmentShader:GRADE_FRAG,
  });
  composer.addPass(grade);
  composer.addPass(new OutputPass());
  const aa = new SMAAPass(); aa.enabled = smaa;
  composer.addPass(aa);             // AFTER tone mapping: on HDR input SMAA prints dark specks on bright highlights

  return { composer, gtao, bloom, grade, smaa:aa,
    setSize(w, h, pr){ composer.setPixelRatio(pr); composer.setSize(w, h); } };
}

// Cap the pixel COUNT, not just the DPR (a 4K monitor at DPR 1 is still 8.3 M pixels). Budgets that worked:
// strong 4.2 M px / DPR <= 2, mid 1.4 M / <= 1.25, weak 0.78 M / <= 1.
export const pixelRatio = (w, h, px = 4.2e6, dpr = 2) => Math.min(devicePixelRatio, dpr, Math.sqrt(px/(w*h)));

// Tone white albedos down so they don't bloom into blobs (day x.6; a night pass may go to x.4).
export function toneWhites(root, k = .6){
  root.traverse(o => { if (!o.isMesh) return;
    for (const m of [o.material].flat()){
      if (!m.isMeshStandardMaterial || m.vertexColors) continue;
      const c = m.color, lum = .2126*c.r + .7152*c.g + .0722*c.b;
      if (lum > .5) c.multiplyScalar(k);
    } });
}
