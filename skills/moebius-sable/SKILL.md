---
name: moebius-sable
description: "Moebius / Sable graphic-novel 3D post-pass for three.js: hand-inked depth+normal Sobel outlines, flat desert cel bands, shadow-only hatching and haze. Use for Moebius, Sable or Journey 3D."
license: MIT
compatibility: >-
  Runs in any browser with WebGL2 (three.js r187 from jsDelivr through an import map; requires WebGLRenderer,
  not WebGPURenderer). No packages to install. With paprika3d, open, look, interact, observe, eval and perf
  verify the page.
metadata:
  author: paprika3d
  license: MIT
---

# Moebius / Sable Graphic-Novel Look

> Original paprika3d MIT shader pass and desert canyon template, licence `LICENSE`.

![Moebius and Sable inspired desert canyon with sandstone arches, hover glider and ringed planet](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Start from the template.** Copy `templates/moebius-pass.js`, `templates/index.html`, and this folder's `LICENSE`
  into the project. The template stages a sunlit desert canyon with wind-carved sandstone arches, stepped monolith
  ruins, billowing wind banners, a hovering desert skiff, and a giant pastel ringed planet in the sky. Its
  `window.__game` reads and sets `t`, `paused`, `camera` (`azimuth`, `polar`, `distance`), and all `moebius` pass
  knobs (`enabled`, `palette`, `inkWeight`, `wobble`, `celBands`, `hatchStrength`, `hazeStrength`, `paperGrain`).
- **See it.** `open` with the project as `cwd` and `index.html` as `url`, then `look`. Crisp wobbly sepia/indigo ink
  contours, flat 3-band pastel colour fields, coloured shadows with subtle diagonal pen hatching, and horizon dust haze
  are the look (declared in `intentional`). Use `look` with `zoom` on the hover-glider or sandstone arch to verify the
  hand-inked wobble and shadow-only hatching without cluttered interior noise.
- **Compare pass and palettes.** Call `interact` with `{ key: "KeyP" }` and `look: true` to compare against the plain
  3D render, and `{ key: "KeyM" }` to cycle through `desert-noon`, `dusk-violet`, and `chalk-oasis`.
- **Speed.** Keep `renderer.setPixelRatio(1)` so ink weights stay consistent across displays and the depth/normal
  passes stay fast. Price the pass cost with `perf` `variants` toggling `window.__game.setState({ moebius: { enabled: false } })`.

## 1. What makes the Moebius / Sable look

1. **Hand-inked UV wobble.** Pure Sobel lines on clean 3D meshes read like CAD wireframes. Warping sample UVs by a
   two-octave smooth noise (`wobble: 1.35` px) introduces subtle nib tremor along silhouettes and shadow boundaries.
2. **Depth + view-normal Sobel outlines.** Depth edges draw clean outer silhouettes (including far arches and the ringed
   planet), while view-normal edges catch interior masonry steps and glider seams and fade gently with distance so far
   cliffs never tangle into black ink blobs.
3. **Sun-bleached flat cel bands with coloured shadows.** Geometry luminance snaps cleanly into 2 or 3 graphic-novel
   bands while preserving local hue; shadow bands shift into warm violet-terracotta, indigo, or slate-teal instead of
   muddy grey, while sky pixels (`depth >= 0.99985`) stay smooth atmospheric gradients.
4. **Shadow-only directional ink hatching.** Fine diagonal pen strokes (with light cross-hatching in deep crevices)
   appear strictly inside shadowed geometry bands, keeping sunlit sand dunes clean and airy.
5. **Horizon-hugging desert haze.** Atmospheric dust fades distant mesas toward the warm horizon tint while clearing
   above the horizon so giant ringed planets and zenith skies stay bright.

## 2. Using `templates/moebius-pass.js`

```js
import { MoebiusPass, MOEBIUS_PALETTES } from './moebius-pass.js';

const renderer = new THREE.WebGLRenderer({ antialias: false });
renderer.setPixelRatio(1);
renderer.toneMapping = THREE.ACESFilmicToneMapping;

const moebius = new MoebiusPass(renderer, scene, camera, {
  palette: 'desert-noon', // 'desert-noon' | 'dusk-violet' | 'chalk-oasis'
  inkWeight: 1.15,
  wobble: 1.35,
  celBands: 3,
  hatchStrength: 0.72,
  hazeStrength: 0.65,
});

addEventListener('resize', () => {
  renderer.setSize(innerWidth, innerHeight);
  moebius.setSize(innerWidth, innerHeight);
});

// Each frame, instead of renderer.render(scene, camera):
moebius.render();
```

### Key settings

| setting | default | good range | effect |
| --- | --- | --- | --- |
| `palette` | `'desert-noon'` | `'desert-noon'`, `'dusk-violet'`, `'chalk-oasis'` | Sets ink, shadow fill, highlight and haze colours |
| `inkWeight` | `1.15` | `0.7` to `2.0` | Sobel contour thickness in pixels |
| `wobble` | `1.35` | `0` to `2.5` | Organic hand-inked pen tremor in pixels |
| `celBands` | `3` | `2` or `3` | Flat graphic-novel light bands |
| `hatchStrength` | `0.72` | `0` to `1` | Shadow-only diagonal ink hatching intensity |
| `hazeStrength` | `0.65` | `0` to `1` | Dusty desert horizon haze |
| `paperGrain` | `0.04` | `0` to `0.10` | Subtle Bristol paper grain |
| `enabled` | `true` | `true` / `false` | Bypass pass to inspect raw 3D render |

## 3. Pitfalls already solved

- **Sky normal artifacts:** `MoebiusPass` clears `scene.background` to `null` and alpha to `0` during the
  `MeshNormalMaterial` pass, so the sky gradient never triggers false normal edges or cel banding.
- **Animated silhouettes staying in sync:** Because the normal pass uses `scene.overrideMaterial`, animate thin props
  like desert banner flags through transforms or CPU vertex buffers (not custom shader-only vertex displacement) so
  depth, normals, and colour stay 100% aligned.
- **Double tone mapping:** The fullscreen shader applies `#include <tonemapping_fragment>` and
  `#include <colorspace_fragment>` once before cel quantization and ink compositing; do not chain another output pass.
- **No wrapper `Scene`:** The fullscreen triangle draws directly via `renderer.render(this.quad, this.quadCamera)` so
  inspection tools stay focused on your main scene.
