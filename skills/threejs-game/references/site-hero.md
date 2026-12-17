# 3D site heroes, product stages and visual craft

> Adapted from [MotionSites Web Builder](https://github.com/Motionsites-AI/claude-skill) (commit `a57e6d245ec4982fd804db5ac38711569bdfd094`), MIT licence: `../LICENSE-MotionSites` (reference recipes and craft defaults only; excludes proprietary examples and media).

Use this reference when building a 3D landing page, hero section, portfolio, scroll story, or product showcase (see also `references/configurator.md` for multi-variant configurators).

## Technique budget

Pick **one signature technique per page**: the single memorable idea (a real interactive 3D hero object, a scroll-driven camera stage, a fluted-glass shader backdrop, or giant display type layered around a subject). Add **2–4 quiet supporting details** (a crisp entrance, one consistent surface material, a disciplined type scale). Never stack competing heavy effects in one viewport.

| Class | Runtime weight on a mid-range phone | Limit per viewport |
|---|---|---|
| **light** | CSS layout, typography, opacity/transform entrances | 2–4 |
| **medium** | Per-frame pointer parallax, scroll-linked transforms, backdrop blur | 1–2 |
| **heavy** | Real-time WebGL/3D model hero, full-screen fragment shader, multi-pass post | **at most 1** |

## Visual craft defaults (3D sites and heroes)

- **No white flash:** Set the page background on `html, body` in the first CSS rule and match it to the scene or media edge colour (`#050505` / `#0a0a0a` on dark themes, `#f0f0ee` / `#f7f5f0` on light themes).
- **One idea per first screen:** Wordmark + quiet nav (3–5 links at 12–15 px) + one headline + one short subline (`max-width: 28–42rem`) + 1–2 CTAs + one 3D or media plane. Keep card grids and long feature lists below the fold.
- **Text and 3D subject never collide:** Place copy in a dedicated empty zone (left column, bottom-left anchor, or top band) and frame the 3D subject into the opposite CSS stage box via `camera.setViewOffset`. On mobile (`<= 860px`), stack the stage under the copy or re-aim framing rather than shrinking text below readability.
- **Typography scale:**
  - Display `h1`: `clamp(40px, 6.5vw, 96px)`, line-height `0.92–1.02`, tracking `-0.02em` to `-0.05em`, weight `400–500` (let scale contrast do the work: `h1` is 4–6× body size).
  - Body: `15–18px`, line-height `1.5–1.6`, tracking `0` to `-0.01em`.
  - Eyebrows / micro-labels: `10–12px`, uppercase, tracking `+0.15em` to `+0.25em`, `45–60%` foreground opacity.
  - At most **2 font families** (plus optional mono for labels).
- **Colour discipline:** 1 background, 1 foreground, 1–2 muted greys (or opacity steps `100% / 75% / 55% / 35%`), and at most **1 accent colour** used on primary CTAs or one focal highlight. Avoid generic purple/indigo glows, floating decorative blobs, and heavy drop shadows.
- **One surface material:** Reuse a single card/pill surface style across nav, chips, and secondary buttons (subtle border at `10–18%` foreground opacity). Primary CTA is solid inverse.

---

## Recipe 1: Interactive 3D product hero (`modelHero`, heavy)

Projects a full-bleed transparent three.js canvas onto any CSS `[data-stage]` element using `camera.setViewOffset` so the model aligns cleanly with responsive CSS layout and can overhang the stage edges without clipping. Follows paprika3d rules: draws a plain first frame immediately without blocking on `compileAsync`, reads keys via `event.code`, and exposes `window.__game`.

```html
<section class="hero3d" data-model="./product.glb">
  <canvas class="hero3d__canvas" aria-hidden="true"></canvas>
  <div class="hero3d__copy">
    <p class="hero3d__eyebrow">01 / HARDWARE</p>
    <h1>Machined to stay quiet.</h1>
    <p class="hero3d__sub">Drag to inspect, pinch or wheel to zoom.</p>
  </div>
  <div class="hero3d__stage" data-stage tabindex="0" role="region" aria-label="Interactive 3D product viewer">
    <img class="hero3d__fallback" data-src="./poster.webp" alt="Product view" hidden>
  </div>
</section>
```

```css
html, body { margin: 0; background: #0a0a0a; color: #f5f5f3; font-family: system-ui, sans-serif; }
.hero3d {
  position: relative; min-height: 100svh; display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.1fr); align-items: center;
  gap: 24px; padding: 48px clamp(20px, 5vw, 64px); overflow: hidden;
}
.hero3d__canvas { position: absolute; inset: 0; width: 100%; height: 100%; display: block; pointer-events: none; }
.hero3d__copy { position: relative; z-index: 1; }
.hero3d__eyebrow { font-size: 11px; letter-spacing: 0.2em; opacity: 0.55; margin: 0 0 12px; }
.hero3d__copy h1 { font-size: clamp(40px, 6vw, 88px); line-height: 0.95; letter-spacing: -0.03em; font-weight: 500; margin: 0 0 16px; }
.hero3d__sub { max-width: 34rem; font-size: 16px; line-height: 1.55; opacity: 0.72; margin: 0; }
.hero3d__stage {
  position: relative; z-index: 1; aspect-ratio: 1 / 1; width: 100%; max-height: 75svh;
  cursor: grab; touch-action: pan-y; outline-offset: 6px;
}
.hero3d__stage:active { cursor: grabbing; }
.hero3d__fallback { width: 100%; height: 100%; object-fit: contain; }
@media (max-width: 860px) {
  .hero3d { grid-template-columns: 1fr; align-content: start; padding-top: 40px; }
  .hero3d__stage { max-height: 52svh; }
}
```

```js
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { DRACOLoader } from 'three/addons/loaders/DRACOLoader.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const easeOutExpo = (t) => (t >= 1 ? 1 : 1 - Math.pow(2, -10 * t));

export function modelHero(root, opts = {}) {
  const o = {
    src: root.dataset.model,
    fov: 30,                    // narrow product-shot lens
    fill: 0.88,                 // fraction of stage shorter side filled by unit bounding sphere
    zoomMin: 1, zoomMax: 1.8,   // start at min so downward wheel scrolls the page
    dragSpeed: 0.006,           // radians per pixel
    friction: 3.5,              // inertia decay per second
    idleAfter: 1800,            // ms before idle sway resumes
    sway: { yaw: 0.22, pitch: 0.06, lift: 0.03, speed: 0.55 },
    rightOnIdle: true,
    baseRotation: [0, 0, 0],
    exposure: 1,
    dracoPath: 'https://www.gstatic.com/draco/versioned/decoders/1.5.7/',
    ...opts,
  };
  const canvas = root.querySelector('.hero3d__canvas');
  const stage = root.querySelector('[data-stage]');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  let renderer, raf = 0, loaded = false, visible = true, dead = false;

  const showFallback = () => {
    if (dead) return;
    dead = true; cancelAnimationFrame(raf); raf = 0;
    root.classList.add('is-fallback');
    const img = root.querySelector('.hero3d__fallback');
    if (img) { if (!img.getAttribute('src') && img.dataset.src) img.src = img.dataset.src; img.hidden = false; }
  };
  if (!o.src || navigator.connection?.saveData) { showFallback(); return null; }
  try {
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
  } catch { showFallback(); return null; }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x000000, 0);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.NeutralToneMapping;
  renderer.toneMappingExposure = o.exposure;
  canvas.addEventListener('webglcontextlost', (e) => { e.preventDefault(); showFallback(); });

  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  const room = new RoomEnvironment();
  scene.environment = pmrem.fromScene(room, 0.04).texture;
  room.dispose?.(); pmrem.dispose();
  const key = new THREE.DirectionalLight(0xffffff, 1.5);
  key.position.set(2.5, 3.5, 4);
  scene.add(key);
  const camera = new THREE.PerspectiveCamera(o.fov, 1, 0.05, 200);

  // Rig: pivot (intro + idle sway) > spin (user rotation + inertia) > holder (unit-scaled model)
  const pivot = new THREE.Group(); pivot.name = 'hero-pivot';
  const spin = new THREE.Group(); spin.name = 'hero-spin';
  const holder = new THREE.Group(); holder.name = 'product';
  holder.rotation.set(...o.baseRotation);
  spin.add(holder); pivot.add(spin); scene.add(pivot);

  let baseDist = 10, zoomT = clamp(1, o.zoomMin, o.zoomMax), zoom = zoomT;
  let vx = 0, vy = 0, dragging = false, swayW = 0, last = null, introElapsed = 0, idleElapsed = 0;
  const AX_X = new THREE.Vector3(1, 0, 0), AX_Y = new THREE.Vector3(0, 1, 0);
  const dq = new THREE.Quaternion(), upright = new THREE.Quaternion(), eul = new THREE.Euler(0, 0, 0, 'YXZ');
  const rotateBy = (ax, ay) => {
    spin.quaternion.premultiply(dq.setFromAxisAngle(AX_Y, ax));
    spin.quaternion.premultiply(dq.setFromAxisAngle(AX_X, ay));
  };

  function layout() {
    const W = canvas.clientWidth, H = canvas.clientHeight;
    if (!W || !H) return;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(W, H, false);
    const c = canvas.getBoundingClientRect();
    let s = stage.getBoundingClientRect();
    if (!s.width || !s.height) s = c;
    const sx = s.left - c.left + s.width / 2, sy = s.top - c.top + s.height / 2;
    camera.aspect = W / H;
    camera.setViewOffset(W, H, W / 2 - sx, H / 2 - sy, W, H);
    const fitPx = o.fill * Math.min(s.width, s.height);
    baseDist = H / (fitPx * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)));
    camera.updateProjectionMatrix();
    camera.position.set(0, 0, Math.max(1.6, baseDist / zoom));
    renderer.render(scene, camera);
    wake();
  }

  function tick(now) {
    raf = 0;
    const dt = last === null ? 1 / 60 : Math.min(0.1, Math.max(0, (now - last) / 1000));
    last = now;
    const rm = reduce.matches;
    let busy = false;
    if (!dragging && (vx || vy)) {
      if (rm) { vx = vy = 0; } else {
        rotateBy(vx * dt, vy * dt);
        const k = Math.exp(-o.friction * dt); vx *= k; vy *= k;
        if (Math.hypot(vx, vy) < 0.02) vx = vy = 0; else busy = true;
      }
    }
    zoom = rm ? zoomT : zoom + (zoomT - zoom) * (1 - Math.exp(-dt * 10));
    if (Math.abs(zoomT - zoom) > 1e-4) busy = true; else zoom = zoomT;
    camera.position.set(0, 0, Math.max(1.6, baseDist / zoom));

    if (loaded) introElapsed += dt;
    const intro = rm || !loaded ? 1 : easeOutExpo(Math.min(1, introElapsed / 1.6));
    if (loaded && intro < 1) busy = true;

    idleElapsed += dt * 1000;
    const idle = loaded && !rm && !dragging && !vx && !vy && idleElapsed > o.idleAfter;
    swayW += ((idle ? 1 : 0) - swayW) * (1 - Math.exp(-dt * (idle ? 1.2 : 6)));
    if (o.rightOnIdle && swayW > 0.001) {
      eul.setFromQuaternion(spin.quaternion); eul.x = 0; eul.z = 0;
      spin.quaternion.slerp(upright.setFromEuler(eul), (1 - Math.exp(-dt * 1.5)) * swayW);
    }
    const t = introElapsed * o.sway.speed;
    pivot.rotation.set(swayW * o.sway.pitch * Math.sin(t * 1.3 + 1), (1 - intro) * -0.9 + swayW * o.sway.yaw * Math.sin(t), 0);
    pivot.position.y = swayW * o.sway.lift * Math.sin(t * 1.7);
    pivot.scale.setScalar(0.9 + 0.1 * intro);

    renderer.render(scene, camera);
    if (visible && !dead && (busy || dragging || !rm)) raf = requestAnimationFrame(tick);
  }
  function wake() { if (!raf && visible && !dead) raf = requestAnimationFrame(tick); }
  const poke = () => { idleElapsed = 0; wake(); };

  // Pointer drag (1 touch/mouse) + pinch zoom (2 touches); touch vertical swipes scroll page
  const pointers = new Map();
  let lastX = 0, lastY = 0, lastT = 0, pinch = 0;
  stage.addEventListener('pointerdown', (e) => {
    if (!loaded || (e.pointerType === 'mouse' && e.button !== 0)) return;
    stage.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.size === 1) { dragging = true; vx = vy = 0; lastX = e.clientX; lastY = e.clientY; lastT = e.timeStamp; }
    else if (pointers.size === 2) { const [a, b] = [...pointers.values()]; pinch = Math.hypot(a.x - b.x, a.y - b.y); }
    poke();
  });
  stage.addEventListener('pointermove', (e) => {
    if (!pointers.has(e.pointerId)) return;
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.size >= 2) {
      const [a, b] = [...pointers.values()];
      const d = Math.hypot(a.x - b.x, a.y - b.y);
      if (pinch > 0) zoomT = clamp(zoomT * (d / pinch), o.zoomMin, o.zoomMax);
      pinch = d;
    } else {
      const dx = e.clientX - lastX, dy = e.clientY - lastY, dms = Math.max(1, e.timeStamp - lastT);
      lastX = e.clientX; lastY = e.clientY; lastT = e.timeStamp;
      const ax = dx * o.dragSpeed;
      const ay = e.pointerType === 'touch' ? 0 : dy * o.dragSpeed * 0.6;
      rotateBy(ax, ay);
      vx = 0.75 * vx + 0.25 * (ax / dms) * 1000;
      vy = 0.75 * vy + 0.25 * (ay / dms) * 1000;
    }
    poke();
  });
  const release = (e) => {
    if (!pointers.delete(e.pointerId)) return;
    if (pointers.size === 1) {
      const [p] = [...pointers.values()];
      lastX = p.x; lastY = p.y; lastT = e.timeStamp; pinch = 0; vx = vy = 0;
    } else if (pointers.size === 0) {
      dragging = false;
      if (e.type === 'pointercancel' || e.timeStamp - lastT > 90 || reduce.matches) vx = vy = 0;
      vx = clamp(vx, -12, 12); vy = clamp(vy, -12, 12);
    }
    poke();
  };
  stage.addEventListener('pointerup', release);
  stage.addEventListener('pointercancel', release);

  // Wheel / trackpad pinch zoom; releases back to page scroll at zoom limits
  stage.addEventListener('wheel', (e) => {
    if (!loaded) return;
    const dy = e.deltaY * (e.deltaMode === 1 ? 16 : 1);
    const atLimit = dy > 0 ? zoomT <= o.zoomMin + 1e-3 : zoomT >= o.zoomMax - 1e-3;
    if (atLimit && !e.ctrlKey) return;
    e.preventDefault();
    zoomT = clamp(zoomT * Math.exp(-dy * (e.ctrlKey ? 0.01 : 0.0015)), o.zoomMin, o.zoomMax);
    poke();
  }, { passive: false });

  // Shared keyboard handler using event.code (works for real keys and window.__game.act)
  const onCode = (code) => {
    if (!loaded) return false;
    const step = 0.26;
    const turns = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    if (turns[code]) rotateBy(...turns[code]);
    else if (code === 'Equal' || code === 'NumpadAdd') zoomT = clamp(zoomT * 1.15, o.zoomMin, o.zoomMax);
    else if (code === 'Minus' || code === 'NumpadSubtract') zoomT = clamp(zoomT / 1.15, o.zoomMin, o.zoomMax);
    else return false;
    poke();
    return true;
  };
  window.addEventListener('keydown', (e) => {
    if (document.activeElement !== stage && document.activeElement !== document.body) return;
    if (onCode(e.code)) e.preventDefault();
  });

  // Draw the first frame immediately, then stage the GLB in after load (guarded compileAsync)
  layout();
  const draco = new DRACOLoader().setDecoderPath(o.dracoPath);
  const loader = new GLTFLoader().setDRACOLoader(draco);
  loader.load(o.src, async (gltf) => {
    draco.dispose();
    if (dead) return;
    const model = gltf.scene;
    model.updateMatrixWorld(true);
    const sphere = new THREE.Box3().setFromObject(model).getBoundingSphere(new THREE.Sphere());
    if (!(sphere.radius > 0) || !Number.isFinite(sphere.radius)) { showFallback(); return; }
    model.position.sub(sphere.center);
    holder.scale.setScalar(1 / sphere.radius);
    holder.add(model);
    const parallel = renderer.extensions?.has('KHR_parallel_shader_compile') ?? true;
    try {
      if (parallel) await renderer.compileAsync(holder, camera, scene); else renderer.compile(holder, camera, scene);
    } catch {}
    if (dead) return;
    loaded = true;
    root.classList.add('is-ready');
    layout();
  }, undefined, () => { draco.dispose(); showFallback(); });

  const ro = new ResizeObserver(() => layout());
  ro.observe(canvas); ro.observe(stage);
  const io = new IntersectionObserver(([en]) => { visible = en.isIntersecting; if (visible) wake(); });
  io.observe(root);
  reduce.addEventListener('change', wake);
  document.fonts?.ready.then(() => layout());

  window.__game = {
    subject: 'product',
    describe: () => ({ name: '3D product hero', controls: 'drag or Arrow keys to rotate, Equal/Minus or wheel to zoom' }),
    observe: () => ({ loaded, fallback: dead, zoom: +zoom.toFixed(3), yaw: +eul.setFromQuaternion(spin.quaternion).y.toFixed(3) }),
    act: ({ key }) => { if (key) onCode(key); },
    setState: (s) => {
      if (typeof s.zoom === 'number') zoom = zoomT = clamp(s.zoom, o.zoomMin, o.zoomMax);
      if (typeof s.yaw === 'number') spin.quaternion.setFromEuler(new THREE.Euler(0, s.yaw, 0, 'YXZ'));
      renderer.render(scene, camera);
    },
  };

  return () => { dead = true; cancelAnimationFrame(raf); ro.disconnect(); io.disconnect(); renderer.dispose(); };
}
```

---

## Recipe 2: Fluted-glass WebGL backdrop shader (heavy)

A light, tactile hero backdrop: slow marble swirl plus a momentum-following accent chroma blob refracted through angled vertical flutes with subtle chromatic aberration and film grain. Draws a single screen-covering triangle, caps DPR at `1.5`, pauses off-screen, renders one still frame under `prefers-reduced-motion`, and falls back to the CSS background if WebGL is unavailable.

```js
const VERT = `attribute vec2 aPos; void main(){ gl_Position = vec4(aPos, 0.0, 1.0); }`;
const FRAG = `
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec2 uRes, uPointer;
uniform float uTime, uFlutes, uAngle, uRefract, uAberr, uHighlight, uGrain;
uniform vec3 uColA, uColB, uAccent;
float hash(vec2 p){ return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float noise(vec2 p){
  vec2 i = floor(p), f = fract(p), u = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x),
             mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);
}
float fbm(vec2 p){ float v = 0.0, a = 0.5; for (int i = 0; i < 4; i++){ v += a * noise(p); p *= 2.0; a *= 0.5; } return v; }
vec3 scene(vec2 uv){
  float aspect = uRes.x / uRes.y, t = uTime * 0.06;
  vec2 p = vec2(uv.x * aspect, uv.y), c = p - vec2(0.5 * aspect, 0.5);
  float r = length(c), ang = atan(c.y, c.x) + r * 1.7 - t;
  vec2 q = vec2(cos(ang), sin(ang)) * r;
  vec3 col = mix(uColA, uColB, smoothstep(0.3, 0.7, fbm(q * 2.5 + vec2(t, -t))));
  vec2 m = vec2(uPointer.x * aspect, uPointer.y);
  float d = length(p - m) + 0.12 * (fbm(p * 3.0 + t * 3.0) - 0.5);
  return mix(col, uAccent, 1.0 - smoothstep(0.0, 0.45, d));
}
void main(){
  vec2 uv = gl_FragCoord.xy / uRes;
  float aspect = uRes.x / uRes.y;
  vec2 p = vec2((uv.x - 0.5) * aspect, uv.y - 0.5);
  float ca = cos(uAngle), sa = sin(uAngle), bend = fract((ca * p.x - sa * p.y) * uFlutes) * 2.0 - 1.0;
  vec2 dir = vec2(ca, -sa), off = dir * bend * uRefract, ab = dir * uAberr;
  off.x /= aspect; ab.x /= aspect;
  vec3 col = vec3(scene(uv + off + ab).r, scene(uv + off).g, scene(uv + off - ab).b);
  col *= 1.0 - 0.06 * bend * bend;
  col += uHighlight * pow(max(0.0, 1.0 - abs(bend)), 6.0);
  col += (hash(gl_FragCoord.xy + fract(uTime) * 61.0) - 0.5) * uGrain;
  gl_FragColor = vec4(col, 1.0);
}`;

export function flutedBackdrop(canvas, opts = {}) {
  const o = { colA: '#ffffff', colB: '#f0f0f0', accent: '#ff5f03', flutes: 8, angle: 31,
    refract: 0.04, aberr: 0.004, highlight: 0.12, grain: 0.05, momentum: 0.04, speed: 1, ...opts };
  const gl = canvas.getContext('webgl', { antialias: false, alpha: false, powerPreference: 'low-power' });
  if (!gl) return false;
  const compile = (type, src) => {
    const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s) || 'shader compile failed');
    return s;
  };
  const prog = gl.createProgram();
  gl.attachShader(prog, compile(gl.VERTEX_SHADER, VERT));
  gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, FRAG));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog) || 'program link failed');
  gl.useProgram(prog);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  const aPos = gl.getAttribLocation(prog, 'aPos');
  gl.enableVertexAttribArray(aPos); gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);
  const U = (n) => gl.getUniformLocation(prog, n);
  const rgb = (h) => { const n = parseInt(h.slice(1), 16); return [(n >> 16 & 255) / 255, (n >> 8 & 255) / 255, (n & 255) / 255]; };
  gl.uniform3fv(U('uColA'), rgb(o.colA)); gl.uniform3fv(U('uColB'), rgb(o.colB)); gl.uniform3fv(U('uAccent'), rgb(o.accent));
  gl.uniform1f(U('uFlutes'), o.flutes); gl.uniform1f(U('uAngle'), o.angle * Math.PI / 180);
  gl.uniform1f(U('uRefract'), o.refract); gl.uniform1f(U('uAberr'), o.aberr);
  gl.uniform1f(U('uHighlight'), o.highlight); gl.uniform1f(U('uGrain'), o.grain);
  const uRes = U('uRes'), uTime = U('uTime'), uPointer = U('uPointer');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  let px = 0.72, py = 0.35, tx = px, ty = py, visible = true, raf = 0;
  const resize = () => {
    const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    canvas.width = Math.round(canvas.clientWidth * dpr);
    canvas.height = Math.round(canvas.clientHeight * dpr);
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.uniform2f(uRes, canvas.width, canvas.height);
  };
  const draw = (t) => {
    px += (tx - px) * o.momentum; py += (ty - py) * o.momentum;
    gl.uniform1f(uTime, (t / 1000) * o.speed); gl.uniform2f(uPointer, px, py);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
  const loop = (t) => { draw(t); raf = visible && !reduce.matches ? requestAnimationFrame(loop) : 0; };
  resize();
  draw(reduce.matches ? 12000 : performance.now());
  addEventListener('resize', () => { resize(); draw(reduce.matches ? 12000 : performance.now()); });
  addEventListener('pointermove', (e) => {
    const r = canvas.getBoundingClientRect();
    tx = (e.clientX - r.left) / r.width; ty = 1 - (e.clientY - r.top) / r.height;
  }, { passive: true });
  new IntersectionObserver(([e]) => { visible = e.isIntersecting; if (visible && !raf && !reduce.matches) raf = requestAnimationFrame(loop); }).observe(canvas);
  if (!reduce.matches) raf = requestAnimationFrame(loop);
  return true;
}
```
