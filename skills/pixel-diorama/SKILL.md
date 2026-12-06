---
name: pixel-diorama
description: >-
  Builds detailed, rotatable three.js dioramas (a tiny staged scene on a slab with a toy-scale animated cast, free
  orbit and a frozen-at-any-second loop) in one of three looks: classic pixel art (64-colour palette snap, ordered
  dither, ink contour), stroked toon / cel (four-step toon shading with fine charcoal outlines), or toon on a low-res
  pixel grid. Use when the request or its pictures ask for pixel art, a pixel, 16-bit or retro 3D look, cel-shaded,
  toon or outlined illustrated 3D, or a miniature, diorama or tiny staged scene with little people. Not for photoreal
  scenes or product renders. Checked with paprika3d's open and look.
license: MIT
compatibility: >-
  Templates are plain ES modules for three.js r170 from a CDN import map, no build. With paprika3d, open, look,
  interact, observe, eval and perf check the page. The research step's optional reference-clip commands use yt-dlp
  and ffmpeg.
metadata:
  author: Nehal Kanak (sloemo01)
  version: "5.7.0"
  source: https://github.com/sloemo01/diorama (commit a4cb078, 2026-11-16)
  adapted-by: paprika3d
---

# Diorama

> Made by Nehal Kanak ([sloemo01/diorama](https://github.com/sloemo01/diorama)), MIT licence: `LICENSE` in this folder.
> paprika3d ships it with these changes: section 0 below, which checks the page with paprika3d's tools in place of
> upstream's Playwright and Python QA scripts (`qa/`, not shipped), and their mentions in the references rewritten to
> those tools; this file keeps upstream's intake gates, look contract and pipeline, and the rest of its 250 KB guide
> is read from `references/` (upstream's own split of it; its "Profile boundary" section moved to
> `references/profile-boundary.md`); `example/` is upstream's `verify/water/` pool harness as a no-build import-map
> page with a `?look=` switch for the three presets, orbit, mesh names, a `window.__game` bridge and a fix to one
> deck strip that ran under the water; dropped: the educational profile (V8 card, lesson dock and their references),
> demo GIFs and videos, the archived pixel v2, the changelog, the npm installer, `build.mjs` (esbuild) and the
> `verify/` unit tests; em-dashes became hyphens. Everything else is upstream's.

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio). Otherwise use it, not upstream's `qa/` scripts, to see and check the page:

- **Run it.** `open` with the project folder as `cwd` and the page as `url`. The page runs on a paused, seeded
  clock, so a scene that is a pure function of `t` (Look Contract rule 9) gives the same frames for the same calls.
  `example/` is a working page to copy or check against: `?look=pixel` (default), `?look=stroked-toon`,
  `?look=pixel-stroke`.
- **The bridge.** Keep upstream's `window.__diorama` (`freeze(t)`, `play()`, `view()`) and add `window.__game` as
  `../threejs-game/SKILL.md` describes: `setState({ t })` freezes at `t`, `observe()` returns `t`, `frozen`, each
  mover's position and the camera as plain JSON, `act({ action: "reset" })` returns to the hero pose. The bottom of
  `example/src/main.js` shows it.
- **A frozen frame** (upstream's `?t=` shot, `shoot.mjs`): `interact` with `[{ state: { t: 12.4 } }]` and
  `look: true`. **A motion strip** (`strip.mjs`, `tile.py`): `look` with `sheet`, one `{ state: { t }, label }` per
  beat, up to 9. **Viewports** (desktop, iPad, phone): `look` with `viewports`.
- **Close-ups** (`portrait.mjs`, 1:1 crops, `probe.py` colour runs): `look` with `target` (one named object alone
  from four sides), `camera`, `zoom` (a crop enlarged up to 4x) and `sample` (colours at points: a stray palette
  entry or a band). With the pixel post pass `look`'s object list sees only the full-screen quad; the toon preset
  lists the scene's named meshes, and `eval` reads `__diorama.scene` in either.
- **Per-entity motion, jams, exits** (`frames.mjs`, `sweep.mjs`, `audit.mjs`): put the movers in `observe()`, then
  `interact` with `trace` over a beat and `expect` ranges; `save` keeps it as a check `test` reruns after each edit.
  `eval` runs the kit's own checks on the live scene (`templates/scene-contract.js`,
  `templates/action-clearance.mjs`, `templates/pose-bounds.mjs`, `templates/interface-checks.js`) and returns the
  report; `look` also flags z-fighting and what never appears. Orbit: `interact` with a mouse drag, then
  `{ action: "reset" }`. Speed: `perf`.
- **Sourcing.** In the hybrid and internet modes, search paprika3d's `asset_search` before the libraries the guide
  names: `pick` writes the loading code and the `CREDITS.md` line.
- **Research clips** use `yt-dlp` and `ffmpeg` (`references/research-before-you-model.md`), which a stock Mac does
  not have: tell the user what they are for and ask before installing; if they decline, skip the clips and work
  from pictures (`reference` reads one).
- **Explaining a mechanism** ("how does X work", lessons, a V8 card): upstream's educational profile is not shipped
  here; its mentions below and in `references/` are upstream's. Read it at the source if the commission needs it.

- **Maintenance:** do not mutate the installed skill after each scene automatically. An explicit maintenance request and filesystem approval are required. Preserve original/current backups. Historical changelogs document prior versions; they do not override this release.

A diorama is a tiny staged scene with a resettable three-quarter hero camera and
free user orbit. The default pixel preset uses a white cut-out, palette-snapped
pixel grid and ink contour; the other presets follow their own presentation
contracts. Narrative scenes retain the slab and toy-scale animated cast;
educational scenes use the exception below.

Classic Pixel Art is the recommended new-project look. **Stroked toon / illustrated miniature**
(`stroked-toon`) and the **pixel + stroke hybrid** (`pixel-stroke`) are optional
rendering presets for any subject, not a coffee-machine genre. **Ask which of the
three to build in at the start of every project** - see `Render Preset Gate` -
because the look changes presentation only, never the subject, story, research
requirements, choreography or construction standard, and nobody should have it
chosen silently on their behalf.

## Current intake contract (5.7.0 - authoritative)

For a new commission, ask **look first, model sourcing second**, using the two gates below. These gates override older three-preset lists, automatic internet-first instructions and one-prompt assumptions elsewhere in this long guide and its references. Do not ask setup questions when merely editing the skill. Explicit answers in the brief skip the corresponding question; existing-project repairs retain recorded choices. An unanswered question is pending, not consent. Rendering and sourcing are independent of narrative/educational purpose.

Three looks are available: `pixel` (Classic Pixel Art; recommended), `stroked-toon`, `pixel-stroke`. Generic “pixel art”, “classic”, “old pixel style” and explicit delegation (“you choose”) resolve to `pixel`. All looks preserve free orbit. An unanswered style gate waits.

Three sourcing modes are available: `internet-full`, `hybrid` (recommended), `authored-only`. Generic “use internet models” resolves to `hybrid` unless the user requests downloaded models throughout. Older `internet-first` records map to `hybrid` on repairs. Sourcing requirements below apply only to modes that acquire external assets; authored-only skips model acquisition, not subject research, quality or geometry/contact checks.


## Render Preset Gate (ask once, every project)

Before the first mesh or presentation work, ask using the structured-choice tool when available. Keep labels and one-sentence consequences visible:

> **Which look should I build this in?**
>
> 1. **Classic Pixel Art (Recommended)** - The original finer palette-snapped miniature look with ink contours and ordered dither.
> 2. **Stroked Toon / Illustrated Miniature** - Smooth bevelled parts, stepped shading and fine charcoal outlines.
> 3. **Pixel + Stroke** - Toon shading and outlines on a low-resolution pixel grid.

Map answers respectively to `pixel`, `stroked-toon`, `pixel-stroke`. Generic “pixel art”, explicit classic and explicit delegation select `pixel`; silence waits. A reference image alone does not settle a materially ambiguous request. Do not repeat the question per material or repair. Record the answer verbatim in DESIGN, including the preset ID and renderer implementation. Every preset supports free orbit and deterministic hero reset; no second orbit question. After the look answer, ask the sourcing question next unless already answered. While either is pending, inspect local files and research the subject, but do not start detailed geometry, model downloads or a presentation implementation that commits the unanswered choice.

## Model Sourcing Gate (ask next, once per project)

> **How should I create the models?**
>
> 1. **Hybrid - source + custom-build (Recommended)** - Search for commercially usable models, download and use the ones that fit, then model missing or scene-specific pieces myself.
> 2. **Internet models throughout** - Search for and use commercially usable downloaded models for all major roles; focus my work on assembly, styling, rigging and animation.
> 3. **Fully agent-modeled** - Build all scene geometry myself for a unified custom look, without downloading third-party models.

This is a separate question after style, not a hidden assumption or a confused “pixel hybrid” choice. Use stable question ID `asset-strategy`, single-select, and map answers to `hybrid`, `internet-full`, `authored-only`. Record exact user wording. Explicit delegation selects hybrid; silence waits. Explicit requests for original/procedural geometry answer authored-only; an offline deliverable alone does NOT mean authored-only (permitted assets can be packaged locally).

- **Hybrid:** actually search for every missing major role and use fitting licensed candidates; fill documented gaps with authored geometry. A token imported prop does not satisfy sourcing the hero/cast/buildings. Do not search and then hand-build suitable assets out of habit.
- **Internet models throughout:** source the hero and all major supporting roles. Scale/material changes, pivots, adapters, collision proxies and simple joining/support geometry are allowed; quietly hand-building a missing hero is not. If no fitting licensed major asset exists, report the specific gap and offer a subject substitute or permission to switch that role to hybrid. Do not guarantee a full matching library before searching, and do not force an unsuitable model just to fill a quota.
- **Fully agent-modeled:** author all visible model geometry, including hero and supporting roles. Subject/photo/motion references and coding/rendering libraries remain allowed; this choice does not mean “no internet research”. Do not download model packs, use an imported model as a hidden starting point, or downgrade the detail/animation/contact bar. User-provided models require an explicit exception if this mode is selected.
- **Commercially usable, not merely commercially available:** in BOTH internet modes verify the actual per-asset license permits commercial use, modification and redistribution/embedding in the delivered scene. Prefer free CC0/compatible CC-BY; preserve required credits, modifications and license notices, check dependencies and package offline. Unknown rights, NC, ND, editorial/personal-only and incompatible licenses fail. Availability for sale is not a rights check. No purchases or subscriptions without separate explicit approval. Explain this briefly with the question; do not overwhelm it with legal boilerplate.
- **Honest exceptions:** unavailable search/download access is not “nothing suitable found”. Disclose the limitation and ask before changing a selected sourcing mode. New choices do not waive subject accuracy or mandatory verification and add no educational UI.

**Pre-build decision receipt:** after both answers, state one short line such as “Classic Pixel Art · hybrid sourcing · narrative · minimal controls”, then record the choices in DESIGN. Before delivery reconcile each major role against its chosen source mode and record native render dimensions, scaling and style crops. Missing answers, unsupported render-preset claims or unapproved sourcing switches cannot pass QA.

### Fast path by scene

| If the commission is... | Read next, in this order |
| --- | --- |
| explicit explanation / guided how-it-works (not a machine or cutaway view alone) | Educational Mechanism Profile → Universal Inspection Controls → chosen render preset → Machine Grammar → Verification (profile-aware) |
| market, food truck, bakery, cafe, shop, laundromat | Cast → Clothed Cast: Heads, Layers, Hands → Service And Queue → Machine Grammar → Carrying, Loading And Mounting → Verification |
| heist, defence, combat | Detail Bar → Tool/Tower recipes → System And Combat Animation → Combat Readability → Verification |
| creature battle, game scene, anime/movie fight | Research Before You Model → Field Notes: Two-Creature Combat → Creature Anatomy → System And Combat Animation → Combat Readability → Verification |
| aquarium, pool, harbour | Cast → base rig → Water templates → Vehicles (boat) → Effects → Verification |
| station, airport, hotel, transit | Service And Queue → Vehicles → Crowd Variation → Verification |
| stage, festival, parade | Cast → Secondary Motion → Crowd Variation → System Grammar → Verification |
| farm, garden, nature | Creature Anatomy → Ambient Loops → Effects → Verification |

The narrative shape is place + repeated ritual + interruption + consequence.
Educational scenes instead use mechanism + causal sequence + observable result;
do not add a fictional interruption or cast. The fast path selects the relevant
reference notes, not extra narrative requirements.

## When to Use

- Educational "how does this work?" mechanisms, cutaways and step-through
  causal explanations; use the Educational Mechanism Profile, not cast quotas.
- "Make a small diorama / miniature scene / pixel scene of X"
- A clip or still shows a flat cut-out scene with chunky pixels and little
  people, and the ask is to match that look
- An existing 3D scene needs the pixel-art presentation (palette, dither, ink,
  reset hero angle plus orbit) rather than a smooth render
- The figures need believable motion: walking, climbing into a car, sitting,
  swimming, diving, and it has to survive close inspection
- The ask is for a *staged diorama*, not a model: several systems, a cast, a goal or boss,
  and a loop that can be frozen at any second
- The user gives only one line ("a bakery at closing", "a lighthouse under
  siege"); this skill is designed to turn that into a complete commission
  without an interview

Don't use for photoreal scenes or full-resolution photographic product renders.
Every scene MUST support free user orbit by default, including pixel, stroked-toon and pixel-stroke. No separate orbit consent exists. Keep a deterministic hero angle for QA/reset, never auto-spin.


## The Look Contract

The ten rules below define the **default pixel preset**, not the optional
stroked-toon preset. Approved stroked-toon builds use the explicit overrides
above; the remaining scene/animation requirements still hold.

1. **Resettable hero angle + free orbit.** Start azimuth 45, elevation 33, fov
   20.5, target just under slab centre. User orbit is enabled in EVERY preset.
   No auto-spin or timeline camera drift. Reset to this pose before frozen QA.
2. **Flat cut-out.** A slab with no plinth, no soil sides, background null, page
   white. Everything below the deck plane hides in the overhang at 33 degrees.
3. **Palette snap.** Every pixel resolves to one entry of a fixed palette. No
   gradients survive; banding is the material.
4. **Ink contour.** A luminance-neighbour edge mixes toward warm near-black at
   about 0.62, suppressed on the outer rim so figures are not haloed.
5. **Dither only where tones move.** Ordered Bayer gated by local edge contrast.
   Flat decks stay flat; ramps stipple.
6. **Contact shadows, not just cast shadows.** A soft radial patch under every
   figure and prop is what anchors it to the ground at this scale.
7. **People read at 30 to 45 px.** Faces need eyes, brows, nose, mouth, ears.
   Bodies need joint fillers so a bend never opens a wedge.
8. **Clipped edge.** The slab is a window, not a stage: four world-space clip
   planes sit on its edges and anything driving in or out is cut at the
   boundary. Nothing ever floats on the white page outside the block.
9. **Everything is a pure function of `t`.** No integration that carries state
   between frames, no `Math.random`, no drift across the loop.
10. **Empty paper (narrative profile only; educational dock and universal orbit controls are exceptions).** The white page carries no DOM title, caption, HUD or
   instructions. Put copy on a modelled sign/screen or in the browser title; a
   label floating on the paper breaks the cut-out.


## Pipeline

Each step ends in something you can look at. Settle the render preset through the
`Render Preset Gate` before step 1 - one question at project start, not a mid-build
decision. In a confirmed `stroked-toon` or `pixel-stroke` build, steps 1–4 use the
authored colour family, fitted long-lens camera, toon lighting and
`templates/stroked-toon.js` recipe instead of pixel snap/dither/Sobel post. Steps
5–10 still apply; use preset-aware QA.

1. **Palette first.** The palette array in `palette.js` plus a named `C` map.
   Every material samples a palette hex, nothing else. Done when a grep for
   colour literals in `materials.js` finds only palette names.
2. **Frame the slab.** Camera constants from `templates/camera.js`, slab sized so
   its projected diamond leaves a margin. Done when a grey slab shot has roughly
   25 to 40 percent white around it at `subjectScale: 1.0`; for a smaller subject,
   apply `subjectScale` after the fit and expect more paper, not a smaller set.
3. **Light it.** Sun plus low hemisphere for daylight; the **Night, Practicals
   And Headlights** rig for a night scene. Tighten the shadow camera to the slab
   and call `updateProjectionMatrix()` after changing the frustum. Done when every
   figure has a readable contact shadow (crisp by day, a soft pool by night).
4. **Post pass.** `templates/post.js`: gamma, grade, ink, gated dither, palette
   snap, rim dither. Done when a 1:1 crop shows square pixels and a dark contour,
   and flat pavement shows no speckle.
5. **Props.** Start with flat-colour boxes and lathes, coarse detail and no
   textures hiding weak geometry. This is the initial silhouette pass, not the
   finished detail target. Done when the 1:1 crop reads the object without colour;
   step 7 adds construction and story. Approved toon may then add restrained
   decals or grain as described in its recipe.
6. **Cast.** `templates/peopleModel.js` (base) or `templates/peopleModel-street.js`
   (clothed) rig, one entry per figure with a base pose. Done when isolated portraits show no gaps, no floating parts, knees
   bending the right way.
7. **Detail pass.** Apply the Detail Bar to every hero object: construction
   layers, attachment, story detail, contact shadow. Done when the object meets
   its row's minimum (5 prop, 6 tower, 8 creature, 8 landmark), has one
   asymmetry and one story detail. "Three assemblies" is a blockout; it is not
   a pass. Do not animate a placeholder.
8. **Animation and systems.** Locomotion, idle, tower/machine actions, reactions,
   exits/deaths, goal contact, crowd variation. Done when each hero actor has all five
   animation layers and each tower has acquire/fire/impact/recovery.
9. **Effects.** Contact shadows, smoke, splash, spill light, debris. Done when the
   effect is visible but never the subject.
10. **QA.** Detail and animation audit, the scene checks of section 0 (`eval`, `interact` `trace`, `look`) for seams/glows/fades,
    camera/render scale, exits and emitters, desktop/iPad/phone, `file://` standalone,
    zero page errors, motion and camera proven from numbers and strips. See
    Verification.

## The rest of the guide

Read only the topic the next step needs: `references/INDEX.md` routes them. Every build reads
`references/research-before-you-model.md` and `references/the-detail-bar.md`; narrative builds add
`references/one-prompt-one-build.md`, `references/the-animation-bar.md` and the chosen look's recipe
(`references/palette-and-the-post-pass.md`, `references/optional-stroked-toon-preset.md` or
`references/optional-pixel-stroke-hybrid.md`). Section names quoted above (`Verification`, `Detail Recipes`,
`Night, Practicals And Headlights`, `Machine Grammar` and the rest) are headings in those files.
`references/profile-boundary.md` holds the profile, occupied-space and asset-workflow rules and the execution index.
