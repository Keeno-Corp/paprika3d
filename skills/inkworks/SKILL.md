---
name: inkworks
description: >-
  Builds interactive 3D "how it works" explainer pages for any machine or mechanism (engines, pumps, locks, gearboxes,
  turbines, printers, hearts) in the Inkworks look, a white engineering drawing with ink-outlined three.js parts,
  numbered balloon labels and a cycle you can slow down, step, scrub and orbit. Two layouts, a full drafting sheet with
  instruments and a cycle chart, or a clean figure card with the model alone. You write one mechanism file of geometry,
  kinematics and words, the kit does the rest. The ink-line look also suits a hand-drawn or blueprint-style game. Use
  for "3D explainer of how X works", "interactive simulation of an engine", "animated cutaway", "inkworks", "drafting
  sheet", "blueprint style 3D page", "ink line", "hand-drawn 3D", "explain this mechanism in 3D", or a GIF of one.
  Checked with paprika3d's open and look.
license: MIT
compatibility: The kit runs in any modern browser with no build step (three.js r169 and Google Fonts from a CDN). scripts/new_project.py needs Python 3, standard library only. With paprika3d, open, look, interact, observe, eval and perf check the page.
metadata:
  author: exploraX (Moh4696)
  source: https://github.com/Moh4696/inkworks-skill (commit 8769b7d, 2026-11-25)
  adapted-by: paprika3d
---

# Inkworks

> Made by exploraX ([Moh4696/inkworks-skill](https://github.com/Moh4696/inkworks-skill)), MIT licence: `LICENSE` in this
> folder. paprika3d ships it with these changes: section 0 below; the page is checked with paprika3d's tools instead of
> upstream's Playwright tools (smoke, stills, clip recorder, sound synthesis, dropped with upstream's clips reference,
> the static server and the demo media); three.js comes from a CDN import map instead of a vendored copy; the kit gets a
> `window.__game` bridge, reads keys by `event.code`, tags its dot texture sRGB and redraws its charts on resize.
> Everything else is upstream's.

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio). Otherwise use it to see and check the page:

- **Run it.** `open` with the project folder as `cwd` and `index.html` as `url`, with the page's switches in the query
  (`index.html?m=pump&layout=figure`). The page plays at load; the camera dollies in over the first 1.8 s.
- **The bridge.** `kit/js/sheet.js` sets `window.__game`: `observe()` gives theta, each unit's phi, the phase, the
  bounds, playing, input, rate, slow, focus, layers and the mechanism's own `state.mech`. `act` takes
  `{ key: "Space" | "ArrowRight" | "ArrowLeft" }` or `{ action }`: `play`, `pause`, `next`, `prev`, `phase` (`index`),
  `speed` (`slow`), `input` (`value` 0..1), `focus` (`unit`), `layer` (`layer`, `on`), `run` (`index` of an action).
  `setState` takes theta, phase (name or index), playing, input, rate, slow, focus, layers and mech.
- **See it.** `look`, and `look` with `zoom` on a part to judge the ink edges and outlines; `interact` with
  `{ state: { playing: false, phase: 2 } }` then `look: true` for one phase, and the ends of the stroke too. `look` with
  `viewports` (`laptop`, `[1280, 720, 1]`, `phone`) replaces upstream's stills at three sizes; check both layouts.
- **Check it.** `interact` with the keys, the actions and mouse drags (orbit, the chart scrub, the slider) and `expect`
  on the observed keys replaces upstream's smoke test; `save` keeps it for `test`. `perf` times the frame.
- **A clip.** `interact` with `record: true` gives a GIF of up to 15 s. An MP4 with sound is not shipped here.
- **In a game.** For a hand-drawn or blueprint-style game, take `kit/js/kit.js` (`part`, `ghost`, the toon ramp and
  outlines) and `references/look.md` without the sheet, and give the game its own `window.__game`
  (`${CLAUDE_PLUGIN_ROOT}/skills/threejs-game/SKILL.md`; outside Claude Code, `${CLAUDE_PLUGIN_ROOT}/skills/` is `../`).

A page made this way is an engineering drawing that moves. One machine, drawn in light grey parts with ink outlines on white grid paper, labelled with numbered drafting balloons, running through its cycle slowly enough to follow. People can pause it, step one phase at a time, scrub a chart, follow one cylinder, open the throttle and orbit the camera.

It started as a four-cylinder engine and was then split into a reusable kit and one small file per machine. The second machine, a bicycle floor pump, proved the split works. Both ship here as worked examples.

## What you get

| Path | What it is |
| --- | --- |
| `kit/` | A complete page. Copy it, add a mechanism, `open` it. No build step, three.js comes from a CDN import map |
| `kit/js/kit.js` | Rendering kit: toon parts with ink edges and outlines, hidden-line ghosts, flow particles, flashes, gears, springs |
| `kit/js/sheet.js` | Everything around the machine: DOM, state, loop, both layouts, controls, gauge, charts, labels, tags, `window.__game` |
| `kit/js/mechanisms/starter.js` | The smallest complete mechanism (a slider-crank), every field commented. Start here |
| `kit/js/mechanisms/engine.js` | Inline-4 four-stroke engine: 4 instances with phase offsets, valvetrain, spark, gas, heat |
| `kit/js/mechanisms/pump.js` | Bike floor pump: 1 instance, phase bounds that move with state, mechanism state, an action button |
| `scripts/new_project.py` | Copies the kit into a new folder with a renamed mechanism and a chosen layout |
| `references/mechanism-api.md` | Every field a mechanism file can set, and what the page does with it |
| `references/look.md` | The visual spec for both layouts. Keep it |
| `references/lessons.md` | Things that broke while building this, and the fixes |

Needs a browser, and Python 3 for `scripts/new_project.py`.

## Workflow

1. **Pin the machine down.** Before any code, settle: what it is, who it is for, what single value drives it (crank angle, handle stroke, gear turn, heartbeat), how many repeated units it has (cylinders, pistons, chambers), what the phases of one cycle are called, and what the reader controls (throttle, pumping speed, load). If the user has a reference to answer, ask what it looks like so the page stays visibly different from it.
2. **Start the project.** `python3 scripts/new_project.py <dest> --name <machine> --from starter` (or `--from engine` / `--from pump` when the new machine is close to one). Add `--layout figure` for the clean card. Run it with `open` (section 0).
3. **Write the kinematics first.** Closed-form functions of the driver angle only: positions, valve lifts, pressures, volumes. If you cannot write a part's position as a function of the angle, the page cannot scrub or step it. State that accumulates (a tyre filling, heat) goes in `state.mech` and only advances when the angle moves forward.
4. **Build the parts.** Use `kit.part()` for solids, `kit.ghost()` for housings and casings, `M.glass` for anything see-through that holds the action (manifolds, barrels, hoses), `kit.stream()` for flowing fluid. Keep to the material palette in `references/look.md`.
5. **Words.** Phase names with a one-word nickname, two or three plain sentences per phase that say what moves and why, labels for 8 to 14 parts, 3 to 5 live readouts. Write for a curious 14 year old. No em dashes.
6. **Frame it.** Set `view.target`, `view.dir` and `view.box` (the bounding box of everything that moves, at full travel), then tune `radius`, `radiusFigure` and `radiusCompact` until nothing leaves the frame at either end of the cycle.
7. **Check.** Drive every control with `interact` (no errors, every `expect` holds), then `look` with `viewports` at 1440x900, 1280x720 and 390x844 in both layouts. Look at both ends of the stroke, not just the start.
8. **Clip (optional).** `interact` with `record: true`: step the phases, push the input, orbit, toggle a layer.

## The rules

1. **One driver variable.** Everything on screen comes from `state.theta`. Play, step, scrub and `window.__game` only ever move theta. No wall-clock animation inside `pose()`, apart from smoothing that uses `dt`.
2. **Phases are honest.** Phase boundaries come from the physics. If they move (the pump's delivery starts later as the tyre fills), compute them in `bounds(state)`; never fake a fixed split.
3. **Show the inside.** Housings are hidden-line ghosts or translucent glass, never opaque shells. The interesting part must be visible from the default camera.
4. **Colour means phase.** The four hues mean the same thing everywhere on the page: 3D gas, chart rows, list dots, tags, readouts. Heat is shown by lerping a material's colour to red, not by emissive glow, which washes out on white.
5. **Labels never pile up.** Callouts are laid out every frame in two columns. Point each one at a part that is visible from the default view, and give the compact list for phones.
6. **Drawing, not render.** Light greys, ink outlines, flat toon light, no shadows, no environment maps, no post effects.
7. **Real behaviour.** Use the real mechanism: real firing order, real valve timing, real check valve logic. Simplify numbers, never the logic, and say so in the text when you round.

## Two layouts

- **sheet** (default for most): grid paper, ink border with zone letters, title, phase panel with readouts (A), instruments with gauge, input slider, speed buttons, x-y plot, transport and title block (B), cycle chart you can scrub (C). Best for a page people explore.
- **figure**: the model alone on a rounded card, labels both sides, instance tags with dashed leaders above the units, a status line ("Shown at 1/60 speed · running"), a phase chip, and a slim control strip. Best for embeds, posts and clips.

Pick with `meta.layout` in the mechanism, `data-layout` on `<body>`, or `?layout=` in the URL. Both are always available, so show the user both.
