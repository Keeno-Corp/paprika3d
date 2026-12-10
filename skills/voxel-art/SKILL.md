---
name: voxel-art
description: "MagicaVoxel-style 3D voxel dioramas and mesh voxelizer for three.js with contact-culled geometry, baked 26-neighbor warm AO, palette snapping and .glb export. Use for voxel art or voxelizing 3D."
license: MIT
compatibility: >-
  Runs in any browser with WebGL2 (three.js r187 from jsDelivr through an import map; no build step or packages
  to install). With paprika3d, open, look, interact, observe, eval and perf verify the page.
metadata:
  author: paprika3d
  based-on: "voxelize-3d-model by pinion05 (pinion05/voxelize-3d-model, MIT)"
  sources: "https://github.com/pinion05/voxelize-3d-model (commit 25b64ab, 2026-11-27)"
---

# Voxel Art

> Built on **voxelize-3d-model** by pinion05 ([pinion05/voxelize-3d-model](https://github.com/pinion05/voxelize-3d-model), MIT),
> licence `LICENSE`.
>
> paprika3d's changes: ported upstream's deterministic surface-to-solid voxelization pipeline (conservative `sqrt(3)/2`
> distance test, 6-connected morphological closing and exterior flood-fill, contact-culled exposed face generation with
> CCW face corner validation, chromatic/achromatic split k-means palette snapping, and direct binary GLB 2.0 export)
> from Python/Blender into a self-contained three.js ES module (`templates/voxel.js`). Added `VoxelGrid` procedural
> diorama primitives (`box`, `sphere`, `ellipsoid`, `cylinder`, `heightfield`, `stamp`), baked 26-neighbor warm vertex
> ambient occlusion with anisotropy-free quad diagonal flipping, micro-bevel face shading, emissive voxels, and the
> floating tea-house island template (`templates/index.html`) with `event.code` controls and a `window.__game` bridge.

![MagicaVoxel-style floating tea house island with baked voxel AO and waterfall](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Start from the template.** Copy `templates/voxel.js`, `templates/index.html`, and this folder's `LICENSE` into the
  project. The template builds a 44 x 36 x 44 floating tea-house island with a turquoise waterfall, cherry blossom tree,
  glowing paper lantern, and a stone garden lantern voxelized live from a three.js mesh via `voxelizeMesh()`. Its
  `window.__game` reads and sets `t`, `paused`, `mode` (`"ao+bevel"`, `"ao-only"`, `"flat"`), `aoStrength`,
  `bevelStrength`, `camera` (`azimuth`, `polar`, `distance`), and reports `voxels` and `lastExportBytes`.
- **See it.** `open` with the project as `cwd` and `index.html` as `url`, then `look`. Crisp cubic silhouettes, warm
  plum-tinted ambient occlusion tucked into interior corners, and subtle micro-bevel edges on each block face are the
  look (declared in `intentional`). Use `look` with `zoom` on the cottage porch or sakura canopy to verify clean crease
  shading and zero z-fighting or inside-out faces.
- **Compare AO and bevels.** Call `interact` with `{ key: "KeyM" }` and `look: true` to cycle `ao+bevel`, `ao-only`,
  and `flat` shading. Call `{ key: "KeyE" }` (or `{ action: "export", download: false }`) and read `lastExportBytes` from
  `observe()` to verify the binary GLB 2.0 export builds cleanly.
- **Voxelizing assets from the library.** Search `asset_search` for a detailed silhouette (vehicle, creature, tree, prop),
  load the GLB with `GLTFLoader`, and pass the loaded group straight to `voxelizeMesh(gltf.scene, 32)` so it matches
  your procedural `VoxelGrid` diorama seamlessly.
- **Speed.** Contact culling emits only exposed exterior faces, so a 44 x 36 x 44 island draws in a single mesh draw
  call with zero per-voxel instances or depth overdraw. Check frame times and triangle counts with `perf`.

## 1. What makes the MagicaVoxel look

1. **Baked 26-neighbor ambient occlusion.** Real-time SSAO blurs across sharp voxel corners and halos around thin blocks.
   Baking per-corner occlusion directly from each exposed face's 3 tangent-slice neighbors plus overhang neighbors gives
   crisp, noise-free contact shadows in every step, eave, and window recess.
2. **Warm crease tint.** Tinting shadowed AO creases slightly toward warm plum/umber (`#593e5c`) instead of pure black
   mimics MagicaVoxel's path-traced bounce light and keeps colourful dioramas lively.
3. **Anisotropy-free quad splitting.** When two diagonal corners of a voxel face are occluded, naive `(0,1,2, 0,2,3)`
   triangulation creates jagged diagonal shading stripes. Flipping the diagonal whenever `ao[0] + ao[2] <= ao[1] + ao[3]`
   keeps every corner gradient symmetric.
4. **Micro-bevel catchlights.** A tiny edge groove and subtle top-rim highlight computed from per-face `aFaceUv` makes
   adjacent same-colour voxels read as individual tactile blocks rather than a flat slab.
5. **Emissive accents + real point light.** Marking lantern and shoji window voxels with `{ emissive: 0.9 }` and placing
   one warm `PointLight` at the lantern gives the cozy focal glow that defines miniature voxel scenes.

## 2. Using `templates/voxel.js`

```js
import { VoxelGrid, voxelizeMesh, buildVoxelMesh, exportVoxelGLB } from './voxel.js';

// 1) Procedural diorama grid
const grid = new VoxelGrid(32, 24, 32, 0.25);
grid.box(4, 0, 4, 24, 3, 24, '#69b34c');
grid.cylinder(16, 3, 16, 4.5, 8, '#f4e8d1');
grid.sphere(16, 13, 16, 6, '#f79dbe');
grid.set(16, 6, 21, '#ffd478', { emissive: 1.0 });

// 2) Voxelize any existing three.js mesh or loaded GLB
const { grid: propGrid } = voxelizeMesh(myThreeMesh, 12, { solidify: true, sigma: 0.02 });
grid.stamp(propGrid, 22, 3, 22);

// 3) Build a single contact-culled mesh with baked AO + bevel shading
const mesh = buildVoxelMesh(grid, { aoStrength: 1.0, bevelStrength: 0.55 });
scene.add(mesh);

// 4) Export deterministic GLB 2.0 (ArrayBuffer)
const glbBytes = exportVoxelGLB(grid, { name: 'my_diorama', bakeAO: true });
```

### API summary

| Export | Purpose |
| --- | --- |
| `new VoxelGrid(nx, ny, nz, voxelSize)` | Stores occupancy (`Uint8Array`), sRGB colors (`Uint8Array`), and emissive strength. |
| `grid.box / carveBox / sphere / ellipsoid / cylinder / heightfield / stamp` | Procedural MagicaVoxel builders; color can be hex, `[r,g,b]`, `THREE.Color`, or a `(x, y, z) => color` callback. |
| `grid.solidify()` | Upstream morphological closing (`erode6(dilate6(surface))`) + 6-connected boundary flood-fill to seal thin shells solid. |
| `grid.bilateralSmooth(sigma)` | 6-neighbor edge-preserving color smooth in linear RGB. |
| `grid.paletteSnap(paletteOrCount)` | Snaps to an explicit hex palette array or quantizes to `k` colors with upstream's chromatic/achromatic split k-means. |
| `voxelizeMesh(root, resolution, opts)` | Deterministic triangle-to-cell surface voxelizer (`d <= sqrt(3)/2`) sampling textures, vertex colors, and material colors. |
| `buildVoxelMesh(grid, opts)` | Contact-culled mesh with baked 26-neighbor AO, diagonal flipping, micro-bevel shader, and runtime `voxelUniforms`. |
| `exportVoxelGLB(grid, opts)` / `downloadVoxelGLB(grid, filename, opts)` | Direct binary GLB 2.0 writer with Y-up `POSITION`, `NORMAL`, `COLOR_0` (baked AO) and `uint32` indices. |

## 3. Pitfalls already solved

- **Inside-out faces or slotted walls:** `FACE_CORNERS` is cross-product verified against `DIRS` at module load so every
  exposed quad winds CCW outward in Three.js Y-up space.
- **Checkerboard holes on sloped meshes:** `voxelizeMesh()` uses the conservative half-diagonal threshold
  `sqrt(3) / 2` and runs morphological closing + flood-fill (`solidify()`), preventing diagonal pinholes even on
  thin unclosed panels.
- **Washed-out GLB colors:** `exportVoxelGLB()` explicitly writes `metallicFactor: 0.0` (the glTF spec default is `1.0`)
  and converts 8-bit sRGB voxels through `srgbToLinear()` before storing `COLOR_0`.
- **Soft shadows in r187:** Use `THREE.PCFShadowMap` with `sun.shadow.radius = 3` for soft sunlight shadows.
