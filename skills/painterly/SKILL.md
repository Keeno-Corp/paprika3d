---
name: painterly
description: >-
  Gives a three.js game or scene a hand-painted look: a Kuwahara brush-stroke filter (flat strokes that follow the
  edges) and a watercolour finish (paper tooth, wet edges, granulation, a hand wobble, thin low-contrast pigment), as
  one small WebGL post pass with a template scene. Use when the request or its pictures say painterly, painted,
  watercolour or watercolor, gouache, oil paint, impressionist, storybook or picture-book painting, or painted anime-style
  backgrounds. Checked with paprika3d's open and look.
license: MIT
compatibility: The pass and the template run in any browser with WebGL2 (three.js r187 from jsDelivr through an import map; the pass needs three >= 0.160 and a WebGLRenderer, not WebGPURenderer). No packages to install. With paprika3d, open, look, interact, observe and perf check the page.
metadata:
  author: paprika3d
  based-on: "Kuwahara effect by the pmndrs contributors (@react-three/postprocessing v3.2.0, MIT); watercolour model by cloveric (claude-drawing-skill, MIT)"
  sources: "https://github.com/pmndrs/react-postprocessing src/effects/Kuwahara.tsx (added in commit f0c28db, 2026-10-10, v3.2.0; unchanged at e07ef9a, 2026-10-21); https://github.com/cloveric/claude-drawing-skill lib/watercolor.py and examples/watercolor_*.py (commit 6af36dc, 2026-11-08)"
---

# Painterly / watercolour

> Built on two MIT projects, credited and licensed here:
> the brush-stroke filter is the anisotropic generalized **Kuwahara** effect from **@react-three/postprocessing**
> v3.2.0 by the pmndrs contributors ([pmndrs/react-postprocessing](https://github.com/pmndrs/react-postprocessing)),
> itself after Kyprianidis et al. and Maxime Heckel's article "On Crafting Painterly Shaders"; licence
> `LICENSE-react-postprocessing`. The watercolour finish follows the model in **claude-drawing-skill** by cloveric
> ([cloveric/claude-drawing-skill](https://github.com/cloveric/claude-drawing-skill), `lib/watercolor.py`): paper tone
> and tooth, glazes that darken subtractively, wet-edge darkening, granulation and patchy density, and the palette of
> its watercolour examples; licence `LICENSE-claude-drawing-skill`.
>
> paprika3d's changes: the Kuwahara GLSL is unchanged, but runs as a plain three.js ShaderMaterial on a full-screen
> triangle (no React, no postprocessing package): `mainImage`, `inputBuffer` and `texelSize` become `main()`, `tInput`
> and `texel`. The watercolour finish is new GPU code that applies those ideas per pixel (with Bousseau et al.'s density
> step `C (1 - (1 - C)(d - 1))`). `templates/painterly.js`, `templates/index.html` and this text are paprika3d's.

![The template, painted](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Start from the template.** Copy `templates/` (`index.html`, `painterly.js`) into the project, with this folder's
  two `LICENSE-*` files beside `painterly.js`. It is a cottage on a hill by a pond, orbited with the mouse. Its
  `window.__game` (`describe`, `observe`, `act`, `setState`) reads and sets the camera (`azimuth`, `polar`,
  `distance`) and every paint setting under `paint`; `act({ action: "toggle", effect: "paint" })` turns the pass off
  and `effect: "finish"` keeps the strokes without the watercolour. P and F do the same from the keyboard.
- **See it.** `open` with the project as `cwd` and `index.html` as `url`, then `look`. Flat stroke patches, dark wet
  rims, paper grain and pale colour are the look, and the template says so in `intentional`. To judge strokes,
  `look` with `zoom` on a box around the subject: strokes are flat patches with crisp, slightly wobbly borders; a
  smooth gradient there means the input had nothing to paint (failure 1 below). `sample` reads a few colours.
- **Painted or not.** `interact` with `{ action: "toggle", effect: "paint" }` and `look: true` shows the plain render
  beside the last look and how much changed; `look` with `save` keeps a painted baseline and `compare` catches a
  later change that flattens it. `cameras` checks the subject from several views at once: a silhouette that only
  reads from one side is a lighting or contrast fault, not a filter fault.
- **Speed.** `perf` with `variants`, each `code` a `window.__game.setState({ paint: { ... } })`: `{ enabled: false }`
  prices the pass, `{ scale: 0.5, radius: 3 }` the fallback. `viewports` with `phone` shows the look at DPR 3.
- **Models and textures.** Search `asset_search` first, textured models and PBR textures above all: the filter paints
  the variation it is given, so a textured asset paints far better than a flat colour.

## 1. What makes the look

1. **Strokes, not blur.** The Kuwahara filter splits a disc around each pixel into sectors, averages each and keeps the
   calmest ones, so flat areas become flat patches and edges stay sharp. The anisotropic version stretches the disc
   along the local edge, so the patches run with the forms like brush strokes. `radius` is the brush size; `sectors`
   the number of directions it tries.
2. **Something to paint.** Strokes come from variation in the input at 10 to 40 screen pixels: soft dabs in a texture,
   jittered vertex colours, real PBR textures, leaves, light and shadow. The template multiplies every material by one
   256 px canvas of soft light and dark ellipses (`dabs`).
3. **A watercolour palette.** Soft greens, ochre, sienna, slate, a pale blue sky over a warm horizon; no pure black,
   no fully saturated primaries. `PAL` in the template is taken from claude-drawing-skill's washes.
4. **Paper.** A warm white (`#fbf8f1`) under everything, with a fine tooth that catches pigment (granulation) and a
   faint raking light.
5. **Wet edges.** Pigment pools at a wash's rim, so where one stroke meets another the colour darkens. The finish
   darkens by the paint's own luminance steps, so outlines appear only at real shape and colour changes.
6. **Soft light, low contrast.** Hemisphere fill plus a warm low sun with soft shadows, light fog for aerial
   perspective, and the finish lifts the colour toward the paper (`wash`) and pulls saturation down a little.

## 2. Using it

```js
import { Painterly } from './painterly.js';

const renderer = new THREE.WebGLRenderer({ antialias: false });   // the filter smooths edges; MSAA is wasted
renderer.setPixelRatio(1);                                          // see section 3
renderer.toneMapping = THREE.ACESFilmicToneMapping;                 // the finish applies it, and the output colour space
const paint = new Painterly(renderer, scene, camera, { radius: 5 });
paint.setSize(innerWidth, innerHeight);                             // again on every resize, after renderer.setSize
renderer.setAnimationLoop(() => { update(); paint.render(); });     // in place of renderer.render(scene, camera)
paint.settings.radius = 4;                                          // any setting, any time
```

The scene renders into a half-float target, the Kuwahara pass writes a second one, and the finish draws to the
canvas. Settings, with the ranges that hold up in a game:

| setting | default | good range | what it does |
| --- | --- | --- | --- |
| `radius` | 5 | 3 to 8 | brush size in paint-buffer pixels; cost grows with it |
| `sectors` | 8 | 4 to 8 | directions tried; 4 is cheaper and blockier |
| `scale` | 1 | 0.5 to 1 | paint buffers against the canvas; 0.5 is the fallback (a quarter of the pixels, softer strokes) |
| `edges` | 0.6 | 0.3 to 1 | wet-edge darkening |
| `granulation` | 0.15 | 0 to 0.3 | pigment in the paper tooth; above 0.3 it reads as stucco |
| `mottle` | 0.2 | 0 to 0.4 | patchy pigment density over large washes |
| `paper`, `paperColor` | 1, `#fbf8f1` | 0 to 1 | paper tone and tooth |
| `wobble` | 1.5 | 0 to 3 | hand wobble of the paint, in canvas pixels |
| `wash` | 0.06 | 0 to 0.2 | lift toward the paper: lower contrast |
| `saturation` | 0.9 | 0.7 to 1.1 | pigment saturation |
| `finish` | true | | false: strokes alone, an oil or gouache look |
| `enabled` | true | | false: the plain render |

Oil or gouache: `finish: false` (or `paper: 0, edges: 0.3`), `radius` 6 to 8, saturated palette. Watercolour: the
defaults, pale palette, more sky. Storybook: the defaults with `edges` 0.8 and soft rounded models.

## 3. Speed

The filter reads about `radius * sectors * 3 + 9` texels per buffer pixel (129 at the defaults), so its cost is that
times the pixel count. Measured with `perf` on the template at 1280 x 800, DPR 1 (Apple M4 Max), GPU work per frame:
0.7 ms with the pass off, 1.4 ms with the defaults, 1.8 ms at `radius` 8, 1.0 ms at `radius` 3 with 4 sectors, 0.8 ms
at `scale` 0.5. An integrated laptop GPU is several times slower, so budget for it:

- Keep `renderer.setPixelRatio(1)` with the pass on. At DPR 2 the canvas has four times the pixels and the strokes
  come out half the size; if the page must be sharp, set `scale: 0.5` so the paint runs at 1x and the finish at full
  size.
- Laptops at 1x: `radius` up to 5 with 8 sectors. Phones, or a frame over budget: `scale: 0.5, radius: 3, sectors: 4`
  (the fallback; strokes get softer and the wet rims wider, still painted). Price both with `perf` `variants`.
- The finish is cheap: `finish: false` saved no measurable time in `perf`.

## 4. With paprika3d's `post()`

`post()` from fx.js (`../threejs-game/references/fx.md`) draws the scene through its own composer and has no
painterly effect; use one or the other, not both, since each renders the scene itself. Its `grade` and `vignette` are
covered here by `wash`, `saturation` and `paper`; `toon`, `pixelate` and `bloom` belong to other looks. A vignette or a
tint on top: add it to the finish shader's last lines rather than a second chain. On a WebGPURenderer use `post()`'s
`toon` and `grade` instead; this pass is GLSL for WebGL.

## 5. Common failures

1. **Blurred, not painted.** Smooth gradients and flat colours stay smooth: the filter has nothing to break into
   strokes. Give surfaces variation at 10 to 40 screen pixels (dabs texture, vertex-colour jitter, real textures).
   Pixel-scale noise is the opposite fault: it comes out as speckle.
2. **Mush.** A radius larger than a third of the smallest thing that must read eats it: a 15 px enemy needs `radius`
   5 or less. Fewer sectors at a large radius makes blocky smears. Lower `radius` before anything else.
3. **Noise and stucco.** Strong `granulation` or a busy input texture reads as a wall finish or burlap, not paper.
   Keep `granulation` under 0.3 and the input's own noise soft.
4. **Unreadable silhouettes.** The finish lowers contrast. Separate the subject in the scene: a value step between it
   and what is behind (light it, or darker and warmer against a pale cool ground), a colour the background lacks, and
   fog on the distance. Wet edges only outline what already differs.
5. **UI text through the filter.** Text in the scene gets painted into smears. Put the HUD in HTML over the canvas
   (as the template's hint), or draw a HUD scene after `paint.render()` with `renderer.autoClear = false`.
6. **Hard black shadows.** They paint as heavy blots. Soft shadows, a hemisphere fill and shadow colours that stay
   in the palette (cool and mid-value, never black).
7. **Paper slides under a moving camera.** Paper, granulation and wobble live in screen space, so the picture moves
   over a fixed sheet. It is the medium's look; on fast cameras lower `wobble` and `granulation`.
8. **Double tone mapping.** The finish already tone maps and converts to the output colour space; do not add an
   `OutputPass` or set colour space conversions on the passes.
