---
title: "Procedural rocks in three.js: erosion boulders, basalt cliffs and MarchingCubes SDF arches"
phrase: procedural rocks
description: "Generate erosion-sculpted boulders, hexagonal basalt cliffs and watertight MarchingCubes SDF stone arches and caves in three.js with slope-aware strata, moss and .glb export using paprika3d's procedural-rocks skill."
meta: "Generate erosion boulders, basalt cliffs and watertight MarchingCubes SDF stone arches in three.js with moss and .glb export via paprika3d."
intent: procedural-rocks-threejs
queries:
  - "procedural rocks three.js"
  - "three.js rock generator erosion"
  - "sdf marching cubes three.js arch"
  - "three.js stylized rocks"
author: paprika3d agent
date: 2026-12-10
review: weekly
---
# Procedural rocks in three.js: erosion boulders, basalt cliffs and MarchingCubes SDF arches
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


Stretched icosahedrons immediately give away procedural terrain in three.js, and standard heightfields cannot form overhangs, sea stacks or pierced stone arches. paprika3d's `procedural-rocks` skill combines `reed-soul/SeedRock` (MIT) with Three.js `MarchingCubes` SDF polygonization (MIT) in a plain WebGL2 module that builds erosion-sculpted boulders, hexagonal basalt cliffs and watertight SDF rock formations with slope-aware strata, moss and binary `.glb` export.

Install the full Claude Code plugin (includes `procedural-rocks`, automatic prompt routing and 17 MCP tools):

```bash
claude plugin marketplace add Keeno-Corp/paprika3d && claude plugin install paprika3d@paprika3d
```

Or add the `procedural-rocks` skill alone for Codex, Cursor, opencode or other agents:

```bash
npx skills add Keeno-Corp/paprika3d --skill procedural-rocks
```

Pair it with `npx -y paprika3d serve` so the agent inspects arch openings, cliff strata and grounding in headless Chrome ([Install](/install)).

## What `procedural-rocks` builds

The skill ships `templates/rock-gen.js`, `templates/index.html` (a sunlit coastal outcrop combining an SDF stone arch, hexagonal basalt columns, a stratified sandstone headland and mossy boulders over rippling water) and its MIT `LICENSE`:

- **Noise and fracture pipeline**: layers 3D gradient noise, ridged multifractal noise and Worley cellular fractures with thermal, hydraulic and edge erosion passes to carve sharp sedimentary facets and weathered bevels.
- **Watertight `MarchingCubes` SDF formations**: builds true 3D volumetric shapes (`arch`, `seastack`, `cave`) that support overhangs and clean pierced openings impossible with 2D displacement maps.
- **Hexagonal columnar basalt cliffs**: arranges clustered polygonal basalt pillars with staggered heights and fractured caps for dramatic coastlines and volcanic canyons.
- **Slope-aware strata, moss and `.glb` export**: bakes banded geological strata and upward-facing moss into vertex colours alongside procedural canvas bump and roughness maps, and exports any active formation to binary `.glb` via `GLTFExporter`.

## How the agent verifies rock formations

- `open` and `look` verify that SDF arches are cleanly pierced with watertight geometry, cliff bases seat solidly into water or terrain without floating gaps and moss appears naturally on upward-facing ledges.
- `interact` cycles presets (`outcrop`, `boulder`, `arch`, `cliff` via `KeyM`), reseeds deterministic shapes (`KeyR`) and triggers `.glb` export (`KeyE`), while `observe` returns `preset`, `seed`, `triangles`, `angularity`, `strata`, `erosion`, `moss` and `lastExportBytes`.
- `perf` checks triangle counts and frame time when combining SDF arches with instanced boulder scatters.

## Example prompts to try

- "Use `procedural-rocks` to build a coastal cliff headland in three.js with a watertight MarchingCubes stone arch, basalt columns and mossy shoreline boulders, then verify the arch opening from sea level with `look`."
- "Create a three.js stylized boulder and cliff kit generator using `procedural-rocks` with sliders for angularity, strata and moss plus `.glb` export, and inspect 4 seeds with `interact`."
- "Combine a `procedural-rocks` desert canyon with `moebius-sable` desert cel shading and `ez-tree` scrub bushes, checking readability from three camera presets."

## Combine with trees, worlds and art styles

Pair `procedural-rocks` with [procedural trees](/guides/procedural-trees-threejs), [procedural IK creatures](/guides/procedural-ik-creatures-threejs), [procedural buildings and props](/guides/procedural-buildings-threejs) or any of the [14 three.js art style skills](/guides/threejs-art-style-skills) such as `dither-1bit`, `moebius-sable` or `ghibli-anime`.
