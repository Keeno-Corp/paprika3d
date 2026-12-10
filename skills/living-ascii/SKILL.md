---
name: living-ascii
description: "Directional living ASCII art in three.js: animate still images into ~160k swaying strands with turning 5x7 stroke glyphs and MP4 export, or render any 3D scene through AsciiPass. Use for ASCII art."
license: MIT
compatibility: >-
  Both templates run in any browser with WebGL2 (three.js r187 from jsDelivr through an import map; requires
  WebGLRenderer, not WebGPURenderer). No packages to install to preview. Optional MP4 export uses scripts/server.mjs
  and scripts/check-loop.mjs with ffmpeg on PATH (or ffmpeg-static). With paprika3d, open, look, interact, observe,
  eval and perf check the page.
metadata:
  author: paprika3d
  based-on: "living-ascii by Yusen (yusen-dev/living-ascii, MIT)"
  sources: "https://github.com/yusen-dev/living-ascii (commit 510bd64, 2026-11-04)"
---

# Living ASCII

> Built on **living-ascii** by Yusen ([yusen-dev/living-ascii](https://github.com/yusen-dev/living-ascii), MIT),
> licence `LICENSE`.
>
> paprika3d's changes: the core 5x7 bitmap font (`font5x7.js`) and directional stroke-glyph colour solver (`ascii.js`)
> ship in `templates/ascii/` with resize support (`setSize`), live uniform setters (`setOptions`) and direct quad draws
> (no wrapper `Scene`, so `look` and `observe` stay on the main scene). The full image-to-strand loop pipeline
> (`maps.js`, `field.js`, `post.js`, `main.js`) ships in `templates/image-loop/` with a CDN import map (no build or
> install to preview), a compact JPEG copy of upstream's `grass.png`, `event.code` keyboard handling and a
> `window.__game` bridge. For 3D three.js games and scenes, `templates/ascii/ascii-pass.js` (`AsciiPass`) wraps
> `AsciiStrokes` with a GPU Sobel structure-tensor pass, demonstrated by `templates/scene-3d/index.html`.
> `scripts/server.mjs` and `scripts/check-loop.mjs` resolve `ffmpeg` from `PATH` first and fall back to
> `ffmpeg-static`. Section 0, `ascii-pass.js`, `templates/scene-3d/` and `quality-bar.jpg` are paprika3d's.

![Living ASCII 3D meadow and image-loop glyphs](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Pick the right template.** Copy `templates/ascii/` alongside whichever template fits the request, plus this folder's
  `LICENSE` beside `ascii.js`:
  - **Still image -> seamless ASCII loop** (`templates/image-loop/`): animates a photo of fine directional texture
    (grass, fur, hair, wheat, reeds, brushwork, wind-swept water) into ~160k swaying 7-segment strands and rotated 5x7
    stroke glyphs. Its `window.__game` reads and sets `t` (loop phase in `[0, 1)`), `paused`, `mode` (`"ascii"` or
    `"flow"`), `windDeg`, `lightDeg`, `amp` and `ascii` (`sat`, `glyphBoost`, `highlightBoost`, `lift`, `vignette`);
    `KeyM` switches mode and `Space` pauses.
  - **Interactive 3D three.js scene or game** (`templates/scene-3d/`): draws any `THREE.Scene` + `THREE.Camera` through
    `AsciiPass` (`templates/ascii/ascii-pass.js`). Its `window.__game` reads and sets `t`, `paused`, `camera`
    (`azimuth`, `polar`, `distance`) and `ascii` (`enabled`, `mode`, `sat`, `glyphBoost`, `highlightBoost`, `lift`,
    `vignette`, `edgeThreshold`); `KeyM` toggles `ascii`/`flow`, `KeyP` toggles the pass off, `Space` pauses.
- **See it.** `open` with the project as `cwd` and `index.html` as `url`, then `look`. Crisp 5x7 stroke glyphs,
  subtle vignette and natural colour preservation are the look, and both templates declare so in `intentional`. To
  inspect individual rotated glyphs and check that strokes follow edges or strands without joining into solid bars,
  call `look` with `zoom` on a small box around the subject. `sample` verifies colours stay faithful to the source or
  unfiltered render rather than going neon or washed out.
- **Compare ASCII against strands or plain 3D.** Call `interact` with `{ key: "KeyM" }` (or `{ action: "toggle" }`) and
  `look: true` to compare `ascii` and `flow`, or `{ key: "KeyP" }` in `scene-3d` to compare against plain 3D. Use
  `look` with `sheet` and `{ state: { t: 0.0 } }`, `{ state: { t: 0.25 } }`, `{ state: { t: 0.5 } }` to check that
  glyphs visibly turn as the scene moves.
- **Speed.** Call `perf` with `variants` toggling `window.__game.setState({ ascii: { enabled: false } })` (in 3D) or
  switching `mode: "flow"` (in image-loop). Measured on Apple M4 Max (DPR 1): `scene-3d` runs in 1.5 ms GPU work at
  1280 x 800 (0.6 ms plain 3D, 0.9 ms flow); `image-loop` runs in 3.9 ms GPU work at 1080 x 1772 with 160k strands
  (3.1 ms flow). Keep `renderer.setPixelRatio(1)`: glyphs are 5x7 buffer pixels, so DPR 2 shrinks characters to half
  size and quadruples shader work.

## 1. How the directional ASCII shader works

1. **Two glyph families in one atlas.** `AsciiStrokes` builds a single nearest-filtered `DataTexture` strip of 42
   glyphs, each 5x7 pixels with the last column and bottom row left blank so adjacent cells never fuse:
   - 10 hand-drawn density ramp glyphs (` .:-+=o*#@` in `font5x7.js`) for cells with no clear direction (undergrowth,
     gaps, flat sky).
   - 32 fitted directional strokes (8 angles over `[0, pi)` x 4 weights: light to heavy). `fitStroke()` searches length
     and thickness so every angle lights roughly the same number of pixels per weight; otherwise horizontal lines read
     darker than diagonal ones.
2. **Doubled-angle direction pass (`tDir`).** Because a stroke at angle `theta` looks the same as `theta + pi`,
   headings are written as `(cos 2*theta, sin 2*theta) * w` in `rg` and weight `w` in `b`. Averaging those vectors
   across a 5x7 cell gives both the dominant orientation (`0.5 * atan(y, x)`) and coherence (`length(xy) / z`).
   - In `image-loop`, each swaying strand renders its exact animated tangent directly into `dirRT`.
   - In `scene-3d`, `AsciiPass` derives `dirRT` on the GPU from a 3x3 tent-smoothed Sobel structure tensor of the
     rendered frame's perceptual luminance, perpendicular to the gradient (so strokes run along edges and textures).
     You can also pass a custom direction renderer `asciiPass.render((dirRT) => ...)` if your 3D scene has explicit
     motion vectors or grass/fur tangents.
3. **Per-cell colour solve.** Naive tinted ASCII either dims the image (because dark background pixels eat brightness)
   or blows highlights into neon. `AsciiStrokes` computes each glyph's exact lit coverage `f` (`uCover[idx]`), sets the
   stroke colour (`ink`) a step brighter than the cell colour with a soft warm-cream shoulder near 1.0, and solves the
   background glow `b` so `f * luma(ink) + (1 - f) * luma(c * b)` matches the cell's target luminance. At viewing
   distance, exposure and hues stay true to the underlying render.

## 2. Image-to-living-ASCII loop workflow

1. **Check the source image first.** Read the image with `reference` and say whether it suits the strand effect before
   rendering. Best subjects have many fine directional strokes: grass, wheat, fur, hair, reeds, brushstroke paintings,
   wind-swept water. Hard-edged subjects (buildings, faces, text) smear because the strands cross their outlines; tell
   the user up front or use `scene-3d` / `AsciiPass` instead.
2. **Preview and tune with paprika3d.** Copy `templates/image-loop/` and `templates/ascii/` into the project (put the
   user's image beside `index.html` or in `input/`), then open `index.html?img=input/NAME.jpg`. Tune via URL
   parameters or `window.__game.setState(...)`:
   - `img`: path to source image (default `grass.jpg`).
   - `mode`: `ascii` or `flow` (strands without ASCII).
   - `width` / `height`: output pixels (default `width=1080`, height follows image). Setting both crops to that aspect
     ratio around `focus=x,y` (0 to 1, default `0.5,0.5`). For wallpapers, render at native screen resolution (e.g.
     `3840x2160` desktop, `1290x2796` phone): never render small and upscale, because 5x7 glyphs blur.
   - `wind`: `auto` (follows the image's structure tensor) or degrees (`0` = right, `90` = up).
   - `light`: degrees where the source image's light comes from (`130` = upper left, `45` = upper right, `270` = below).
   - `amp`: sway amplitude (default `1`; raise to `1.3` to `1.5` if motion reads too subtle at phone size).
   - `density`: strand count multiplier (default `1`; raise if strands look too fat or sparse).
   - `loop` (seconds, default `12`), `fps` (default `30`), `t` (0 to 1 freeze for stills), `export` (`ascii,flow`).
3. **Optional MP4 export.** Previewing and inspecting stills needs no server or packages. When the user wants an MP4
   video file, run `node scripts/server.mjs <project-dir>` (requires `ffmpeg` on `PATH` or `ffmpeg-static`) and open
   `http://localhost:5177/?img=...&export=ascii,flow` until `document.title` reads `done`. Output lands in
   `out/<name>-ascii.mp4` and `out/<name>-flow.mp4`.
4. **Verify every export.**
   - **Seamless loop:** `node scripts/check-loop.mjs out/<name>-ascii.mp4` must print `OK seamless` (last -> first PSNR
     within 1 dB of an ordinary frame step). Every motion term in `field.js` repeats an integer number of times per
     loop, so a longer `loop` only slows motion down.
   - **Motion reads at phone size:** compare two frames 0.5 s apart scaled to 360 px wide; PSNR should be ~25 dB or
     lower (if 29+, raise `amp`).
   - **True colour and zero NaN specks:** compare the ASCII render against `mode=flow` via `look` and `sample`. Bright
     areas should not turn fluorescent or white-washed, and no black squares should appear.

## 3. Using AsciiPass on a 3D three.js scene

```js
import { AsciiPass } from './ascii/ascii-pass.js';

const ascii = new AsciiPass(renderer, scene, camera, {
  sat: 0.97,
  glyphBoost: 2.0,
  highlightBoost: 1.3,
  lift: 1.0,
  vignette: 0.16,
  edgeThreshold: 0.04,
});

// on resize:
ascii.setSize(innerWidth, innerHeight);

// each frame:
ascii.render();
```

- **Give the structure tensor something to follow.** Just like `painterly`, flat untextured solids leave only their
  outer silhouette edges directional, while textured surfaces, brushstrokes, stone courses, rippling water and instanced
  grass give the tensor rich directional strokes across the whole frame.
- **Keep UI in HTML.** Put HUD text and menus in DOM elements above the canvas so 5x7 glyphs never chew up small UI
  labels.
- **Tuning `edgeThreshold`.** Lower (`0.02` to `0.035`) turns subtle gradients (clouds, distant hills) into directional
  strokes; higher (`0.06` to `0.10`) reserves directional strokes for crisp silhouettes and strong textures while softer
  areas stay in the clean dot/symbol density ramp.

## 4. Pitfalls already solved (keep them solved)

- **NaN black specks:** MSAA can extrapolate varyings slightly outside `[0, 1]`; `pow()` of a negative number produces
  `NaN`, which spreads into black squares. Always `clamp()` before `pow()` and guard `atan(0, 0)`.
- **Loop seam:** every moving term in `field.js` must complete a whole number of cycles per loop, and drifting noise
  must use periodic `pfbm` with an integer period on the drift axis.
- **GLSL traps:** never end a GLSL comment in a backslash, and never name a variable `half` (reserved in GLSL).
- **Brightness by angle:** keep `fitStroke()` matching lit pixel counts across all 8 angles; raw rotated lines make
  horizontal regions look darker than diagonals.
- **Colour balance:** keep strokes at the cell's own hue with the soft warm-cream shoulder above 0.75; whitening loses
  colour and boosting saturation turns the image neon.
- **Keep `renderer.setPixelRatio(1)`.** Higher DPR shrinks the 5x7 glyph cells and multiplies fragment cost.
