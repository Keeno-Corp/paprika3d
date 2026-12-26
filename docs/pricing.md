---
title: paprika3d pricing: the three.js MCP server and Claude Code plugin are free
description: paprika3d, the three.js MCP server and Claude Code plugin, is free and open source under Apache-2.0. Every tool, the skills, and asset search on the hosted library cost nothing; bring your own key to generate models or pictures.
meta: Is paprika3d free? Yes: the three.js MCP server, Claude Code plugin, all tools and asset search are free and open source (Apache-2.0).
---
# paprika3d pricing: free and open source
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


paprika3d, the three.js MCP server and Claude Code plugin, is free and open source under the Apache License 2.0. There is no paid tier, no account and no key needed to use it.

## What is free

- The MCP server (`npx -y paprika3d serve`) with all its tools, in Claude Code, Cursor, Codex or any MCP client. [Install](/install) has every client.
- The Claude Code plugin with its skills and hooks: `/plugin marketplace add Keeno-Corp/paprika3d`, then `/plugin install paprika3d@paprika3d`.
- `look`, `test` and `perf`: screenshots, scripted play-tests and frame-time captures of your page in headless Chrome on your own machine.
- `asset_search` on the hosted asset library, in both builds, with no key.
- The invite-only [publish](/publish) preview, up to 5 games per key on `paprika3d.app`.
- The code, at [github.com/Keeno-Corp/paprika3d](https://github.com/Keeno-Corp/paprika3d).

## The hosted asset library

`asset_search` searches the paprika3d asset library at `assets.keeno.dev`, and `pick` downloads the file into your project with its loading code and its credit line:

| Kind | Count | Licence |
|---|---|---|
| Models (GLB) | 84,249 | CC BY 4.0 or CC0 |
| PBR textures | 3,747 | CC0 |
| HDRI skies | 1,434 | CC0 |

The models are web-ready: meshopt-packed GLB with `KHR_mesh_quantization`, each with its real-world height, triangle count, licence, author and source, so a credit line is never lost.

## Generating new models: bring your own key

Already pay for Meshy or Tripo? Set your own key and paprika3d can generate models with it, billed by them at their price, with no markup. A fal or Scenario key generates models too, and an optional fal, OpenAI, Gemini or Scenario key makes concept art and textures. Nothing else needs a key of yours.

Questions: open an issue at [github.com/Keeno-Corp/paprika3d/issues](https://github.com/Keeno-Corp/paprika3d/issues).
