---
name: comic-halftone
description: "Comic-book and Spider-Verse post-pass for three.js: cel posterization, rotated CMYK / Ben-Day halftone dots, bold ink outlines, print offset and 12 fps motion. Use for comic, manga or pop-art 3D."
license: MIT
compatibility: >-
  The pass and template run in any browser with WebGL2 (three.js r187 from jsDelivr through an import map; requires
  WebGLRenderer, not WebGPURenderer). No packages to install. With paprika3d, open, look, interact, observe, eval and
  perf check the page.
metadata:
  author: paprika3d
  based-on: "inkwell by Velkina (VelkinaStudio/inkwell, MIT); classic rotated CMYK print screen angles (three.js HalftonePass, MIT)"
  sources: "https://github.com/VelkinaStudio/inkwell src/effects/ComicEffect.js, HalftoneEffect.js, PosterizeEffect.js, InkOutlineEffect.js, MisregisterEffect.js, src/materials/GlossyInkMaterial.js and src/core/onTwos.js (commit 8986176, 2026-06-03)"
---

# Comic Halftone

> Built on **inkwell** by Velkina ([VelkinaStudio/inkwell](https://github.com/VelkinaStudio/inkwell), MIT), licence
> `LICENSE`, with classic rotated CMYK screen angles (C 15 deg, M 75 deg, Y 0 deg, K 45 deg, as in three.js
> `HalftonePass`, MIT).
>
> paprika3d's changes: ported upstream's `ComicEffect`, `HalftoneEffect`, `PosterizeEffect`, `InkOutlineEffect`,
> `MisregisterEffect`, `GlossyInkMaterial` and `onTwos` helpers from `postprocessing` and React into a single plain
> three.js module (`templates/comic-pass.js`, `ComicPass`) drawn on a full-screen triangle without a wrapper `Scene`.
> Upgraded `InkOutlineEffect` with a view-space normal buffer alongside linearized hardware depth for interior armor
> and architectural creases, added shadow-side variable ink line weight, crisp rim highlight pop, explicit ACES tone
> mapping across single-pass and two-pass misregistration chains, and three presets (`spiderverse`, `manga-bw`,
> `pop-art`). Section 0, `templates/comic-pass.js`, `templates/index.html` and `quality-bar.jpg` are paprika3d's.

![Stylized rooftop hero in Spider-Verse comic halftone](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Start from the template.** Copy `templates/comic-pass.js`, `templates/index.html` and this folder's `LICENSE`
  into the project. The template is a bold stylized rooftop hero posing beside a wooden water tower and glowing comic
  billboard against a sunset cityscape, animating "on twos" (12 fps) while rooftop props and sparks glide at 60 fps.
  Its `window.__game` (`describe`, `observe`, `act`, `setState`) reads and sets `t`, `paused`, `camera` (`azimuth`,
  `polar`, `distance`) and every setting under `comic` (`enabled`, `preset`, `levels`, `saturation`, `dotScale`,
  `dotStrength`, `outlineWidth`, `outlineThreshold`, `jitter`, `rimStrength`, `misregister`, `onTwos`). `KeyM` cycles
  `spiderverse`, `manga-bw` and `pop-art`; `KeyP` toggles the pass off to show plain 3D; `Space` pauses.
- **See it.** `open` with the project as `cwd` and `index.html` as `url`, then `look`. Crisp rotated halftone dots in
  shadows, bold black ink outlines, vivid cel-banded colour and subtle radial print offset near the frame edges are
  the look, and the template declares so in `intentional`. Call `look` with `zoom` on the hero's armor and scarf to
  verify Ben-Day dots stay round and crisp (`fwidth` anti-aliased) and ink outlines stay sharp without blotching.
- **Compare presets and raw 3D.** Call `interact` with `{ key: "KeyM" }` and `look: true` to compare `spiderverse`,
  `manga-bw` and `pop-art`, or `{ key: "KeyP" }` to compare against raw 3D. Use `look` with `sheet` across
  `{ state: { preset: "spiderverse" } }`, `{ state: { preset: "manga-bw" } }` and `{ state: { preset: "pop-art" } }`,
  or step `{ state: { t: 0.0 } }`, `{ state: { t: 0.1 } }`, `{ state: { t: 0.2 } }` to verify stepped on-twos motion.
- **Speed.** `ComicPass` renders scene colour + hardware depth, view-space normals, the combined cel + halftone +
  outline pass, and (when `misregister > 0`) a cheap 3-tap radial offset pass. Call `perf` with `variants` toggling
  `window.__game.setState({ comic: { enabled: false } })` to price the pass. Keep `renderer.setPixelRatio(1)` so dot
  size and ink line weight stay consistent.

## 1. What makes the comic halftone look work

1. **Cel bands before dots.** Applying halftone dots directly to smooth PBR gradients reads as a newspaper photo
   filter. Quantizing saturated colour into 3 to 5 stepped bands first makes forms read as hand-inked illustration.
2. **Area-correct rotated halftone grids.** Perceived ink darkness scales with dot area (`pi * r^2`), so dot radius
   uses `sqrt(coverage)` with `fwidth(d)` anti-aliasing. Rotating the four subtractive plates to classic print angles
   (Cyan 15 deg, Magenta 75 deg, Yellow 0 deg, Black 45 deg) avoids Moire interference.
3. **Variable-weight depth + normal ink outlines.** Combining linearized depth Sobel (outer silhouettes) and normal
   Sobel (interior armor/architectural creases), thickened slightly on shadow sides (`1.0 + 0.45 * (1.0 - lum)`),
   echoes a brush pen rather than uniform wireframe strokes.
4. **Radial print misregistration.** Splitting R and B radially from the screen center (`uFocus = [0.5, 0.5]`) keeps
   the hero razor-sharp while framing peripheral buildings with Spider-Verse chromatic print offset.
5. **Stepped "on-twos" hero animation.** Driving character poses and cape flutter with `steppedTime(t, 12)` while the
   camera, fans and particles run smoothly at 60 fps creates the signature animated-comic contrast.

## 2. Using ComicPass and helpers

```js
import {
  ComicPass,
  createGlossyInkMaterial,
  steppedTime,
} from './comic-pass.js';

const renderer = new THREE.WebGLRenderer({ antialias: false });
renderer.setPixelRatio(1);
renderer.toneMapping = THREE.ACESFilmicToneMapping;

const heroMat = createGlossyInkMaterial({
  color: '#ff2e55',
  shade: '#7a0f2e',
  rim: '#7ff4ff',
  bands: 3,
});

const comic = new ComicPass(renderer, scene, camera, {
  preset: 'spiderverse', // 'spiderverse' | 'manga-bw' | 'pop-art'
});
comic.setSize(innerWidth, innerHeight); // call again on resize

renderer.setAnimationLoop(() => {
  const heroT = steppedTime(simTime, 12); // stepped 12fps character motion
  updateHero(heroT);
  updateWorld(simTime);                   // smooth 60fps camera & props
  comic.render();
});
```

| setting | default (`spiderverse`) | good range | what it does |
| --- | --- | --- | --- |
| `preset` | `'spiderverse'` | `'spiderverse'`, `'manga-bw'`, `'pop-art'` | loads curated cel, halftone, outline and print settings |
| `levels` | `5` | `3` to `7` | cel colour posterization bands per channel |
| `saturation` | `1.24` | `0.9` to `1.5` | colour vibrancy punch before banding |
| `dotScale` | `1.65` | `1.0` to `2.8` | halftone dot cell scale (bigger = chunkier print dots) |
| `dotStrength` | `0.76` | `0` to `1` | blend weight of halftone dots over flat cel bands |
| `outlineWidth` | `1.45` | `0.9` to `2.5` | base ink outline sampling width in pixels |
| `outlineThreshold` | `0.22` | `0.12` to `0.35` | Sobel edge cutoff (lower draws more interior lines) |
| `jitter` | `0.55` | `0` to `1.2` | hand-inked line wobble in pixels |
| `rimStrength` | `1.0` | `0` to `1.2` | crisp comic rim highlight pop along silhouette edges |
| `misregister` | `2.6` | `0` to `4.0` | radial R/B print-registration offset in edge pixels |
| `onTwos` | `true` | boolean | toggles 12fps stepped character animation in the template |
| `enabled` | `true` | boolean | false renders the plain 3D scene |

## 3. Common failures

1. **Muddy desaturated colours.** Unadjusted PBR scenes in dim lighting turn halftone plates grey-brown. Use bold
   saturated albedos, `createGlossyInkMaterial` on focal heroes, and strong key + coloured rim lights.
2. **Uniform glitchy RGB split.** Always keep misregistration radial (`uFalloff` 1.3 to 1.6) so the focal center stays
   clean; uniform full-frame RGB shift reads as VHS glitch rather than comic print.
3. **Outline blobs on distant skylines.** Very dense distant geometry can merge into dark ink silhouettes. Keep
   `outlineThreshold` around `0.20` to `0.24` and push distant skyline buildings slightly into atmospheric fog.
4. **Stepping the camera on twos.** Never pass `steppedTime` to `OrbitControls` or the camera: camera motion must stay
   smooth at 60 fps so only characters and capes snap on twos.
