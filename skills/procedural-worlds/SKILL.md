---
name: procedural-worlds
description: "Procedural 3D dungeon generator (Delaunay/MST rooms, semantics, themes) and 2D/3D Wave Function Collapse village/tile solver in three.js. Use for procedural dungeons, WFC towns or tile worlds."
license: MIT
compatibility: >-
  Runs in any browser with WebGL2 (three.js r187 from jsDelivr through an import map). Zero packages or external assets
  required. With paprika3d, open, look, interact, observe, eval and perf inspect both modes.
metadata:
  author: paprika3d
  based-on: >-
    threejs-procedural-dungeon by Majid Manzarpour (majidmanzarpour/threejs-procedural-dungeon, MIT),
    three-wfc by fennec (Fennec-hub/three-wfc, MIT) and ndwfc by Lingdong Huang (LingDong-/ndwfc, MIT)
  sources: >-
    https://github.com/majidmanzarpour/threejs-procedural-dungeon (commit 0a2aa09, 2026-07-05);
    https://github.com/Fennec-hub/three-wfc (commit ebb5f56, 2025-06-02);
    https://github.com/LingDong-/ndwfc (commit 3479af8, 2020-05-21)
---

# Procedural Worlds (Dungeon + WFC)

> Built on **threejs-procedural-dungeon** by Majid Manzarpour
> ([majidmanzarpour/threejs-procedural-dungeon](https://github.com/majidmanzarpour/threejs-procedural-dungeon), MIT,
> `LICENSE-dungeon`), **three-wfc** by fennec ([Fennec-hub/three-wfc](https://github.com/Fennec-hub/three-wfc), MIT,
> `LICENSE-three-wfc`), and **ndwfc** by Lingdong Huang ([LingDong-/ndwfc](https://github.com/LingDong-/ndwfc), MIT,
> `LICENSE-ndwfc`).
>
> paprika3d's changes: extracted the deterministic `mulberry32`, Bowyer-Watson Delaunay, Prim MST + loop pruning, room
> semantics and instanced stone masonry builder into plain ES module `templates/dungeon.js` (upgraded to three.js r187
> with procedural stone textures and four themes). Combined `three-wfc`'s indexed `WFCMinHeap` with `ndwfc`'s
> directional constraint propagation and seeded restarts into `templates/wfc.js`, paired with `expandRotatedTiles()` and
> an instanced 3D cobblestone/canal village generator (`buildWfcVillage`). `templates/index.html` combines both modes
> behind `KeyM`, `KeyR`, `KeyT`, `Space` (`event.code`) and a `window.__game` bridge. Section 0, the procedural village
> tile kit, `templates/index.html` and `quality-bar.jpg` are paprika3d's.

![Procedural WFC canal village and semantic torchlit stone dungeon](quality-bar.jpg)

## 0. In paprika3d

If `open` and `look` are not among your tools, the paprika3d MCP server is not installed: it runs as
`npx -y paprika3d serve` (stdio).

- **Copy the templates.** Copy `templates/dungeon.js`, `templates/wfc.js`, `templates/index.html` and the three license
  files (`LICENSE-dungeon`, `LICENSE-three-wfc`, `LICENSE-ndwfc`) into the project directory (or copy only
  `templates/dungeon.js` + `LICENSE-dungeon` for dungeons, or `templates/wfc.js` + `LICENSE-three-wfc` + `LICENSE-ndwfc`
  for WFC tile worlds).
- **See both modes.** Call `open` with `cwd` set to the project and `url: "index.html"`, then `look` to inspect the
  sunlit `wfc-village` diorama. Call `interact` with `{ key: "KeyM" }` and `look: true` to switch to the torchlit
  `dungeon` mode.
- **Test seeds and themes.** Call `interact` with `{ key: "KeyR" }` (reseed) and `{ key: "KeyT" }` (cycle theme), or
  call `window.__game.setState({ mode: "dungeon", theme: "molten", seed: 777 })` and
  `window.__game.setState({ mode: "wfc-village", theme: "autumn", gridSize: 10, seed: 2025 })`. Use `look` with `sheet`
  to compare themes and verify zero disconnected roads, canals or dungeon rooms.
- **Speed.** Both builders batch floors, walls, cottages, roads, canals and props into `THREE.InstancedMesh` and cap
  dungeon point lights at 10. Call `perf` when scaling to large grids (`gridSize > 12` or `roomCount > 20`).

## 1. Using `templates/dungeon.js`

```js
import { generateDungeon, buildDungeonMesh } from './dungeon.js';

const layout = generateDungeon({
  seed: 1337,
  roomCount: 14,
  loopChance: 0.28,
  theme: 'ancient', // 'ancient' | 'molten' | 'frost' | 'verdant'
});

const { group, update, stats } = buildDungeonMesh(layout, 'ancient');
scene.add(group);
// In animation loop:
update(elapsedSeconds);
```

Pipeline stages inside `generateDungeon()`:
1. Scatter small, medium and large rooms (rectangles, ellipses, octagons) and resolve overlaps by iterative AABB push.
2. Triangulate room centers with Bowyer-Watson `delaunay()`, build a Prim MST for guaranteed connectivity, add short
   loop edges, and prune loops if needed so at least 3 dead-end alcoves survive for entrance and treasure vaults.
3. Tag semantics by BFS graph distance: largest room = `boss`, deepest leaf from boss = `entrance`, deep dead ends =
   `treasure`, off-critical side rooms = `shrine`, near-boss critical rooms = `elite`.
4. Carve straight or L-bend corridors, ring floors with walls and optional glowing pools, detect doorway arch cells,
   and run a final BFS reachability pass from `entrance` to `boss`.

## 2. Using `templates/wfc.js`

```js
import { WFCSolver, expandRotatedTiles, buildWfcVillage } from './wfc.js';

// Ready-made 3D cobblestone village with canals, bridges, cottages and towers
const village = buildWfcVillage({ seed: 4201, gridSize: 9, theme: 'sunlit' });
scene.add(village.group);

// Or drive WFCSolver directly with any 2D (depth=1) or 3D (depth>1) socket tileset:
const tiles = expandRotatedTiles([
  { id: 'grass', sockets: ['G', 'G', 'G', 'G'], weight: 2, allowRotate: false },
  { id: 'road', sockets: ['R', 'G', 'R', 'G'], weight: 1.5 },
  { id: 'turn', sockets: ['R', 'R', 'G', 'G'], weight: 1.2 },
  { id: 'end', sockets: ['G', 'G', 'R', 'G'], weight: 0.8 },
]);
const solver = new WFCSolver({ width: 10, height: 10, depth: 1, tiles, seed: 99 });
const { ok, grid } = solver.solve(20);
```

## 3. Pitfalls already solved

- **WFC contradiction loops:** every socket type in `VILLAGE_BASE_TILES` (`G`, `R`, `W`) has dead-end termination tiles
  (`road_end`, `canal_pond`) plus corners and straights, and `WFCSolver.solve(maxRetries, setupFn)` re-applies seeded
  pre-constraints (such as the center market plaza) on every retry.
- **Rotation and socket alignment:** `expandRotatedTiles()` rotates sockets `[N, E, S, W]` clockwise by `r * 90` deg,
  matching Three.js `rotation.y = -r * Math.PI / 2` so road curbs, bridges and canal walls meet flush across seams.
- **Torch light budget:** `buildDungeonMesh()` strides real `THREE.PointLight` instances across torch locations (max 10)
  while keeping every sconce's emissive flame mesh instanced and animated, avoiding fragment shader light-loop slowdown.
