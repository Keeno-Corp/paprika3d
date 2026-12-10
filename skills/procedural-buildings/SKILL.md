---
name: procedural-buildings
description: "Modular procedural multi-story 3D buildings in three.js: instanced facades, windows, balconies, awnings, AC units, storefronts, rooftop props and .glb export. Use for city blocks or buildings."
license: MIT
compatibility: >-
  Runs in any browser with WebGL2 (three.js r187 from jsDelivr through an import map). Zero packages or external texture
  files required. With paprika3d, open, look, interact, observe, eval and perf inspect the street block.
metadata:
  author: paprika3d
  based-on: "BuildingGeneratorThreeJS by mohamedachrefelouafi (achrefelouafi/BuildingGeneratorThreeJS, MIT)"
  sources: "https://github.com/achrefelouafi/BuildingGeneratorThreeJS (commit 74cb71b, 2026-07-05)"
---

# Procedural Buildings

> Built on **BuildingGeneratorThreeJS** by mohamedachrefelouafi
> ([achrefelouafi/BuildingGeneratorThreeJS](https://github.com/achrefelouafi/BuildingGeneratorThreeJS), MIT),
> licence `LICENSE`.
>
> paprika3d's changes: ported the deterministic hash RNG (`hash01`, `randBool`, `randInt`, `randVecComponent`),
> facade-grid/roof placement rules and `InstancedMesh` batcher with negative-determinant mirrored-geometry baking from
> TypeScript into plain ES module `templates/building-gen.js` in Y-up metres, replacing the 100 MB Blender GLB and
> external PNG textures with procedural modular geometry and procedural canvas textures across four architectural styles
> (`hongkong`, `brownstone`, `parisian`, `industrial`) plus `exportBuildingGLB()`. `templates/index.html` adds a sunlit
> four-building street corner with `event.code` controls and a `window.__game` bridge. Section 0, procedural kit meshes,
> canvas textures, `templates/index.html` and `quality-bar.jpg` are paprika3d's.

![Sunlit four-building procedural street corner](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Copy the template.** Copy `templates/building-gen.js`, `templates/index.html` and this folder's `LICENSE` into the
  project directory.
- **See it.** Call `open` with `cwd` set to the project and `url: "index.html"`, then `look`. Verify that all four
  corner buildings sit cleanly on the raised sidewalks, storefronts face the intersection, awnings and balconies project
  outward without z-fighting, and shadows anchor the streetscape.
- **Test styles, seeds and proportions.** Call `interact` with `{ key: "KeyS" }` (cycle style) and `{ key: "KeyR" }`
  (reseed), or call `window.__game.setState({ style: "brownstone", floors: 6, width: 6, depth: 3, seed: 404 })`. Use
  `look` with `sheet` across `hongkong`, `brownstone`, `parisian` and `industrial` to compare facade density and rooftop
  silhouettes.
- **Speed.** Every repeated wall bay, casement, awning, AC unit, sign and roof tile is batched into one
  `THREE.InstancedMesh` per geometry+material pair. Call `perf` to check draw calls and triangle counts when expanding
  the street corner into a full city block.

## 1. Using `templates/building-gen.js`

```js
import { createBuilding, exportBuildingGLB, BAY_W } from './building-gen.js';

const { group, stats } = createBuilding({
  style: 'hongkong', // 'hongkong' | 'brownstone' | 'parisian' | 'industrial'
  floor: 6,          // total stories including ground floor
  length: 5,         // front/back bay count (each bay is BAY_W = 2.8 m)
  width: 3,          // side bay count
  randomise: 101,    // deterministic seed
  acUnit: 0.72,
  balconyProbability: 0.4,
  storeSign: 0.75,
});
scene.add(group);

// Export as a clean binary .glb
await exportBuildingGLB(group, 'tenement-101.glb');
```

## 2. How the modular placement engine works

1. **Pure hash-per-cell RNG.** Each placement rule hashes `(elementIndex, seed)` via `hash01()`, so adding a balcony or
   changing `roofProbability` does not scramble unrelated window or storefront choices.
2. **Four oriented facades + roof grid.** `generateBuildingPlacements()` lays out front (open/shuttered storefronts,
   signs, awnings, upper windows), back (service bays + upper windows), Side A (all windows), Side B (first column
   replaced with solid masonry panels for realistic party-wall asymmetry) and a roof grid with guaranteed water tower /
   stairwell bulkhead landmarks plus HVAC and vent scatter.
3. **InstancedMesh batching with mirrored-geometry baking.** `ProceduralKit.buildGroup()` groups placements by part key
   and separates negative-determinant transforms (such as mirrored right-hand hinged casements). Instead of passing a
   negative scale in `instanceMatrix` (which flips triangle winding and breaks lighting), `#mirroredGeometry()` bakes
   the X-reflection into a cached geometry copy with reversed triangle winding so every instance keeps a positive
   determinant.

## 3. Pitfalls already solved

- **Inverted normals on mirrored parts:** keep `#mirroredGeometry()` whenever instancing reflected windows, shutters
  or corner moldings.
- **Glass shadow blocking:** `ProceduralKit.buildGroup()` disables `castShadow` on the translucent `glass` material so
  recessed interiors and warm storefront lighting stay readable in sunlight.
- **Consistent world units:** bays are `2.8 m` wide, upper floors `3.1 m` high and ground storefronts `3.8 m` high, so
  buildings line up directly with metre-scale streets, curbs and characters.
