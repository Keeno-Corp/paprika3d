---
name: procedural-ik
description: "Zero-rig procedural articulated 3D creatures in three.js: analytic 2-bone/3-bone IK legs, wave/tripod gait controller and terrain raycast stepping. Use for spiders, mechs, walkers or IK creatures."
license: MIT
compatibility: >-
  Runs in any browser with WebGL2 (three.js r187 from jsDelivr through an import map). Zero build step or packages
  required. With paprika3d, open, look, interact, observe, eval and perf verify the scene.
metadata:
  author: paprika3d
  based-on: "threejs-procedural-spider by Majid Manzarpour (majidmanzarpour/threejs-procedural-spider, MIT)"
  sources: "https://github.com/majidmanzarpour/threejs-procedural-spider (commit 763f814, 2026-06-26)"
---

# Procedural IK Creatures

> Built on **threejs-procedural-spider** by Majid Manzarpour
> ([majidmanzarpour/threejs-procedural-spider](https://github.com/majidmanzarpour/threejs-procedural-spider), MIT),
> licence `LICENSE`.
>
> paprika3d's changes: extracted the analytic and decomposed two-bone/three-bone leg IK solvers, Cruse-rule gait
> scheduler, second-order spring suspension, analytic collider + terrain foothold probing, pedicel waist articulation
> and Verlet antennae into a reusable ES module (`templates/ik-creature.js`) supporting both an 8-leg arachnid and a
> 4-leg quadruped walker, paired with a sunlit rocky terrain demo (`templates/index.html`) using `event.code` controls,
> `THREE.PCFShadowMap`, `OrbitControls` and a `window.__game` bridge. Section 0 and `quality-bar.jpg` are paprika3d's.

![Procedural IK spider and quadruped walker on sunlit rocky terrain](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Copy the template.** Copy `templates/ik-creature.js`, `templates/index.html` and this folder's `LICENSE` into the
  project. The creature starts walking on load under autopilot (`autopilot: true`) across bumpy rocky terrain with
  real foot targets, springy pitch/roll suspension and soft shadows.
- **See it.** Call `open` with the project as `cwd` and `index.html` as `url`, then `look`. Verify feet plant cleanly
  on the rocky surface and boulders without sinking into the ground or floating above it, and that the legs bend
  naturally at the knee/ankle joints.
- **Test locomotion and mode switching.** Call `interact` with `{ wait: 45 }` and `look: true` to confirm the creature
  advances across terrain while cycling planted and swinging legs (`legContacts`). Send `{ key: "KeyM" }` to switch
  between the 8-leg `'spider'` and 4-leg `'walker'`, `{ key: "KeyP" }` to toggle autopilot, `{ key: "KeyW", down: true }`
  with `{ wait: 30 }` to verify manual WASD steering, and `{ key: "Space" }` to pause.
- **Inspect state.** `observe` reads `mode`, `pos`, `autopilot`, `paused`, `gaitSpeed`, `legContacts` (`{ planted, total }`)
  and `camera` (`{ azimuth, polar, distance }`). Use `setState` to place the creature on a specific boulder or switch
  modes for close-up inspection.

## 1. Architecture of `templates/ik-creature.js`

1. **Two-bone and three-bone IK solvers.**
   - `twoBoneKnee(root, target, l1, l2, poleDir, out)`: classic law-of-cosines analytic 2-bone IK solving the knee
     position toward `poleDir`.
   - `twoBoneKneeDecomposed(root, target, l1, l2, poleDir, restAxis, out)`: length-then-aim decomposed IK (after Kiaran
     Ritchie). Poses the bent chain along the limb's canonical `restAxis` first, then rotates it onto the target ray
     about the hip socket, producing organic base-driven leg arcs.
   - **Three-bone foot chain**: each leg lifts an `ankle` point along the terrain surface normal (`surfN`) by `tarsus`,
     solves `hip -> knee -> ankle` with 2-bone IK, and connects `ankle -> foot` vertically onto the ground contact.
2. **Cruse-rule gait coordination.**
   - Every leg tracks a local `home` stance, angular sector limits (`cw`, `ccw`), radial reach band (`rMin`, `rMax`)
     and phase offset (`off`).
   - A leg requests a step when its gait phase crosses `duty`, its planted foot drifts farther than `stepThresh` from
     home, it leaves its angular/reach sector, or an obstacle occludes the leg chord.
   - **Cruse Rule 1** forbids adjacent legs from lifting simultaneously (unless an emergency over-extension or occlusion
     triggers), guaranteeing a stable tripod/tetrapod support polygon at all times.
   - Stepping feet follow a smoothstep horizontal trajectory with an adaptive parabolic vertical lift that clears rocks
     along the swing chord.
3. **Body suspension, terrain conformance and waist flex.**
   - The planted feet define a Newell support-plane normal (`feetN`), blended with the terrain normal below the torso so
     the body pitches and rolls over ridges and boulders.
   - `SecondOrderSpring` drives vertical suspension heave from active step count and gait phase.
   - The rear abdomen pivots at a local `PEDICEL` hinge and lags behind terrain pitch changes so the body folds over
     crests instead of riding like a rigid box.
4. **Pluggable `SurfaceWorld`.**
   - Supports closed-form analytic heightfields (`heightAt`, `normalAt`), analytic sphere/box colliders (`addSphere`,
     `addBox`) with collision-avoiding knee swivel search, and optional `THREE.Mesh` raycasting (`meshes`).

## 2. Quick integration snippet

```js
import { ProceduralCreature, SurfaceWorld } from './ik-creature.js';

const surface = new SurfaceWorld({
  heightAt: (x, z) => 0.8 * Math.sin(x * 0.15) * Math.cos(z * 0.15),
  bounds: 40,
});
surface.addSphere(new THREE.Vector3(3, 0.5, 2), 1.1);

const creature = new ProceduralCreature(scene, surface, {
  mode: 'spider', // or 'walker'
});

// inside requestAnimationFrame:
creature.update(dt, { ix: 0, iy: 1, camYaw: 0, sprint: false });
```

## 3. Common pitfalls (already avoided here)

- **Clamping `dt`:** clamp frame delta to `<= 0.05 s` inside the spring and Verlet integrators so tab switches or slow
  frames never blow up velocities.
- **Foot probing on steep boulders:** start foothold casts well above the desired stance point (`+3.6` along body up)
  and retreat horizontally toward the torso if a cast lands buried inside a rock collider.
- **Shadow camera tracking:** recenter the directional light and its target on `creature.pos` each frame so soft
  `THREE.PCFShadowMap` shadows stay crisp everywhere on the terrain.
- **Keyboard handling:** always match physical key codes via `e.code` (`KeyW`, `KeyA`, `KeyS`, `KeyD`, `KeyM`, `KeyP`, `Space`) so Shift modifiers never stick movement keys.
