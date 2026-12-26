---
name: threejs-glb-audit
description: Check and shrink the .glb, .gltf and USD models a three.js page loads - size, triangles, textures, Draco, meshopt and KTX2, a verdict for a website or Shopify, a smaller copy with WebP textures. Use for a large model file. paprika3d's model_audit tool.
---

# Check a three.js page's model files

`model_audit` needs no page open: `path` is one file or a folder (the whole project when left out), read from the file itself with no decoder. Each file gets its megabytes, triangles, materials, each texture's size and format, and whether it uses Draco, meshopt and KTX2, then a verdict against `target`: `site` (the default: 4 MB of assets, 200,000 triangles, 2048 px textures) or `shopify` (a GLB of about 4 MB, textures at most 2048 px on a side).

A GLB that three.js cannot load (a wrong length in its header, a missing chunk) is an error that names the fault, and a file that requires an extension three.js ignores fails. A failing file's reply ends with its fix, a `shrink` call where one makes that file smaller: `shrink: { textures: 2048 }` caps each texture at that size as WebP, `textures: false` drops them, `triangles: 50000` decimates the file to about that many (welded or not) and `drop: ["fence"]` removes nodes by name; a file whose weight is geometry gets `triangles` in its fix. With the page open, `look { save: "before" }` first, then shrink, point the page at the new file and `look { compare: "before" }` (`../threejs-game/references/assets.md`).

If `model_audit` is not among your tools, the paprika3d MCP server is not installed: it runs as `npx -y paprika3d serve` (stdio), and https://paprika3d.com/docs/install?ref=skill has each agent's line.
