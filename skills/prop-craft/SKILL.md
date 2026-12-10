---
name: prop-craft
description: "Parametric hard-surface 3D prop kitbashing in three.js and model_run (lanterns, crates, bridges, barrels, furniture, signposts) with canvas PBR maps and .glb export. Use for bespoke 3D props."
license: MIT
compatibility: >-
  Runs in any browser with WebGL2 (three.js r187 from jsDelivr through an import map). Zero build step or packages
  required. Works standalone in a browser or inside paprika3d's model_run. With paprika3d, open, look, interact,
  observe, eval and perf verify the scene.
metadata:
  author: paprika3d
  based-on: "Original paprika3d procedural prop-craft kit (MIT)"
---

# Prop Craft: Parametric Hard-Surface 3D Props

> Original **paprika3d** MIT skill (`Copyright (c) 2026 the paprika3d authors`), licence `LICENSE`.
>
> Ships a reusable parametric prop library (`templates/prop-kit.js`) with 7 detailed multi-part builders
> (`buildLantern`, `buildWoodenCrate`, `buildStoneBridge`, `buildChair`, `buildTable`, `buildBarrel`, `buildSignpost`),
> matched procedural canvas PBR map generators (`makePbrCanvasSet` for wood, metal, stone and fabric) and binary `.glb`
> export (`exportGlb`), paired with a sunlit workshop courtyard showcase (`templates/index.html`).

![Workshop courtyard showcasing 7 parametric procedural 3D props on a stone plinth](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Copy the template.** Copy `templates/prop-kit.js`, `templates/index.html` and this folder's `LICENSE` into the
  project. Opening `index.html` displays all 7 crafted props arranged on a tiered stone courtyard plinth under warm
  daylight and glowing lantern light.
- **See it.** Call `open` with the project as `cwd` and `index.html` as `url`, then `look`. Verify silhouettes read
  clearly from every angle: turned lathe contours, beveled wood planks, forged iron hoops and rivets, radial bridge
  voussoirs and grounded contact shadows with no floating gaps.
- **Inspect individual props.** Call `interact` with `{ key: "KeyM" }` and `look: true` to cycle from `'diorama'` into
  solo turntable close-ups of `'lantern'`, `'crate'`, `'bridge'`, `'chair'`, `'table'`, `'barrel'` and `'signpost'`,
  or call `setState({ mode: "lantern" })` directly.
- **Export `.glb` assets.** Press `KeyE` (or call `interact` with `{ action: "export" }`) to serialize the current prop
  or full diorama via `GLTFExporter` and read `lastExportBytes` from `observe`. Individual builders also drop straight
  into `model_run` when you want standalone `.glb` files.

## 1. Hard-surface craft techniques in `templates/prop-kit.js`

1. **Profile turning (`LatheGeometry`).**
   - Use smooth radius/height profiles (`latheFromPairs`) for stepped lantern bases, domed chimney hoods, coopered
     barrel staves with bilge curvature, tapered iron hoops welded tightly to the barrel contour, and turned baluster
     chair/table legs.
2. **Beveled profiles (`ExtrudeGeometry`).**
   - Avoid razor-sharp primitive boxes on hero props: extrude rounded-rectangle seats, chamfered oak tabletop boards,
     arched masonry bridge barrels and tapered signpost arrow boards with `bevelEnabled: true`, `bevelSegments: 2` so
     edges catch crisp specular rim highlights.
3. **Hardware, trim and silhouette layering.**
   - Layer secondary craftsmanship details onto primary forms: forged iron corner brackets with brass rivet domes,
     radial arch voussoirs + proud keystone, apron rails + wedged H-stretchers, carry bail rings (`TorusGeometry`) and
     woven linen cushions/runners.
4. **Matched procedural PBR canvas sets (`makePbrCanvasSet`).**
   - Generates deterministic `{ map, roughnessMap, bumpMap }` `CanvasTexture` triplets with `SRGBColorSpace` on albedo
     and linear space (`NoColorSpace`) on roughness and bump maps:
     - `'wood'`: plank tonal variation, bezier grain fibers, knots and recessed plank seams.
     - `'metal'`: forged blackened iron or brushed brass with hammered dimples and micro-scratches.
     - `'stone'`: coursed ashlar masonry blocks with recessed mortar joints and mineral speckle.
     - `'fabric'`: woven warp/weft thread structure with artisan stripe trim.

## 2. Quick integration snippet

```js
import {
  createPropMaterials,
  buildLantern,
  buildBarrel,
  buildTable,
  exportGlb,
} from './prop-kit.js';

const materials = createPropMaterials(42);

const table = buildTable({ materials });
scene.add(table);

const lantern = buildLantern({ materials });
lantern.position.set(0, 0.805, 0);
scene.add(lantern);

const barrel = buildBarrel({ materials });
barrel.position.set(-1.35, 0, 0.4);
scene.add(barrel);

// Export any prop directly to .glb:
// await exportGlb(lantern, 'workshop-lantern.glb');
```

## 3. Common pitfalls (already solved here)

- **Ground every prop at `y = 0`:** build every prop's bottom resting plane at local `y = 0` so placing it on a plinth,
  floor or tabletop never requires guessing offset magic numbers.
- **Colour space on PBR maps:** always set `SRGBColorSpace` on albedo `map` and `NoColorSpace` on `roughnessMap` and
  `bumpMap`; treating roughness as sRGB washes out specular contrast.
- **LatheGeometry pole degeneracy:** keep minimum profile radius `>= 0.0005` instead of exact `0` when closing caps so
  vertex normals remain finite and clean in `GLTFExporter`.
- **Keyboard handling:** match physical key codes via `e.code` (`KeyM`, `KeyE`, `KeyR`, `Space`) so Shift or layout changes never break shortcuts.
