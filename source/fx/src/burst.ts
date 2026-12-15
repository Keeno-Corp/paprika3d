// burst: a fixed pool of particles (sparks, debris, dust, fire, smoke) as one THREE.Points, rewritten on the CPU each
// `update(dt)`. Each particle flies from `emit` (or a `stream`), falls by `gravity` (a number along -y, negative to rise,
// or a vector [x, y, z] for a z-up game), slows by `drag` (per second, 0 none), and over its `life` runs through its
// `color`, `size` (world units, it shrinks with distance) and `opacity`: one value, or up to 4 stops spread evenly over
// its life. `look` picks its sprite from one canvas atlas drawn in code (a soft `dot`, a `smoke` puff, a `spark`
// stretched along its motion, a `flame` tongue); smoke draws over what is behind it, the others add light. A pool draws
// one blending, so a particle of the other kind goes to a second pool the burst makes as its child. Presets (`fire`,
// `smoke`, `sparks`, `explosion`, `dust`, `magic`) set all of it. Positions are in the burst's own space; add it to the
// scene. Nothing reads `Math.random` or the clock: the same `seed` and the same calls give the same particles.
// Under WebGPURenderer (which draws a Points one pixel wide) a Sprite drawn `alive` times in a PointsNodeMaterial reads
// the same buffers and draws the same sprites; see node.ts for when it takes over.
// `shake` is a seeded, decaying shake for a camera or any Object3D.
//
//   const fx = burst({ max: 2000 }); fx.name = "fx"; scene.add(fx);
//   fx.emit(hit.point, "explosion"); fx.emit(hit.point, { preset: "sparks", color: 0x66ccff });
//   const chimney = fx.stream(new THREE.Vector3(0, 5, 0), "smoke"); // chimney.stop(); a stream of an Object3D follows it
//   const cam = shake(camera); cam.kick(0.3);
//   // each frame, after placing the camera: fx.update(1 / 60); cam.update(1 / 60);
import * as THREE from "three";
import { AdditiveBlending, Box3, BufferAttribute, BufferGeometry, CanvasTexture, Color, InstancedInterleavedBuffer, NormalBlending, SRGBColorSpace, type PerspectiveCamera, Points, PointsMaterial, Quaternion, Sprite, Vector3, type ColorRepresentation, type Object3D } from "three";
import { tex } from "./tex.ts";
import { loadTSL, ownNodes } from "./node.ts";

export type BurstLook = "dot" | "smoke" | "spark" | "flame";
export type BurstPreset = "fire" | "smoke" | "sparks" | "explosion" | "dust" | "magic";
type Stops<T> = T | T[]; // one value, or up to 4 spread evenly from birth to death

export type Emit = {
  count?: number; speed?: number; life?: number; gravity?: number | number[]; drag?: number;
  color?: Stops<ColorRepresentation>;
  size?: Stops<number>;    // world units across; the pool's `size` by default
  opacity?: Stops<number>; // [1, 0] by default: fades out
  spread?: number; // half-angle of the cone around `up`, in radians; Math.PI is a sphere
  up?: Vector3 | { x: number; y: number; z: number } | [number, number, number];
  look?: BurstLook;        // the sprite: "dot" by default
  additive?: boolean;      // adds light (fire, sparks) or draws over (smoke, dust); by default the look's, else the pool's
  radius?: number;         // starts each particle within a ball this wide around `at`
  spin?: number;           // turns each sprite up to this many radians a second, from a seeded angle
  streak?: number;         // stretches the sprite along its motion over this many seconds (sparks: 0.04)
  scale?: number;          // multiplies size, speed, radius and gravity: a bonfire is fire at scale 3
  preset?: BurstPreset;    // its settings under the other options given
  rate?: number;           // a stream's particles per second
};

/** A stream: `at` (a Vector3 in the burst's space, read each update, or an Object3D whose world position it follows) and
    `rate` can change any time; `stop()` ends new particles (the live ones finish), `start()` resumes. */
export type BurstStream = { at: Vector3 | Object3D; rate: number; playing: boolean; stop(): void; start(): void };

const LOOKS: BurstLook[] = ["dot", "smoke", "spark", "flame"];
const LOOK_ADDS: Partial<Record<BurstLook, boolean>> = { smoke: false, spark: true, flame: true };

// The presets, tuned on fixtures/fx-vfx under the paprika3d look tool on WebGL 2 and WebGPU. Layers are one emit each.
export const BURST_PRESETS: Record<BurstPreset, (Emit & { rate?: number })[]> = {
  fire: [{ look: "flame", rate: 50, count: 30, speed: 0.6, spread: 0.35, gravity: -3.5, drag: 1.6, life: 0.9, radius: 0.22, size: [0.8, 0.6, 0.3], color: [0xffb347, 0xff6a10, 0xb02008, 0x200400], opacity: [0.45, 0.4, 0.25, 0] }],
  smoke: [{ look: "smoke", rate: 8, count: 12, speed: 0.6, spread: 0.5, gravity: -0.45, drag: 0.5, life: 5, radius: 0.25, size: [0.8, 2.2, 3.6], color: [0x9a9a9a, 0x707070], opacity: [0, 0.45, 0.3, 0], spin: 0.4 }],
  sparks: [{ look: "spark", rate: 40, count: 40, speed: 7, spread: 0.9, gravity: 9.8, drag: 0.6, life: 0.8, size: 0.07, streak: 0.07, color: [0xffffff, 0xffd27a, 0xff6a1a], opacity: [1, 1, 0] }],
  explosion: [
    { look: "dot", count: 2, speed: 0, life: 0.2, size: [2.5, 4], color: 0xffe2a8, opacity: [0.7, 0] },
    { look: "smoke", additive: true, count: 30, speed: 1.8, spread: Math.PI, gravity: -1.5, drag: 3, life: 0.9, radius: 0.5, size: [1.2, 2.2, 2.6], color: [0xffd890, 0xff8a24, 0xc0300a, 0x300804], opacity: [0.55, 0.5, 0.25, 0], spin: 1.5 },
    { look: "spark", count: 30, speed: 11, spread: Math.PI, gravity: 9.8, drag: 1, life: 0.9, size: 0.07, streak: 0.05, color: [0xffffff, 0xffc060, 0xff5010], opacity: [1, 1, 0] },
    { look: "smoke", count: 12, speed: 1.6, spread: Math.PI, gravity: -0.8, drag: 1.8, life: 3, radius: 0.5, size: [1.2, 2.6, 3.6], color: [0x333333, 0x505050], opacity: [0, 0.5, 0.45, 0], spin: 0.4 },
  ],
  dust: [{ look: "smoke", rate: 25, count: 22, speed: 4.5, spread: 1.52, gravity: -0.15, drag: 4, life: 1.6, radius: 0.15, size: [0.35, 1.4], color: 0xb59f80, opacity: [0.6, 0.4, 0], spin: 0.8 }],
  magic: [
    { look: "spark", rate: 45, count: 36, speed: 0.6, spread: Math.PI, gravity: -1.2, drag: 1, life: 1.6, radius: 0.5, size: [0.2, 0.14, 0], color: [0xffffff, 0xc58cff, 0x5a6bff], opacity: [1, 0.9, 0] },
    { look: "dot", rate: 6, count: 5, speed: 0.3, spread: Math.PI, gravity: -0.5, life: 1.2, radius: 0.3, size: [1.1, 0.6], color: 0x7a5aff, opacity: [0.35, 0] },
  ],
};

/** mulberry32, as in tex and place: a seeded generator of numbers in [0, 1). */
const seeded = (seed: number) => () => {
  seed = (seed + 0x6d2b79f5) | 0;
  let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
  t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};
const v = new Vector3(), w = new Vector3();
const vec = (u: NonNullable<Emit["up"]>) => Array.isArray(u) ? new Vector3(...u) : new Vector3(u.x, u.y, u.z);

/** The sprite atlas, 2 x 2 cells of 128 px in LOOKS order (dot, smoke / spark, flame), white, each fading to nothing
    before its cell's edge. Drawn once per page. */
let ATLAS: CanvasTexture | undefined;
const atlas = () => ATLAS ??= (() => {
  const N = 128, c = document.createElement("canvas"), x = c.getContext("2d")!;
  c.width = c.height = N * 2;
  const g = x.createRadialGradient(N / 2, N / 2, 0, N / 2, N / 2, N / 2); // the dot burst always drew
  g.addColorStop(0, "#fff"); g.addColorStop(1, "#fff0");
  x.fillStyle = g; x.fillRect(0, 0, N, N);
  const noise = (seed: number, scale: number) => (tex.noise({ size: N, scale, colors: [0, 0xffffff], seed }).image as HTMLCanvasElement).getContext("2d")!.getImageData(0, 0, N, N).data;
  const n1 = noise(7, 3), n2 = noise(11, 6), img = x.getImageData(0, 0, N * 2, N * 2), d = img.data;
  const ss = (a: number, b: number, t: number) => { t = Math.min(1, Math.max(0, (t - a) / (b - a))); return t * t * (3 - 2 * t); };
  for (let j = 0; j < N; j++) for (let i = 0; i < N; i++) {
    const u = (i + 0.5) / N * 2 - 1, y = 1 - (j + 0.5) / N * 2, r = Math.hypot(u, y), k = (j * N + i) * 4;
    const a = n1[k]! / 255, b = n2[k]! / 255;
    const put = (cx: number, cy: number, lum: number, alpha: number) => {
      const o = ((cy * N + j) * N * 2 + cx * N + i) * 4;
      d[o] = d[o + 1] = d[o + 2] = Math.round(255 * Math.min(1, lum)); d[o + 3] = Math.round(255 * Math.min(1, Math.max(0, alpha)));
    };
    // smoke: a lumpy ball, lit from above, its edge eaten by noise
    const lump = ss(0.25, 0.75, a), edge = r + (0.5 - lump) * 0.5 + (b - 0.5) * 0.25;
    put(1, 0, 0.6 + 0.4 * (y * 0.4 + 0.6) * (0.5 + 0.5 * lump), (1 - ss(0.3, 0.95, edge)) * (0.3 + 0.7 * lump));
    // spark: a hot core in a short glow; stretched along its motion it is a streak
    put(0, 1, 1, Math.exp(-r * r * 18) + 0.35 * Math.exp(-r * r * 4) * (1 - ss(0.7, 0.98, r)));
    // flame: a tongue, round at the foot and drawn to a point at the top, with a flicker of noise inside
    const fy = (y + 1) / 2, half = 0.62 * Math.sqrt(Math.max(0, 1 - fy)) * Math.min(1, fy * 3.5 + 0.35);
    const fe = Math.abs(u) / Math.max(half, 1e-3) + (a - 0.5) * 0.5;
    put(1, 1, 1, (1 - ss(0.45, 1, fe)) * ss(0.02, 0.2, fy) * (1 - ss(0.75, 0.97, fy)) * (0.7 + 0.3 * b));
  }
  x.putImageData(img, 0, 0);
  return Object.assign(new CanvasTexture(c), { colorSpace: SRGBColorSpace }); // a colour map: untagged, look flags it
})();

// per particle on the CPU: velocity 0-2, age 3, life 4, gravity 5-7, drag 8, then colour stops (count 9, rgb 10-21),
// size stops (count 22, 23-26), opacity stops (count 27, 28-31), spin 32, rotation 33, sprite cell 34, streak 35
const S = 36;
/** Value `t` (0..1) of the `n` stops at p[k..]: evenly spaced, linear between. */
const at1 = (p: Float32Array, k: number, n: number, t: number) => {
  if (n < 2) return p[k]!;
  const f = t * (n - 1), j = Math.min(n - 2, f | 0);
  return p[k + j]! + (p[k + j + 1]! - p[k + j]!) * (f - j);
};
const stops = <T,>(x: Stops<T>, what: string): T[] => {
  const a = Array.isArray(x) ? x : [x];
  if (a.length < 1 || a.length > 4) throw new TypeError(`burst ${what}: one value or 2 to 4 stops`);
  return a;
};

type Layer = Required<Omit<Emit, "preset" | "rate" | "additive">> & { additive?: boolean; rate?: number };
type Spawn = { e: Layer; q: Quaternion; gv: number[]; head: number[]; spin: number; streak: number; radius: number; speed: number; cell: number; add: boolean };
type Live = BurstStream & { spawns: Spawn[]; shares: number[]; acc: number[]; cur: Vector3; last: Vector3; moved: boolean };

export class Burst extends Points<BufferGeometry, PointsMaterial> {
  alive = 0;
  defaults: Required<Omit<Emit, "preset" | "rate" | "additive">>;
  random: () => number;
  /** The pool for the other blending (smoke in a fire pool, fire in a smoke pool), made on first use; its `alive` is its own. */
  other?: Burst;
  readonly additive: boolean;
  private p: Float32Array;
  private own: Emit;
  private preset?: BurstPreset;
  private streams: Live[] = [];
  private k = { value: 1 }; // the camera's 1 / tan(fov / 2), as the shader's uniform
  private mean = 0.1;
  private gpu?: { sprite: Sprite; buffers: InstancedInterleavedBuffer[]; k: any; persp: any } | "pending";

  constructor(o: BurstPreset | (Emit & { max?: number; seed?: number }) = {}) {
    const opts = typeof o === "string" ? { preset: o } : o;
    const { max = 500, seed = 1, preset, additive, ...own } = opts;
    const first = preset && BURST_PRESETS[preset][0]!, look = own.look ?? first?.look ?? "dot";
    const adds = additive ?? (own.look ? LOOK_ADDS[look] : first?.additive ?? LOOK_ADDS[look]) ?? true;
    const g = new BufferGeometry();
    g.setAttribute("position", new BufferAttribute(new Float32Array(max * 3), 3));
    g.setAttribute("color", new BufferAttribute(new Float32Array(max * 4), 4)); // rgba: alpha fades, so no black specks
    g.setAttribute("fxv", new BufferAttribute(new Float32Array(max * 4), 4)); // velocity, streak seconds
    g.setAttribute("fxd", new BufferAttribute(new Float32Array(max * 3), 3)); // size, rotation, sprite cell
    g.setDrawRange(0, 0);
    super(g, new PointsMaterial({ size: 0.1, ...(globalThis.document ? { map: atlas() } : {}), vertexColors: true, transparent: true, depthWrite: false, blending: adds ? AdditiveBlending : NormalBlending }));
    this.additive = adds;
    this.frustumCulled = false; // the bounds move every frame
    g.boundingBox = new Box3();
    this.own = own; this.preset = preset;
    this.defaults = { count: 20, speed: 4, life: 1, gravity: 9.8, drag: 0, color: 0xffffff, spread: Math.PI, up: new Vector3(0, 1, 0),
      size: 0.1, opacity: [1, 0], look: "dot", radius: 0, spin: 0, streak: 0, scale: 1, ...(preset ? {} : own) } as Burst["defaults"];
    this.random = seeded(seed);
    this.p = new Float32Array(max * S);
    this.glsl();
    // PointsMaterial scales a point by viewport height / distance, with no field of view in it: a sprite drawn at `size`
    // is narrower by tan(fov / 2) than `size` world units. Undo that for the camera that draws it. `material.size` is
    // the live sprites' mean size, which look's id pass draws them at.
    const viewport = new THREE.Vector4();
    this.onBeforeRender = (renderer: any, _s, camera) => {
      // With no perspective divide, the points shader takes drawing-buffer pixels directly.
      this.k.value = (camera as THREE.OrthographicCamera).isOrthographicCamera && renderer.isWebGLRenderer
        ? renderer.getCurrentViewport(viewport).w * Math.abs(camera.projectionMatrix.elements[5]) / 2
        : 1 / Math.tan(((camera as PerspectiveCamera).fov ?? 90) * Math.PI / 360);
      this.material.size = this.mean * this.k.value;
      if (renderer?.isWebGPURenderer && !this.gpu) this.webgpu(renderer);
    };
    if (ownNodes(THREE)) this.webgpu(null); // bare three is three.webgpu.js: only a WebGPURenderer can draw this page
  }

  /** WebGLRenderer: per-sprite size, rotation, stretch and atlas cell in three's points shader. */
  private glsl() {
    const m = this.material;
    m.customProgramCacheKey = () => "fx-burst";
    m.onBeforeCompile = s => {
      s.uniforms.fxK = this.k;
      s.vertexShader = s.vertexShader.replace("void main() {", `attribute vec4 fxv; attribute vec3 fxd; uniform float fxK; varying float vRot, vStretch; varying vec2 vCell;
void main() {`).replace("gl_PointSize = size;", `vec3 vv = ( modelViewMatrix * vec4( fxv.xyz, 0.0 ) ).xyz * fxv.w;
	vec2 d = isPerspectiveMatrix( projectionMatrix ) ? ( mvPosition.xy * vv.z - vv.xy * mvPosition.z ) / - mvPosition.z : vv.xy;
	float L = length( d );
	vStretch = min( 1.0 + L / max( fxd.x, 1e-4 ), 12.0 );
	vRot = L > 1e-5 ? atan( d.y, d.x ) : fxd.y;
	vCell = vec2( mod( fxd.z, 2.0 ), 1.0 - floor( fxd.z / 2.0 ) ) * 0.5;
	gl_PointSize = fxK * fxd.x * vStretch;`);
      s.fragmentShader = s.fragmentShader.replace("void main() {", `varying float vRot, vStretch; varying vec2 vCell;
void main() {`).replace("#include <map_particle_fragment>", `vec2 fq = vec2( gl_PointCoord.x, 1.0 - gl_PointCoord.y ) - 0.5;
	float fc = cos( vRot ), fs = sin( vRot );
	fq = vec2( fc * fq.x + fs * fq.y, ( fc * fq.y - fs * fq.x ) * vStretch );
	if ( abs( fq.x ) > 0.5 || abs( fq.y ) > 0.5 ) discard;
	#ifdef USE_MAP
		diffuseColor *= texture2D( map, vCell + ( fq + 0.5 ) * 0.5 );
	#endif`);
    };
  }

  /** WebGPURenderer: a Sprite drawn `alive` times in a PointsNodeMaterial, reading the same arrays, takes over drawing;
      the Points stays for the API and the bounds. */
  private webgpu(renderer: any) {
    const build = (T: any, PointsNode: any) => {
      const viewport = new THREE.Vector4();
      const g = this.geometry.attributes, mk = (a: BufferAttribute) => new InstancedInterleavedBuffer(a.array as Float32Array, a.itemSize);
      const buffers = [g.position!, g.color!, g.fxv!, g.fxd!].map(a => mk(a as BufferAttribute));
      const [P, C, V, D] = buffers.map((b, i) => T.instancedBufferAttribute(b, ["vec3", "vec4", "vec4", "vec3"][i]));
      const { uniform, vec2, vec4, float, uv, texture, modelViewMatrix, length, atan, cos, sin, min, max, select, abs, step, mod, floor, mix, varying } = T;
      const k = uniform(this.k.value), persp = uniform(1);
      const mv = modelViewMatrix.mul(vec4(P, 1)).xyz, vv = modelViewMatrix.mul(vec4(V.xyz, 0)).xyz.mul(V.w);
      const d = mix(vv.xy, mv.xy.mul(vv.z).sub(vv.xy.mul(mv.z)).div(mv.z.negate()), persp), L = length(d);
      const stretch = varying(min(L.div(max(D.x, 1e-4)).add(1), 12)), rot = varying(select(L.greaterThan(1e-5), atan(d.y, d.x), D.y));
      const cell = varying(vec2(mod(D.z, 2), float(1).sub(floor(D.z.div(2)))).mul(0.5));
      const q0 = uv().sub(0.5), fc = cos(rot), fs = sin(rot);
      const q = vec2(fc.mul(q0.x).add(fs.mul(q0.y)), fc.mul(q0.y).sub(fs.mul(q0.x)).mul(stretch));
      const inside = step(abs(q.x), 0.5).mul(step(abs(q.y), 0.5));
      const old = this.material, m = new PointsNode({ transparent: true, depthWrite: false, blending: old.blending, fog: old.fog });
      m.positionNode = P;
      m.sizeNode = D.x.mul(stretch).mul(k);
      const t = old.map ? texture(old.map, cell.add(q.add(0.5).mul(0.5))) : vec4(1);
      m.colorNode = vec4(t.rgb.mul(C.rgb), t.a.mul(C.a).mul(inside));
      const sprite = new Sprite(m as any);
      sprite.frustumCulled = false; sprite.count = 0; sprite.visible = false;
      sprite.onBeforeRender = (r, _s, camera) => {
        // PointsNodeMaterial applies screenDPR to the logical pixel size.
        k.value = (camera as THREE.OrthographicCamera).isOrthographicCamera
          ? r.getViewport(viewport).w * Math.abs(camera.projectionMatrix.elements[5]) / 2
          : 1 / Math.tan(((camera as PerspectiveCamera).fov ?? 90) * Math.PI / 360);
        persp.value = (camera as PerspectiveCamera).isPerspectiveCamera ? 1 : 0;
      };
      this.add(sprite);
      this.gpu = { sprite, buffers, k, persp };
      old.visible = false; // three's WebGPU points are one pixel wide
      this.update(0);
    };
    const own = ownNodes(THREE);
    if (own) return build(own.T, (THREE as any).PointsNodeMaterial);
    this.gpu = "pending";
    this.material.visible = false;
    const swap = loadTSL().then(T => {
      if (!T) { this.material.visible = true; return; }
      build(T, renderer.library?.getMaterialNodeClass?.("PointsMaterial") ?? T.PointsNodeMaterial);
    });
    (globalThis as any).__clock?.hold?.(swap);
  }

  /** The layers an emit or stream runs: a preset's, each under the burst's own options and this call's. */
  private resolve(o: Emit | BurstPreset): Layer[] {
    const call = typeof o === "string" ? { preset: o } : o, { preset, ...rest } = call;
    const name = preset ?? (this.preset && !("preset" in call) ? this.preset : undefined);
    if (name && !BURST_PRESETS[name]) throw new TypeError(`burst preset: one of ${Object.keys(BURST_PRESETS).join(", ")}`);
    return (name ? BURST_PRESETS[name] : [{}]).map(l => ({ ...this.defaults, ...l, ...(name ? this.own : {}), ...rest }) as Layer);
  }

  private plan(e: Layer): Spawn {
    const s = e.scale, gv = (typeof e.gravity === "number" ? [0, -e.gravity, 0] : e.gravity);
    if (gv?.length !== 3 || !gv.every(Number.isFinite)) throw new TypeError("burst.emit gravity: a number or [x, y, z]");
    const cell = LOOKS.indexOf(e.look);
    if (cell < 0) throw new TypeError(`burst look: one of ${LOOKS.join(", ")}`);
    const cs = stops(e.color, "color").map(c => new Color(c)), ss = stops(e.size, "size"), os = stops(e.opacity, "opacity");
    const head = [cs.length, ...[0, 1, 2, 3].flatMap(i => (cs[i] ?? cs[cs.length - 1]!).toArray()),
      ss.length, ...[0, 1, 2, 3].map(i => (ss[i] ?? 0) * s), os.length, ...[0, 1, 2, 3].map(i => os[i] ?? 0)];
    return { e, q: new Quaternion().setFromUnitVectors(new Vector3(0, 1, 0), vec(e.up).normalize()), gv: gv.map(g => g * s), head,
      spin: e.spin, streak: e.streak, radius: e.radius * s, speed: e.speed * s, cell, add: e.additive ?? LOOK_ADDS[e.look] ?? this.additive };
  }
  private pool(add: boolean): Burst {
    if (add === this.additive) return this;
    if (!this.other) {
      this.other = new Burst({ max: this.p.length / S, additive: add });
      this.other.random = this.random; // one seeded sequence for both
      // smoke draws before the fire in it and fire after the smoke: a hair's renderOrder apart, as the pools' bounds
      // (which three sorts transparent objects by) say nothing about which is in front
      this.other.renderOrder = this.renderOrder + (add ? 1e-6 : -1e-6);
      this.add(this.other);
    }
    return this.other;
  }

  /** Starts `count` particles at `at` (past the pool's `max`, the rest are dropped), or a preset's by name:
      `emit(p, "explosion")`, `emit(p, { preset: "sparks", color: 0x66ccff })`. Speed and life vary by up to half. */
  emit(at: Vector3, o: Emit | BurstPreset = {}) {
    for (const e of this.resolve(o)) { const s = this.plan(e); this.pool(s.add).spawn(at, s, e.count, 0, at); }
    this.update(0);
  }

  /** Emits `rate` particles a second (a preset's rate by default, else 30) from `at` until stopped, each update; a
      moving `at` spreads them along its path. Returns the handle to move, re-rate or stop it. */
  stream(at: Vector3 | Object3D, o: Emit | BurstPreset = {}): BurstStream {
    const ls = this.resolve(o), total = ls.reduce((n, l) => n + l.count, 0) || 1, call = typeof o === "string" ? {} : o;
    const live: Live = {
      at, rate: call.rate ?? ls[0]!.rate ?? 30, playing: true, spawns: ls.map(l => this.plan(l)), shares: ls.map(l => l.count / total), acc: ls.map(() => 0),
      cur: new Vector3(), last: new Vector3(), moved: false,
      stop: () => { live.playing = false; live.moved = false; this.streams = this.streams.filter(x => x !== live); },
      start: () => { if (!live.playing) { live.playing = true; this.streams.push(live); } },
    };
    this.streams.push(live);
    return live;
  }

  /** Starts `n` particles, the k-th already `dt * (k + 0.5) / n` seconds old along the path from `from` to `at`. */
  private spawn(at: Vector3, s: Spawn, n: number, dt: number, from: Vector3) {
    const r = this.random, p = this.p, x = this.geometry.attributes.position!.array as Float32Array, max = x.length / 3, box = this.geometry.boundingBox!;
    const { e, q, gv, head } = s, cosS = Math.cos(e.spread);
    for (let c = 0; c < n && this.alive < max; c++) {
      const i = this.alive++, k = i * S, y = 1 - r() * (1 - cosS), t = r() * 2 * Math.PI, rho = Math.sqrt(1 - y * y);
      v.set(rho * Math.cos(t), y, rho * Math.sin(t)).applyQuaternion(q).multiplyScalar(s.speed * (0.5 + r() / 2));
      p[k] = v.x; p[k + 1] = v.y; p[k + 2] = v.z; p[k + 3] = 0; p[k + 4] = e.life * (0.5 + r() / 2);
      p[k + 5] = gv[0]!; p[k + 6] = gv[1]!; p[k + 7] = gv[2]!; p[k + 8] = e.drag;
      p.set(head, k + 9);
      p[k + 32] = 0; p[k + 33] = 0; p[k + 34] = s.cell; p[k + 35] = s.streak;
      if (s.spin) { p[k + 33] = r() * 2 * Math.PI; p[k + 32] = (r() * 2 - 1) * s.spin; }
      const age = dt ? dt * (c + 0.5) / n : 0;
      w.copy(from).lerp(at, dt ? 1 - age / dt : 1);
      if (s.radius) { // a point in the ball: a direction and a cube-root radius
        const z = r() * 2 - 1, a = r() * 2 * Math.PI, rr = s.radius * Math.cbrt(r()), h = Math.sqrt(1 - z * z);
        w.x += rr * h * Math.cos(a); w.y += rr * z; w.z += rr * h * Math.sin(a);
      }
      x[i * 3] = w.x; x[i * 3 + 1] = w.y; x[i * 3 + 2] = w.z;
      if (age) this.step(i, age);
      this.write(i);
      box.expandByPoint(v.fromArray(x, i * 3));
    }
  }

  /** Ages, moves and slows particle `i` by `dt`; false when it has died. */
  private step(i: number, dt: number) {
    const p = this.p, k = i * S, x = this.geometry.attributes.position!.array as Float32Array;
    if ((p[k + 3]! += dt) >= p[k + 4]!) return false;
    const damp = Math.exp(-p[k + 8]! * dt);
    for (let j = 0; j < 3; j++) x[i * 3 + j]! += (p[k + j] = (p[k + j]! + p[k + 5 + j]! * dt) * damp) * dt;
    p[k + 33]! += p[k + 32]! * dt;
    return true;
  }

  /** Writes particle `i`'s colour, opacity, size, rotation, cell and velocity at its age into the drawn buffers. */
  private write(i: number) {
    const p = this.p, k = i * S, a = this.geometry.attributes, c = a.color!.array as Float32Array, fv = a.fxv!.array as Float32Array, fd = a.fxd!.array as Float32Array;
    const t = Math.min(1, p[k + 3]! / p[k + 4]!), nc = p[k + 9]!;
    if (nc < 2) { c[i * 4] = p[k + 10]!; c[i * 4 + 1] = p[k + 11]!; c[i * 4 + 2] = p[k + 12]!; }
    else {
      const f = t * (nc - 1), j = Math.min(nc - 2, f | 0), u = f - j, o = k + 10 + j * 3;
      for (let m = 0; m < 3; m++) c[i * 4 + m] = p[o + m]! + (p[o + 3 + m]! - p[o + m]!) * u;
    }
    c[i * 4 + 3] = at1(p, k + 28, p[k + 27]!, t);
    const size = fd[i * 3] = at1(p, k + 23, p[k + 22]!, t);
    fd[i * 3 + 1] = p[k + 33]!; fd[i * 3 + 2] = p[k + 34]!;
    fv[i * 4] = p[k]!; fv[i * 4 + 1] = p[k + 1]!; fv[i * 4 + 2] = p[k + 2]!; fv[i * 4 + 3] = p[k + 35]!;
    return size;
  }

  /** Runs the streams, then moves, ages and recolours every particle; a dead one takes the last live one's slot. Keeps
      the geometry's box on the live particles (empty when none is), so look sees where they are. */
  update(dt: number) {
    const p = this.p, g = this.geometry, pos = g.attributes.position!, x = pos.array as Float32Array, box = g.boundingBox!.makeEmpty();
    let sum = 0;
    for (let i = 0; i < this.alive; i++) {
      if (!this.step(i, dt)) {
        const last = --this.alive;
        p.copyWithin(i * S, last * S, last * S + S); x.copyWithin(i * 3, last * 3, last * 3 + 3);
        i--; continue;
      }
      sum += this.write(i);
      box.expandByPoint(v.fromArray(x, i * 3));
    }
    if (dt > 0) for (const st of this.streams) {
      const at = (st.at as Object3D).isObject3D ? this.worldToLocal((st.at as Object3D).getWorldPosition(st.cur)) : st.cur.copy(st.at as Vector3);
      if (!st.moved) { st.last.copy(at); st.moved = true; }
      for (let j = 0; j < st.spawns.length; j++) {
        const s = st.spawns[j]!, n = Math.floor(st.acc[j]! += st.rate * st.shares[j]! * dt);
        st.acc[j]! -= n;
        if (n) this.pool(s.add).spawn(at, s, n, dt, st.last);
      }
      st.last.copy(at);
    }
    if (this.alive) this.mean = (sum + 1e-9) / this.alive;
    g.boundingSphere = null; // recomputed when asked
    g.setDrawRange(0, this.alive);
    for (const name of ["position", "color", "fxv", "fxd"]) {
      const a = g.attributes[name] as BufferAttribute; a.clearUpdateRanges(); a.addUpdateRange(0, this.alive * a.itemSize); a.needsUpdate = true;
    }
    if (this.gpu && this.gpu !== "pending") {
      for (const b of this.gpu.buffers) { b.clearUpdateRanges(); b.addUpdateRange(0, this.alive * b.stride); b.needsUpdate = true; }
      const sp = this.gpu.sprite; sp.count = this.alive; sp.visible = this.alive > 0; sp.renderOrder = this.renderOrder;
    }
    this.other?.update(dt);
  }
}

export const burst = (o?: ConstructorParameters<typeof Burst>[0]) => new Burst(o);

/** A seeded shake that decays by `decay` per second. Call `update(dt)` after placing the object each frame. */
export function shake(o: Object3D, { seed = 1, decay = 6 } = {}) {
  const r = seeded(seed), off = new Vector3(), at = new Vector3();
  let amp = 0;
  return {
    kick(strength: number) { amp += strength; },
    update(dt: number) {
      if (o.position.equals(at)) o.position.sub(off); // not moved since our last offset: take it off first
      amp *= Math.exp(-decay * dt);
      at.copy(o.position).add(off.set(r() * 2 - 1, r() * 2 - 1, r() * 2 - 1).multiplyScalar(amp));
      o.position.copy(at);
    },
  };
}
