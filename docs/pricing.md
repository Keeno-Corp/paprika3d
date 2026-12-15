---
title: paprika3d hosted tier: three.js asset CDN, hosted GPU renders and team runs (waitlist)
description: paprika3d's planned hosted tier for three.js teams: models, textures and HDRIs served from the paprika3d asset CDN, look and perf captures on hosted GPUs, and shared runs for a team. The three.js MCP server and Claude Code plugin stay free and open source. Join the waitlist.
meta: paprika3d hosted tier for three.js: served assets from the asset CDN, hosted GPU renders, team runs. The MCP server and plugin stay free. Join the waitlist.
---
# paprika3d pricing: the free three.js MCP server, and a hosted tier on the waitlist
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


paprika3d, the three.js MCP server and Claude Code plugin, is free and open source (Apache-2.0), and it stays that way. A hosted tier is coming for what a laptop does badly: generating new 3D models with no vendor account, serving a game's models from a CDN, rendering on a real GPU, and sharing runs across a team. It has no price yet; the people on the waitlist help set it.

<div class="pricing-wl">
<form class="wl" id="pw-form" data-pricing-waitlist>
<label>Email <input type="email" name="email" required maxlength="254" autocomplete="email"></label>
<label>What would you use it for? <span class="opt">(optional)</span> <textarea name="use_case" rows="3" maxlength="500" placeholder="Generating props for a three.js game, a product configurator, a team of 5 testing scenes in CI..."></textarea></label>
<input type="hidden" name="ref" value="">
<button type="submit">Join the hosted tier waitlist</button>
<p id="pw-said" role="status"></p>
</form>
</div>

We use your email only to tell you when the hosted tier opens and to ask what it should cost.

## Free and open: the MCP server and the plugin

Everything paprika3d does today is free, on your own machine, and stays free:

- The MCP server (`npx -y paprika3d serve`) with all its tools, in Claude Code, Cursor, Codex or any MCP client. [Install](/install) has every client.
- The Claude Code plugin with its skills and hooks: `/plugin marketplace add Keeno-Corp/paprika3d`, then `/plugin install paprika3d@paprika3d`.
- `asset_search` on the hosted asset library, in both builds, with no key.
- Already pay for Meshy or Tripo? Set your own key and paprika3d can generate with it, billed by them; it never asks for one otherwise.
- The code, at [github.com/Keeno-Corp/paprika3d](https://github.com/Keeno-Corp/paprika3d), under the Apache License 2.0.

The hosted tier adds services that cost us money to run. It takes nothing away from the free tools.

## Hosted 3D model generation: no vendor key

Ask your agent for a model that is not in the library, and the hosted tier generates it on Keeno GPUs with open-weight models: text or a picture in, a web-ready GLB in your project, packed the way the library's models are. It needs no account with a 3D generation vendor and no API key; it runs with the same paprika3d login as [publish](/publish), metered per model. Its price is not set yet, and the waitlist helps set it.

## Hosted three.js assets: models served from the asset CDN

Today `asset_search` searches the paprika3d asset library at `assets.keeno.dev`, and `pick` downloads the file into your project with its loading code and its credit line. The library holds:

| Kind | Count | Licence |
|---|---|---|
| Models (GLB) | 84,249 | CC BY 4.0 or CC0 |
| PBR textures | 3,747 | CC0 |
| HDRI skies | 1,434 | CC0 |

The model files are already web-ready: meshopt-packed GLB with `KHR_mesh_quantization`, each with its real-world height, triangle count, licence, author and source, so a credit line is never lost.

What the hosted tier adds, as a three.js asset CDN for your game:

- **Served assets**: load a picked model, texture or sky from a stable CDN URL instead of committing megabytes of GLB to your repo and your own hosting.
- **Your own assets on the same CDN**: upload the models your team made or bought, packed the way the library's are, and serve them next to the library's.
- **Higher limits** for asset search and image search than the free tier's.

## Hosted GPU renders: look and perf captures on a real GPU

paprika3d's `look`, `test` and `perf` tools run your page in headless Chrome on your machine. A laptop without a GPU, a CI runner or a cloud agent renders slowly or in software, so screenshots differ and frame times mean little. The hosted tier runs the same captures on hosted GPUs:

- Look captures and baseline comparisons rendered on a real GPU, the same machine every time.
- Perf captures with frame times you can compare run to run.
- Captures from cloud agents and CI, where there is no GPU at all.

## Team features

- Shared runs: a teammate opens the captures, clips and test results of your agent's run by link.
- Shared baselines, so every agent on the team compares against the same pictures.
- One place for the team's asset picks and credits.
- Published games on `paprika3d.app` under a team, beyond the free [publish](/publish) preview's 5 games per key.

## What exists today, and what is planned

Exists: the MCP server, the plugin, `asset_search` on the hosted library, and the invite-only `publish` preview. Planned, for the waitlist: hosted model generation with no vendor key, served assets on the CDN, your own assets on it, hosted GPU captures and the team features above. This page changes as they ship.

Questions: open an issue at [github.com/Keeno-Corp/paprika3d/issues](https://github.com/Keeno-Corp/paprika3d/issues).
