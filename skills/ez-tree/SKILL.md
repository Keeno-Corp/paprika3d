---
name: ez-tree
description: "Procedural multi-species 3D trees and foliage in three.js (oak, pine, aspen, willow, bush) with canvas bark/leaf maps, wind sway, LODs and .glb export. Use when building trees or forests in code."
license: MIT
compatibility: >-
  Runs in any browser with WebGL2 (three.js r187 from jsDelivr through an import map). Zero packages or image assets
  required. With paprika3d, open, look, interact, observe, eval and perf inspect and playtest the grove.
metadata:
  author: paprika3d
  based-on: "ez-tree by Daniel Greenheck (dgreenheck/ez-tree, MIT)"
  sources: "https://github.com/dgreenheck/ez-tree (commit dcf309b, 2026-07-16)"
---

# EZ-Tree Procedural Trees

> Built on **ez-tree** by Daniel Greenheck ([dgreenheck/ez-tree](https://github.com/dgreenheck/ez-tree), MIT),
> licence `LICENSE`.
>
> paprika3d's changes: the deterministic `Tree`, `TreeOptions`, `Branch` and `RNG` engine ships in one plain ES module
> (`templates/ez-tree.js`) alongside procedural canvas PBR bark maps (`color`, `normal`, `roughness` for oak, pine,
> aspen and willow) and alpha-cutout botanical leaf-sprig textures so no external image assets are needed, a `willow`
> weeping preset alongside `oak`, `pine`, `aspen` and `bush`, automatic `Uint16Array`/`Uint32Array` index sizing, and
> an `exportTreeGLB()` helper via `GLTFExporter`. `templates/index.html` adds a sunlit multi-species grove showcase
> with `event.code` keyboard controls and a `window.__game` bridge. Section 0, procedural textures, `templates/index.html`
> and `quality-bar.jpg` are paprika3d's.

![EZ-Tree multi-species procedural grove on a sunlit meadow hill](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Copy the template.** Copy `templates/ez-tree.js`, `templates/index.html` and this folder's `LICENSE` into the
  project directory.
- **See it.** Call `open` with `cwd` set to the project and `url: "index.html"`, then `look`. Verify that trunks sit
  firmly on the terrain, bark furrows and alpha-cutout leaf sprigs read clearly, and every canopy casts soft shadows.
- **Test presets, seeds and wind.** Call `interact` with `{ key: "KeyN" }` (next species preset), `{ key: "KeyR" }`
  (reseed) and `{ key: "Space" }` (pause/resume), or call `window.__game.setState({ preset: "willow", seed: 4201, wind: 1.2 })`.
  Use `look` with `sheet` and `{ state: { preset: "oak" } }`, `{ state: { preset: "pine" } }`,
  `{ state: { preset: "aspen" } }`, `{ state: { preset: "willow" } }` to inspect all silhouettes side by side.
- **Budget check.** Read `triangles` from `observe` (or `tree.triangleCount`) and call `perf` when scattering many
  trees. For forests, switch to `tree.generateLODs()` or call `tree.createGeometry(detail)` once per species and draw
  hundreds of copies through `THREE.InstancedMesh`.

## 1. Using `templates/ez-tree.js`

```js
import { createPresetTree, exportTreeGLB, PRESETS } from './ez-tree.js';

// One-line preset with procedural bark and leaf textures attached
const oak = createPresetTree('oak', { seed: 4201 });
oak.scale.setScalar(0.2); // ez-tree native units are ~35-50 tall; 0.2 -> 7-10 m
scene.add(oak);

// In the animation loop (t in seconds, windMultiplier >= 0)
oak.update(elapsedSeconds, 0.8);

// Export a clean binary .glb (works in Blender, Unity, Unreal, three.js)
await exportTreeGLB(oak, 'oak-4201.glb');
```

## 2. Species presets and parameters

- **`oak`**: broad 3-level deciduous crown with upward growth force, furrowed dark-brown bark and lobed oak leaf sprigs.
- **`pine`**: tall single-level evergreen spire with 68 radially stratified whorls, tapering lower-to-upper branch
  length, scaly reddish-brown bark and dense pine needle fans.
- **`aspen`**: slender pale papery trunk with dark lenticels, narrow upward branches and sunlit golden-green quivering
  leaves.
- **`willow`**: wide arching scaffold branches pulled downward by negative vertical growth force (`force.direction.y = -1`,
  `strength: 0.022`) and long slender weeping leaf fronds.
- **`bush`**: low multi-stem shrub (`length[0] = 0.4`) with dense spreading foliage near ground level.

Every `Tree` separates **skeleton growth** (all RNG calls) from **meshing** (no RNG), so `generateLODs()` and
`createGeometry({ sectionStride, segmentFactor, leafStride, leafScale, billboard })` produce strictly matching shapes
at lower polygon budgets.

## 3. Pitfalls already solved

- **Consistent species scale:** `ez-tree` presets use native lengths around 25 to 50 units; scale each `Tree` group by
  `~0.18` to `0.24` so trunks match human-scale metre scenes.
- **GLB export safety:** `mat.userData.shader` is attached with `enumerable: false` so `GLTFExporter` skips live WebGL
  uniforms instead of failing on circular Texture references, and `metalnessMap` shares `roughnessMap` with
  `metalness: 0` to avoid redundant merged textures during export.
- **Rounded canopy lighting:** `roundedNormals: true` blends leaf quad normals outward from each cluster origin and
  disables backface normal flipping in the fragment shader so double-sided foliage reads as soft sunlit volume rather
  than flat intersecting cards.
- **Large canopy index overflow:** `#buildBufferGeometry()` automatically promotes the index buffer to `Uint32Array`
  whenever vertex count exceeds 65,535.
