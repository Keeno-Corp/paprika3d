---
name: ghibli-anime
description: >-
  Builds three.js worlds in a hand-painted, Ghibli-style anime look: a painted sky dome with soft cumulus, a halo
  and horizon haze; toon light in soft 2-3 band ramps with warm (never grey) shadow fill; puffy foliage that glows
  when backlit; wind in grass and leaves with shadows that move; broad brush strokes in the light on painted
  scenery; cel-shaded characters and props with ink outlines and limbs posed on twos; bloom and a gold-and-teal
  split-tone grade. Unlike pixel-diorama's stroked toon (small staged dioramas, hard four-step bands, charcoal lines
  on everything), it paints open landscapes and keeps land and foliage free of outlines. Use when the request or its
  pictures say Ghibli, Miyazaki-like, anime landscape or countryside, hand-painted or painterly 3D, painted sky and
  clouds, toon trees and meadows, or cel-shaded anime characters in a world. Checked with paprika3d's open and look.
license: MIT
compatibility: >-
  The template and the kit run in any browser with WebGL2: three.js r187 from jsDelivr through an import map, its
  stock addons only (EffectComposer passes, BufferGeometryUtils). No packages to install, no build. With paprika3d,
  open, look, interact, observe, eval and perf check the page; asset_search, model_run and model_look supply models.
metadata:
  authors: "nicksonthc (ghibli-threejs); Jasbenben (cel-toon-3d); xymeow (three-anime-style)"
  sources: "https://github.com/nicksonthc/ghibli-threejs (commit a4ef3ef, 2026-12-03); https://github.com/Jasbenben/cel-toon-3d (commit d24f1f4, 2026-11-27); https://github.com/xymeow/three-anime-style (commit a451104, 2026-09-19)"
  adapted-by: paprika3d
---

# Ghibli / anime look

> Three MIT projects, credited and licensed here. The main source is **ghibli-threejs** by nicksonthc
> ([nicksonthc/ghibli-threejs](https://github.com/nicksonthc/ghibli-threejs)), licence `LICENSE`; the ink outlines,
> painted cel shadows and on-twos timing come from **cel-toon-3d** by Jasbenben
> ([Jasbenben/cel-toon-3d](https://github.com/Jasbenben/cel-toon-3d)), licence `LICENSE-cel-toon-3d`; the brush strokes
> in painted scenery come from **three-anime-style** by xymeow ([xymeow/three-anime-style](https://github.com/xymeow/three-anime-style)),
> licence `LICENSE-three-anime-style`.
>
> paprika3d's changes: ghibli-threejs's 31 skills are merged into this one. Its toon-shading patch, sky dome, clouds,
> anime post chain, meadow grass and canopy rim ship as `templates/ghibli/` with their text and numbers below; its
> day-cycle, night and vegetation numbers are cut into `references/`. Its water, boat, wake, waterfall, underwater,
> rain, fish, fur, butterflies, lanterns, HUD, tour, loading screen, interaction, sound, streaming and first-person
> skills are left out (they are effects, not the look), as are its headless Blender pipelines (`model_run`,
> `model_look` and `asset_search` instead), its Playwright capture and GPU timing scripts (paprika3d's `look`,
> `interact` and `perf` instead), lil-gui panels and media. Fixes: each shader `#define` on its own line (upstream's
> one-line list left the backlight term undefined), colour-space output in the sky and cloud shaders, no render layers.
> From cel-toon-3d: the painted shadow band and stepped rim (the patch's `cel` option), the ink shell (now with welded
> normals, so boxes have no corner gaps) and on-twos timing; its esbuild starter, Kit and rig are not shipped. From
> three-anime-style: the brush atlas and its triplanar term (the patch's `paint` option); the library itself (pinned to
> r186, installed from git) is not vendored. Section 0, `templates/index.html` and `media/hill-meadow.jpg` are new.

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Start from the template.** Copy `templates/` into the project (`index.html` and `ghibli/`), with this folder's
  `LICENSE`, `LICENSE-cel-toon-3d` and `LICENSE-three-anime-style` inside `ghibli/`. It is a hill meadow: a painted sky
  with drifting cumulus, 80,000 wind-blown grass blades, a puffy camphor tree, a white cottage and a child in a straw
  hat (cel shaded, ink outlines, limbs on twos), through bloom, the grade and SMAA. `media/hill-meadow.jpg` is how its
  first frame should look. Its `window.__game` (`describe`, `observe`, `act`, `setState`, `subject: "girl"`) reads and
  sets the player, the orbit camera, the sun (`az`, `el` in degrees) and every look switch (`look.toon`, `paint`,
  `cel`, `outlines`, `wind`, `post`, `ao`, `bloom`, `grade`, `smaa`); `act({ action: "toggle", effect: "outlines" })`
  flips one, `{ action: "sun", az, el }` moves the sun, `{ action: "wave" }` waves. Replace the scene, keep the kit.
- **Run and see it.** `open` with the project as `cwd` and `index.html` as `url`, then `look`. Upstream checks every
  step in close-up, eye-level and wide views: `look` with `cameras` gives all three in one grid. `look` with `zoom` on
  a canopy shows its bands, puffs and flecks; on the child, the ink line and the cool shadow band. `sample` reads a
  shadow's colour: warm brown or blue-green, never neutral grey.
- **A/B a switch.** `look` with `save`, then `interact` with `{ action: "toggle", effect: "paint" }` and `look` with
  `compare`: the diff shows what the switch adds. `{ state: { look: { post: false } } }` shows the frame before post.
- **Wind and on twos move.** `interact` with `record: true` and `{ wait: 120 }` gives a GIF: grass and leaves sway with
  their shadows, and the child's limbs step 12 times a second while she glides. Walk with `{ key: "KeyW", frames: 60 }`;
  `expect` on `player` and `look` checks the state, and `save` keeps the play for `test`.
- **Speed.** `perf`: grass is the triangle bill (about 1.1 M) and GTAO draws the scene a second time. `perf` with
  `variants` (`code: "window.__game.setState({ look: { ao: false } })"`) times a switch; the weak tier turns GTAO and
  SMAA off and thins grass to x.55.
- **Models.** Search `asset_search` before modelling a tree, house, character or prop. A loaded model gets the look by
  patching its materials (keep their maps): `patch(m, { toon: true, cel: true })` and `addInk(model, h * .02)` for a
  character or building, `addClusterCenters(leafGeometry)` then `patch(m, { toon, puff, sss, rim, flecks, wind })` for
  baked foliage. To build a prop in code, `model_run` and `model_look`, then the same patches in the page.
- **Packages.** None. Upstream tunes in a lil-gui panel; that is an extra package the look does not need: tune through
  `setState` and `look` instead.

## 1. What makes it read as hand-painted

A Ghibli frame is a background painting with characters in it. In order of how much each moves the picture:

1. **The sky carries the mood**: a saturated blue zenith, pale turquoise mid-sky, warm cream at the horizon, a haze band
   that melts into the fog colour with no seam, a soft painted sun glow (no disc), and a sparse row of fair-weather
   cumulus with cream tops, sky-blue sides and lilac bellies. Let it fill a third of the frame or more.
2. **Light falls in 2-3 soft steps, shadows stay warm.** A banded toon ramp that keeps soft PCF shadows and specular,
   a strong warm hemisphere fill and a warm shadow fill term: shadows are warm brown on the ground and blue-green in
   foliage, never flat grey or black.
3. **Foliage shades as volumes**: each leaf clump as one puffy ball (puff normals), lit tops yellow-green, a backlit
   glow, a saturated rim, painterly flecks, a ragged lobed outline instead of a balloon.
4. **Everything breathes**: grass and leaves sway in world-space wind with gusts, and their shadows move too.
5. **Distance turns to haze**: far hills and trees sink into the fog colour, which is also the sky's horizon colour.
6. **Characters and buildings are cels**: two hard bands, the shadow band painted toward a cool colour, a thin stepped
   rim, dark brown ink outlines, limbs held on twos. Land and foliage get no outlines.
7. **The grade finishes it**: bloom only on the sunniest tips and halos, gold/peach highlights over teal mid-shadows,
   a little more saturation and warmth, a gentle vignette.

## 2. Sky and clouds (`templates/ghibli/sky.js`)

`buildSky()` is a `ShaderMaterial` on a `BackSide` sphere (`depthWrite: false`, `fog: false`, `renderOrder = -10`,
`gl_Position.z = gl_Position.w` so it sits on the far plane). `buildClouds(U, rand, opts)` is one
`InstancedBufferGeometry` draw of icosphere puffs. Both read the shared `SKY` uniforms, so whatever moves the sun
drives them.

- Gradient on `t = clamp(dir.y, 0, 1)`: `mix(horizon, mid, smoothstep(0, hazeH*1.6, t))`, then toward `top` by
  `smoothstep(hazeH, .85, pow(t, .8))`. Haze: `pow(1 - smoothstep(-.04, hazeH*.55, y), hazePow)` into the fog colour,
  `hazeH = 0.14`, `hazePow = 2.2` (above 1 hugs the horizon). Warmth gathers toward the sun's azimuth.
- Sun halo: three exponential lobes of `(1 - cosA)` (widths 90, 11, 2.2, weights .75/.28/.08), no disc. Dithered
  output removes gradient banding.
- Palette (sRGB): zenith `0x3684d8`, mid `0x8ccbee`, horizon `0xf7e6c6`, fog `0xdcefe4`; dusk `0x3a5f9a / 0xe9a26f /
  0xffb46a`. **Every frame copy `scene.fog.color` into `SKY.low`**, so the horizon always matches the fog.
- Clouds: 5-9 belly puffs on one flat base line, then 4-7 crown puffs peaking off-centre; a near layer and a far one,
  bigger, higher and hazier. A sparse sky (about 9 clouds) reads more like a painting than a full one. Three tones as a
  continuous transfer keyed on `dot(N, L)` brushed with noise (lit `0xfff8e8`, mid `0xb4dcef`, shade `0x9a8fc6`), puff
  normals blended toward the whole-cloud normal (.42), torn wispy limbs, core occlusion, powder and a Henyey-Greenstein
  silver lining (g .62) that turns fiery at dusk. They drift (+X about 1.3 m/s) and wrap every 840 m.

Pitfalls: a hard horizon line (blend the haze into the fog colour, every frame). `IcosahedronGeometry` without
`mergeVertices` renders faceted. Hard toon bands on clouds look like cut paper. A cloud bank meant to sit on the sun's
path needs near-zero drift (.03). Clouds in an AO pass become dark sheets: push them to `aoHidden`. Normalise a linear
sun colour and blend it halfway to white for tints, or it reads orange.

## 3. Toon light (`templates/ghibli/patch.js`)

`patch(material, options)` patches a built-in `MeshStandardMaterial` / `MeshPhysicalMaterial` / `MeshDepthMaterial`
through `onBeforeCompile`, so it keeps three's shadows, fog, instancing and tone mapping. One shared uniform object `U`
re-tunes every patched material at once; `options.uniforms` overrides some for one material.

| Option | What it adds | Starting values |
|---|---|---|
| `toon` | banded diffuse, PCF shadows and GGX specular untouched (`RE_Direct` wrapper) | bands 3, soft .10, mix .85 |
| `fill` (on by default) | warm fill where the sun does not reach | `0xffb27a`, .14 (above .2 sunlit grass turns lime) |
| `puff` | normals blended toward the clump centre (`clusterCenter` attribute) | .72 (.6-.8; above .9 plastic balls) |
| `sss` | backlit glow `pow(saturate(dot(-V, L)), 3)` | .55, `0xd6ff6a` (natural GLB foliage .24, `0xc4dc8c`) |
| `rim` | saturated rim, brighter toward the sun | .30, `0xbfff8a` |
| `flecks` | painterly object-space leaf flecks | .55 at 3.2 per m; off for pink blossoms (they turn orange) |
| `bark` | warm grained wood, darker at the roots and inside the canopy | `0x8a5a36`, mix .35, grain .45 |
| `wind`, `flutter` | GLSL weight expressions for world-space sway and leaf-edge flutter | trees `'clamp((position.y-2.)*.06,0.,.6)*.22'`, `'.55'`; grass `'position.y*position.y*.16'` |
| `paint` | three-anime-style's broad brush strokes in the light, triplanar in world space, strongest at the terminator | strength .7, .24 atlas repeats per m |
| `cel` | cel-toon-3d's shadow band painted toward a cool colour and a stepped rim | tint `0x6a78c0` at .5, rim .22 |
| `color`, `normal`, `vertexPars`, `vertexBegin`, `fragmentPars`, `onShader` | free GLSL hooks | |

The ramp: `toonRamp(x)` bands `pow(x, .85)` into `uBands` steps with `smoothstep` edges `uSoft` wide, then
`tl.color *= clamp(toonRamp(ndl)/ndl, 0., 4.)` before the stock `RE_Direct_Physical` re-applies the cosine.
Hemisphere sky `0xd9e6ff`, ground `0x7d6a36`, kept strong and warm. A character or building takes
`{ toon: true, cel: true, uniforms: { uBands: { value: 2 }, uSoft: { value: .04 } } }`: two hard bands.

Pitfalls:
- **Un-synced shadows**: wind in the main material but not in `customDepthMaterial` leaves shadows frozen. Give every
  swaying mesh `patch(new THREE.MeshDepthMaterial({ depthPacking: THREE.RGBADepthPacking }), { wind, flutter })` with
  the identical expressions, and declare there every attribute they read.
- Don't gamma-lift `ndl` below about .85 in the ramp: grazing light gets boosted about 3x and the scene washes out.
- The helper GLSL goes after `lights_physical_pars_fragment`, never into a shared noise block depth materials include.
- `onBeforeCompile` sees unexpanded `#include`s, which is why `lights_fragment_begin` is inlined from
  `THREE.ShaderChunk` before the `replaceAll`. Each `#define` must sit on its own line.
- `customProgramCacheKey` is set from the options, or differently patched materials share one program.
- Keep grass off the toon ramp: uniform blade normals band into one flat tone. Opt out wet, clearcoated materials.
- Over-dark foliage shadows ruin the look: keep ambient strong and use the fill term.
- Leaf cards need `alphaTest` (about .5), not `transparent: true`. Compress GLBs with Draco, not meshopt (meshopt moves
  `position` into a normalised range, and flecks and bark read object space).

## 4. Foliage and grass

- **Trees in code** (the template's `canopyGeometry`): 20-30 lumpy icosphere clumps (detail 3, `mergeVertices` first,
  gentle lumps; deep ones band into folded paper) on a dome, each with its centre as `clusterCenter`, lighter on top,
  bluer underneath, plus small leaf cards rooted in each clump and tipped outward to break the balloon outline.
  `CANOPY_RIM` (passed as `normal`) cuts a ragged, lobed outline: discard where `1 - |N.V| > uRimCut + .62*lobe(fbm)`,
  and darkens the gaps between clumps. A trunk with a flared base and three forks reaching into the clumps, so no
  canopy floats on a stick. Faceted normals read as green boxes; smooth outward normals as balloons.
- **Trees from GLBs**: `addClusterCenters(geometry, 36)` (seeded k-means per triangle) gives baked foliage its clumps.
  More in `references/vegetation.md`.
- **Meadow grass** (`templates/ghibli/grass.js`): V-folded blades (midrib raised `w*.45`, pointed tip, real normals) in
  tussocks of 2-5, lean at most .33 rad, about 8.6 cm wide at the base, instanced per 16 m cell, radial density falloff
  (no box edge), patchy by noise. Per-blade droop and dry tips from the instance position, veins, a darker foot, SSS
  `0xd9f07c`, normals blended .18 toward the sky (at .5 the meadow goes flat pale lime). 10 triangles a blade.
- **Painted land**: vertex colours in broad patches (deep and fresh greens, sunny ochre, a worn path), `toon` and
  `paint` on, so brush-shaped strokes run along the terminator of every hill.

## 5. Characters, buildings and props (`templates/ghibli/ink.js`)

- **Cel shading**: `patch(m, { toon: true, cel: true, uniforms: { uBands: { value: 2 }, uSoft: { value: .04 } } })`.
  The shadow band is painted a cooler colour (`uShadowTint`, a blue/violet; at golden hour `0x6a5aa0`, at night
  `0x3a4a8a`), not a grey multiply; `uCelEdge` (.58) is where shade turns to shadow. Flat colours and chunky shapes suit
  it; photo-textured models fight the bands.
- **Ink**: `addInk(root, width)` adds a back-face shell pushed out along welded normals, in a very dark warm brown
  (`INK`), never pure black. Widths: characters about 2 % of their height, props .045, eyes and decals 0 (`skip`).
  `setInk(root, false)` hides them. No ink on foliage or land: upstream tried it on trunks and canopies and judged it
  not worth it.
- **On twos**: `const t = onTwos(actor, seconds); if (t !== null) { /* pose from t */ }` updates limbs 12 times a
  second while position, facing and camera stay smooth. Big key poses (limb angles .4-1.2 rad), anticipation then
  action, a small root bob, snap between poses rather than tweening; a per-actor `phase` de-syncs a crowd. An imported
  clip keeps its `AnimationMixer`: `mixer.setTime(t)` only on a new tick. Effects that pop (dust, sparks, UI) step too.
- **White albedos** bloom into blobs: `toneWhites(root, .6)` from `post.js`, or author whites at about .85.

## 6. Post and grade (`templates/ghibli/post.js`)

`buildPost(renderer, scene, camera, { ao, smaa })`: `RenderPass` -> `GTAOPass` at half resolution (8 samples, denoise
8, radius .35, blend .85) with everything in `aoHidden` hidden from it -> `UnrealBloomPass(.42, .55, 1.05)` -> the
grade `ShaderPass` -> `OutputPass` -> `SMAAPass` last. Composer target `HalfFloatType`, `ACESFilmicToneMapping`,
exposure .9, `antialias: false`.

- Grade, in linear HDR before tone mapping: saturation 1.18, warmth .05, split .35 at amount .42, highlights
  `0xffe2bf`, shadows `0x8ec6cf`, mid-tones white by day, vignette .28.
- **Bloom threshold is linear HDR**: about .85 on screen is 1.05 linear; at .85 linear sunlit grass tips sparkle.
- SMAA after `OutputPass`: on HDR input it prints dark single-pixel specks on bright highlights.
- Transparent sheets drawn solid by the AO pass print as dark panels: push every cloud, mist, petal and mote into
  `aoHidden`. Saturated highlight tints past `0xffe2bf` turn sunlit grass lime. Guard every shader division.
- Cap the pixel count, not just the DPR: `pixelRatio(w, h)` (strong 4.2 M px / DPR 2, mid 1.4 M / 1.25, weak .78 M /
  1). The weak tier turns GTAO and SMAA off and keeps bloom, grade and `OutputPass`.

## 7. Time of day and night

One writer, `applySun(az, el)` (in the template), sets the light, the sky stops, the fog and every sun uniform; the
day cycle, a time slider and a night toggle all go through it, so nothing compounds. Sun colour lerps from `0xff8a4a`
to noon by `smoothstep(el, 4, 40)`, intensity falls below 25 degrees, the sky and fog lerp toward the dusk palette.
Night is a blend `k` over the day state, never a second scene. Numbers and pitfalls: `references/time-of-day.md`.

## 8. Checking it

- Eye level: no seam where land meets sky; the horizon colour equals the fog colour (`sample` both).
- Toward the sun at low elevation (`act({ action: "sun", az, el: 8 })`): halo soft, cloud limbs glowing, no disc.
- Close-up of a canopy (`look` with `zoom`): clumps read as soft volumes, 2-3 light steps, soft shadow edges, a warm
  yellow-green glow when backlit, not white.
- Under trees and on the cel faces: warm brown or cool painted shadow, never flat grey or black; the shadows move
  with the leaves (`interact` with `record: true`).
- A white object in full sun: no bloom blob. Sunlit grass at 1:1: no sparkling tips. Toggle `ao` with clouds in view:
  no dark sheets.
- Ink: dark brown lines round the child and the cottage, none on the meadow or trees.
