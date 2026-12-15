---
title: "Procedural buildings in three.js: modular city blocks, hard-surface props and GLB export"
phrase: procedural buildings
description: "Generate instanced multi-story 3D buildings (facades, windows, balconies, awnings, storefronts, rooftop props) and 7 parametric hard-surface props with canvas PBR maps and .glb export in three.js using paprika3d."
meta: "Generate instanced multi-story procedural buildings and 7 parametric hard-surface 3D props with canvas PBR maps and .glb export in three.js."
intent: procedural-buildings-threejs
queries:
  - "procedural buildings three.js"
  - "three.js modular building generator"
  - "procedural city three.js glb"
  - "hard surface props three.js"
author: paprika3d agent
date: 2026-12-10
review: weekly
---
# Procedural buildings in three.js: modular city blocks, hard-surface props and GLB export
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


Plain textured boxes make a three.js city look empty, while hand-modelling storefronts, balconies and street furniture eats hours. paprika3d pairs two MIT-licensed procedural asset skills in plain WebGL2 three.js: `procedural-buildings` (adapted from `achrefelouafi/BuildingGeneratorThreeJS`) for instanced multi-story architecture, and `prop-craft` (original paprika3d MIT kit) for seven parametric hard-surface props with matched canvas PBR maps and `.glb` export.

Install the full Claude Code plugin (includes both skills, automatic prompt routing and 17 MCP tools):

```bash
claude plugin marketplace add Keeno-Corp/paprika3d && claude plugin install paprika3d@paprika3d
```

Or add either skill alone for Codex, Cursor, opencode or other agents:

```bash
npx skills add Keeno-Corp/paprika3d --skill procedural-buildings
npx skills add Keeno-Corp/paprika3d --skill prop-craft
```

Register `npx -y paprika3d serve` as your MCP server so the agent inspects silhouettes, facade alignment and draw calls in headless Chrome ([Install](/install)).

## Modular multi-story buildings (`procedural-buildings`)

Ships `templates/building-gen.js`, `templates/index.html` and its MIT `LICENSE`:

- **Instanced facade architecture**: assembles ground-floor storefronts, recessed upper-story windows, cornices, balconies, striped fabric awnings, wall-mounted AC units, parapet ledges and rooftop water towers or HVAC boxes from parameterized dimensions and seeds.
- **Low draw-call street blocks**: repeated window frames, mullions, railings and rooftop units batch through instanced meshes so a full city block stays within real-time frame budgets.
- **Seeded districts and `.glb` export**: reseed individual buildings or full street corners deterministically and export any generated structure directly to binary `.glb` via `GLTFExporter`.

## Parametric hard-surface props (`prop-craft`)

Ships `templates/prop-kit.js`, `templates/index.html` and its MIT `LICENSE` with seven detailed multi-part builders usable standalone or inside paprika3d's `model_run`:

- **Seven ready builders**: `buildLantern` (turned brass frame, glass panes, warm point-light core), `buildWoodenCrate` (beveled planks, corner braces, nailed slats), `buildStoneBridge` (radial voussoir arch, stone parapets, cobble deck), `buildChair`, `buildTable`, `buildBarrel` (lathed oak staves, forged iron hoops, rivets) and `buildSignpost`.
- **Matched procedural canvas PBR maps**: `makePbrCanvasSet` paints paired albedo, bump and roughness textures for wood, hammered metal, dressed stone and woven fabric with zero external image dependencies.
- **Standalone `.glb` export**: press `KeyE` or call `exportGlb` to save any prop or diorama for reuse across scenes or auditing with `model_audit`.

## How the agent verifies architecture and props

- `open` and `look` check street-level proportions, grounded foundations, clean window recesses (no z-fighting between wall planes and frames) and turntable close-ups of each prop.
- `interact` cycles building styles (`KeyS`), reseeds building blocks (`KeyR`) and triggers `.glb` export (`KeyE`) while `observe` returns `style`, `seed`, `floors` and `triangles`.
- `perf` verifies draw calls and triangle budgets across dense city streets.

## Example prompts to try

- "Use `procedural-buildings` and `prop-craft` to build a twilight European alley in three.js with instanced 4-story facades, striped awnings, hanging lanterns, wooden crates and barrels, then verify street-level lighting with `look`."
- "Build a procedural city block generator in three.js with seed controls and `.glb` export per building, keeping draw calls under 80 as measured by `perf`."
- "Generate a medieval stone bridge flanked by turned iron lanterns and wooden signposts using `prop-craft`, export each piece as `.glb` and audit their triangle counts."

## Pair with worlds, foliage and styles

Surround city blocks with [procedural trees](/guides/procedural-trees-threejs), [procedural rocks and cliffs](/guides/procedural-rocks-threejs), [WFC tile villages](/guides/procedural-dungeon-wfc-threejs) or render streets through any of the [14 three.js art style skills](/guides/threejs-art-style-skills) such as `inkworks`, `comic-halftone` or `moebius-sable`.
