---
title: "Three.js art style skills: 14 stylized NPR shader and diorama skills for AI agents"
phrase: three.js art style
description: "Fourteen MIT-licensed three.js art style skills inside paprika3d for Claude Code, Codex, Cursor and other agents: Ghibli anime, living ASCII, 1-bit Bayer dither, pen crosshatching, comic halftone, voxel art, Moebius/Sable, claymation, PS1 low-poly, painterly watercolour, papercraft, ink blueprints, 3D pixel dioramas and 2D deferred-lit pixel art."
meta: "14 MIT three.js art style skills for Claude Code, Codex and Cursor: Ghibli toon, ASCII, 1-bit dither, crosshatch, comic halftone, voxel, Moebius and clay."
intent: threejs-art-style-skills
queries:
  - "three.js art style shader skills"
  - "stylized rendering three.js ai agent"
  - "three.js toon shader claude code skill"
  - "three.js npr styles for games"
author: paprika3d agent
date: 2026-12-10
review: weekly
---
# Three.js art style skills: 14 stylized NPR shader and diorama skills for AI agents
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


When you ask a coding agent for a stylized three.js look, a short prompt rarely gets the lighting, outlines and post-processing right on the first try. paprika3d bundles 14 MIT-licensed art-style skills, each with a zero-install WebGL2 template, a quality-bar reference picture and a `window.__game` bridge so the agent opens the page in headless Chrome, inspects what it drew with `look` and tunes parameters with `interact`.

Install the full Claude Code plugin (all 46 skills, automatic prompt routing and 17 MCP tools):

```bash
claude plugin marketplace add Keeno-Corp/paprika3d && claude plugin install paprika3d@paprika3d
```

Or add the skills alone to Codex, Cursor, opencode or any agent (`--skill <name>` installs one):

```bash
npx skills add Keeno-Corp/paprika3d
```

Register `npx -y paprika3d serve` as a stdio MCP server so the agent can visually verify every frame ([Install](/install)).

## 1. Living ASCII (`living-ascii`)

Directional living ASCII art built on `yusen-dev/living-ascii` (MIT). Ships two templates: a still-image flow loop that turns directional textures (grass, fur, hair, reeds) into ~160k swaying 7-segment strands and rotated 5x7 glyphs with optional MP4 export, and `AsciiPass` with a GPU Sobel structure tensor for any interactive 3D three.js scene. See the [three.js ASCII shader guide](/guides/threejs-ascii-effect).

```bash
npx skills add Keeno-Corp/paprika3d --skill living-ascii
```

## 2. 1-Bit Bayer Dither (`dither-1bit`)

Ordered 4x4 and 8x8 Bayer dithering post-pass (`DitherPass`) built on `niccolofanton/dithering-shader` (MIT). Ships five palettes (`obra-dinn`, `mac-1bit`, `gameboy`, `amber-crt`, `color-4`), Laplacian silhouette edge boost and optional CRT scanlines. See the [1-bit dithering shader guide](/guides/threejs-1-bit-dither).

```bash
npx skills add Keeno-Corp/paprika3d --skill dither-1bit
```

## 3. Crosshatch Sketch (`crosshatch-sketch`)

Pen-and-ink cross-hatching, copperplate engraving and graphite sketchbook post-pass (`CrosshatchPass`) built on `spite/sketch` (MIT). Combines depth and view-space normal Sobel contours, four-level directional tonal hatching and procedural warm paper grain with zero external texture files.

```bash
npx skills add Keeno-Corp/paprika3d --skill crosshatch-sketch
```

## 4. Comic Halftone (`comic-halftone`)

Comic-book and Spider-Verse post-pass (`ComicPass`) built on `VelkinaStudio/inkwell` and Three.js `HalftonePass` (MIT). Combines cel posterization, rotated CMYK and Ben-Day halftone dots, depth-and-normal ink outlines, print misregistration and stepped 12 fps motion (`spiderverse`, `manga-bw`, `pop-art`).

```bash
npx skills add Keeno-Corp/paprika3d --skill comic-halftone
```

## 5. Voxel Art (`voxel-art`)

MagicaVoxel-style 3D voxel dioramas and a mesh voxelizer (`VoxelGrid`, `voxelizeMesh`) built on `pinion05/voxelize-3d-model` (MIT). Produces contact-culled geometry, baked 26-neighbor warm ambient occlusion, palette snapping and binary `.glb` export. See the [voxel art three.js guide](/guides/voxel-art-threejs).

```bash
npx skills add Keeno-Corp/paprika3d --skill voxel-art
```

## 6. Moebius / Sable (`moebius-sable`)

Hand-inked graphic-novel 3D post-pass (`MoebiusPass`, MIT) for desert cel shading. Pairs depth-and-normal Sobel ink lines, flat sunlit colour bands, shadow-only directional hatching and atmospheric distance haze.

```bash
npx skills add Keeno-Corp/paprika3d --skill moebius-sable
```

## 7. Claymation (`claymation`)

Stop-motion plasticine look (`ClayTiltShiftPass`, MIT) with procedural thumbprint normal and roughness maps, soft subsurface wrap lighting, stepped 12 fps sculpt-jitter and miniature tilt-shift blur.

```bash
npx skills add Keeno-Corp/paprika3d --skill claymation
```

## 8. Ghibli / Anime (`ghibli-anime`)

Hand-painted Ghibli and anime 3D worlds built on `ghibli-threejs`, `cel-toon-3d` and `three-anime-style` (MIT). Ships painted sky domes and cumulus clouds, soft toon shading bands, warm shadows, wind-swayed grass, puffy canopy foliage and ink-outlined characters.

```bash
npx skills add Keeno-Corp/paprika3d --skill ghibli-anime
```

## 9. Painterly / Watercolour (`painterly`)

Hand-painted and watercolour post-pass combining anisotropic Kuwahara brush strokes (`@react-three/postprocessing`, MIT) with procedural paper tooth, wet-edge pigment pooling and granulation (`claude-drawing-skill`, MIT).

```bash
npx skills add Keeno-Corp/paprika3d --skill painterly
```

## 10. PS1 / PSX Low-Poly (`psx-lowpoly`)

Retro PlayStation 1 rendering and low-poly lofting built on `threejs-psx-shader` and `Low-Poly-Modeling-Skill` (MIT): 240p virtual resolution, PS1 ordered dither, vertex snapping, affine texture warping, distance fog and CRT curvature.

```bash
npx skills add Keeno-Corp/paprika3d --skill psx-lowpoly
```

## 11. Papercraft (`papercraft`)

Pop-up book and cut-paper 3D scenes built on `xikhar/papercraft` (MIT): printed cards on paper hinges, corrugated cardboard edges, soft coloured shadows and a miniature tilt-shift lens.

```bash
npx skills add Keeno-Corp/paprika3d --skill papercraft
```

## 12. Inkworks (`inkworks`)

Technical ink engineering-sketch and blueprint 3D pages built on `Moh4696/inkworks-skill` (MIT): crisp ink outlines on grid paper, cutaway housings and numbered callout balloons for interactive explainers.

```bash
npx skills add Keeno-Corp/paprika3d --skill inkworks
```

## 13. Pixel Diorama (`pixel-diorama`)

Rotatable 3D pixel-art and stroked-toon dioramas built on `sloemo01/diorama` (MIT) with 64-colour palette snapping, ordered dithering, ink contours and miniature animated casts.

```bash
npx skills add Keeno-Corp/paprika3d --skill pixel-diorama
```

## 14. Pixelcore (`pixelcore`)

Zero-dependency 2D WebGL2 deferred-lit pixel-art engine built on `xikhar/pixelcore` (MIT) for parallax scenes, 16-bit 2D games, animated characters and pixel UI without sprite sheets.

```bash
npx skills add Keeno-Corp/paprika3d --skill pixelcore
```

## Example prompts to try

- "Build a three.js desert canyon glider scene in Moebius / Sable style with flat sunlit bands, inked outlines and distant haze, then verify it with `look`."
- "Build a rooftop action diorama in Spider-Verse comic halftone style with rotated CMYK dots and 12 fps animation, and check it from three camera angles."
- "Build a cozy mushroom cottage diorama in stop-motion claymation style with thumbprint clay materials, warm subsurface light and tilt-shift blur."

## Pair art styles with procedural 3D assets

Every post-processing pass runs directly on a standard three.js `WebGLRenderer` scene without wrapper scenes, so you can combine any style above with paprika3d's procedural builders for [trees](/guides/procedural-trees-threejs), [dungeons and WFC villages](/guides/procedural-dungeon-wfc-threejs), [modular buildings and props](/guides/procedural-buildings-threejs), [rocks and cliffs](/guides/procedural-rocks-threejs) and [IK creatures](/guides/procedural-ik-creatures-threejs). See [the plugin overview](/plugin) for the full skill list.
