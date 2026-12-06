# Libraries to import instead of writing

Some jobs have a small, permissively licensed library that does them better than code written for one game. Import it
through the page's import map (or the project's package manager), keep `three` the page's own, and name what it draws so
`look` lists it. Each line says which renderer it works on: checked in paprika3d's headless Chrome on three r186.

| Job | Import | Licence | Renderer |
|---|---|---|---|
| Raycasts and collision against big meshes (picking, line of sight, feet on a level mesh) | `three-mesh-bvh` | MIT | either: it runs on the CPU |
| Crisp text in the scene (signs, labels, damage numbers) | `troika-three-text` | MIT | WebGLRenderer only |
| 3D titles, or any text on a WebGPURenderer | three's `TextGeometry` (`three/addons/geometries/TextGeometry.js`) | MIT | either |
| Tweens with chaining and easing (UI, doors, pick-ups) | `@tweenjs/tween.js` | MIT | either |
| Vehicles, ragdolls, soft bodies | `jolt-physics` (JoltPhysics.js) | MIT | either |

**Fast raycasts.** Patch once, build a tree per geometry, and ask for the first hit only:

```js
import { computeBoundsTree, disposeBoundsTree, acceleratedRaycast } from "three-mesh-bvh";
THREE.BufferGeometry.prototype.computeBoundsTree = computeBoundsTree;
THREE.BufferGeometry.prototype.disposeBoundsTree = disposeBoundsTree;
THREE.Mesh.prototype.raycast = acceleratedRaycast;
level.traverse(o => o.isMesh && o.geometry.computeBoundsTree());   // once, after loading; again if the geometry changes
raycaster.firstHitOnly = true;
```

2,000 rays against a 51,200-triangle mesh took 4.5 ms with it. Use it when a ray hits meshes over a few thousand
triangles every frame; a handful of boxes needs nothing.

**Text.** `troika-three-text`'s `Text` is a mesh: set `text`, `fontSize`, `color`, `anchorX`, then `sync()`. On a
WebGPURenderer it draws a solid rectangle instead of the glyphs, so a WebGPU page uses `TextGeometry` with a
`FontLoader` font (extruded, lit like any mesh) or a canvas texture on a plane (fx's `tex`).

**Tweens.** For one value over time, a lerp driven by the game's own clock is enough. A tween library earns its import
for chains and sequences; step it from the game loop with the game's time (`group.update(t * 1000)`), never wall time,
so the harness's paused clock replays it. GSAP's licence is its own "no charge" licence, not an open source one: prefer
tween.js in anything that ships. Crossfading character animations needs no library: `AnimationMixer` actions'
`crossFadeTo(next, 0.3, false)`.

## Fluids

Pick by what the player sees, and by the renderer:

| What | How | Renderer | Start from |
|---|---|---|---|
| Waves on a sea, lake or river that boats ride | fx's `water()` | either | `fx.md` |
| Splashes and wakes rippling across a pool | a heightfield wave simulation | WebGL 2: `GPUComputationRenderer`; WebGPU: compute | three's `webgl_gpgpu_water` / `webgpu_compute_water` examples |
| Smoke or dye swirling in a 2D plane (a menu, a screen, a top-down game) | a grid Navier-Stokes simulation in render targets | either, cheap enough for phones at low resolution | PavelDoGreat/WebGL-Fluid-Simulation (MIT) |
| Liquid as particles (pouring, sloshing) | SPH / MLS-MPM in compute shaders | WebGPU only; desktop GPUs | three's `webgpu_compute_particles_fluid` |
| Fire, smoke or clouds as a volume | raymarched 3D noise | WebGPU (or WebGL 2 for clouds) | three's `webgpu_volume_fire`, `webgl_volume_cloud` |

Rain and snow are particles, not fluids (`webgpu_compute_particles_rain`, `_snow`, or fx's `burst`). Read but do not
copy GPL code (haxiomic/GPU-Fluid-Experiments is GPL-3.0) or code with no licence file; three.js's examples are MIT.
A simulation runs in fixed steps from the game loop, so the harness's paused clock gives the same frames every run;
check it with `look` after a few steps and its frame cost with `perf`.
