---
name: psx-lowpoly
description: >-
  Builds three.js games and scenes in the PS1 / PSX retro low-poly style (late-90s PlayStation look): the scene
  rendered at 240 lines and upscaled with hard pixels, the PS1 dither and 15-bit colour, trembling snapped vertices,
  swimming affine textures, fog over a short draw distance, an optional CRT, and low-poly models in the era's budgets
  (smooth-shaded bodies, faceted hair and props, one small nearest-filtered texture atlas). Use when the request or
  its pictures say PS1, PSX, PlayStation 1, retro 3D, low-poly horror, 32-bit era, vertex wobble, affine textures or
  dithered low-res 3D. Checked with paprika3d's open and look.
license: MIT
compatibility: The template and the shader kit run in any browser with WebGL2 (three.js r187 from jsDelivr through an import map; the kit needs three >= 0.160 and nothing else). No packages to install. With paprika3d, open, look, interact, observe, eval and perf check the page; model_run and model_look build and check the low-poly models.
metadata:
  authors: "Parsifal (IAmTheParsifal/Low-Poly-Modeling-Skill); psx-shader contributors (lferreira457/threejs-psx-shader)"
  sources: "https://github.com/IAmTheParsifal/Low-Poly-Modeling-Skill (commit 3e28026, 2026-11-18); https://github.com/lferreira457/threejs-psx-shader (commit f189d59, 2026-07-18)"
  adapted-by: paprika3d
---

# PS1 / PSX low-poly

> Two MIT projects, credited and licensed here:
> the look's kit is **threejs-psx-shader** by the psx-shader contributors ([lferreira457/threejs-psx-shader](https://github.com/lferreira457/threejs-psx-shader),
> itself a port of Math-Man/URP-PSX-FORKED, MIT), licence `LICENSE`; the modelling method is the **Low-Poly-Modeling-Skill**
> by Parsifal ([IAmTheParsifal/Low-Poly-Modeling-Skill](https://github.com/IAmTheParsifal/Low-Poly-Modeling-Skill)), licence
> `LICENSE-Low-Poly-Modeling-Skill`.
>
> paprika3d's changes: the kit's `src/` and `index.js` ship as `templates/psx/`, unchanged but for `FullScreenQuad.js`,
> which draws its quad mesh rather than a Scene holding it, so `look` and `observe` find the game's scene. The
> Low-Poly skill's scripts run inside Blender (`bpy`), so they are left out: its `ring()` and loft builder are ported
> to three.js as `templates/lowpoly.js` (+Y up), and its renders, measuring and gate become paprika3d's `model_run`,
> `model_look`, `look` and `stats`. Its text below is cut to the parts that hold outside Blender, with axes changed to
> three.js's and em-dashes replaced. Section 0 and `templates/index.html` (a small walkable scene) are new.

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Start from the template.** Copy `templates/` into the project (`index.html`, `lowpoly.js`, `psx/`) with this
  folder's `LICENSE` as `psx/LICENSE` and `LICENSE-Low-Poly-Modeling-Skill` beside `lowpoly.js`. It is a night alley:
  the scene goes through `PSXPipeline`, every material through `applyPSXMaterial`, and the figure is a lofted
  blockout. Its `window.__game` (`describe`, `observe`, `act`, `setState`) reads and sets the player and every PSX
  switch (`psx.resolutionHeight`, `steps`, `pattern`, `effects.crt`, `snap`, `affine`, `jitter`), and
  `act({ action: "toggle", effect: "crt" })` turns one effect off.
- **Run and see it.** `open` with the project as `cwd` and `index.html` as `url`, then `look`. Hard pixel edges,
  colour banding and grain are the look, and the template says so in `intentional`. To read the dither crosshatch
  and the 240-line pixels, `look` with `zoom` on a small box; `sample` gives a few points' colours.
- **Snapping and the warp move.** Vertex snapping shows as trembling edges and the affine warp as textures that bend on
  walls seen at an angle: walk with `interact` (`{ key: "KeyW", frames: 60 }`, `look: true`, or `record` for a GIF),
  or `look` with `save` before and `compare` after a change. `observe` and `expect` check the state.
- **Speed.** `perf`: the scene draws at 384 x 240 (on a 16:10 page), so the passes are cheap; the CRT pass alone runs
  at full size.
- **Models.** Before modelling a prop or a figure, search `asset_search` for a low-poly or PSX one. To build one,
  paste `lowpoly.js` without its import line into `model_run` (THREE is in scope there), build it from tables of
  rings, check it with `model_look` and `stats` (`closed` is the weld gate below), and `save` it as a `.glb`. In the
  page, swap the loaded model's materials for `MeshLambertMaterial` with the same map, set the map's filters to
  `THREE.NearestFilter`, and pass each through `applyPSXMaterial`.

## 1. The look: threejs-psx-shader

PS1-style rendering for Three.js: low resolution rendering, ordered dithering, reduced color depth, screen-space
fog, CRT filter, vertex snapping and affine texture mapping. The effects run as post-processing passes and material
patches.

```js
import * as THREE from 'three';
import { PSXPipeline, applyPSXMaterial } from './psx/index.js';

// keep antialiasing off so edges stay aliased
const renderer = new THREE.WebGLRenderer({ antialias: false });
renderer.setPixelRatio(1);

const psx = new PSXPipeline(renderer, scene, camera);
psx.setSize(window.innerWidth, window.innerHeight);

window.addEventListener('resize', () => {
  renderer.setSize(window.innerWidth, window.innerHeight);
  psx.setSize(window.innerWidth, window.innerHeight);
});

function animate(dt) {
  // instead of renderer.render(scene, camera):
  psx.render(dt);
}
```

This creates the default chain (fog, dithering, pixelation, CRT) with reasonable defaults. Vertex snapping and
texture warping are material effects, so they are applied to materials directly:

```js
const material = applyPSXMaterial(
  new THREE.MeshLambertMaterial({ map: texture }),
  { snap: true, affine: 0.75 }
);
```

### Configuration

Each effect lives in its own file under `templates/psx/src/effects/`, and its options are documented in the header
comment of its class file. Effects expose a plain `settings` object that can be read and written at any time:

```js
psx.getEffect('pixelation').settings.resolutionHeight = 240;
psx.getEffect('pixelation').settings.steps = 32;      // color levels per channel
psx.getEffect('dithering').settings.pattern = 'psx';  // the PS1 GPU pattern
psx.getEffect('fog').settings.density = 0.05;
psx.getEffect('fog').settings.color = '#8f949c';
psx.getEffect('crt').settings.bend = 8;
psx.getEffect('crt').enabled = false;                 // disable a single pass
psx.enabled = false;                                  // bypass the pipeline
```

| Effect | File | Description |
| --- | --- | --- |
| Pixelation | `PixelationEffect.js` | renders the scene at low resolution and reduces color depth |
| Dithering | `DitheringEffect.js` | 4x4 ordered dithering, including the pattern used by the PS1 GPU |
| Fog | `FogEffect.js` | depth-based fog with animated noise |
| CRT | `CRTEffect.js` | screen curvature, vignette, scanlines, grain, chromatic aberration |
| Material | `PSXMaterial.js` | vertex snapping and affine texture mapping for materials (`setVertexSnapEnabled`, `setJitterScale`, `setAffineAmount`, `setAffineCap`, `setAffineFade`) |

The chain can also be built by hand, with only the effects you want, or extended with your own passes by subclassing
`PSXEffect` (see `src/PSXEffect.js`):

```js
import { PSXPipeline, PixelationEffect, DitheringEffect } from './psx/index.js';

const psx = new PSXPipeline(renderer, scene, camera, {
  effects: [
    new PixelationEffect({ resolutionHeight: 180 }),
    new DitheringEffect({ pattern: 'bayer' }),
  ],
});
```

Effects depend only on the `PSXEffect` base class, never on each other, so a single effect can be imported directly.
Nothing in the package modifies the renderer, the scene or any global state on import.

### How it works

The scene is rendered into a small internal frame buffer (roughly 320x240 by default) and upscaled to the canvas
with nearest-neighbour sampling. The pixelation is real rather than simulated: geometry edges come out aliased
because the scene is actually rendered at that resolution, not filtered afterwards.

The passes run in a fixed order. Fog runs first, in linear color space, so it blends the same way as Three.js scene
fog. The image is then converted to display values, and dithering and color reduction happen there; this matches the
original hardware, which dithered and truncated to 15-bit color at output. The CRT pass runs last at full window
resolution, so scanlines and the grille stay one pixel wide instead of being scaled up with the image.

Vertex snapping and affine texture mapping need access to the geometry, so they are injected into standard Three.js
materials through `onBeforeCompile` instead of running as a screen pass. One deliberate difference from the original
hardware: unrestricted affine mapping distorts heavily on large polygons (PS1 games worked around this by
tessellating their geometry), so the warp here is clamped and fades out near the camera. Details are in the comments
in `PSXMaterial.js`.

### Recommendations

- Create the renderer with `antialias: false` and `setPixelRatio(1)`.
- Use small textures (32 to 128 px) with `THREE.NearestFilter`.
- `MeshLambertMaterial` fits the period better than PBR materials.
- Subdivide large floors and walls into triangles of roughly 2 m so vertex snapping and texture warping stay subtle.
- Keep the far plane short and let the fog cover the horizon. Setting `scene.background` to the fog colour hides the
  world's edges, which is what lets a small scene with a short draw distance read as a large one.

## 2. The models: Low-Poly-Modeling-Skill

### What the style is

PS1 style = **small poly budget + one painted texture atlas**. It is *not* flat shading. The body is smooth-shaded;
only hair and hard props stay faceted. Flat-shading the whole model reads as 2005 low-poly, not 1997. Detail lives in
the texture, so the mesh is judged on silhouette and edge flow, never on surface detail.

### Conventions (measured from real PS1-era reference models, not guessed)

- +Y up, character faces **+Z**, feet on **y = 0**, metres (three.js's and glTF's axes; upstream's Blender ones are
  +Z up, facing -Y).
- One object, or one object for the body and one per garment; one material, one texture atlas. Either way there are
  no intersecting tubes and no clothes painted onto a naked limb you never model.
- 100% smooth shading, except hair and hard-surface props.
- No normal maps, no PBR, no shape keys.
- One connected surface for the body: no loose vertices, no loose edges, no zero-area faces, no non-manifold edges,
  no coincident vertices. Quads for shells, triangles only where a shape needs them (joint bands, tips).
- **Build** in a T-pose (level rings make every cut and weld trivial), then **pose the finished, welded mesh** before
  saving: a rigid per-ring drop of the arms (35 deg about the shoulder socket, ramped along the arm) and a rigid hand
  turn about the wrist seam (25 deg). Every reference ships A-pose at rest, and a T-pose base reads as an unshipped
  blockout.

Budgets from five reference models:

| model | verts | tris | notes |
|---|---|---|---|
| rigged male basemesh | 772 | 1540 | 84 bones, 256² atlas, A-pose, 1.98 m |
| Walking (PSXProp) | 349 | 645 | all tris, 512² atlas, T-pose, 1.77 m |
| LE0GAR | 548 | 943 | 9 objects, one 256² atlas, Rigify, 2.4 m |
| PSX_Char_Male_Base v2 | 447 | 880 | 47-bone UE4 rig, untextured, A-pose, 1.82 m |
| Retro_Char_Base_Female v2 | 451 | 880 | same rig and budget, A-pose, 1.71 m |

That is a rigged **bare body**. Hair volume and accessories legitimately push past it: a 1100 v / 2200 tri character
with a full mane, belt and boots is still a PS1 character. Never cut silhouette to hit a number derived from a bare
body.

### The builder (`templates/lowpoly.js`)

```js
ring(cx, cy, cz, rx, rz, n = 12, e = 2, axis = 'Y', phase = 0)
```
One closed cross-section. `e` is the superellipse exponent: 2 = circle, higher = boxier. Useful: 2.1 limbs and head,
2.2 legs, 2.3 torso and belt, 2.6 palm. `axis: 'X'` lays the ring in YZ for limbs along X.

```js
const b = new Build();
b.loft(rings, { capStart, capEnd });   // a shell, faces outward whichever way the rings run
const m = b.mark(); /* one leg */ b.mirrorX(m);   // returns the mirrored vertex offset
b.add(verts, faces);                   // faces written by hand: a torso grid with a socket left open
b.geometry({ flat })                   // welds coincident vertices, smooth normals (flat: faceted)
```

`geometry()` welds vertices that sit at the same place, so two lofts that use the same ring become one surface
(technique 4 below). Upstream's `bridge()` and `extrude()` are not ported: write those faces with `add`.

### One surface, not a bag of parts

The default low-poly habit is to model each part as its own tube and push them into each other. It is fast, and it is
wrong in three ways: the crossing surfaces show as a jagged seam in close-up, the interior faces are wasted, and every
joint tears when it deforms.

Build the body as **one welded surface** instead. Four techniques cover every joint:

1. **Split a rim into limbs (hips, shoulders of a four-legged animal).** The pelvis's lowest ring is not a cap: each
   leg takes *six of its twelve verts* plus two crotch verts shared by both legs, and the two gaps left (front and
   back) are one triangle each. The legs then loft from that loop down. Order each leg's loop by angle around its own
   thigh axis before lofting, or the first band twists.
2. **Cut a socket and stitch (shoulders, wrists, ankles, neck).** Write the parent's faces out by hand instead of
   lofting, skipping the quads where the limb attaches. That leaves an opening whose boundary is a known loop of
   vertices; fill it with a band to the limb's first ring, unless the rim's count already equals the limb's ring
   count, in which case use technique 4 and skip the band.
3. **Extrude a welded quad (fingers, thumbs).** Take four existing vertices (four corners of the palm's end ring) and
   grow the digit from them. Adjacent digits share their side edge, so the knuckles are one surface with a crease.
4. **Share a ring outright (wrist, ankle).** If both sides are the same vertex count and the same place, use the
   parent's ring *as* the child's first ring. Costs no geometry.

**Cut the socket to the joint's real size, and let the hole BE the limb's first ring.** A shoulder is as tall as the
deltoid: a 2x2 quad cut (~110 mm tall on a 1.8 m figure) leaves an 8-vert rim, exactly the arm's ring count, so
technique 4 applies. A one-band (40 mm) slot forces a small first ring and a deltoid that swells afterwards: that is
the shoulder-pad step. Where the socket cannot be sized to the joint (a wrist, an ankle): two quads wide, the limb's
ring at the socket plane, a small ring that swells one or two rings later. Three quads wide was worse, never better.

### Workflow

1. **Measure the reference before modelling.** Read the turnaround with `reference` (its `grid` gives pixel
   positions) and write the width-at-height table down. Eyeballing proportions is the single biggest source of rounds
   lost.
2. **Block with lofts, then weld.** Torso grid first (its face list is hand-written so sockets can be cut), then
   pelvis split, legs, feet, sockets, arms, hands, neck, head.
3. **Look at close-ups of every joint.** Full-body views hide joints completely: `model_look` with `object`, and
   `look` with `zoom` or `target` on the page, from two angles before believing a seam.
4. **Compare against reference models**, not just the image: `load` one into `model_run` and read both with `stats`
   at one height.
5. **Audit numerically**: `stats` says `closed` and the triangles. "It looks attached" is not evidence: a digit whose
   base ring was *copied* instead of shared looks welded in a picture and shows up as an open mesh.

### Traps, each one of these cost at least one round trip

1. **A copied base ring is not a weld.** A new ring at the same coordinates duplicates the vertices unless they are
   welded; the digit renders as attached and the mesh is open.
2. **Rings of different counts need a stitch band; same counts do not need anything.** Two 8-vert loops at the same
   place can simply share vertices. A stitch band where a shared ring would do adds triangles and a visible crease.
3. **Radii at a stitched junction must be monotonic.** Neck thinner than the skull's opening, opening wider than the
   neck: if the surface goes out, in, out, the groove catches shadow and reads as a crack across the throat. Same rule
   under a jaw, a cuff, a boot top.
4. **Keep the head and its accessories in one register.** Put the head's vertical offset in a single constant and
   apply it to skull, nose, eyes and hair together.
5. **Hair: don't cut the face slot out of the shell.** On a thick mane, columns inside the slot get a radial scale
   around 0.45 plus a small push forward, ramping to full radius roughly 10 deg past the slot half-angle. At ~20 mm of
   short hair, fold the slot columns straight back into the head instead, so the hairline is the column at the rim.
6. **Never alternate a fringe hem by column parity.** `j % 2` on an even column count puts a tooth notch dead centre.
   Use a smooth function of the column angle.
7. **A single-apex pyramid is not a nose.** It reads as a thin sliver from the front. Use a six-vertex wedge with a
   separate bridge point and tip point, base closed so the head stays watertight.
8. **Frame the whole pose.** A wide pose spans about the character's height; a view that frames the torso crops the
   hands off and hides every hand problem.
9. **Normalise every direction vector** before scaling by a length. An unnormalised one produced a 1 m thumb.
10. **Pose the welded mesh, don't model it posed.** Build level, then rotate the finished blocks: an arm drop whose
    angle ramps along x, plus a rigid hand turn about the wrist seam. Mirroring *after* posing gives the other side
    for free. The wrist break is what makes a hanging hand read as a hand instead of a paddle.
11. **Check that a socket cut matches the table it indexes.** When a junction looks wrong, print the rim vertices and
    compare their height with the limb's first ring *before* tuning the limb.
12. **Faces are structural, not optional.** 8 columns give a centre line and +-45 deg (the cheek), so an eye socket
    has nowhere to be. 12 columns with a pair at +-22.5 deg, a brow ring set ahead of the eye ring, and +-2 mm
    socket/cheek offsets carry painted features. Keep offsets small; don't flat-shade a skull to fake structure the
    texture should paint.
13. **A 2x2 socket cut orphans the vert at the hole's centre.** Delete loose verts before welding.
14. **Garments are radius steps in the same surface.** A hem or cuff is a 10-15 mm outward jump between two rings
    10-20 mm apart, plus one ring turning back in at the very bottom so the edge drapes. A raised zip bead (a 4-vert
    loft down the front, flat-shaded) makes a closed jacket read as a jacket. Going forward, keep a complete closed body
    underneath and each garment as its own closed shell, 4-8 mm off the skin (a 2400-tri character becomes ~3000).

### Texturing

One 256² or 512² atlas, nearest filtered; keep the hair's inner surfaces on a dark region so the shell edges read as
depth, and paint the face: the mesh stays a mask. The template's figure reads its atlas by height (boots, trousers,
jacket, skin, hair), the cheapest UV that still gives one material and one texture.
