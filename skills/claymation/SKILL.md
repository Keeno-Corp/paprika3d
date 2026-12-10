---
name: claymation
description: "Stop-motion plasticine / claymation look in three.js: procedural thumbprint normal maps, soft subsurface wrap lighting, stepped 12 fps sculpt-jitter and tilt-shift. Use for claymation or plasticine 3D."
license: MIT
compatibility: >-
  Runs in any browser with WebGL2 (three.js r187 from jsDelivr through an import map; requires WebGLRenderer,
  not WebGPURenderer for the tilt-shift pass). No packages to install. With paprika3d, open, look, interact,
  observe, eval and perf verify the page.
metadata:
  author: paprika3d
  license: MIT
---

# Stop-Motion Claymation

> Original paprika3d MIT clay shader kit, procedural thumbprint texture generator, and tabletop diorama template,
> licence `LICENSE`.

![Stop-motion plasticine mushroom cottage tabletop diorama with waving clay character](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Start from the template.** Copy `templates/clay.js`, `templates/index.html`, and this folder's `LICENSE` into the
  project. The template builds a miniature stop-motion clay tabletop diorama: a plump red-capped mushroom cottage, a
  smiling clay character waving on twos at 12 fps, rolled cobblestones, clay pine trees, and a garden snail under warm
  tungsten studio lights. Its `window.__game` reads and sets `t`, `paused`, `stepped`, `jitter`, `tiltShift`, and
  `camera` (`azimuth`, `polar`, `distance`).
- **See it.** `open` with the project as `cwd` and `index.html` as `url`, then `look`. Slightly bumpy hand-molded
  forms, whorled thumbprint sheen, warm subsurface wrap glow around silhouettes, and miniature tilt-shift softness at
  top and bottom frame edges are the look (declared in `intentional`). Use `look` with `zoom` on the mushroom cap or
  character head to inspect the thumbprint normal ridges and waxy rim glow.
- **Test stop-motion stepping and clay boil.** Call `interact` with `{ key: "KeyM" }` to toggle 12 fps stepped timing
  versus smooth 60 fps motion, `{ key: "KeyJ" }` to toggle per-frame thumbprint and vertex sculpt-jitter, and
  `{ key: "KeyP" }` to compare with and without the miniature tilt-shift lens pass. Use `look` with `sheet` across
  `{ state: { t: 0.0 } }`, `{ state: { t: 0.17 } }`, `{ state: { t: 0.34 } }` to confirm crisp 12 fps pose jumps.
- **Speed.** Keep `renderer.setPixelRatio(1)` when `ClayTiltShiftPass` is active. Price the lens pass with `perf`
  `variants` toggling `window.__game.setState({ tiltShift: { enabled: false } })`.

## 1. What makes stop-motion plasticine read as real clay

1. **Thumbprints and finger-oil roughness.** Real modeling clay is matte-satin (`roughness ~0.72`), never glossy vinyl
   or chalky Lambert. `createClayTextures()` stamps concentric whorled thumbprint clusters, sculpting streaks, and tiny
   pits into a tileable normal map while raising specular sheen slightly along thumbprint crests.
2. **Subsurface wrap lighting.** Plasticine scatters tungsten studio light gently across the shadow terminator and at
   grazing angles. `applyClayMaterial()` adds warm wrap scatter (`(NdotL + wrap) / (1 + wrap)`) and soft back-lit
   translucency tinted toward warm apricot/terracotta so shadows stay creamy and tactile.
3. **Animation on twos (12 fps) + clay boil.** Quantizing animation time with `steppedTime(t, 12)` snaps character
   poses onto discrete stop-motion frames, while shifting the thumbprint UVs and a tiny 3D vertex sculpt-jitter on each
   stepped `steppedFrame(t, 12)` gives the unmistakable feeling of human hands re-posing the puppet between shutter
   clicks.
4. **Glossy baked eyes vs matte clay skin.** Real stop-motion puppets pair matte plasticine bodies with smooth glossy
   beads for eyes (`roughness: 0.14`) so studio catchlights immediately bring the character to life.
5. **Miniature tabletop framing.** A 32 to 38 degree camera lens, a shallow tilt-shift focal band (`ClayTiltShiftPass`),
   and a warm studio cyclorama backdrop turn any 3D diorama into a physical soundstage miniature.

## 2. Using `templates/clay.js`

```js
import { ClayStudio, ClayTiltShiftPass, steppedTime, steppedFrame } from './clay.js';

const clay = new ClayStudio({ size: 256, repeat: 2.2, fps: 12, jitterAmp: 0.015 });
const matRedClay = clay.material('#d94132', { scatterTint: '#ff965e', scatterStrength: 0.68 });
const matCreamClay = clay.material('#f2e5cb', { scatterTint: '#ffcf94' });

// Optional miniature macro tilt-shift lens pass (no wrapper Scene):
const tiltPass = new ClayTiltShiftPass(renderer, scene, camera, { focusY: 0.48, blurAmount: 2.4 });

// Each frame:
const t = steppedTime(simTime, 12);
clay.update(simTime, { stepped: true, fps: 12, jitter: true });
characterArm.rotation.z = Math.sin(t * 7.2) * 0.45;
tiltPass.render(steppedFrame(simTime, 12));
```

Or patch an existing `MeshStandardMaterial` directly:

```js
import { createClayTextures, applyClayMaterial } from './clay.js';

const textures = createClayTextures({ size: 256, seed: 4219 });
const uniforms = applyClayMaterial(myStandardMat, { textures, jitterAmp: 0.012, wrapAmount: 0.58 });
// Per stepped frame:
uniforms.uClayFrame.value = steppedFrame(simTime, 12);
```

### API summary

| Export | Purpose |
| --- | --- |
| `createClayTextures(opts)` | Generates deterministic seamless `normalMap`, `roughnessMap`, and `speckMap` (`CanvasTexture`). |
| `applyClayMaterial(mat, opts)` | Patches a `MeshStandardMaterial` with thumbprints, subsurface wrap glow, and stepped vertex sculpt-jitter. |
| `new ClayStudio(opts)` | Manages shared clay textures and updates `uClayFrame`, `uJitterAmp`, and thumbprint boil across all materials. |
| `steppedTime(t, fps)` / `steppedFrame(t, fps)` | Quantizes continuous time onto stop-motion frames (default `12` fps). |
| `new ClayTiltShiftPass(renderer, scene, camera, opts)` | Lightweight fullscreen triangle macro tilt-shift blur + warm studio vignette + stepped film grain. |

## 3. Pitfalls already solved

- **Hard dark plastic terminators:** Plain `MeshStandardMaterial` with dark shadows looks like injection-molded toys.
  Keep `metalness: 0`, pair a warm tungsten key light with a soft cool hemisphere fill and a gentle back-rim light,
  and let `applyClayMaterial()` wrap warm light softly across curved forms.
- **Tearing thin seams with jitter:** Keep `jitterAmp` subtle (`0.008` to `0.018`) and scale down on tiny props or
  flat tabletop bases so joints never detach during the 12 fps clay boil.
- **Double tone mapping:** `ClayTiltShiftPass` already applies `#include <tonemapping_fragment>` and
  `#include <colorspace_fragment>` in its final quad draw; keep `renderer.setPixelRatio(1)` when it is enabled.
- **Soft shadows in r187:** Use `THREE.PCFShadowMap` with `keyLight.shadow.radius = 4` for soft tungsten studio shadows.
