// The physics worker: one Rapier world (the deterministic build, so the same inputs give the same bytes on every run),
// driven only by messages. `init` builds the world from a body list; each `step` applies the inputs that came with it
// (bodies added and removed, velocities, impulses, teleports, character moves, joints made and broken, in the order
// queued), steps once at a fixed 1/60 s,
// answers the raycasts against the new state, drains the contact and sensor events and writes every listed body's
// position, rotation and velocity into the buffer it was handed, which goes back by transfer
// (no SharedArrayBuffer, which needs COOP/COEP headers that static hosts such as GitHub Pages cannot set).
// `snapshot`/`restore` use Rapier's own world serialization, deflated, so rewind covers physics: mesh and heightfield
// colliders and joints are inside it, and character controllers, which hold only settings, are made again from the body
// list after a restore. Nothing here reads time or
// Math.random. Loaded as a worker it answers messages in order; imported in the page, `createHandler()` gives the
// same handler for the client's no-worker fallback.
import RAPIER from "@dimforge/rapier3d-deterministic-compat";
import { STRIDE } from "./physics.ts";

export type Vec = { x: number; y: number; z: number };
/** One rigid body with one collider. `size` is half extents for a box ([h] for a cube), [radius] for a sphere and
 *  [halfHeight, radius] for a capsule along y; the other shapes take no size. `trimesh` collides with the triangles of
 *  `mesh` (vertices xyz in the body's frame, indices three per triangle; for fixed level geometry), `convex` with the
 *  hull of `mesh.vertices`, and `heightfield` with `heights`: `rows` x `cols` samples, row r along z and column c along x,
 *  `data[r * cols + c]` the height above the body at x = -width/2 + c * width/(cols-1), z = -depth/2 + r * depth/(rows-1).
 *  A kinematic body is velocity-based, moved by `linvel` inputs, except one with `controller`: a kinematic character moved
 *  by `move` inputs through Rapier's character controller. Sensors and bodies with `events` report contact start and
 *  end. `rot` is the starting rotation; friction (Rapier's default 0.5), restitution (0), density (1), damping (0) and
 *  `ccd` (off) are Rapier's own. */
export type BodySpec = {
  row: number; shape: "box" | "sphere" | "capsule" | "trimesh" | "convex" | "heightfield"; size?: number[]; type?: "dynamic" | "fixed" | "kinematic";
  mesh?: MeshData; heights?: Heights; controller?: Controller;
  pos: Vec; rot?: Vec & { w: number }; lockRotations?: boolean; sensor?: boolean; events?: boolean;
  friction?: number; restitution?: number; density?: number; linearDamping?: number; angularDamping?: number; ccd?: boolean;
};
export type MeshData = { vertices: ArrayLike<number>; indices?: ArrayLike<number> };
export type Heights = { rows: number; cols: number; data: ArrayLike<number>; width: number; depth: number };
/** Character controller settings: `offset` the gap kept from what it touches (0.01), `climb` the steepest slope it walks
 *  up and `slide` the gentlest it slides down, in radians (both π/4), `step` the highest step it climbs on its own (0.3,
 *  0 for none) with `stepWidth` free floor on top (0.1), `snap` how far down it sticks to the ground when walking off a
 *  bump or down a slope (0.2, 0 for none), and `push` whether it pushes dynamic bodies (true), as heavy as `mass` (its
 *  own body's mass by default). */
export type Controller = { offset?: number; climb?: number; slide?: number; step?: number; stepWidth?: number; snap?: number; push?: boolean; mass?: number };
/** A joint between the bodies in rows `a` and `b`, made where they are when it is made: `at` is the world point they
 *  share (default: a's centre) and `axis` the world axis a revolute joint turns about (default y). A revolute joint's
 *  `limits` are [min, max] radians of turn from where it was made; `collide: false` stops the two bodies colliding. */
export type JointSpec = { type: "fixed" | "revolute" | "spherical"; a: number; b: number; at?: Vec; axis?: Vec; limits?: [number, number]; collide?: boolean };
/** `move` is the translation a character wants this step; the controller corrects it against what is in the way. */
export type Input = ({ op: "linvel" | "impulse" | "teleport" | "move"; row: number } & Vec) | { op: "add"; body: BodySpec } | { op: "remove"; row: number }
  | { op: "joint"; joint: JointSpec } | { op: "unjoint"; a: number; b: number };
/** A ray from a fixed `origin`, or from the body in row `from` (plus `offset`) where it is after the step the ray is cast
 *  in. It ignores sensors and the body in row `exclude`, which defaults to `from`. */
export type RayQuery = { origin?: Vec; from?: number; offset?: Vec; dir: Vec; maxToi: number; exclude?: number };
/** The worker's body list, in buffer order; collider and body handles survive snapshots. Snapshots carry it. */
export type Entry = { row: number; body: number; collider: number; sensor: boolean; ctl?: Controller };
/** What a `move` did: the translation the controller allowed and whether the character ended it on the ground; null
 *  when the row has no character. */
export type Moved = { row: number; x: number; y: number; z: number; grounded: boolean } | null;
/** A contact or sensor overlap between the bodies in rows `a` and `b` that started (or ended) this step. */
export type Contact = { a: number; b: number; started: boolean; sensor: boolean };
export type Msg =
  | { type: "init"; bodies: BodySpec[]; gravity?: Vec }
  | { type: "step"; buf: Float32Array; inputs: Input[]; rays: RayQuery[] }
  | { type: "snapshot" }
  | { type: "restore"; world: Uint8Array; meta: Entry[] };
export type StepReply = { type: "step"; buf: Float32Array; hits: (number | null)[]; events: Contact[]; moves: Moved[] };
export type Reply = { type: "ready" } | StepReply | { type: "snapshot"; world: Uint8Array; meta: Entry[] } | { type: "restored" } | { type: "error"; message: string };

/** The bytes through a compression or decompression stream. */
const squeeze = async (bytes: Uint8Array, through: CompressionStream | DecompressionStream) =>
  new Uint8Array(await new Response(new Blob([bytes as BlobPart]).stream().pipeThrough(through)).arrayBuffer());

type Quat = Vec & { w: number };
const f32 = (a: ArrayLike<number>) => a instanceof Float32Array ? a : Float32Array.from(a);
/** v turned by q, or by q's inverse with `inv`. */
const turn = (q: Quat, v: Vec, inv = false): Vec => {
  const s = inv ? -1 : 1, x = q.x * s, y = q.y * s, z = q.z * s, w = q.w;
  const tx = 2 * (y * v.z - z * v.y), ty = 2 * (z * v.x - x * v.z), tz = 2 * (x * v.y - y * v.x);
  return { x: v.x + w * tx + y * tz - z * ty, y: v.y + w * ty + z * tx - x * tz, z: v.z + w * tz + x * ty - y * tx };
};
/** The quaternion product a · b, with a conjugated by `inv`. */
const qmul = (a: Quat, b: Quat, inv = false): Quat => {
  const s = inv ? -1 : 1, ax = a.x * s, ay = a.y * s, az = a.z * s, aw = a.w;
  return { x: aw * b.x + ax * b.w + ay * b.z - az * b.y, y: aw * b.y - ax * b.z + ay * b.w + az * b.x, z: aw * b.z + ax * b.y - ay * b.x + az * b.w, w: aw * b.w - ax * b.x - ay * b.y - az * b.z };
};
const sub = (a: Vec, b: Vec): Vec => ({ x: a.x - b.x, y: a.y - b.y, z: a.z - b.z });
const PI4 = Math.PI / 4;

/** The collider for a body's shape. */
function shape(b: BodySpec): RAPIER.ColliderDesc {
  const need = <T>(v: T | undefined, what: string): T => { if (!v) throw new Error(`row ${b.row}: a ${b.shape} body needs ${what}`); return v; };
  if (b.shape === "trimesh") {
    const m = need(b.mesh, "mesh: { vertices, indices }"), ix = need(m.indices, "mesh.indices");
    // Merges the vertices a GLB splits at UV seams and smooths contacts across shared edges, so a ball rolls over them.
    // Two-sided: with FIX_INTERNAL_EDGES alone a triangle wound the other way (a mirrored mesh) let bodies fall through.
    return RAPIER.ColliderDesc.trimesh(f32(m.vertices), ix instanceof Uint32Array ? ix : Uint32Array.from(ix), RAPIER.TriMeshFlags.FIX_INTERNAL_EDGES_TWO_SIDED);
  }
  if (b.shape === "convex") {
    const d = RAPIER.ColliderDesc.convexHull(f32(need(b.mesh, "mesh: { vertices }").vertices));
    if (!d) throw new Error(`row ${b.row}: no convex hull for these points (fewer than four, or all on one plane)`);
    return d;
  }
  if (b.shape === "heightfield") {
    const { rows, cols, data, width, depth } = need(b.heights, "heights: { rows, cols, data, width, depth }");
    if (!(rows >= 2 && cols >= 2) || data.length !== rows * cols) throw new Error(`row ${b.row}: heights needs rows, cols >= 2 and rows * cols values (${data.length} for ${rows} x ${cols})`);
    const h = new Float32Array(rows * cols); // Rapier's is column-major
    for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) h[c * rows + r] = data[r * cols + c];
    return RAPIER.ColliderDesc.heightfield(rows - 1, cols - 1, h, { x: width, y: 1, z: depth }, RAPIER.HeightFieldFlags.FIX_INTERNAL_EDGES);
  }
  const [x, y = x, z = x] = need(b.size, "size");
  return b.shape === "sphere" ? RAPIER.ColliderDesc.ball(x) : b.shape === "capsule" ? RAPIER.ColliderDesc.capsule(x, y) : RAPIER.ColliderDesc.cuboid(x, y, z);
}

/** A message handler with its own world. Messages must be handled one at a time, in order. */
export function createHandler() {
  let world!: RAPIER.World, queue!: RAPIER.EventQueue, list: Entry[] = [], bodies: RAPIER.RigidBody[] = [];
  const ctls = new Map<number, RAPIER.KinematicCharacterController>(); // row to its character controller
  const tv = { x: 0, y: 0, z: 0 }, qv = { x: 0, y: 0, z: 0, w: 1 }, lv = { x: 0, y: 0, z: 0 };
  const index = new Map<number, number>(), rowOf = new Map<number, number>(); // row to list index; collider to row
  const link = (e: Entry, i: number) => { bodies[i] = world.bodies.get(e.body)!; index.set(e.row, i); rowOf.set(e.collider, e.row); };
  const relink = () => { bodies = []; index.clear(); rowOf.clear(); list.forEach(link); };
  // A row can name a body removed earlier in the same step (an enemy that casts a ray, or is pushed, the frame it dies):
  // inputs and rays for it are skipped, not thrown, since one throw used to stop physics, and the game, for good.
  const body = (row: number | undefined): RAPIER.RigidBody | undefined => {
    const i = row === undefined ? undefined : index.get(row);
    return i === undefined ? undefined : bodies[i];
  };
  const add = (b: BodySpec) => {
    if (index.has(b.row)) throw new Error(`row ${b.row} already has a physics body`);
    const cd = shape(b); // first: a shape that throws leaves no body behind
    const d = b.controller ? RAPIER.RigidBodyDesc.kinematicPositionBased() : b.type === "fixed" ? RAPIER.RigidBodyDesc.fixed()
      : b.type === "kinematic" ? RAPIER.RigidBodyDesc.kinematicVelocityBased() : RAPIER.RigidBodyDesc.dynamic();
    d.setTranslation(b.pos.x, b.pos.y, b.pos.z);
    if (b.rot) d.setRotation(b.rot);
    if (b.lockRotations) d.lockRotations();
    if (b.linearDamping !== undefined) d.setLinearDamping(b.linearDamping);
    if (b.angularDamping !== undefined) d.setAngularDamping(b.angularDamping);
    if (b.ccd) d.setCcdEnabled(true);
    const rb = world.createRigidBody(d);
    if (b.sensor) cd.setSensor(true);
    if (b.friction !== undefined) cd.setFriction(b.friction);
    if (b.restitution !== undefined) cd.setRestitution(b.restitution);
    if (b.density !== undefined) cd.setDensity(b.density);
    if (b.sensor || b.events) cd.setActiveEvents(RAPIER.ActiveEvents.COLLISION_EVENTS);
    // a character touches fixed and kinematic bodies too, so a fixed sensor (a coin, a goal) sees it walk in
    if (b.controller) cd.setActiveCollisionTypes(RAPIER.ActiveCollisionTypes.DEFAULT | RAPIER.ActiveCollisionTypes.KINEMATIC_FIXED | RAPIER.ActiveCollisionTypes.KINEMATIC_KINEMATIC);
    const e: Entry = { row: b.row, body: rb.handle, collider: world.createCollider(cd, rb).handle, sensor: !!b.sensor, ...b.controller && { ctl: b.controller } };
    link(e, list.push(e) - 1);
    if (e.ctl) control(e);
  };
  const control = ({ row, ctl: c = {} }: Entry) => {
    const k = world.createCharacterController(c.offset ?? 0.01), step = c.step ?? 0.3, snap = c.snap ?? 0.2;
    k.setUp({ x: 0, y: 1, z: 0 });
    k.setMaxSlopeClimbAngle(c.climb ?? PI4);
    k.setMinSlopeSlideAngle(c.slide ?? PI4);
    k.setSlideEnabled(true);
    if (step > 0) k.enableAutostep(step, c.stepWidth ?? 0.1, false); else k.disableAutostep();
    if (snap > 0) k.enableSnapToGround(snap); else k.disableSnapToGround();
    k.setApplyImpulsesToDynamicBodies(c.push ?? true);
    if (c.mass !== undefined) k.setCharacterMass(c.mass);
    ctls.set(row, k);
  };
  // Body positions set since the last step (teleports, adds) reach the colliders a character's move tests against.
  let moved = false;
  const hit = new RAPIER.CharacterCollision();
  const move = (row: number, v: Vec): Moved => {
    const rb = body(row), k = ctls.get(row);
    if (!rb || !k) return null;
    if (moved) { world.propagateModifiedBodyPositionsToColliders(); moved = false; }
    k.computeColliderMovement(world.getCollider(list[index.get(row)!].collider), v, RAPIER.QueryFilterFlags.EXCLUDE_SENSORS);
    const m = k.computedMovement(), t = rb.translation();
    rb.setNextKinematicTranslation({ x: t.x + m.x, y: t.y + m.y, z: t.z + m.z });
    // Rapier counts a slope too steep to climb as ground, so a game that stops falling while grounded stuck to it:
    // grounded here needs a touch this move on ground it could walk up, or none at all (snapped down onto it).
    let grounded = k.computedGrounded();
    const n = k.numComputedCollisions();
    if (grounded && n) {
      const flat = Math.cos(k.maxSlopeClimbAngle()) - 1e-4;
      grounded = false;
      for (let i = 0; i < n && !grounded; i++) grounded = k.computedCollision(i, hit)!.normal1.y >= flat; // the ground's normal
    }
    return { row, x: m.x, y: m.y, z: m.z, grounded };
  };
  // Made where the two bodies are now, so the joint holds them as they stand.
  const joint = (j: JointSpec) => {
    const b1 = body(j.a), b2 = body(j.b);
    if (!b1 || !b2) return;
    const p1 = b1.translation(), q1 = b1.rotation(), p2 = b2.translation(), q2 = b2.rotation(), at = j.at ?? p1;
    const a1 = turn(q1, sub(at, p1), true), a2 = turn(q2, sub(at, p2), true);
    let d: RAPIER.JointData;
    if (j.type === "fixed") d = RAPIER.JointData.fixed(a1, { x: -q1.x, y: -q1.y, z: -q1.z, w: q1.w }, a2, { x: -q2.x, y: -q2.y, z: -q2.z, w: q2.w });
    else if (j.type === "spherical") d = RAPIER.JointData.spherical(a1, a2);
    else d = RAPIER.JointData.revolute(a1, a2, { x: 1, y: 0, z: 0 }); // its frames are set below
    const made = world.createImpulseJoint(d, b1, b2, true);
    if (j.type === "revolute") {
      // Both bodies' joint frames are set to one world frame whose x is the axis, so the hinge's angle is 0 as made
      // and `limits` count from there; the frames Rapier derives from the two local axes differ once a body is turned.
      const ax = j.axis ?? { x: 0, y: 1, z: 0 }, n = Math.hypot(ax.x, ax.y, ax.z) || 1, u = { x: ax.x / n, y: ax.y / n, z: ax.z / n };
      const r = u.x < -0.999999 ? { x: 0, y: 1, z: 0, w: 0 } : { x: 0, y: -u.z, z: u.y, w: 1 + u.x }, rn = Math.hypot(r.x, r.y, r.z, r.w);
      const frame = { x: r.x / rn, y: r.y / rn, z: r.z / rn, w: r.w / rn };
      made.setFrameX1(qmul(q1, frame, true)); made.setFrameX2(qmul(q2, frame, true));
      // set on the joint: limits on the JointData are not applied in this build
      if (j.limits) (made as RAPIER.RevoluteImpulseJoint).setLimits(j.limits[0], j.limits[1]);
    }
    if (j.collide === false) made.setContactsEnabled(false);
  };
  const unjoint = (a: number, b: number) => {
    const b1 = body(a), b2 = body(b), gone: RAPIER.ImpulseJoint[] = [];
    if (!b1 || !b2) return;
    world.impulseJoints.forEach(j => {
      const h1 = j.body1().handle, h2 = j.body2().handle;
      if ((h1 === b1.handle && h2 === b2.handle) || (h1 === b2.handle && h2 === b1.handle)) gone.push(j);
    });
    for (const j of gone) world.removeImpulseJoint(j, true);
  };
  // A removed body leaves a hole that the end of the inputs closes in one pass: a splice and relink per remove made
  // clearing 3,000 bodies take 200 ms. Indices of the others stay valid meanwhile, and adds go on the end.
  let holes = false;
  const remove = (row: number) => {
    const rb = body(row);
    if (!rb) return; // removed already
    const k = ctls.get(row);
    if (k) { world.removeCharacterController(k); ctls.delete(row); }
    world.removeRigidBody(rb); // and its joints
    const i = index.get(row)!;
    list[i] = null!; index.delete(row);
    holes = true;
  };

  return async function handle(m: Msg): Promise<[Reply, Transferable[]]> {
    switch (m.type) {
      case "init": {
        await RAPIER.init();
        world = new RAPIER.World(m.gravity ?? { x: 0, y: -9.81, z: 0 });
        world.timestep = 1 / 60;
        queue = new RAPIER.EventQueue(true);
        m.bodies.forEach(add);
        return [{ type: "ready" }, []];
      }
      case "step": {
        const moves: Moved[] = [];
        for (const i of m.inputs) {
          if (i.op === "add") { add(i.body); moved = true; continue; }
          if (i.op === "remove") { remove(i.row); continue; }
          if (i.op === "joint") { joint(i.joint); continue; }
          if (i.op === "unjoint") { unjoint(i.a, i.b); continue; }
          const v = { x: i.x, y: i.y, z: i.z };
          if (i.op === "move") { moves.push(move(i.row, v)); continue; }
          const rb = body(i.row);
          if (!rb) continue;
          if (i.op === "linvel") rb.setLinvel(v, true);
          else if (i.op === "impulse") rb.applyImpulse(v, true);
          else { rb.setTranslation(v, true); moved = true; }
        }
        moved = false;
        if (holes) { holes = false; list = list.filter(Boolean); relink(); }
        world.step(queue);
        // Sensors are left out: a ground check that lands on a goal trigger is almost always a bug.
        const hits = m.rays.map(r => {
          const from = body(r.from);
          if (r.from !== undefined && !from) return null; // cast from a body that is gone: no hit
          const t = from ? from.translation() : r.origin!, d = r.offset, ex = r.exclude ?? r.from;
          const origin = d ? { x: t.x + d.x, y: t.y + d.y, z: t.z + d.z } : t;
          const hit = world.castRay(new RAPIER.Ray(origin, r.dir), r.maxToi, true, RAPIER.QueryFilterFlags.EXCLUDE_SENSORS,
            undefined, undefined, body(ex));
          return hit ? rowOf.get(hit.collider.handle) ?? null : null;
        });
        // A removed body's last contacts end with it and are not reported.
        const events: Contact[] = [];
        queue.drainCollisionEvents((h1, h2, started) => {
          const a = rowOf.get(h1), b = rowOf.get(h2);
          if (a !== undefined && b !== undefined) events.push({ a, b, started, sensor: list[index.get(a)!].sensor || list[index.get(b)!].sensor });
        });
        const f = m.buf;
        // read into three reused objects: translation(), rotation() and linvel() each allocate one per body otherwise
        for (let i = 0, o = 0; i < bodies.length; i++, o += STRIDE) {
          const rb = bodies[i], t = rb.translation(tv), q = rb.rotation(qv), v = rb.linvel(lv);
          f[o] = t.x; f[o + 1] = t.y; f[o + 2] = t.z;
          f[o + 3] = q.x; f[o + 4] = q.y; f[o + 5] = q.z; f[o + 6] = q.w;
          f[o + 7] = v.x; f[o + 8] = v.y; f[o + 9] = v.z;
        }
        return [{ type: "step", buf: f, hits, events, moves }, [f.buffer]];
      }
      case "snapshot": {
        // deflated here, off the main thread: a world snapshot is about 60% zero bytes (1,000 bodies: 3.6 MB → about
        // 0.7 MB), so rewind keeps about 5× more snapshots under its cap and back() replays about 5× fewer frames
        const data = await squeeze(world.takeSnapshot(), new CompressionStream("deflate-raw"));
        return [{ type: "snapshot", world: data, meta: list.map(e => ({ ...e })) }, [data.buffer]];
      }
      case "restore": {
        const data = await squeeze(m.world, new DecompressionStream("deflate-raw"));
        world.free(); // and its character controllers
        ctls.clear();
        world = RAPIER.World.restoreSnapshot(data);
        world.timestep = 1 / 60;
        queue.clear();
        list = m.meta.map(e => ({ ...e }));
        relink();
        for (const e of list) if (e.ctl) control(e);
        return [{ type: "restored" }, []];
      }
    }
  };
}

declare const WorkerGlobalScope: undefined | (new () => unknown);
// Bun's workers have no WorkerGlobalScope, so they are told apart by Bun.isMainThread.
// Skip auto-installing self.onmessage when imported in-page (`__paprikaInPage`) or from another browser worker.
const inWorker = typeof WorkerGlobalScope !== "undefined" ? self instanceof WorkerGlobalScope : (globalThis as { Bun?: { isMainThread: boolean } }).Bun?.isMainThread === false;
const inPageLoad = !!(globalThis as { __paprikaInPage?: number }).__paprikaInPage;
const isWorkerEntry = typeof WorkerGlobalScope === "undefined" || !globalThis.location?.href || globalThis.location.href === import.meta.url;
if (inWorker && !inPageLoad && isWorkerEntry) {
  const handle = createHandler();
  let chain = Promise.resolve();
  self.onmessage = (e: MessageEvent<Msg>) => {
    chain = chain.then(() => handle(e.data)).then(
      ([r, t]) => postMessage(r, { transfer: t }),
      (err: Error) => postMessage({ type: "error", message: String(err?.message ?? err) } satisfies Reply));
  };
}
