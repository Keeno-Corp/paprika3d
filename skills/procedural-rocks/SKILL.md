---
name: procedural-rocks
description: "Erosion-sculpted procedural 3D rocks, basalt cliffs and MarchingCubes SDF stone arches/caves in three.js with strata/moss vertex colours and .glb export. Use for rocks, cliffs or caves in code."
license: MIT
compatibility: >-
  Runs in any browser with WebGL2 (three.js r187 from jsDelivr through an import map; requires WebGLRenderer, not
  WebGPURenderer). Zero build step or packages required. With paprika3d, open, look, interact, observe, eval and perf
  verify the scene.
metadata:
  author: paprika3d
  based-on: "SeedRock by SeedRock contributors (reed-soul/SeedRock, MIT) + Three.js MarchingCubes (MIT)"
  sources: "https://github.com/reed-soul/SeedRock (commit ba753d5, 2026-07-11)"
---

# Procedural Rocks and SDF Formations

> Built on **SeedRock** by the SeedRock contributors
> ([reed-soul/SeedRock](https://github.com/reed-soul/SeedRock), MIT), licence `LICENSE`, combined with Three.js
> `MarchingCubes` SDF polygonization (MIT).
>
> paprika3d's changes: ported SeedRock's 3D gradient/ridged noise, Worley fracture displacement, thermal/hydraulic/edge
> erosion pipeline, hexagonal columnar basalt layout and boulder/cliff geometry builders from WebGPU/TSL to a crisp
> WebGL2-compatible plain three.js module (`templates/rock-gen.js`), added watertight `MarchingCubes` SDF formations
> (`arch`, `seastack`, `cave`), slope-aware strata/moss vertex colour baking, procedural canvas bump/roughness maps and
> a direct `GLTFExporter` `.glb` helper. `templates/index.html`, Section 0 and `quality-bar.jpg` are paprika3d's.

![Sunlit coastal rocky outcrop with stone arch, basalt columns and mossy boulders](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Copy the template.** Copy `templates/rock-gen.js`, `templates/index.html` and this folder's `LICENSE` into the
  project. Opening `index.html` renders a sunlit coastal outcrop combining an SDF stone arch, hexagonal basalt cliff
  pillars, a stratified sandstone headland and erosion-sculpted mossy boulders over rippling turquoise water.
- **See it.** Call `open` with the project as `cwd` and `index.html` as `url`, then `look`. Verify the arch opening is
  cleanly pierced with watertight geometry, strata layers and crevices read clearly under sunlight, and moss sits
  naturally on upward-facing ledges without floating rocks.
- **Cycle presets and reseed.** Call `interact` with `{ key: "KeyM" }` and `look: true` to inspect each preset
  (`outcrop`, `boulder`, `arch`, `cliff`), and `{ key: "KeyR" }` to verify deterministic reseeding produces fresh rock
  silhouettes with zero visual defects.
- **Inspect state and export.** `observe` returns `preset`, `seed`, `triangles`, `angularity`, `strata`, `erosion`,
  `moss`, `lastExportBytes` and `camera`. Calling `{ key: "KeyE" }` (or `{ action: "export" }`) serializes the active
  formation to binary `.glb` via `GLTFExporter`.

## 1. What `templates/rock-gen.js` provides

1. **Erosion-sculpted boulders (`createBoulderGeometry`).**
   - Starts from a welded `IcosahedronGeometry`, applies radial 3D FBM + ridged noise, flattens fracture faces using 3D
     Worley (`F2 - F1`) cellular distances controlled by `angularity`, carves horizontal sedimentary `strata` ledges,
     and runs SeedRock's mesh-domain `thermalErode`, `hydraulicErode` and `edgeWear` passes.
   - Bakes geological vertex colours (`bakeRockVertexColors`) combining warped strata stripes, Voronoi crevice darkening
     and upward-facing `moss` + lichen blends.
2. **Basalt colonnades and stratified cliffs (`createCliffColumnGeometry`, `createStratifiedCliffGeometry`).**
   - Hexagonal close-packed basalt pillars with individual height falloff, lateral strata notches, fractured sloped tops
     and slight natural lean.
   - Volumetric stratified coastal cliff buttresses with broad talus bases, stepped overhangs and mossy plateau ledges.
3. **SDF `MarchingCubes` organic formations (`createSdfFormationGeometry`).**
   - Evaluates smooth-min/smooth-max (`smin`/`smax`) 3D signed distance fields directly into Three.js `MarchingCubes`
     with boundary padding so every extracted mesh is closed and watertight.
   - Built-in archetypes: `'arch'` (natural coastal stone bridge), `'seastack'` (wave-undercut pillar with sea tunnel)
     and `'cave'` (vaulted rock grotto), or pass a custom `sdf(x, y, z)` callback in `[-1, 1]^3`.
   - Extracts `[0, mc.count)`, welds vertices via `mergeVertices`, grounds `min.y` to `0`, computes smooth normals and
     bakes strata + moss vertex colours.
4. **Rock PBR material and `.glb` export (`createRockMaterial`, `exportRockGlb`, `downloadRockGlb`).**
   - Generates seamless procedural canvas `bumpMap` and `roughnessMap` textures paired with `vertexColors: true`.
   - Exports any single rock mesh or multi-rock group directly to binary `.glb` with `GLTFExporter`.

## 2. Quick integration snippet

```js
import * as THREE from 'three';
import {
  createBoulderGeometry,
  createSdfFormationGeometry,
  createRockMaterial,
  downloadRockGlb,
} from './rock-gen.js';

const rockMat = createRockMaterial({ seed: 77 });

const arch = new THREE.Mesh(
  createSdfFormationGeometry({ type: 'arch', seed: 42, scale: 4.6, strata: 0.65, moss: 0.6 }),
  rockMat
);
scene.add(arch);

const boulder = new THREE.Mesh(
  createBoulderGeometry({ seed: 101, radius: 1.5, angularity: 0.6, strata: 0.5, erosion: 0.5, moss: 0.6 }),
  rockMat
);
boulder.position.set(3.2, 0, 1.8);
scene.add(boulder);

// Export to binary .glb when needed:
// await downloadRockGlb(arch, 'coastal-arch.glb');
```

## 3. Common pitfalls (already solved here)

- **MarchingCubes boundary holes:** `MarchingCubes` triangulates `1 .. size - 2`. Force all border voxels
  (`x <= 1 || x >= size - 2`, same for `y`, `z`) negative (`-1.0`) with `isolation = 0` so meshes close watertight.
- **Oversized MarchingCubes buffers:** `mc.geometry` preallocates `maxPolyCount * 3` vertices and sets a draw range.
  Always slice `position` to `mc.count * 3` before welding and exporting to `.glb`, otherwise exported files contain
  huge zero-padded buffers.
- **WebGL2 compatibility:** Use plain `MeshStandardMaterial` + `vertexColors: true` + procedural canvas bump/roughness
  maps instead of `three/webgpu` node materials so assets run on every WebGL2 browser and export cleanly to glTF.
- **Shadow acne on rough rocks:** Pair `THREE.PCFShadowMap` with `shadow.bias = -0.0005` and `shadow.normalBias = 0.02`.
