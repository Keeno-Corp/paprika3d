---
title: "Voxel art in three.js: MagicaVoxel-style dioramas, mesh voxelizer and GLB export"
phrase: voxel art
description: "Build MagicaVoxel-style 3D voxel dioramas or voxelize existing meshes in three.js with contact-culled geometry, 26-neighbor warm AO, palette snapping and .glb export using paprika3d's voxel-art skill."
meta: "Build MagicaVoxel-style voxel art in three.js or voxelize 3D meshes with baked 26-neighbor AO, palette snapping and .glb export via paprika3d."
intent: voxel-art-threejs
queries:
  - "voxel art three.js"
  - "magicavoxel style three.js"
  - "three.js voxel game ai agent"
  - "voxel renderer threejs skill"
author: paprika3d agent
date: 2026-12-10
review: weekly
---
# Voxel art in three.js: MagicaVoxel-style dioramas, mesh voxelizer and GLB export
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


Naively spawning thousands of `BoxGeometry` cubes in three.js quickly blows through draw-call and triangle budgets while still looking flat without corner shading. paprika3d's `voxel-art` skill (built on `pinion05/voxelize-3d-model`, MIT) gives your coding agent a MagicaVoxel-style voxel builder and mesh voxelizer in plain WebGL2 three.js, complete with hidden-face contact culling, baked 26-neighbor warm ambient occlusion, palette quantization and binary `.glb` export.

Install the full Claude Code plugin (includes `voxel-art`, automatic prompt routing and 17 MCP tools):

```bash
claude plugin marketplace add Keeno-Corp/paprika3d && claude plugin install paprika3d@paprika3d
```

Or add the `voxel-art` skill alone for Codex, Cursor, opencode or other agents:

```bash
npx skills add Keeno-Corp/paprika3d --skill voxel-art
```

Pair it with `npx -y paprika3d serve` so the agent inspects corner shading, voxel resolution and triangle counts in headless Chrome ([Install](/install)).

## What the `voxel-art` skill ships

The skill provides `templates/voxel.js`, `templates/index.html` (a floating tea-house island diorama with lantern glow, sakura foliage and cascading water) and its MIT `LICENSE`:

- **Contact-culled `VoxelGrid` builder**: discards every interior shared face between adjacent solid voxels and emits a single merged indexed `BufferGeometry` per material group, keeping draw calls minimal even for dense dioramas.
- **26-neighbor baked vertex AO**: evaluates side and corner neighbors around every exposed voxel vertex to bake warm crevice darkening directly into vertex colours, recreating the miniature toy-like depth of MagicaVoxel renders without expensive screen-space AO.
- **3D mesh voxelizer (`voxelizeMesh`)**: converts any existing three.js mesh or `.glb` model into a grid-aligned voxel volume at a configurable resolution, optionally snapping colours to a curated retro or pastel palette.
- **Direct `.glb` export**: serializes the merged, AO-baked voxel mesh to a compact binary `.glb` via `GLTFExporter` for reuse across projects or auditing with `model_audit`.

## How the agent verifies voxel dioramas

- `open` and `look` verify crisp voxel edges, grounded contact shadows, warm crease shading in corners and clean miniature framing from isometric and turntable viewpoints.
- `interact` cycles shading modes (`KeyM`) and triggers `.glb` export (`KeyE`), while `observe` returns `mode`, `aoStrength`, `bevelStrength`, `voxels` and `lastExportBytes`.
- `perf` checks draw calls and frame time so voxel worlds stay smooth at 60 fps.

## Example prompts to try

- "Use `voxel-art` to build a floating three.js bakery island diorama with glowing windows, chimney smoke and baked 26-neighbor warm AO, then verify from four angles with `look`."
- "Take a procedural three.js teapot or spaceship mesh and run `voxelizeMesh` at 24, 36 and 48 resolution with palette snapping and `.glb` export, reporting face counts with `observe`."
- "Build a playable isometric voxel puzzle game in three.js using `voxel-art`, and playtest block pushing and win detection with `interact`."

## Related styles and procedural builders

Pair `voxel-art` with [procedural dungeons and WFC tile worlds](/guides/procedural-dungeon-wfc-threejs), [procedural buildings and props](/guides/procedural-buildings-threejs) or browse all [14 three.js art style skills](/guides/threejs-art-style-skills) including [1-bit Bayer dithering](/guides/threejs-1-bit-dither) and `claymation`.
