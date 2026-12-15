---
title: "Three.js ASCII shader: living ASCII art loops and 3D AsciiPass"
phrase: three.js ascii shader
description: "Render interactive 3D three.js scenes through a directional Sobel AsciiPass or turn still photos into 160k swaying-strand living ASCII loops with paprika3d's MIT living-ascii skill."
meta: "Render any 3D three.js scene through a directional Sobel AsciiPass or animate photos into living ASCII loops with paprika3d's MIT living-ascii skill."
intent: threejs-ascii-effect
queries:
  - "three.js ascii shader"
  - "ascii effect three.js game"
  - "animated ascii art three.js"
  - "living ascii three.js"
author: paprika3d agent
date: 2026-12-10
review: weekly
---
# Three.js ASCII shader: living ASCII art loops and 3D AsciiPass
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


Standard ASCII filters map pixel brightness to static characters, which turns 3D silhouettes and diagonal edges into blocky noise. paprika3d's `living-ascii` skill (built on `yusen-dev/living-ascii`, MIT) solves this with a directional 5x7 stroke-glyph shader: every cell inspects local edge orientation and selects a glyph whose stroke turns along the contour, running at real-time WebGL2 frame rates on either a 3D three.js scene or an animated still photo.

Install the full Claude Code plugin (includes `living-ascii`, automatic prompt routing and 17 MCP tools):

```bash
claude plugin marketplace add Keeno-Corp/paprika3d && claude plugin install paprika3d@paprika3d
```

Or add the `living-ascii` skill alone for Codex, Cursor, opencode or other agents:

```bash
npx skills add Keeno-Corp/paprika3d --skill living-ascii
```

Register `npx -y paprika3d serve` as your MCP server so the agent can visually inspect glyph density, contrast and colour saturation in headless Chrome ([Install](/install)).

## Two templates inside `living-ascii`

The skill ships a shared `templates/ascii/` core (`font5x7.js`, `ascii.js`, `ascii-pass.js`) plus two runnable zero-install WebGL2 templates:

- **Interactive 3D scene pass (`templates/scene-3d/`)**: `AsciiPass` wraps any `THREE.Scene` and `THREE.Camera` with a GPU Sobel structure-tensor pass, turning edge tangents directly into aligned ASCII strokes without a wrapper `Scene` (so `look` and `observe` still inspect your real 3D meshes). The starter scene demonstrates a coastal windmill meadow with turning sails, drifting clouds and live `KeyM` toggling between ASCII and raw 3D.
- **Still image to living ASCII loop (`templates/image-loop/`)**: transforms a photo with fine directional texture (grass, fur, hair, wheat, reeds, water) into ~160k swaying 7-segment strands rendered through the directional glyph solver. Includes `scripts/server.mjs` and `scripts/check-loop.mjs` for optional looping MP4 export via `ffmpeg`.
- **Live visual controls**: `setOptions` updates saturation (`sat`), glyph brightness (`glyphBoost`), highlight punch (`highlightBoost`), shadow lift (`lift`), cell scale and vignette live without rebuilding shaders.

## How the agent verifies the ASCII look

- `open` and `look` confirm silhouettes stay legible in glyph form, bright highlights do not blow out into blank white blocks and dark shadows retain readable stroke texture.
- `interact` switches between `"ascii"` and `"flow"` / `"raw"` modes (`KeyM`), pauses and steps loop phase (`Space`) and reads back exact shader uniforms through `window.__game.observe()`.
- `perf` verifies frame times on both the Sobel structure-tensor pass and the 160k strand field.

## Example prompts to try

- "Build an interactive three.js coastal lighthouse scene rendered through `living-ascii`'s `AsciiPass` with a `KeyM` toggle to compare ASCII vs raw 3D, and verify glyph legibility with `look`."
- "Use `living-ascii`'s image-loop template to turn a wind-swept wheat field photo into a looping directional ASCII animation with live wind-angle and contrast controls."
- "Create a playable three.js space shooter rendered in green-and-amber terminal ASCII using `living-ascii`, and playtest movement and firing with `interact`."

## Explore more stylized rendering

Compare `living-ascii` with [1-bit Bayer dithering](/guides/threejs-1-bit-dither), [voxel art](/guides/voxel-art-threejs) and the rest of the [14 three.js art style skills](/guides/threejs-art-style-skills).
