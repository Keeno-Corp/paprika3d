---
name: dither-1bit
description: "Ordered Bayer 1-bit monochrome and retro-palette dither post-pass for three.js (Obra Dinn, Mac Classic, Game Boy, Amber CRT, 4-colour). Use for 1-bit dithering, Obra Dinn or retro dither shading."
license: MIT
compatibility: >-
  The pass and template run in any browser with WebGL2 (three.js r187 from jsDelivr through an import map; requires
  WebGLRenderer, not WebGPURenderer). No packages to install. With paprika3d, open, look, interact, observe, eval and
  perf check the page.
metadata:
  author: paprika3d
  based-on: "dithering-shader by Niccolo Fanton (niccolofanton/dithering-shader, MIT)"
  sources: "https://github.com/niccolofanton/dithering-shader src/dithering-shader/DitheringShader.ts (commit 805231f, 2026-09-20)"
---

# 1-Bit Bayer Dither

> Built on **dithering-shader** by Niccolo Fanton ([niccolofanton/dithering-shader](https://github.com/niccolofanton/dithering-shader),
> MIT), licence `LICENSE`.
>
> paprika3d's changes: ported upstream's 4x4 ordered Bayer dithering shader (`DitheringShader.ts`) from
> `postprocessing` into a plain three.js `ShaderMaterial` (`templates/dither-pass.js`, `DitherPass`) drawn on a
> full-screen triangle without a wrapper `Scene`, so `look` and `observe` stay on the main scene. Added an 8x8
> recursive Bayer matrix, 4-shade ramp and per-channel RGB colour quantization modes, subtle Laplacian silhouette
> edge boost, optional CRT scanlines, and five curated retro palettes (`obra-dinn`, `mac-1bit`, `gameboy`,
> `amber-crt`, `color-4`). Section 0, `templates/dither-pass.js`, `templates/index.html` and `quality-bar.jpg` are
> paprika3d's.

![Moonlit lighthouse and sailing ship in 1-bit Bayer dither](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Start from the template.** Copy `templates/dither-pass.js`, `templates/index.html` and this folder's `LICENSE`
  into the project. The template is a moonlit headland lighthouse and wooden sailing ship hull rocking on rolling
  waves, orbited with the mouse. Its `window.__game` (`describe`, `observe`, `act`, `setState`) reads and sets `t`,
  `paused`, `camera` (`azimuth`, `polar`, `distance`) and every setting under `dither` (`enabled`, `palette`, `mode`,
  `matrixSize`, `pixelSize`, `levels`, `contrast`, `brightness`, `edgeBoost`, `scanlines`, `invert`). `KeyM` cycles
  the five palettes, `KeyP` toggles the dither pass off to show plain 3D, and `Space` pauses.
- **See it.** `open` with the project as `cwd` and `index.html` as `url`, then `look`. Crisp ordered Bayer dot grids
  and high-contrast two-tone shading are the look, and the template says so in `intentional`. Call `look` with `zoom`
  on the ship sails or lighthouse tower to verify each Bayer cell snaps cleanly to `pixelSize` without soft blur or
  sub-pixel shimmer.
- **Compare palettes and raw 3D.** Call `interact` with `{ key: "KeyM" }` and `look: true` to step through
  `obra-dinn`, `mac-1bit`, `gameboy`, `amber-crt` and `color-4`, or `{ key: "KeyP" }` to compare against the plain
  lit 3D render. Use `look` with `sheet` and `{ state: { palette: "obra-dinn" } }`, `{ state: { palette: "gameboy" } }`,
  `{ state: { palette: "amber-crt" } }` to inspect all palettes side by side.
- **Speed.** `DitherPass` is a single full-screen fragment shader with one primary texture read (five when `edgeBoost`
  is active). Call `perf` with `variants` comparing `window.__game.setState({ dither: { enabled: false } })` to price
  the pass. Keep `renderer.setPixelRatio(1)`: higher DPR shrinks `pixelSize` blocks and multiplies fragment cost.

## 1. What makes 1-bit dithering read

1. **Strong value separation in the 3D scene.** In 1-bit monochrome, hue vanishes and only luminance survives. Place
   a bright moonlit key light, a crisp opposing rim light, and warm local lanterns so dark timber hulls separate from
   dark water and pale sails separate from the night sky.
2. **8x8 vs 4x4 Bayer matrix.** An 8x8 Bayer matrix offers 64 ordered threshold steps, which keeps large sky gradients,
   fog and smooth curved hulls clean without harsh banding. Drop to 4x4 with `pixelSize: 3` for chunkier handheld
   (`gameboy`) or early-PC (`color-4`) charm.
3. **Subtle silhouette edge boost.** Thin geometry (ship masts, rigging stays, lantern mullions) can dissolve between
   dither dots. A light Laplacian sharpen (`edgeBoost: 0.25` to `0.4`) before thresholding locks crisp highlights and
   darks onto thin lines.
4. **No double tone mapping.** `DitherPass` renders the scene into a `HalfFloatType` target, runs Three.js's
   `tonemapping_fragment` and `colorspace_fragment` once inside the dither shader, and maps directly to display sRGB
   palette colours.

## 2. Using DitherPass

```js
import { DitherPass } from './dither-pass.js';

const renderer = new THREE.WebGLRenderer({ antialias: false });
renderer.setPixelRatio(1);
renderer.toneMapping = THREE.ACESFilmicToneMapping;

const dither = new DitherPass(renderer, scene, camera, {
  palette: 'obra-dinn', // 'obra-dinn' | 'mac-1bit' | 'gameboy' | 'amber-crt' | 'color-4'
});
dither.setSize(innerWidth, innerHeight); // call again on resize

renderer.setAnimationLoop(() => {
  update();
  dither.render();
});
```

| setting | default | good range | what it does |
| --- | --- | --- | --- |
| `palette` | `'obra-dinn'` | 5 named presets | loads curated colours, matrix size, pixel size and mode |
| `mode` | `'1bit'` | `'1bit'`, `'ramp4'`, `'color'` | 2-colour threshold, 4-shade ramp, or per-channel RGB quantization |
| `matrixSize` | `8` | `4` or `8` | 4x4 (16 steps, punchy) or 8x8 (64 steps, smooth gradients) |
| `pixelSize` | `2` | `1` to `4` | screen pixels per dither block (snapped to integer) |
| `levels` | `4` | `2` to `8` | RGB steps per channel when `mode: 'color'` |
| `contrast` | `1.18` | `0.8` to `1.6` | tonal contrast before Bayer thresholding |
| `brightness` | `0.02` | `-0.2` to `0.2` | overall exposure lift before thresholding |
| `edgeBoost` | `0.35` | `0` to `0.6` | Laplacian edge sharpening so thin silhouettes survive 1-bit |
| `scanlines` | `0.0` | `0` to `0.6` | horizontal CRT scanline modulation (`amber-crt` uses `0.42`) |
| `invert` | `false` | boolean | flips ink and paper polarity |
| `enabled` | `true` | boolean | false renders the plain 3D scene |

## 3. Common failures

1. **Flat grey soup.** Even ambient lighting puts every surface near 0.5 luminance and fills the screen with a uniform
   checkerboard. Use a strong directional key, deep shadows (`THREE.PCFShadowMap`), and rim lighting.
2. **Blurry dither dots.** Missing `renderer.setPixelRatio(1)` or non-integer `pixelSize` makes Bayer cells alias
   unevenly across the screen. Keep `setPixelRatio(1)` and integer `pixelSize` (`2` or `3`), with `image-rendering: pixelated`
   on the canvas.
3. **UI chewed up by dithering.** Keep HUD labels and dialogue boxes in HTML overlays above the canvas so text stays
   crisp and readable.
4. **Shimmering motion.** High-frequency bump maps or sub-pixel noise strobe under 1-bit thresholding. Prefer clean
   broad forms, chunky architectural stonework, and smooth fog gradients.
