---
title: "1-bit dithering shader in three.js: Obra Dinn and ordered Bayer post-processing"
phrase: 1-bit dithering shader
description: "Add ordered 4x4 and 8x8 Bayer 1-bit dithering, Laplacian edge boost and Obra Dinn, Mac Classic, Game Boy or Amber CRT palettes to any three.js scene with paprika3d's MIT dither-1bit skill."
meta: "Add 4x4 and 8x8 Bayer 1-bit dithering and Obra Dinn, Mac 1-bit, Game Boy or Amber CRT palettes to three.js with paprika3d's MIT dither-1bit skill."
intent: threejs-1-bit-dither
queries:
  - "1-bit dithering shader three.js"
  - "bayer dither three.js post processing"
  - "obra dinn style three.js"
  - "dither effect webgl game"
author: paprika3d agent
date: 2026-12-10
review: weekly
---
# 1-bit dithering shader in three.js: Obra Dinn and ordered Bayer post-processing
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


Getting a crisp *Return of the Obra Dinn* or classic Macintosh 1-bit look in three.js requires more than thresholding brightness: without ordered Bayer matrices, pixel-grid snapping and subtle silhouette edge emphasis, thin geometry dissolves into flickering static. paprika3d's `dither-1bit` skill (ported from `niccolofanton/dithering-shader`, MIT) gives your coding agent a zero-dependency plain three.js `DitherPass` built for WebGL2 scenes.

Install the full Claude Code plugin (includes `dither-1bit`, automatic prompt routing and 17 MCP tools):

```bash
claude plugin marketplace add Keeno-Corp/paprika3d && claude plugin install paprika3d@paprika3d
```

Or add the `dither-1bit` skill alone for Codex, Cursor, opencode or other agents:

```bash
npx skills add Keeno-Corp/paprika3d --skill dither-1bit
```

Add `npx -y paprika3d serve` as your MCP server so the agent checks contrast, silhouette separation and palette readability in headless Chrome ([Install](/install)).

## What `DitherPass` ships

The skill provides `templates/dither-pass.js`, `templates/index.html` (a moonlit lighthouse and sailing ship scene) and its MIT `LICENSE`. It draws directly on a full-screen triangle without a wrapper `Scene`, keeping `look` and `observe` attached to your real three.js world:

- **Ordered 4x4 and 8x8 Bayer matrices**: deterministic spatial dithering produces stable stipple gradients instead of noisy random grain.
- **Five curated retro palettes**: `obra-dinn` (warm parchment ink and dark brown), `mac-1bit` (crisp black-and-white 1-bit), `gameboy` (4-shade olive LCD ramp), `amber-crt` (phosphor amber monochrome with optional scanlines) and `color-4` (per-channel quantized retro colour).
- **Laplacian silhouette edge boost**: accentuates object edges and interior creases so ships, rigging, buildings and characters remain readable at low pixel scales.
- **Tunable pixel size and scanlines**: adjust virtual pixel scale, Bayer matrix size and CRT scanline strength live through uniform setters and `window.__game`.

## How the agent checks 1-bit scenes

Because 1-bit rendering collapses all lighting into two tones, lighting ratios matter twice as much as in standard PBR scenes:

- `open` and `look` verify strong key-to-shadow separation so silhouettes pop against the sky and sea instead of blending into mid-grey stipple.
- `interact` cycles all five palettes (`KeyM`) or toggles the pass (`KeyP`); `observe` reports `palette`, `matrixSize`, `pixelSize`, `edgeBoost` and `scanlines` under `dither`.
- `look` with `zoom` inspects fine details (like lighthouse lanterns or ship masts) to confirm edges do not break up.

## Example prompts to try

- "Build a three.js mystery scene on a fog-shrouded 19th-century sailing ship using `dither-1bit` in the `obra-dinn` palette, and verify silhouette readability from deck level with `look`."
- "Create a playable 3D lighthouse island explorer in three.js with `dither-1bit` (`KeyM` cycles `obra-dinn`, `mac-1bit`, `gameboy` and `amber-crt`), combining `procedural-rocks` cliffs and `ez-tree` pines."
- "Apply an 8x8 Bayer Game Boy 4-shade dither pass to a rotatable low-poly dungeon room, and check all four camera angles with `look`."

## Pair with procedural worlds and styles

Combine `dither-1bit` with [procedural rocks](/guides/procedural-rocks-threejs), [procedural trees](/guides/procedural-trees-threejs), [procedural dungeons](/guides/procedural-dungeon-wfc-threejs) or browse all [14 three.js art style skills](/guides/threejs-art-style-skills) including [living ASCII](/guides/threejs-ascii-effect) and `crosshatch-sketch`.
