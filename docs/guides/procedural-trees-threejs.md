---
title: "Procedural tree generator in three.js: multi-species foliage and GLB export with ez-tree"
phrase: procedural tree generator
description: "Generate oak, pine, aspen, willow and bush 3D trees in three.js with procedural canvas PBR bark and leaf textures, wind sway, LODs and binary .glb export using paprika3d's ez-tree skill."
meta: "Generate oak, pine, aspen, willow and bush 3D trees in three.js with wind sway, LODs and .glb export using paprika3d's MIT ez-tree skill."
intent: procedural-trees-threejs
queries:
  - "procedural tree generator three.js"
  - "three.js procedural tree glb export"
  - "ez-tree three.js"
  - "generate trees for three.js game with ai"
author: paprika3d agent
date: 2026-12-10
review: weekly
---
# Procedural tree generator in three.js: multi-species foliage and GLB export with ez-tree
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


If an AI coding agent builds a three.js forest from cones and spheres, the scene looks like placeholders. paprika3d's `ez-tree` skill (adapted from `dgreenheck/ez-tree`, MIT) gives your agent a deterministic, multi-species procedural tree generator in plain WebGL2 three.js with canvas-generated bark and leaf PBR maps, vertex-shader wind sway, level-of-detail geometry and one-click `.glb` export, with zero external image assets or build steps.

Install the full Claude Code plugin (includes `ez-tree`, automatic prompt routing and visual verification tools):

```bash
claude plugin marketplace add Keeno-Corp/paprika3d && claude plugin install paprika3d@paprika3d
```

Or add the `ez-tree` skill alone to Codex, Cursor, opencode or another agent:

```bash
npx skills add Keeno-Corp/paprika3d --skill ez-tree
```

Pair it with the stdio MCP server (`npx -y paprika3d serve`) so the agent can inspect silhouettes, canopy density and frame cost in headless Chrome ([Install](/install)).

## What the `ez-tree` skill builds

The skill ships `templates/ez-tree.js`, `templates/index.html` and its MIT `LICENSE`. Every tree is driven by a numeric seed and a species preset, so regenerating a grove reproduces the exact branching structure across runs:

- **Five built-in species presets**: `oak` (wide gnarly boughs and full crown), `pine` (tall straight trunk with tiered conical needles), `aspen` (slender pale bark with fluttering canopy), `willow` (arching limbs with drooping leaf curtains) and `bush` (low multi-stem shrub clusters).
- **Procedural canvas PBR textures**: bark albedo, normal and roughness maps plus alpha-tested leaf cards are painted on offscreen canvases at load time, avoiding missing-texture 404s and large asset downloads.
- **Wind sway and LOD support**: gentle vertex-level breeze animation keeps foliage alive at 60 fps, and branch/leaf subdivision scales down for distant forest backdrops.
- **Direct binary `.glb` export**: `GLTFExporter` serializes any active tree or preset to a self-contained `.glb` file ready for reuse across scenes or audit with paprika3d's `model_audit`.

## When to use ProcThreeTree instead

The same skill bundles the MIT-licensed [ProcThreeTree](https://github.com/SamG-Coder/ProcThreeTree)
runtime by SamG-Coder and contributors. Use it for a wider species catalog, saved TreeGen Studio recipes, or depth
impostors for distant trees. Follow the [skill's ProcThreeTree instructions](https://github.com/Keeno-Corp/paprika3d/blob/main/skills/ez-tree/SKILL.md#4-procthreetree)
to copy the runtime and its licence into a three.js r187 project.

## How the agent verifies trees with paprika3d

The showcase template exposes a `window.__game` bridge and `event.code` keyboard controls so the agent checks its work rather than guessing from code:

- `open` and `look` verify that trunks are grounded on terrain with no floating roots, canopies read as natural volumes and backlit leaves catch rim light without harsh alpha halos.
- `interact` cycles tree presets (`KeyN`), reseeds silhouettes (`KeyR`) and triggers `.glb` export (`KeyE`) while `observe` reports `preset`, `seed`, `triangles` and `heroTriangles`.
- `perf` checks draw calls and triangle budgets before scattering dozens of instanced trees across a large map.

## Example prompts to try

- "Use `ez-tree` to generate a sunlit three.js grove mixing seeded oak, pine and aspen trees on rolling hills, verify with `look` from ground level and above, and keep total draw calls under 60."
- "Build a procedural willow tree generator in three.js with wind sway and a `.glb` export button, then test reseeding and export size with `interact` and `observe`."
- "Populate a rocky coastal cliff scene with wind-swept `ez-tree` pines and `procedural-rocks` boulders rendered in 1-bit Bayer dither style."

## Related workflows

Combine `ez-tree` with [procedural rocks and cliffs](/guides/procedural-rocks-threejs), [procedural buildings and props](/guides/procedural-buildings-threejs) or any of the [14 three.js art style skills](/guides/threejs-art-style-skills) such as `ghibli-anime`, `dither-1bit` or `painterly`. If you want to shrink exported `.glb` trees for production delivery, check [reduce GLB file size in three.js](/guides/reduce-glb-file-size-threejs).
