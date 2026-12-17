# game-state

The skill's game-state library: state in typed arrays, a generated `window.__game`, rewind, and Rapier in a worker (`state/` in the plugin). SKILL.md says when to use it.

game-state writes `window.__game` for you. Copy its files first, as SKILL.md says; import from `./game-state.js`; `three` stays the game's own import.

```js
import { createState, list, physics, loop } from './game-state.js';
const state = createState({                       // the observe() schema's shape, with defaults: observe() is state.toJSON()
  player: { x: 0, y: 0, z: 0, vx: 0, vy: 0, vz: 0, grounded: false },
  platforms: list(256, { x: 0, y: 0, z: 0, w: 1, h: 1, d: 1 }), // list(capacity, item defaults): numbers and booleans only
  coins: list(256, { x: 0, y: 0, z: 0 }),
  collected: 0, won: false,
  held: { left: false, right: false, jump: false }, // held keys live in the state too; extra keys beside the schema's are fine
});
// read and write it in that shape: state.player.x += 1; const c = state.coins.push({ x: 3 }); state.coins.remove(c);
const world = await physics(state, {              // Rapier, in a worker; leave physics out if the game needs none
  player: { size: [0.6, 1.8, 0.6], lockRotations: true }, // FULL sizes, as three.js: box [w, h, d], sphere [diameter], capsule [height, diameter]
  platforms: { size: p => [p.w, p.h, p.d], type: 'fixed' },
  coins: { shape: 'sphere', size: [0.8], sensor: true },
});
const game = loop({ state, physics: world, tick, render, describe });
// mounting it again (a hot reload, a React effect's cleanup, a restart that rebuilds the game): end this one first
import.meta.hot?.dispose(() => { game.stop(); world.close(); });
```

- `tick(inputs)` is the game's rules for one frame. `inputs` are the key events since the last frame (`{ key }` on press, `{ key, down: false }` on release, `key` being the `event.code`: `KeyW`, `Space`, `ArrowLeft`, whatever Shift or the layout; a held key's repeats are no new press) and `act()` objects. Read and write only `state` and `world`. Use `state.random()`, never `Math.random`. `tick` runs once per 1/60 s of game time whatever the display's rate (twice a frame at 30 fps, every other frame at 120), so treat one tick as 1/60 s and never read time. Only the first tick of a frame gets that frame's inputs.
- Lists iterate in order and have `length`, `at(i)`, `push(item)` (returns the item) and `remove(item)`; spread one (`[...state.coins]`) to `map` or `filter`. Removing the current item inside `for (const c of state.coins)` is safe.
- A body's options beside `shape` and `size`: `type` (`'dynamic'` by default, `'fixed'`, or `'kinematic'`, moved by `setVelocity`), `lockRotations`, `sensor`, `events`, and Rapier's own `friction` (default 0.5), `restitution` (0), `density` (1), `linearDamping` and `angularDamping` (0) and `ccd` (off; turn it on for a fast, small body that would pass through a thin wall).
- Shapes beside box, sphere and capsule: `shape: 'trimesh'` with `mesh: trimesh(gltf.scene)` (every mesh under it, world-transformed: give the body the origin) for a fixed level, `shape: 'convex'` with `mesh` (its hull) for a rock that moves, and `shape: 'heightfield'` with `heights: heightfield(land, 128)` (fx's `field()`, or `heightfield((x, z) => y, 128, [x0, z0, x1, z1])`; the body sits at the area's centre). `trimesh` and `heightfield` are imported from `./game-state.js`. Each new shape is saved in every rewind snapshot, so a level trimesh of 20,000 triangles adds about 1 MB to each one: collide with a simplified mesh.
- A character: give its key `controller: {}` (a kinematic capsule; options `climb` and `slide` in radians, both π/4, `step` 0.3, `snap` 0.2, `push` true, `offset` 0.01) and call `world.move(item, { x, y, z })` once a tick with the move it wants. The controller climbs steps and gentle slopes, slides down steep ones and pushes dynamic bodies; it adds no gravity, and the next step writes the item's `grounded` (true only on ground it could walk up) and its `vx/vy/vz` as moved. `world.moves` lists what each move did.
- Joints: `world.joint(a, b, { type, at, axis, limits, collide })` joins two items as they stand: `'fixed'` welds them, `'revolute'` hinges them about the world `axis` through the world point `at` (`limits: [min, max]` radians from where it was made), `'spherical'` swings freely about `at`. `world.unjoint(a, b)` breaks it; removing either body does too.

```js
const world = await physics(state, {
  level: { shape: 'trimesh', mesh: trimesh(gltf.scene), type: 'fixed' },
  player: { shape: 'capsule', size: [1.8, 0.6], controller: {} },
});
function tick(inputs) {                           // walk with held keys, fall while not grounded
  const p = state.player, vy = (p.grounded ? (state.held.jump ? 6 : 0) : p.vy) - 9.81 / 60;
  world.move(p, { x: dx * 4 / 60, y: vy / 60, z: dz * 4 / 60 });
}
```
- Bodies follow their item's `x/y/z`, `vx/vy/vz` and `qx/qy/qz/qw` when it has them, and start at the item's rotation, so a fixed ramp can be tilted; `push` and `remove` on a bound list add and remove bodies. `world.setVelocity(item, v)`, `world.impulse(item, v)`, `world.teleport(item, p)`. `world.events` lists the step's sensor overlaps, and contacts of bodies given `events: true`, as `{ a, b, started, sensor }` with items, so `e.a === state.player` works. `world.ray({ from: item, dir, maxToi })` is answered next frame in `world.hits` (an item or null), in the order queued.
- `render()` draws from the state each frame. Give meshes names, as usual. On a 100 or 120 Hz display some frames run no tick, so what is drawn straight from the state stutters: for what the player watches move, keep `const pose = game.between(() => [p.x, p.y, p.z])` from what `loop` returned and draw `pose()` in `render`. It is between the last two ticks, and exactly the newest one on the harness's clock.
- Call `loop` before any `renderer.compileAsync`: the first frame draws the plain scene, and the effects (`water()`, `foliage()`, `post()`, scan materials, a noise sky) join after it from `render`, each batch compiled with `compileAsync` and added when it resolves, never awaited before `loop` nor held with `__clock.hold` (`optimize.md`, Load time).
- Measure the staged load cold with `perf` or `open` and `network: "broadband"` (20 Mbps, 40 ms, no cache; `{ downKbps, upKbps, latencyMs }` for another), never a hand-written throttle: the first-visit line gives the first scene frame, the bytes before it, and whether a software renderer drew it (then only the bytes count).
- A river's `water({ flow })` moves what `float()` holds, so float logs, boats and the player's raft in `tick` (once a tick, after `water.update(seconds)` with the game's seconds kept in the store, ticks / 60), copy their x, z into the store, and keep that drift out of `render`; `water.current(x, z)` gives a raft's steering or a paddle the current to work against. A floating thing with its own physics body takes `drift: 0` and the current as a force instead.
- `loop` sets `window.__game`, listens for keys, and keeps a short rewind in memory: `back(n)` on what it returns. `stop()` on it ends that loop (its frames, its key listeners, and `window.__game` if a newer loop has not taken it; safe to call twice, and from inside `tick`, which is then the last thing it runs), so a game mounted again never ticks or takes a key twice; `world.close()` after it ends the physics, which `stop()` leaves open and ready for a `loop` mounted on it next. `setState` on a body's `x/y/z` teleports it and stops it, unless the same state gives `vx/vy/vz`. Nothing is written to disk.

## Headless simulation in Bun

`headless({ state, physics, tick, describe, capBytes })` runs the same `createState`, `physics`, and `tick` code in Bun or Node without `requestAnimationFrame`, DOM listeners, `reportError`, or `globalThis.__game`:

```js
import { headless } from './game-state.js';
import { createSim } from './sim.js';

const { state, world, tick, describe } = await createSim({ worker: false, onError: 'throw' });
const sim = headless({ state, physics: world, tick, describe, capBytes: 0 });
sim.act({ key: 'ArrowRight' });
await sim.step(60); // 60 fixed 1/60 s ticks
console.log(sim.observe());
sim.stop();
world?.close();
```

- Pass `{ worker: false, onError: 'throw' }` to `physics()` in Bun so Rapier runs in-process (safe inside parallel Bun `Worker`s without clobbering `self.onmessage`) and surfaces step failures from `step()`.
- Omit `capBytes` (or pass `capBytes > 0`) when you need `await sim.back(n)` rewind; pass `capBytes: 0` to skip snapshotting and input logging for fast rollouts or sweeps.
- Typed-array arithmetic, `state.random()`, and Rapier WASM match byte-for-byte between Bun and Chrome; standard JS transcendental math (`Math.sin`, `Math.cos`, `Math.atan2`, `Math.exp`, `Math.pow`) can differ by 1 ULP between V8 and JavaScriptCore.

## Its Rapier and the project's

Its `physics()` runs its own Rapier (`@dimforge/rapier3d-deterministic-compat` 0.21.0) in a worker file of 4.4 MB the game ships; `templates/rapier.ts` instead uses the project's own `@dimforge/rapier3d-compat` on the main thread, for a game that needs neither rewind nor a worker. The two are separate copies, so the project's version need not match the worker's. In a plain page, map it with `"@dimforge/rapier3d-compat": "./node_modules/@dimforge/rapier3d-compat/dist/rapier.mjs"` (the file in 0.20 and 0.21; 0.19 has `rapier.mjs` at its root, and any version's package.json names it in `module`), then `import RAPIER from "@dimforge/rapier3d-compat"; await RAPIER.init();`. Before using Rapier's character controller (moving platforms, a capsule that will not move), read the note at the top of `templates/rapier.ts`.
