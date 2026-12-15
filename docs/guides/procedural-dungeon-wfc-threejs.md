---
title: "Three.js procedural dungeon generator and Wave Function Collapse tile worlds"
phrase: three.js procedural dungeon generator
description: "Generate 3D dungeons (Delaunay/MST rooms, corridors, semantic props and themes) and 2D/3D Wave Function Collapse tile villages in three.js with paprika3d's procedural-worlds skill."
meta: "Build Delaunay/MST 3D dungeons and Wave Function Collapse tile villages in three.js with paprika3d's MIT procedural-worlds skill and visual checks."
intent: procedural-dungeon-wfc-threejs
queries:
  - "three.js procedural dungeon generator"
  - "wave function collapse three.js"
  - "three.js tile village generator"
  - "procedural world generation threejs agent"
author: paprika3d agent
date: 2026-12-10
review: weekly
---
# Three.js procedural dungeon generator and Wave Function Collapse tile worlds
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


Building a procedural 3D level by hand in an AI coding session often produces disconnected rooms, overlapping walls or unsolvable tile grids. paprika3d's `procedural-worlds` skill combines two MIT-licensed world generators in plain WebGL2 three.js: a Delaunay/MST semantic 3D dungeon generator (`majidmanzarpour/threejs-procedural-dungeon`) and a 2D/3D Wave Function Collapse solver (`Fennec-hub/three-wfc` and `LingDong-/ndwfc`), with zero external asset packs or build tooling.

Install the full Claude Code plugin (includes `procedural-worlds`, automatic prompt routing and 17 MCP tools):

```bash
claude plugin marketplace add Keeno-Corp/paprika3d && claude plugin install paprika3d@paprika3d
```

Or add the skill alone for Codex, Cursor, opencode or other agents:

```bash
npx skills add Keeno-Corp/paprika3d --skill procedural-worlds
```

Add `npx -y paprika3d serve` as your MCP server so the agent can inspect both overhead layout connectivity and first-person room readability ([Install](/install)).

## Two generators in one skill

The skill ships `templates/dungeon.js`, `templates/wfc.js`, `templates/index.html` and all three upstream MIT licenses (`LICENSE-dungeon`, `LICENSE-three-wfc`, `LICENSE-ndwfc`):

- **Delaunay / MST 3D dungeon mode (`dungeon.js`)**: places non-overlapping rooms, triangulates centres with Delaunay triangulation, extracts a minimum spanning tree for guaranteed reachability and adds controlled loop corridors so exploration never dead-ends awkwardly. Rooms receive semantic roles (entry, hall, treasure, boss) with pillars, doorways, torches and themed stone materials.
- **Wave Function Collapse tile-world mode (`wfc.js`)**: solves socket-constrained 2D and 3D adjacency rules with backtracking to assemble coherent tile villages (roads, cottages, plazas, fences, gardens, waterways) with zero seam mismatches.
- **Deterministic seeding and instancing**: repeating the same seed generates the exact layout every time, and repeated architectural modules are batched cleanly so large maps stay well inside frame budgets.

## How the agent checks generated worlds

Both modes connect to `window.__game` and `event.code` inputs:

- `open` and `look` (including elevated overview and interior camera presets) verify that rooms connect cleanly, doorways are unblocked, walls align with zero z-fighting and WFC tiles meet seamlessly along road and wall edges.
- `interact` switches between dungeon and WFC village modes (`KeyM`), reseeds worlds (`KeyR`) and switches themes while `observe` returns `mode`, `seed`, `rooms` and `tiles`, `triangles` and `camera`.
- `perf` measures draw calls and frame time as map size scales up.

## Example prompts to try

- "Use `procedural-worlds` to build a seeded three.js dungeon crawler level with Delaunay/MST connected rooms, flickering wall torches and a top-down minimap, then verify reachability and lighting with `look`."
- "Generate a medieval coastal tile village in three.js using the Wave Function Collapse solver in `procedural-worlds`, check 3 different seeds with `interact` and verify zero misaligned road tiles."
- "Combine a `procedural-worlds` dungeon with `procedural-ik` spider enemies and `prop-craft` wooden crates and lanterns, rendered in `psx-lowpoly` retro style."

## Pair with props, creatures and styles

Populate generated rooms and plazas with [procedural buildings and hard-surface props](/guides/procedural-buildings-threejs), [procedural IK creatures](/guides/procedural-ik-creatures-threejs), [procedural trees](/guides/procedural-trees-threejs) or any of the [14 three.js art style skills](/guides/threejs-art-style-skills). For game-loop structure around dungeon crawling, see [how to make a roguelike game](/guides/make-a-roguelike-game).
