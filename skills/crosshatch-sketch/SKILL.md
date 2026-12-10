---
name: crosshatch-sketch
description: "Pen-and-ink cross-hatching, copperplate engraving and graphite sketchbook post-pass for three.js (Sobel contours, 4-level tonal hatching, paper grain). Use for crosshatch, engraving or woodcut 3D."
license: MIT
compatibility: >-
  The pass and template run in any browser with WebGL2 (three.js r187 from jsDelivr through an import map; requires
  WebGLRenderer, not WebGPURenderer). No packages or external paper textures required. With paprika3d, open, look,
  interact, observe, eval and perf check the page.
metadata:
  author: paprika3d
  based-on: "sketch by Jaume Sanchez / thespite (spite/sketch, MIT)"
  sources: "https://github.com/spite/sketch post-cross-hatch-i/post.js, post-cross-hatch-ii/post.js, post-cross-hatch-iii/post.js, post-lines-i/post.js and shaders/ (commit eaf9b4a, 2026-08-02)"
---

# Crosshatch Sketch

> Built on **sketch** by Jaume Sanchez / thespite ([spite/sketch](https://github.com/spite/sketch), MIT), licence
> `LICENSE`.
>
> paprika3d's changes: combined upstream's normal-buffer Sobel ink contours (`shaders/sobel.js`), directional tonal
> hatching (`post-cross-hatch-i/post.js`, `post-lines-i/post.js`), anti-aliased line stepping (`shaders/aastep.js`),
> and darken compositing (`shaders/blend-darken.js`) into a single plain three.js pass
> (`templates/crosshatch-pass.js`, `CrosshatchPass`) with direct full-screen triangle draws (no wrapper `Scene`),
> linearized hardware depth silhouettes alongside normal creases, procedural warm paper grain (zero external PNG
> files), and three modes (`pen-ink`, `engraving`, `graphite`). Section 0, `templates/crosshatch-pass.js`,
> `templates/index.html` and `quality-bar.jpg` are paprika3d's.

![Classical temple rotunda in pen-and-ink crosshatch sketch](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Start from the template.** Copy `templates/crosshatch-pass.js`, `templates/index.html` and this folder's `LICENSE`
  into the project. The template is a sunlit classical temple rotunda with fluted columns, a central Greek amphora
  with rotating bronze armillary rings, a fallen column drum and Mediterranean cypresses. Its `window.__game`
  (`describe`, `observe`, `act`, `setState`) reads and sets `t`, `paused`, `camera` (`azimuth`, `polar`, `distance`)
  and every setting under `sketch` (`enabled`, `mode`, `spacing`, `lineWidth`, `contourWidth`, `contourStrength`,
  `wobble`, `grain`, `colorWash`, `contrast`). `KeyM` cycles `pen-ink`, `engraving` and `graphite`; `KeyP` toggles the
  pass off to show plain 3D; `Space` pauses.
- **See it.** `open` with the project as `cwd` and `index.html` as `url`, then `look`. Crisp ink outlines on fluted
  columns, progressive 4-level hatching inside cast shadows and warm sketchbook paper grain are the look, and the
  template declares so in `intentional`. Call `look` with `zoom` on the amphora and shadowed column flutes to verify
  strokes stay anti-aliased and distinct without Moire shimmer.
- **Compare sketch modes and raw 3D.** Call `interact` with `{ key: "KeyM" }` and `look: true` to compare `pen-ink`,
  `engraving` and `graphite`, or `{ key: "KeyP" }` to compare against raw 3D. Use `look` with `sheet` across
  `{ state: { mode: "pen-ink" } }`, `{ state: { mode: "engraving" } }` and `{ state: { mode: "graphite" } }`.
- **Speed.** `CrosshatchPass` draws the scene once for colour + hardware `DepthTexture`, once with `MeshNormalMaterial`
  for interior crease detection, and one full-screen composite triangle. Call `perf` with `variants` toggling
  `window.__game.setState({ sketch: { enabled: false } })` to measure the normal-pass and shader cost. Keep
  `renderer.setPixelRatio(1)` so line spacing and contour width stay physically consistent.

## 1. How the crosshatching pass works

1. **Depth + normal Sobel ink contours.** A normal pass alone misses silhouettes where two parallel planes overlap at
   different depths; a depth pass alone misses interior architectural creases (flutes, cornices, carved steps).
   `CrosshatchPass` runs 3x3 Sobel on both view-space normals and relative linearized depth, hiding `scene.background`
   during the normal pass so the sky stays clean paper.
2. **Four progressive tonal hatch layers.** Perceptual luminance after tone mapping drives four crisp directional line
   sets (`+45 deg` diagonal, `-45 deg` counter-diagonal, horizontal mid-shadow, and dense 2x crosshatch in deep
   shadows). Analytical `fwidth()` anti-aliasing keeps thin strokes crisp across camera movement.
3. **Three distinct drawing media.**
   - `pen-ink`: warm sepia-black ink on ivory sketchbook paper, hand-wobbled 4-level crosshatch, subtle watercolour
     tint wash (`colorWash: 0.14`).
   - `engraving`: copperplate burin lines whose thickness swells smoothly with shadow darkness on antique rag paper,
     tight wobble, zero wash.
   - `graphite`: soft wide pencil strokes that break up organically across toothy cotton paper grain.
4. **Procedural warm paper grain.** Multi-scale value noise plus directional rag fibres and raking tooth relief create
   warm paper texture in the shader with no external image downloads.

## 2. Using CrosshatchPass

```js
import { CrosshatchPass } from './crosshatch-pass.js';

const renderer = new THREE.WebGLRenderer({ antialias: false });
renderer.setPixelRatio(1);
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFShadowMap;

const sketch = new CrosshatchPass(renderer, scene, camera, {
  mode: 'pen-ink', // 'pen-ink' | 'engraving' | 'graphite'
});
sketch.setSize(innerWidth, innerHeight); // call again on resize

renderer.setAnimationLoop(() => {
  update();
  sketch.render();
});
```

| setting | default (`pen-ink`) | good range | what it does |
| --- | --- | --- | --- |
| `mode` | `'pen-ink'` | `'pen-ink'`, `'engraving'`, `'graphite'` | switches hatching algorithm, ink and paper presets |
| `spacing` | `7.5` | `5` to `12` | pixel distance between parallel hatch strokes |
| `lineWidth` | `1.45` | `0.9` to `2.5` | ink stroke thickness in screen pixels |
| `contourWidth` | `1.35` | `0.8` to `2.5` | Sobel sampling radius for ink outlines |
| `contourStrength` | `0.96` | `0` to `1` | opacity of silhouette and crease outlines |
| `wobble` | `1.35` | `0` to `2.5` | hand-drawn coordinate displacement in pixels |
| `grain` | `0.22` | `0` to `0.45` | sketchbook paper tooth and fibre visibility |
| `colorWash` | `0.14` | `0` to `0.5` | subtle tint from scene colours over the paper |
| `contrast` | `1.12` | `0.8` to `1.5` | tonal contrast before hatching thresholds |
| `enabled` | `true` | boolean | false renders the plain 3D scene |

## 3. Common failures

1. **Flat white silhouettes with no hatching.** High ambient light pushes every lit surface above 0.8 luminance so none
   of the four hatch tiers trigger. Use strong raking directional sunlight with crisp `THREE.PCFShadowMap` shadows and
   moderate hemisphere fill (`0.45` to `0.6`).
2. **Hatch lines swimming across the sky.** Keep `camera.far` reasonable and let the shader's `isSky` depth mask lift
   sky luminance so open sky stays clean paper.
3. **False outlines around skyboxes.** `CrosshatchPass` clears `scene.background` temporarily during the normal pass;
   if you add a custom sky dome mesh, either give it `depthWrite: false` or keep its radius close to `camera.far`.
4. **Screen-space hatch swimming on fast motion.** Screen-space hatching is the medium's look (like an animated ink
   flipbook); for fast-moving cameras keep `wobble` modest (`0.8` to `1.4`) so lines stay calm.
