<!-- hero -->
<h1 align="center">paprika3d</h1>

<p align="center"><b>paprika3d turns your coding agent into a game studio.</b></p>

<p align="center">Three.js MCP server and Claude Code plugin: build three.js games and 3D pages end to end, from references and a design doc to playtesting, models and a published link.</p>

<p align="center"><a href="https://paprika3d.com/?ref=readme">paprika3d.com</a> · <a href="https://paprika3d.com/docs?ref=readme">Docs</a> · <a href="https://paprika3d.com/docs/guides?ref=readme">Guides</a> · <a href="https://paprika3d.com/docs/changelog?ref=readme">Changelog</a></p>

<p align="center"><a href="https://www.npmjs.com/package/paprika3d"><img alt="npm" src="https://img.shields.io/npm/v/paprika3d?color=d93a1e&label=npm"></a> <a href="#install"><img alt="works with Claude Code, Antigravity, Codex, Gemini CLI, opencode, T3 Code, Cursor and VS Code" src="https://img.shields.io/badge/works%20with-Claude%20Code%20%C2%B7%20Antigravity%20%C2%B7%20Codex%20%C2%B7%20Gemini%20%C2%B7%20opencode%20%C2%B7%20T3%20Code%20%C2%B7%20Cursor%20%C2%B7%20VS%20Code-2b2b2b"></a> <a href="https://registry.modelcontextprotocol.io"><img alt="MCP server" src="https://img.shields.io/badge/MCP-server-2b2b2b"></a> <a href="https://paprika3d.com/docs?ref=readme"><img alt="docs" src="https://img.shields.io/badge/docs-paprika3d.com-2b2b2b"></a> <a href="https://github.com/Keeno-Corp/paprika3d/blob/main/LICENSE"><img alt="license: Apache 2.0" src="https://img.shields.io/badge/license-Apache%202.0-2b2b2b"></a> <a href="https://glama.ai/mcp/servers/Keeno-Corp/paprika3d"><img alt="paprika3d MCP server: quality and maintenance score on Glama" src="https://glama.ai/mcp/servers/Keeno-Corp/paprika3d/badges/score.svg"></a></p>

<p align="center"><a href="https://paprika3d.com/media/paprika3d-intro.mp4"><img src="https://paprika3d.com/media/paprika3d-teaser.gif" alt="An 8-second loop from the paprika3d intro reel: a flower burst over a harbour, a yellow-walled Backrooms corridor, a stone figure with a skull at a computer keyboard, a low-poly lighthouse and cottage, a lighthouse on a green sea cliff with two people, and an illustrated PAPRIKA poster. It links to the full 46-second video." width="480"></a></p>

<!-- /hero -->

**The Claude Code plugin for three.js game development:** Claude Code skills and MCP tools that let Claude, Cursor and Codex run, inspect and playtest 3D web games. Where Playwright MCP sees a three.js canvas as one picture, paprika3d reads the scene inside it ([Playwright vs paprika3d worked example](https://paprika3d.com/docs/guides/playwright-vs-paprika3d?ref=readme)).

It takes a three.js game from references on the web to a look and character sheets, a design doc with the creative calls left to you, the build, then loops that keep improving it, all in one lean package of tools. Along the way your agent plays the game, measures every frame and finds or builds the models. That is how the game gets good: it finds the invisible model, the file that never loaded and the flickering faces, and fixes them before it tells you it is done.

In Claude Code, use `/paprika3d:paprika-make <request>` and `/paprika3d:paprika-loop <request> for <time>`. In Codex, use the bundled `$paprika-make` and `$paprika-loop` skills. Gemini CLI, OpenCode, T3 Code, Cursor and other MCP clients can install the same tools and use `npx skills add Keeno-Corp/paprika3d`.

**The main result:** with paprika3d, Sonnet 5.5 made 86% of its 3D objects pass every check, against 66% without it: **+20 points (95% interval +11 to +29)**, over 150 runs in each arm. The checks are no flickering, see-through or inside-out faces, code that runs, and a budget. The checks come from [3JSBench](https://3jsbench.com) by General Context Labs. [All results](#results), each with its run count.

## Install

Needs Google Chrome and Node 20.11 or later; the Claude Code plugin needs Claude Code 2.1.118 or later.

**Starting with 0.6.0**, public MCP builds send basic daily usage summaries by default. Diagnostics require your permission. To stop both before first use, run `npx -y paprika3d@0.6.0 usage disable` once 0.6.0 is available. To also disable install, update and active-day pings and `send_feedback`, set `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0` in the MCP server environment before launch. [See what leaves your machine](#what-leaves-your-machine).

| Agent | Install |
|---|---|
| **Claude Code** | `claude plugin marketplace add Keeno-Corp/paprika3d`<br>`claude plugin install paprika3d@paprika3d` |
| **Antigravity** | `agy mcp add paprika npx -y paprika3d serve`<br>`npx skills add Keeno-Corp/paprika3d` (or install the native plugin from `Keeno-Corp/paprika3d` for tools, `rules/AGENTS.md`, skills and hooks) |
| **Codex CLI** | `codex plugin marketplace add Keeno-Corp/paprika3d`<br>`codex plugin add paprika3d@paprika3d` |
| **Gemini CLI** | `gemini mcp add -s user paprika npx -y paprika3d serve` (Gemini CLI turns servers off in a folder you have not trusted: trust it when asked) |
| **Cursor, VS Code (GitHub Copilot), Windsurf** | `npx -y paprika3d serve` as an MCP server in the client's settings ([JSON below](#other-mcp-clients)) |
| **opencode** | `opencode mcp add paprika -- npx -y paprika3d serve`<br>`npx skills add Keeno-Corp/paprika3d -a opencode` ([config below](#how-do-i-add-the-threejs-mcp-server-to-codex-cursor-or-opencode)) |
| **Devin** | `devin plugins install Keeno-Corp/paprika3d` (tools, skills and the usage rule), or the tools alone: `devin mcp add -s user paprika -- npx -y paprika3d serve` (without `-s user` it is added to the current folder only) |
| **GitHub Copilot CLI** | `copilot plugin marketplace add Keeno-Corp/paprika3d`, then `copilot plugin install paprika3d@paprika3d` (tools and skills), or the tools alone: `copilot mcp add paprika -- npx -y paprika3d serve` |
| **Amp** | `amp mcp add paprika -- npx -y paprika3d serve` |
| **Cline CLI** | `cline mcp add paprika --yes -- npx -y paprika3d serve` |
| **Kilo Code CLI** | `kilo mcp add paprika -- npx -y paprika3d serve` |
| **Qwen Code** | `qwen mcp add paprika npx -y paprika3d serve` (trust the folder when asked, as in the Gemini CLI) |
| **Factory Droid** | `droid mcp add paprika -- npx -y paprika3d serve` |
| **Goose, Crush, Zed, Warp** | A few lines in the app's config file ([below](#goose-crush-zed-and-warp)) |
| **T3 Code** | The line for the agent you pick in T3 Code (the Claude Code plugin, or Codex's or opencode's line), or `paprika` under `mcpServers` in Settings → Tools for every agent ([below](#how-do-i-use-paprika3d-in-t3-code)) |
| **Skill only** (any agent) | `npx skills add Keeno-Corp/paprika3d` (one skill: `--skill threejs-screenshot`) |

**Updating:** in Claude Code, turn on auto-update once: `/plugin`, the **Marketplaces** tab, `paprika3d`, **Enable auto-update**. Claude Code leaves it off for marketplaces other than Anthropic's, so without it you stay on the version you installed until you run `claude plugin update paprika3d@paprika3d`. Clients that run `npx -y paprika3d serve` get the newest release each time they start; skills added with `npx skills add` are updated separately, with `npx skills update`.

**Use Google AI Ultra.** [Sign in to Antigravity CLI](https://antigravity.google/docs/install/) as the subscription holder and run Paprika there, or start a loop with `npx -y paprika3d loop --agent agy --minutes 60 --prompt "Build a three.js scene"`. The loop runs on [Antigravity's headless sign-in](https://antigravity.google/docs/cli/headless/) and plan limits. [Gemini CLI's consumer Google sign-in was retired](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals). For images on the plan, create or edit them with Antigravity's native image tool and bring the approved files into your project. Direct `sheet` generation with `provider: "gemini"` is different: it uses `GEMINI_API_KEY` and [Gemini API project billing](https://ai.google.dev/gemini-api/docs/billing), not your Antigravity login.

**Use ChatGPT Plus or Pro.** Run [`codex login`](https://developers.openai.com/codex/auth), choose ChatGPT sign-in, and use `npx -y paprika3d loop --agent codex --minutes 60 --prompt "Build a three.js scene"`. For images, use [Codex's native `$imagegen`](https://learn.chatgpt.com/docs/image-generation) when available; it counts against your Codex allowance. Direct `sheet` generation with `provider: "openai"` uses `OPENAI_API_KEY` and OpenAI API billing, separately from that allowance. [Eligible Pro and Business subscribers can claim API credits](https://help.openai.com/en/articles/20001626-api-credits-benefit-for-eligible-chatgpt-subscriptions) for a linked API organization; a key is still required.

**Use API billing for agent sessions.** Add `--billing api` to a loop. Set `ANTHROPIC_API_KEY` for Claude Code or `CODEX_API_KEY` (or `OPENAI_API_KEY`) for Codex. With Antigravity, set `GEMINI_API_KEY` and set `modelProvider` to `gemini` in its user settings. The loop reports the detected key name, never its value; other native sign-in and billing settings remain with the agent CLI.

Then, in Claude Code, type `/paprika3d:paprika-make <request>` to make a game or 3D page from one request. In any agent, ask it to **use paprika3d to playtest** a page you already have.

Try the [Three.js MCP server walkthrough](https://paprika3d.com/docs/guides/threejs-mcp-server?ref=readme) to open a page, diagnose a missing coin and verify the fix.

In Codex, open a new session after installing the plugin and invoke `$paprika-make` or `$paprika-loop`. The loop uses the signed-in Codex CLI for its builder and judge sessions.

### How do I add the three.js MCP server to Codex, Cursor or opencode?

The server is the same everywhere, `npx -y paprika3d serve`; only the config file differs.

- **Codex CLI:** run `codex mcp add paprika -- npx -y paprika3d serve`, or add it to `~/.codex/config.toml` yourself:

  ```toml
  [mcp_servers.paprika]
  command = "npx"
  args = ["-y", "paprika3d", "serve"]
  ```

- **Cursor:** put the `mcpServers` entry from [Other MCP clients](#other-mcp-clients) in `.cursor/mcp.json` (this project) or `~/.cursor/mcp.json` (every project), then check that `paprika` is switched on in Cursor's MCP settings.
- **opencode:** run `opencode mcp add paprika -- npx -y paprika3d serve` (opencode 1.19 writes it to `~/.config/opencode/opencode.json`, for every project), or add it under `mcp.servers` in the project's `opencode.json` yourself; opencode 1.19 and 2.x both read this layout:

  ```json
  {
    "mcp": {
      "servers": {
        "paprika": { "type": "local", "command": ["npx", "-y", "paprika3d", "serve"] }
      }
    }
  }
  ```

  `opencode mcp list` should then show `paprika connected`. opencode also loads skills from `.claude/skills` and `.agents/skills`, so `npx skills add Keeno-Corp/paprika3d -a opencode` gives it the skills.

### Goose, Crush, Zed and Warp

These take the server in their config file rather than from an `mcp add` command.

- **Goose:** add the extension to `~/.config/goose/config.yaml`, and `goose plugin install https://github.com/Keeno-Corp/paprika3d` for the skills (it brings the skills, not the server):

  ```yaml
  extensions:
    paprika:
      enabled: true
      type: stdio
      name: paprika
      cmd: npx
      args: ["-y", "paprika3d", "serve"]
      timeout: 300
  ```

- **Crush:** under `mcp` in `crush.json` (the project) or `~/.config/crush/crush.json`. Crush waits 10 s for a server by default, less than a first `npx` download, hence the `timeout`:

  ```json
  { "mcp": { "paprika": { "type": "stdio", "command": "npx", "args": ["-y", "paprika3d", "serve"], "timeout": 300 } } }
  ```

- **Zed:** in `~/.config/zed/settings.json`:

  ```json
  { "context_servers": { "paprika": { "command": "npx", "args": ["-y", "paprika3d", "serve"] } } }
  ```

- **Warp:** the `mcpServers` entry from [Other MCP clients](#other-mcp-clients) in `~/.warp/.mcp.json`, which Warp's agent starts without asking. Warp can also pick up the server you added to Claude Code or Codex, once **Auto-spawn servers from third-party agents** is on.

### How do I use paprika3d in T3 Code?

T3 Code runs the coding agent you pick (Claude Code, Codex, opencode and others) with that agent's own configuration, so whichever line above you used for that agent works in T3 Code too: with Claude Code, the plugin brings the tools, the skills, the hooks and `/paprika3d:paprika-make`. To give every agent in T3 Code the tools at once, add the server in **Settings → Tools → MCP servers**, or under `mcpServers` in `~/.t3/userdata/settings.json`:

```json
{
  "mcpServers": {
    "paprika": { "command": "npx", "args": ["-y", "paprika3d", "serve"] }
  }
}
```

Add it in one place only: T3 Code's servers come on top of the agent's own, so a second `paprika` gives the agent two copies of every tool. Run **Restart agent session** after adding it.

### How do I know the three.js MCP server is working?

Start your dev server and ask the agent to "use paprika3d to look at http://localhost:5173". It should call `open` and then `look`, and answer with what is drawn in the canvas, not only a screenshot. For the skills as well, add `npx skills add Keeno-Corp/paprika3d -a codex` (or `-a cursor`, `-a opencode`).

### Other MCP clients

Cursor (`.cursor/mcp.json`), Windsurf (`~/.codeium/windsurf/mcp_config.json`) and any other MCP client take this entry; VS Code's `.vscode/mcp.json` (what GitHub Copilot's agent mode reads) takes the same entry under `servers` instead of `mcpServers`:

```json
{
  "mcpServers": {
    "paprika": {
      "command": "npx",
      "args": ["-y", "paprika3d", "serve"]
    }
  }
}
```

The server also offers `paprika-make` as an MCP prompt (a slash command in clients that list prompts), which starts a build the way `/paprika3d:paprika-make` does in Claude Code, and the files that skill reads as MCP resources (`paprika3d://skills/...`), so a client needs no access to the server's files.

## Three.js MCP server: which tool does what

### Is there an MCP server for three.js?

Yes. `npx -y paprika3d serve` is a three.js MCP server for Claude Code, Codex, Cursor, Gemini CLI, VS Code and any other MCP client ([Install](#install)). It opens your page in headless Chrome and reads the scene inside the canvas (meshes, camera, lights, loaded files, frame time), so your agent works from what is actually drawn instead of one screenshot. It works on any three.js, React Three Fiber or WebGL page with no changes to the page.

### Which paprika3d MCP tool should my agent call?

| When your agent needs to | Call |
|---|---|
| Load the page and find known API migration issues for its three.js release | `open` |
| See what is on screen, what never appears and why, and which files failed to load | `look`, `observe` |
| Press keys, click, touch or scroll on exact frames and read the state after | `interact` |
| Keep a play as a check and rerun every check after each edit | `test` |
| Measure how a hit or pickup reads on screen | `feel` |
| Run JavaScript against `scene`, `camera` and `renderer`, or read a mesh's triangles and bounds | `eval` |
| Find why it stutters: frame time against a budget, and what costs it | `perf` |
| Compare the page with a picture it should match | `reference` |
| Check or shrink a .glb, .gltf or USD model | `model_audit` |
| Find a ready-made model, texture or sky, or build one in code | `asset_search`, `model_run`, `model_look` (preview) |
| Move the scene into Unity 6 | `unity_export` |

Every tool, with its arguments and when to reach for it: [what the plugin adds](https://paprika3d.com/docs/plugin?ref=readme).

For a React Three Fiber project, an `asset_search` GLB pick with `snippet: "r3f"` returns a JSX loader component.

In Chrome, `perf` can time when a game is ready for input separately from when it first draws. Pass its readiness expression as `ready`.

For deterministic playtesting, `interact` steps a seeded clock and replays input on exact frames. Use `sweep: [30, 60, 120]` for a pass/fail from a fresh reload at each rate. A `control` step chooses held keys from game state; `watch` summarizes state across frames.

`eval`'s `edit` mode lets your agent inspect a named mesh for opacity blending and texture color-space issues without opening an overlay. Preview camera, light and material tweaks (including emissive color and intensity, opacity and transparency), list the changes as three.js code or undo them without editing source files.

The [three.js game skill's version guide](skills/threejs-game/references/versions.md) helps match three.js, React and React Three Fiber to the project's installed versions and renderer.

Clients that request MCP progress get live updates during long tool calls. See [status-line setup](https://paprika3d.com/docs/install?ref=readme#status-line-and-live-progress) for Claude Code, Antigravity and Codex.

## Three.js agent skills for Claude Code, Codex and Cursor

### Which three.js skills does paprika3d add?

Each skill is a `SKILL.md` your agent can load when the task matches. In Claude Code, asking for a timed, unattended build can load `paprika-loop` without a slash command; it asks before starting paid builder and judge sessions. The `threejs-` skills, the fourteen art-style skills, the six procedural 3D asset-building skills, `extract-taste` and `photographing-software` work in any agent that reads skills; the `paprika-` ones are written for Claude Code (and Codex via `$paprika-make` and `$paprika-loop`).

| Skill | Use it to |
|---|---|
| `threejs-game` | Build any three.js, React Three Fiber or WebGL page and run, see, play, measure and speed it up as you go |
| `threejs-screenshot` | Ask Claude Code to capture a screenshot or frame of a 3D scene or canvas; the plugin routes the request to this skill to show what's on screen and what never appears |
| `threejs-play` | Playtest a game's controls: keys, mouse, touch and scroll on exact frames, the state read back |
| `threejs-test` | Keep a play as a check and rerun every check after each edit |
| `threejs-perf` | Find why a scene stutters: frame time, draw calls, triangles against a budget |
| `threejs-visual-regression` | Diff a scene before and after a change |
| `threejs-glb-audit` | Check and shrink .glb, .gltf and USD models |
| `threejs-to-unity`, `threejs-to-unreal` | Move a three.js scene into Unity 6 or Unreal Engine 5 |
| `2d-game` | Build a React + TypeScript + Phaser game, use the browser harness for screenshots and exact playtests, and package it with Capacitor for iOS and Android |
| [`playable-ads`](skills/playable-ads/SKILL.md) | Turn a brief and assets into an engine-agnostic HTML5 playable ad; package HTML or ZIP with network-specific CTAs and static upload checks |
| `paprika-loop-2d` | Run a timed builder/judge loop for a flat 2D game with `loop --2d` |
| `paprika-loop-swarm` | Run a timed, unattended multi-agent 3D swarm loop in isolated git worktrees with `paprika3d swarm` (uses tokens much faster than `paprika-loop`; macOS/Linux, Python 3.10+ stdlib only; System 1 models optional and off by default) |
| `paprika-make`, `paprika-loop`, `paprika-publish` | Make a game from one request, keep improving it for a set time, publish it |
| `papercraft` | A pop-up papercraft look for any subject: printed cards on hinges, soft coloured shadows, a tilt-shift lens ([xikhar/papercraft](https://github.com/xikhar/papercraft), MIT) |
| `pixel-diorama` | Detailed, rotatable three.js dioramas in classic pixel art (palette snap, dither, ink contour) or stroked toon / cel, with a toy-scale animated cast ([sloemo01/diorama](https://github.com/sloemo01/diorama), MIT) |
| `inkworks` | Interactive 3D "how it works" pages and hand-drawn or blueprint-style games drawn like an ink engineering sketch ([Moh4696/inkworks-skill](https://github.com/Moh4696/inkworks-skill), MIT) |
| `psx-lowpoly` | PS1/PSX retro low-poly: 240-line render, PS1 dither, vertex snapping, affine textures, fog, CRT, period-budget models ([lferreira457/threejs-psx-shader](https://github.com/lferreira457/threejs-psx-shader), [IAmTheParsifal/Low-Poly-Modeling-Skill](https://github.com/IAmTheParsifal/Low-Poly-Modeling-Skill), MIT) |
| `painterly` | A painted or watercolour look for three.js: a Kuwahara brush-stroke pass with paper, wet edges and granulation, and a template scene ([pmndrs/react-postprocessing](https://github.com/pmndrs/react-postprocessing), [cloveric/claude-drawing-skill](https://github.com/cloveric/claude-drawing-skill), MIT) |
| `ghibli-anime` | Hand-painted Ghibli / anime worlds: painted sky and cumulus, soft toon bands with warm shadows, puffy foliage, wind in grass, brushed scenery, cel characters with ink outlines on twos ([nicksonthc/ghibli-threejs](https://github.com/nicksonthc/ghibli-threejs), [Jasbenben/cel-toon-3d](https://github.com/Jasbenben/cel-toon-3d), [xymeow/three-anime-style](https://github.com/xymeow/three-anime-style), MIT) |
| `pixelcore` | Layered, deferred-lit 2D pixel-art games, scenes, seamless loops, characters and UI on a zero-dependency WebGL2 engine, procedural with no sprite sheets ([xikhar/pixelcore](https://github.com/xikhar/pixelcore), MIT) |
| `living-ascii` | Directional living ASCII art for three.js: bring still images to life as ~160k swaying strands with turning 5x7 stroke glyphs and seamless MP4 loops, or render any 3D three.js scene through its true-colour directional ASCII pass ([yusen-dev/living-ascii](https://github.com/yusen-dev/living-ascii), MIT) |
| `dither-1bit` | 1-bit *Obra Dinn* and retro ordered Bayer dithering post-pass for three.js with classic palettes (Obra Dinn, Mac 1-bit, Game Boy, Amber CRT, 4-colour) ([niccolofanton/dithering-shader](https://github.com/niccolofanton/dithering-shader), MIT) |
| `crosshatch-sketch` | Pen-and-ink cross-hatching, engraving and graphite sketch post-pass for three.js with Sobel contours, 4-level tonal hatching and sketchbook paper grain ([spite/sketch](https://github.com/spite/sketch), MIT) |
| `comic-halftone` | Comic-book / Spider-Verse halftone look for three.js: cel posterization, rotated CMYK / Ben-Day shadow dots, bold ink outlines, print misregistration and stepped 12 fps motion ([VelkinaStudio/inkwell](https://github.com/VelkinaStudio/inkwell), MIT) |
| `voxel-art` | MagicaVoxel-style 3D voxel art and mesh voxelizer for three.js with contact-culled geometry, baked 26-neighbor warm ambient occlusion, palette snapping and `.glb` export ([pinion05/voxelize-3d-model](https://github.com/pinion05/voxelize-3d-model), MIT) |
| `moebius-sable` | Moebius / *Sable* graphic-novel 3D look: hand-inked depth+normal Sobel outlines, flat sun-bleached desert cel bands, shadow-only hatching and horizon haze (MIT) |
| `claymation` | Stop-motion plasticine / clay look for three.js: procedural thumbprint normal maps, soft subsurface wrap lighting, stepped 12 fps sculpt-jitter and miniature tilt-shift (MIT) |
| `ez-tree` | Procedural 3D trees and foliage in three.js. [EZ-Tree](https://github.com/dgreenheck/ez-tree) (MIT) supplies five presets and `.glb` export; [ProcThreeTree](https://github.com/SamG-Coder/ProcThreeTree) by SamG-Coder and contributors (MIT) adds a wider species catalog, TreeGen Studio recipes and depth impostors. |
| `procedural-buildings` | Modular procedural multi-story 3D buildings in three.js with instanced facades, windows, balconies, awnings, AC units, storefronts, rooftop props and `.glb` export ([achrefelouafi/BuildingGeneratorThreeJS](https://github.com/achrefelouafi/BuildingGeneratorThreeJS), MIT) |
| `procedural-worlds` | Procedural 3D dungeon generator (Delaunay/MST room graphs + semantics + themes) and 2D/3D Wave Function Collapse village/tile world solver ([majidmanzarpour/threejs-procedural-dungeon](https://github.com/majidmanzarpour/threejs-procedural-dungeon), [Fennec-hub/three-wfc](https://github.com/Fennec-hub/three-wfc), [LingDong-/ndwfc](https://github.com/LingDong-/ndwfc), MIT) |
| `procedural-ik` | Zero-rig procedural articulated 3D creatures in three.js: analytic 2-bone/3-bone IK legs, wave/tripod gait controller, terrain raycast stepping and spring body suspension ([majidmanzarpour/threejs-procedural-spider](https://github.com/majidmanzarpour/threejs-procedural-spider), MIT) |
| `procedural-rocks` | Erosion-sculpted procedural rocks, basalt cliffs and `MarchingCubes` SDF stone arches/caves in three.js with strata/moss vertex colours and `.glb` export ([reed-soul/SeedRock](https://github.com/reed-soul/SeedRock), MIT) |
| `prop-craft` | Parametric hard-surface 3D prop building and kitbashing for three.js and `model_run` (lanterns, crates, bridges, barrels, furniture, signposts) with procedural PBR canvas maps and `.glb` export (MIT) |
| `extract-taste` | Turn a site, image, video or app into a live HTML canvas of its taste: palette, fonts, type scale, signature moment and key elements ([ibelick/skills](https://github.com/ibelick/skills), MIT) |
| `photographing-software` | Make photographic images of software on realistic 3D device screens with depth of field, room light and film finish ([ibelick/skills](https://github.com/ibelick/skills), MIT) |
| `game-telemetry` | Granular game telemetry and event hooks, measured onboarding funnel, PostHog + R2 mirror data pipeline (D1-D90 retention, CVR, ARPU/ARPPU), automated pipeline tests and live-feedback agent hillclimbing for three.js and React/TypeScript/Capacitor games (MIT) |
| `player-identity` | Persistent guest UUID and optional verified accounts for three.js and React/TypeScript/Capacitor games; PostHog links guest history to the first verified account per install (MIT) |
| `referral-attribution` | Consented referral and campaign links for three.js and Capacitor games, shared PostHog/R2 attribution, and server-only Meta web conversions (MIT) |

### How do I install a three.js skill in Claude Code, Codex or Cursor?

- **Claude Code:** the plugin ([Install](#install)) carries every skill and the MCP tools they use; they run as `/paprika3d:<skill>`.
- **Codex, Cursor, GitHub Copilot and other agents:** `npx skills add Keeno-Corp/paprika3d` adds them all; `--skill threejs-game` adds one and `-a codex`, `-a cursor` or `-a opencode` names the agent. Add the MCP server too (`npx -y paprika3d serve`), since the skills call its tools.

### Is a three.js skill enough on its own?

No. A skill is text: it tells the agent how to build and check a scene, but it cannot open the page. paprika3d's skills point to tools (`open`, `look`, `interact`, `perf`) that run the page in headless Chrome and report what is actually drawn. [three.js skills for Claude Code](https://paprika3d.com/docs/guides/threejs-skills-for-claude-code?ref=readme) walks through one on a real page.

### Can I use paprika3d with other three.js agent skills packs?

Yes. Skills load side by side, each when its description matches the task, so a graphics or reference pack (lighting, materials, shaders, post-processing) and paprika3d's skills work together: the pack shapes the code the agent writes, and paprika3d's skills and tools open the page and check what that code drew.

## How it works

`/paprika3d:paprika-make <request>` works in this order, with a few rounds of questions for the calls that are yours. The first three stages each write a file you can read and change; [how it works](https://paprika3d.com/docs/how-it-works?ref=readme) has each stage's files, questions and keys.

| Stage | What happens | Tools and files |
|---|---|---|
| **1. References** | Your pictures, or a subagent's picks from Wikimedia Commons and Openverse with each licence and source, numbered on one picture for you to keep or drop. If you say yes, a search of the web, YouTube included, for study references and free models; these stay in `refs/study/` and are never published | `refs/`, `reference` |
| **2. Look and characters** | A style sheet (`LOOK.md`: palette, light, materials, camera and the checks the build is held to) and character sheets (`CHARACTERS.md`), written from the tagged references. A free look board of your references and their colours every time; with your own fal, OpenAI or Gemini key, an image model's look board and front, side and back views of up to four characters | `sheet` (preview), `refs/sheets/` |
| **3. Design doc** | For a game, `DESIGN.md`: core loop, controls, progression, win and lose, levels, feel, audio and UI. The calls that change what the game is (tone, the progression, the win condition) are asked of you; the rest are logged as the builder's, with the options not taken, so you can change one. Your own design doc is read and added to, never overwritten. `BRIEF.md` lists what the build is checked against | `DESIGN.md`, `BRIEF.md` |
| **4. Build** | Where each key model comes from: the library, a free CC0 or CC BY model from the web, a model generated with your own fal, Meshy or Tripo key, or code. Then the whole page in one pass, opened, played, measured and fixed against the brief, with a critic listing what still looks wrong | `asset_search` (preview), `model_run` and `model_look` (preview), `model_audit`, `geo.js`, `fx.js`, and [the tools below](#how-the-game-gets-good) |
| **5. Loops** | `/paprika3d:paprika-loop <request> for <time>` keeps improving it unattended until the time is up: fresh `claude -p` sessions, a builder then a read-only judge each round, a commit per round. Change `paprika-loop/PROMPT.md` while it runs to change course. `publish` (preview, invite-only) puts the game on `https://<name>.paprika3d.app` when you ask; `playtest: true` also gives a link pinned to that build for 7 days, never listed, with a Feedback button players use with no account, and `feedback: true` reads their notes | `paprika-loop`, `publish` (preview) |

A one-line request takes about four rounds of questions and spends nothing on your keys unasked. `sheet` names which image and 3D model keys are set, never their values; set one with `/plugin configure paprika3d` or the provider's usual variable, such as `FAL_KEY`. The loop starts only when you type it; each round is two Claude Code sessions, and a third to compare builds when the score drops, billed as such, and it needs `claude` and `git` on PATH. To publish, build and inspect a project with paprika3d, ask your agent to request an invite with your email ([how invites work](https://paprika3d.com/waitlist?ref=readme)), and set `PAPRIKA3D_PUBLISH_INVITE` to your code; [what a publish uploads and records](https://paprika3d.com/docs/publish?ref=readme).

The full flow runs in Claude Code. In other agents the tools below work the same, and `npx skills add Keeno-Corp/paprika3d` adds the skills.

## How the game gets good

From the first draft on, every stage runs on these tools. Your agent opens its page in headless Chrome on a clock it controls, reads which objects are on screen and which never appear, plays inputs on exact frames and times each frame. They work on any three.js, React Three Fiber or WebGL page, `WebGPURenderer` included (drawn on WebGPU even on a Linux machine with no GPU): games, product viewers and configurators, scroll sites, simulations, shader and post-processing demos. Your page needs no changes.

| Part | What your agent does | Tools |
|---|---|---|
| **See it** | Sees what is on screen, what never appears and why (behind the camera, outside the view, too small), which files failed to load, and which lighting and surface faults show | `open`, `look`, `observe` |
| **Play it** | Presses keys, drives a virtual gamepad, clicks, touches and scrolls on exact frames of a paused, seeded clock, reads the state after each input, keeps a play as a check that reruns after every edit, measures how a hit or pickup shows on screen, and checks for geometry and texture count growth across a play | `interact`, `test`, `feel` |
| **Ask it** | Runs any JavaScript against `scene`, `camera` and `renderer`, and reads each mesh's triangles, bounds, closed edges, volume and genus | `eval` |
| **Speed it** | Times the frame against a desktop, mobile or site budget, finds what costs it, and tries runtime switches; kept resolution or LOD changes that alter the picture come with before and after images | `perf` |
| **Match a picture** | Reads a picture the page should match (a crop with a pixel grid, colours at points), and puts the page beside it with the differences by region | `reference` |
| **Find models** | Finds a ready-made model, PBR texture or HDRI sky in a hosted library (84,249 models, 3,747 textures, 1,434 skies), by words or by a crop of a picture; CC BY hits show the author and source page when available. `pick` downloads one into the project with the code that loads it, and a CC BY model's credit line into `CREDITS.md`. The skill and the tool descriptions have the agent search here before building any character, vehicle, building, prop or texture in code | `asset_search` (preview) |
| **Build models** | Builds a model in code, in a modelling scene kept between calls (three.js and Manifold: booleans, hull, extrude, revolve), shows it true to size from four sides, and saves a .glb the page loads | `model_run`, `model_look` (preview) |
| **Check models** | Checks .glb, .gltf and USD files for size, triangles, textures and compression, with a site or Shopify verdict; `shrink` rewrites a .glb or .gltf smaller | `model_audit` |
| **Hand off to an engine** | Moves the scene at its current frame into Unity 6 as a project (the GLB with glTFast, a scene built with the page's camera, fog and lights, the game state as C#, and a list of what does not carry over), or into Unreal Engine 5 as a GLB whose manifest lists what the import drops, with an editor Python script that imports it | `unity_export`, `fx.js` `handoff` and `unrealScript` |

`open` also puts helper files in the project: `geo.js` (procedural geometry), `fx.js` (sound, textures, particle bursts with curves/streams/presets and `trail()`, a lighting setup, Gerstner water with opt-in ripples and `disturb()`, wind-swayed grass and trees, one-call post-processing with outline, SMAA/FXAA, pixelate, toon and LUT for WebGL or WebGPU, `navmesh.js` walkable mesh baking and pathfinding with navcat, and an engine handoff), and the skill can add `@paprika3d/game-state`, which keeps game state in typed arrays and runs Rapier physics in a worker (trimesh, heightfield and convex hull colliders, character controller, and hinge, weld and ball joints). The skills tell agents to use `send_feedback` only when you ask to report a problem. Leave private details out. Posting a public issue requires separate permission. Every tool, with when to reach for it, the skills, the hooks and the files: [what the plugin adds](https://paprika3d.com/docs/plugin?ref=readme).

### What your agent sees

Every reply is short text with the numbers that fix the problem. Part of one `look` reply, on a test page with a start line laid flat on a road:

```text
Surfaces: "road" and "startDecal" share a face plane (y = 0.00) over 2.6 × 16 units: they flicker as the camera moves (z-fighting). Move one at least 0.00054 units off the plane (what the depth buffer can tell apart at 21 units from this camera), give the top one material.polygonOffset = true with polygonOffsetFactor -1, or remove the hidden face.
On screen (4):
road 44% [0, 307, 1279, 799] 500 × 18 units, along the view
grass 17% [0, 307, 1279, 587] 600 × 400 units
startDecal 0.46% [366, 427, 915, 440] 16 × 2.6 units, across the view
board4 0.075% [553, 286, 587, 307] 8 × 5 units
Never visible: none
```

## Results

[3JSBench](https://3jsbench.com) by General Context Labs checks the 3D objects a model builds from one-line requests. In our run of its checks, more objects pass with paprika3d:

| 3JSBench | Without paprika3d | With paprika3d | Difference (95% interval) | Runs |
|---|---|---|---|---|
| Sonnet 5.5: objects that pass every check | 66% | 86% | +20 points (+11 to +29) | 150 per arm (50 objects, 3 runs each) |
| Opus 5.5: objects that pass every check | 63% | 78% | +15 points (+4 to +26) | 150 per arm (50 objects, 3 runs each) |
| Sonnet 5.5: objects with no flickering (z-fighting) faces | 68% | 88% | +20 points (+11 to +29) | 150 per arm (50 objects, 3 runs each) |
| Opus 5.5: objects with no flickering (z-fighting) faces | 69% | 89% | +21 points (+11 to +31) | 150 per arm (50 objects, 3 runs each) |

**Imported models show up, at the right size.** Sonnet 5.5 building three.js pages that each load a glTF model. The paprika3d runs had a one-time reminder to open the page after the first edit; the plugin's after-edit hook now says once that a page the agent wrote has not been opened.

| Imported models | Without paprika3d | With paprika3d | Runs |
|---|---|---|---|
| Model loaded and shown at the right size | 1 of 11 runs | 9 of 11 runs | 11 per arm, a small sample |
| Draco-compressed model loaded | 0 of 3 runs | 3 of 3 runs | 3 per arm, a small sample |

On a mini golf page the agent loaded a toy car so small it never showed up, and the screenshot looked fine. `look` named it: `Never visible: ToyCar (0.0338 units, in view)`.

**Finding flickering faces in finished objects.** An agent was shown 133 finished objects, one run each, and asked for their defects. With Sonnet 5.5, paprika3d found 75% of the flickering faces and Playwright MCP with a written QA skill and a measuring script found 44%; paprika3d passed 80% of the clean objects and Playwright 66%. With Opus 5.5 the two were close: 40% and 35% of the flickering faces found.

**Heavy physics leaves the main thread free.** With game-state, a scene of about 2,000 crates spent 1.3 to 2.0 ms of each frame on the main thread instead of 7 to 11 ms, and passed 18 of 18 game checks either way. Opus 5.5, 2 runs per arm, a small sample; both arms had paprika3d, the difference is game-state.

## How it compares with Playwright MCP and Blender MCP

paprika3d is built for one job: an agent making a three.js game or 3D page, end to end.

| | paprika3d | Playwright MCP | Blender MCP |
|---|---|---|---|
| Sees the three.js scene graph (named objects, sizes, what never appears) | Yes | No | No |
| Paused, seeded clock: the same inputs give the same frames | Yes | Not built in | No |
| Input on an exact frame, with the game's state back | Yes | No | No |
| Frame time against a budget, and an optimizer | Yes | No | No |
| Lighting and z-fighting faults named | Yes | No | No |
| References, a style sheet, a design doc, a build and an unattended loop in one flow | Yes | No | No |

How it differs from three.js skills packs and the other three.js MCP servers, with where each is the better pick: [three.js skill comparison](https://paprika3d.com/docs/guides/threejs-skills-mcp-servers-compared?ref=readme).

## Making a game checkable

Any page works as it is. Add `window.__game` (`describe`, `observe`, `act` and `setState`) once the page has loaded, and your agent reads and sets the game's exact state: [the convention](https://paprika3d.com/docs/convention?ref=readme).

### Save a visual check

Add `expectVisual` to an `interact` play with `save` to test what the player sees on its last frame.

```json
{ "save": "badge-visible", "steps": [{ "wait": 1 }], "expectVisual": { "badge": { "visible": true, "minCoverage": 0.01 } } }
```

Here the mesh named `badge` must cover at least 1% of the canvas. The exact threshold passes. Omit `minCoverage` to require just one visible pixel. Each name must be unique. Coverage must be greater than zero and at most one.

- **Supported scenes.** Use Chrome and one full-canvas draw of the main scene through `WebGLRenderer`. Each target must be one opaque mesh with a built-in material. An overlay, split view, post-processing, instancing, skinning, LOD, transparency or a custom shader in view can invalidate the count. Firefox has no calibrated count. Missing evidence prevents saving and fails a replay.
- **Replay.** The page, viewport, pixel ratio, device, canvas size, camera kind, final frame and rendering backend must match. A different GPU model is fine. A masked backend or a switch between GPU and software rendering prevents verification.
- **Compatibility.** The first visual save upgrades the whole `game-tests.json` file to version 2. It stays at version 2. Readers in 0.4.2 and 0.4.7 reject that file and ignore visual fields in version 1. This reader rejects those fields in version 1 and keeps state-only projects on version 1. Agents can edit saved checks, so customer acceptance requires independent evidence.

## Where runs go

`paprika3d/runs/<time>/`: one folder per open. Each open deletes the pictures and clips (.png, .gif, .mp4) of all but the newest 10 run folders, keeping `run.json`, `last-test.json` and every other file; a folder written to in the last hour is left whole. Saved baselines live in `paprika3d/baselines/`. Add `paprika3d/` to the project's `.gitignore`.

`geo.js` and `fx.js` are written on the first open and replaced when the plugin's copy changes, never by an older version; leave them in place.

## What leaves your machine

### Daily usage in public builds from 0.6.0

Public 0.5.x builds send no daily tool summary. From 0.6.0, **basic summaries are on by default**. Before starting the MCP server you can run `npx -y paprika3d@0.6.0 usage disable` to turn off both new tiers. To also stop the existing pings and voluntary reports, set `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0` in the server environment. Either setting overrides your saved choice.

- **Basic** counts which tools ran (and daily per-tool call totals), returned normally, had errors (from 0.7.0, including fixed error categories and `open`/`look` retries) or took at least one or ten seconds once execution starts (excluding queue wait). It records whether three.js, declared React Three Fiber or WebGPU appeared, and whether a picture request returned an image or text alone. Each flag counts once per UTC day.
- **Diagnostics** requires your confirmation in a terminal. It adds fixed flags for tool discovery, selected features, inspecting the page you opened, saved checks and test outcomes, and performance warnings (in 0.6.0, error categories and retries were also under Diagnostics). Comparisons happen on your machine. Neither tier sends a conversation, project name, file, URL, argument value, code, screenshot, raw error or ordered list of calls.
- Starting with the first eligible tool reply (or tool discovery for diagnostics), the server sends best-effort updates in the background. Your account counts once per tool per UTC day. Each summary includes the date, a random token that changes daily, the release, broad MCP client family and whether it is your first measured tool day. That date can be later than installation. The service uses a separate daily keyed hash of your IP address to limit uploads. After midnight UTC, the next valid submission or authorized report request combines prior days into totals, removes those tokens and rate counters, and deletes totals older than 90 days. Cleanup waits while the service is idle.

Run `npx -y paprika3d@0.6.0 usage status` to check your setting, `npx -y paprika3d@0.6.0 usage preview` to see sample payloads and the flag order, `npx -y paprika3d@0.6.0 usage enable` to opt into diagnostics or `npx -y paprika3d@0.6.0 usage basic` to use just the basic tier. The choice applies across projects for this operating system account. Restart MCP clients after changing it. Disabling stops future summaries and cannot recall previously sent data.

### Other requests and pings

- **`look` and `interact`**, when the project has no matching three.js installed, have Chrome fetch that three.js version from `cdn.jsdelivr.net`.
- **`asset_search`** sends your agent's searches (the words, the crop of a picture it searches by, or the whole picture it passes as `styleRef`) and what it picks to the asset library at `assets.keeno.dev`.
- **`send_feedback`** sends report text as written when called. It includes a report ID, time, kind, random install and run IDs, plugin version, OS and Node version. It can include the previous tool's name, option names, fixed choices and error category. The install ID is kept in `~/.paprika3d/telemetry/id`. `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0` turns reports off.
- **Once per install and per update,** the MCP server sends the same install id, the plugin version, OS and Node version and your MCP client's name and version, so the team can count installs; nothing about your project. The same switches turn it off.
- **Once a day, on a day a paprika3d tool runs,** it sends the same install id, the plugin version, the date, a timestamp, a random per-run id, OS, Node major version and your MCP client's name and version (the server stores only the install id, day, timestamp, plugin version, channel, client, hashed IP and country), so the team can tell installs that are used from installs that are not; nothing about your project or the tools you ran. The same switches turn it off.
- **At most once a day, in the Claude Code plugin with auto-update off,** the MCP server asks `registry.npmjs.org` for paprika3d's newest version, so your agent can tell you once when a release is out (after 0.9.1). It sends nothing about you or your project, and the same switches turn it off.
- **`/paprika3d:paprika-make`'s reference search** sends words from your request to Wikimedia Commons and Openverse, and, after you say yes, to a web and YouTube search.
- **`sheet`,** with your own key, when an image or model is asked for: the prompt and the approved pictures it is made from, to the provider you chose (Scenario, fal, OpenAI or Gemini for pictures; Scenario, fal, Meshy or Tripo for models), billed to your key.
- **`publish`,** only when you ask: the built project, to host it.

## What stays stable

The tool names and their inputs, the skill names, the `paprika3d serve` command and the environment variables documented on [the install page](https://paprika3d.com/docs/install?ref=readme) are removed, renamed or changed in meaning only in a minor release before 1.0, and only with a note in [CHANGELOG.md](CHANGELOG.md), which lists each release. A patch release may add an optional tool input, named in the changelog, and never removes or changes an existing one. The previews may change in any minor release: `publish`, `sheet`, `model_run` and `model_look`, `asset_search`, and `open`'s `browser: "firefox"`.

Requirements and limits (Chrome's location, Firefox, running with no GPU, headless Chrome): [the install page](https://paprika3d.com/docs/install?ref=readme).

## Guides

Task-by-task guides, each run in the harness before it was published: [Three.js MCP server](https://paprika3d.com/docs/guides/threejs-mcp-server?ref=readme), [React Three Fiber MCP server](https://paprika3d.com/docs/guides/react-three-fiber-mcp-server?ref=readme), [Screenshot a three.js scene from an agent](https://paprika3d.com/docs/guides/screenshot-threejs-scene-headless?ref=readme), [Test a three.js game in Claude Code](https://paprika3d.com/docs/guides/test-threejs-game-claude-code?ref=readme), [A Playwright alternative for three.js and WebGL](https://paprika3d.com/docs/guides/playwright-alternative-threejs-webgl?ref=readme), [Visual regression test a three.js scene](https://paprika3d.com/docs/guides/visual-regression-test-threejs?ref=readme), [Measure three.js draw calls and FPS](https://paprika3d.com/docs/guides/threejs-fps-draw-calls?ref=readme), [MCP server for 3D modeling with three.js](https://paprika3d.com/docs/guides/mcp-server-3d-modeling-threejs?ref=readme). The browser your agent already has, on a three.js page: [Can Claude Code see the browser?](https://paprika3d.com/docs/guides/claude-code-see-the-browser?ref=readme), [Claude Code Playwright MCP](https://paprika3d.com/docs/guides/claude-code-playwright-mcp?ref=readme), [Chrome DevTools MCP vs Playwright MCP](https://paprika3d.com/docs/guides/chrome-devtools-mcp-vs-playwright-mcp?ref=readme), [Can Cursor see the browser?](https://paprika3d.com/docs/guides/cursor-see-the-browser?ref=readme), [Codex and the browser](https://paprika3d.com/docs/guides/codex-use-the-browser?ref=readme), [Cline's browser tool](https://paprika3d.com/docs/guides/cline-browser-tool?ref=readme), [Gemini CLI browser tools](https://paprika3d.com/docs/guides/gemini-cli-browser?ref=readme), [Windsurf browser preview](https://paprika3d.com/docs/guides/windsurf-browser-preview?ref=readme), [three.js skills for Claude Code](https://paprika3d.com/docs/guides/threejs-skills-for-claude-code?ref=readme), [Claude Code plugins for game development](https://paprika3d.com/docs/guides/claude-code-plugins-for-game-development?ref=readme). All of them: [the guides](https://paprika3d.com/docs/guides?ref=readme).

## Source, contributions and license

Each release ships the readable TypeScript it was built from, in `source/`. Contributions are welcome as a patch in an issue or a pull request, each commit signed off for the Developer Certificate of Origin (`git commit -s`); see `CONTRIBUTING.md`. Issues: https://github.com/Keeno-Corp/paprika3d/issues.

paprika3d is made by [Keeno Corp.](https://keeno.dev) Apache License 2.0 (`LICENSE`). The packages each build bundles keep their own licences, listed in `THIRD_PARTY_NOTICES.md`.

## Opt-in gameplay checks

Solo and swarm 3D reviews use the same rubric: play with real controls, compare matched runs and distinguish unverified behavior from failures.

From a static game's project root, try `paprika3d reproduce --check ID` with a saved check. The command returns a private case ID after confirming the same failure three times. Use `paprika3d diagnose --case ID --base REF --control CHECK` to compare Git revisions, or `paprika3d perf-play --scenario ID --base REF` for matched gameplay timing. Use synthetic setup and trusted project files only. Cases expire after 30 days. Remove one with `reproduce --purge ID`.

The developer can opt into saved design choices with `paprika3d memory add --topic camera --preference "High fixed view"`. Set PAPRIKA3D_DESIGN_MEMORY=1 to let the configured builder provider read selected preferences. Use `memory list` and `memory forget --id ID` to inspect or remove them. Solo and swarm runs accept `--plateau-recovery` and `--blind-ab` for additional review within the run budget.
