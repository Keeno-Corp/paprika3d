# Product viewers and configurators

A configurator shows one product in many variants (colours, materials, parts). For landing pages, 3D product heroes, CSS stage alignment (`camera.setViewOffset`), touch/wheel scroll passthrough, and 3D-site visual craft rules, also read `references/site-hero.md`. Give the page a `window.__game` whose `setState` switches the variant (`{ color: "red", trim: "oak" }`) and whose `observe()` returns it, so the harness can set each one. `templates/viewer.html` is one in full: a product of named parts under `OrbitControls`, a click on a part cycles its variant (a drag orbits), `observe()` returns `{ color, trim, selected }`, and `setState` switches any variant. It sets `renderer.toneMapping = THREE.NeutralToneMapping` after `stage()`: a swatch and the material it names should read as one colour, and `stage()`'s ACES default mutes and shifts saturated colours.

## A click on a part

`look` lists each named part with its box in page pixels; check a point on the visible surface with `look { at: [[640, 380]] }` before saving a click. The centre of a hollow part or a group such as the stool legs can hit the ground. Choose a pixel on a leg and verify that both `selected` and `trim` change. Here is a seat check.

```json
{ "steps": [{ "mouse": "click", "x": 640, "y": 380 }], "expect": { "selected": "seat" }, "save": "pick-seat" }
```

## Every variant in one picture

`look` with `sheet`: one item per variant, each pictured on a freshly reloaded page set with its `state`, in one labelled grid (up to 9).

```json
{ "sheet": [
  { "label": "red, oak", "state": { "color": "red", "trim": "oak" } },
  { "label": "black, walnut", "state": { "color": "black", "trim": "walnut" } }
] }
```

Add `steps` to an item to open a drawer or turn the product first, as `interact` does. Each variant's own model file gets `model_audit` (`path` the file, or the folder holding them all), with `target: "shopify"` for a listing; see `references/assets.md`.

## What the harness does not measure

The `open` tool serves the page at the URL its reply starts with (or runs your dev server), and that URL stays up while the harness runs. Give the same URL to:

- Chrome DevTools, or the chrome-devtools-mcp server, for a performance trace with Core Web Vitals (LCP, INP, CLS) or a memory heap snapshot.
- Lighthouse (`npx lighthouse <url>`) for its scores.

A model over about 1 MB gets a small progress indicator that is gone once it has loaded (the skill's no-loading-text rule is for games); `look` with `opening: true` shows how long it stays.

The harness's own server sends files uncompressed, so their transfer sizes run larger than behind a CDN. `perf` with `budget: "site"` and `open` with `network` cover the first scene frame, the script size and the asset budget.
