---
title: Three.js Claude Code plugin: paprika3d's MCP tools, skills, hooks
description: paprika3d is a Claude Code plugin and MCP server for making three.js games. Everything it adds to a three.js project: the 17 tools and when to reach for each, the skills, the Claude Code hooks, the files it writes, where runs go and the hosted asset library.
meta: "paprika3d, the three.js Claude Code plugin: install in two commands and Claude Code runs, sees and playtests your game. Its 17 MCP tools, skills, hooks."
---
# Three.js Claude Code plugin: paprika3d's MCP tools, skills, hooks

Is there a Claude Code plugin for making games with three.js? paprika3d is one: a Claude Code plugin and MCP server that lets Claude Code (and Cursor, Codex or any MCP client) run your three.js game in headless Chrome, see it, playtest it and check what it built. Install it with `/plugin marketplace add Keeno-Corp/paprika3d` then `/plugin install paprika3d@paprika3d` ([Install](/install) has every client). The stable build lists 17 tools, 42 skills (nine `threejs-*`, five `paprika-*`, `2d-game`, `playable-ads`, fourteen art-style skills, six procedural 3D asset-building skills, `extract-taste`, `photographing-software`, and four live-ops skills: `game-telemetry`, `monetization-surfaces`, `player-identity` and `referral-attribution`), three Claude Code hooks, and a few files in your project. This page lists them all; the [tools page](/tools) has each tool's full description, as the server registers it, and [How it works](/how-it-works) shows how `paprika-make` and `paprika-loop` use them.

## The 17 tools, by stage

In Claude Code a tool's full name is `mcp__plugin_paprika3d_paprika__<tool>`; from a project's `.mcp.json` it is `mcp__paprika__<tool>`. They are grouped here in the order of the flow [How it works](/how-it-works) describes; every MCP client gets all 17.

### References and design spec

Used by `paprika-make` for the references and the sheets; `reference` also checks a page against a picture.

| Tool | Reach for it when | What it does |
|---|---|---|
| `reference` | The page should match a picture | Reads the picture with no page open (a crop with a pixel grid, colours at points); `compare` puts the page beside it, with the differences by region |
| `sheet` | You need a board, concept/reference art, texture or 3D model | `check: true` lists configured providers and project jobs, never key values. With no provider, compose a free sheet. With your API key, `kind: "board"` makes a look board; `"turnaround"`, `"concept"`, `"texture"` and `"model"` (image-to-GLB) start background jobs. Scenario, fal, Gemini (Nano Banana 3) and OpenAI (GPT Image 2) can generate from text or use approved reference images. `remember: "yes"` keeps a yes to picture sheets across projects; `"ask"` forgets it (preview) |

### Build

Models for the page: found, built in code, seen and checked.

| Tool | Reach for it when | What it does |
|---|---|---|
| `asset_search` | The page needs a ready-made model, PBR texture or HDRI sky | Finds one by words or by a crop of a picture, with a contact sheet; `save` writes that sheet to a file under the project (`refs/assets/fox.jpg`), as the picking round does. `pick` downloads one into the project with its loading code and its credit line. Model searches are logged to `paprika3d/sourcing.json` (preview) |
| `model_run` | A model is faster to build in code than to find | Builds it in a modelling scene kept between calls (three.js and Manifold: booleans, hull, extrude, revolve), takes `file` for a script to run, keeps a modelling page per project and loaded animation clips, and saves a .glb the page loads; `load` also reads .obj and .fbx, so a web download becomes a GLB. `searched` logs why a thing is built in code ("by design: terrain") to `paprika3d/sourcing.json`, which the critic and a loop's judge read. The first run that adds geometry in a project with no model search on record says so in one line (preview) |
| `model_look` | You need to see that model true to size | Shows the modelling scene from the front, right, top and three-quarter against a grid, with each object's size, triangles, closed or open edges, volume and genus (preview) |
| `model_audit` | The page loads .glb, .gltf or USD files | Checks each file's size, triangles, textures and compression, with a site or Shopify verdict; `shrink` rewrites a .glb or .gltf smaller |

### See

| Tool | Reach for it when | What it does |
|---|---|---|
| `open` | A three.js, R3F or WebGL page has been written or changed | Runs the page (a file or folder, an http URL or a dev-server command) in headless Chrome on a paused, seeded clock, and reports the files that loaded and failed, dev-server errors, an unsized canvas and old or removed three.js APIs. Holds 4–12 pages at once by default, depending on memory (`PAPRIKA3D_MAX_GAMES` overrides it); `browser: "firefox"` uses the installed Firefox (preview) |
| `look` | You need to see what a viewer sees | Shows a screenshot and names every object on screen and every one never seen, with its size and where it is, plus the lighting, z-fighting, canvas and HTML-overlay faults. Modes: `target`, `cameras`, `sheet`, `viewports`, `scroll`, `zoom`, `sample`, `at`, `opening`, `save`, `compare`; `file` copies the picture to a `.png` path in the project |
| `observe` | You need the state without acting | Reads the state as JSON (`window.__game.observe()`, or the named three.js objects), with renderer counts, new console errors and what changed |
| `eval` | You need a number the other tools do not give, or to try a change before writing it | Runs any JavaScript in the page with `scene`, `camera`, `renderer`, `find` and `stats` in scope; `import()` gets the page's own modules (`import('three')` the page's three); `save` writes text or JSON to a `.json`, `.txt`, `.md` or `.csv` path |

### Play and test

| Tool | Reach for it when | What it does |
|---|---|---|
| `interact` | You need to play an interaction the request names | Plays keys, mouse, touch, wheel, scroll, resize and clock steps on exact frames, and reports what changed in the state. `{ state }` and `until` steps; `trace` and `expect` options beside `steps`; `save` keeps the play as a check; `record: true` makes a real-time GIF, and `record: "review"` shows 10 labelled moments a game second |
| `feel` | You need to know whether a hit, pickup or win lands on screen | Measures camera shake, scale pops, eased moves versus teleports, flashes, particles, spawns, HUD ticks and sounds after the steps |
| `test` | After an edit that could break an earlier feature | Reruns every saved check from a fresh reload, reporting each check as it finishes; `only` runs the named checks |

### Measure

| Tool | Reach for it when | What it does |
|---|---|---|
| `perf` | A reply says the frame is over budget, or the user asks about speed | Times the frame: frame time, draw calls, triangles and asset size against a budget; `variants` in one call, `costs` by named group, `throttle`, `network`. With `optimize: true` it speeds the page up instead: tries the runtime's switches (resolution, defaults, instancing, LOD, dispose) one at a time, keeps in `game-runtime.json` only the ones that help (`resolution` and `lod` may change the picture, and a kept one that did comes with before and after pictures), and ends with the final `test` when the project has saved checks |

### Hand off

| Tool | Reach for it when | What it does |
|---|---|---|
| `unity_export` | The scene or game moves to Unity (from 0.4.3) | Writes the open page's scene at its current frame as a Unity 6 project: the GLB with glTFast, an editor script that builds the scene with the page's camera, fog and lights, `GameState.cs` from `__game.observe()`, and `PORTING.md` with what does not carry over |

For Unreal Engine 5, `fx.js`'s `handoff` and `unrealScript`, run through `eval`, write the GLB and the editor script that imports it ([the guide](/guides/threejs-to-unreal)).

### Share

| Tool | Reach for it when | What it does |
|---|---|---|
| `publish` | Only when the user asks for a public link | Puts the built page on `https://<name>.paprika3d.app` (preview, invite-only); from 0.4.3, `playtest: true` also gives a link pinned to that build for 7 days with a Feedback button players use with no account, and `feedback: true` reads their notes |
| `send_feedback` | Only when you ask your agent to report a paprika3d problem | Sends your report and details of the previous call to the team. Leave private details out. A refusal ends the attempt. A public issue needs separate permission. |

## Godot, Unity and Unreal

`open` with `engine` (`godot`, `unity` or `unreal`) and the project folder plays that project in its own engine through a
small bridge paprika3d adds to it, paused at frame 0 on a fixed 60 Hz clock. `observe`, `interact`, `look`, `eval`,
`perf` and `test` then work on it as on a page; the game contract is the same `describe`, `observe`, `act`
and `set_state`. Godot 4.5+ is tested end to end; the Unity and Unreal bridges are new and not yet run in their engines.

## The skills

| Skill | What it does |
|---|---|
| `threejs-game` | Loads by itself for any three.js page: build the first version whole and as impressive as it can be, then what each tool shows; the `window.__game` convention, and references for lighting, geometry, effects, performance and model files |
| `/paprika3d:paprika-make <request>` | Asks a few questions in batches as needed (what it is, a web search for study references, picture sheets, the kind of models), gathers the pictures to work from (when you have none, a subagent finds some and you confirm them), writes a style sheet (`LOOK.md`), character sheets (`CHARACTERS.md`) and for a game a design doc (`DESIGN.md`, yours read and added to, never overwritten), asks where each key asset comes from (the library, a free model on the web, generated with your key, or code), writes a short brief to `BRIEF.md`, and builds the page in this session. Study references stay in `refs/study/` and are never published |
| `/paprika3d:paprika-loop <request> for <time>` | Builds from the same brief, unattended until the time is up: fresh `claude -p` sessions, a builder then a read-only judge each round, a commit per round and the best tagged `paprika-loop/best` (`paprika-loop/<folder>/best` for a game in a folder of a larger repo). You can also ask in plain language; Claude confirms before starting the paid sessions. Edit `paprika-loop/PROMPT.md` while it runs to change the request. Each round is two Claude Code sessions, and a third to compare builds when the score drops, billed as such; needs `claude` and `git` on PATH |
| `paprika-loop-2d` | Runs a timed, unattended builder/judge loop for a 2D canvas game (React, TypeScript, Phaser or PixiJS), with desktop and phone playtesting and Capacitor packaging |
| `paprika-loop-swarm` | Runs a timed, unattended multi-agent swarm loop across parallel git worktrees with headless Chrome merge gating and polish waves, keeping `paprika-swarm/best` |
| `paprika-publish` | Tells the agent when to publish and what to tell you |
| `2d-game` | Builds, playtests and profiles flat 2D canvas games (React + TypeScript + Phaser or PixiJS) with deterministic play, screenshots and Capacitor packaging |
| `playable-ads` | Builds and packages offline single-file HTML5 playable ads with MRAID or store CTAs for AppLovin, Unity Ads, ironSource, Google/AdMob, Meta, TikTok and Mintegral |
| `threejs-screenshot`, `threejs-visual-regression`, `threejs-play`, `threejs-test`, `threejs-perf`, `threejs-glb-audit`, `threejs-to-unity`, `threejs-to-unreal` | One task each: which tool sees the scene (`open`, `look`), plays it (`interact`), keeps and reruns checks (`interact` `save`, `test`), times the frame (`perf`) or checks model files (`model_audit`), with `threejs-game` for the method. In Claude Code, requests to capture a screenshot or frame route to `threejs-screenshot` |
| `papercraft`, `pixel-diorama`, `inkworks`, `psx-lowpoly`, `painterly`, `ghibli-anime`, `pixelcore`, `living-ascii`, `dither-1bit`, `crosshatch-sketch`, `comic-halftone`, `voxel-art`, `moebius-sable`, `claymation` | Fourteen MIT-licensed [art-style skills](/guides/threejs-art-style-skills), each adapted with `window.__game` bridges and `paprika-make` look hooks: pop-up papercraft, 3D pixel/toon dioramas, ink engineering sketches, PS1 retro low-poly, Kuwahara watercolour/painterly, hand-painted Ghibli/anime worlds, layered deferred-lit 2D pixel art, [directional living ASCII](/guides/threejs-ascii-effect), [1-bit Bayer dithering](/guides/threejs-1-bit-dither), pen cross-hatching, comic/Spider-Verse halftone, [MagicaVoxel-style voxel art](/guides/voxel-art-threejs), Moebius/Sable desert cel shading and stop-motion claymation |
| `ez-tree`, `procedural-buildings`, `procedural-worlds`, `procedural-ik`, `procedural-rocks`, `prop-craft` | Six MIT-licensed procedural 3D asset-building skills with `.glb` export and `window.__game` bridges: [multi-species trees and foliage](/guides/procedural-trees-threejs), [modular multi-story buildings and parametric hard-surface props](/guides/procedural-buildings-threejs), [Delaunay/MST dungeons and WFC tile villages](/guides/procedural-dungeon-wfc-threejs), [zero-rig analytic IK creatures](/guides/procedural-ik-creatures-threejs), and [erosion rocks and MarchingCubes SDF arches](/guides/procedural-rocks-threejs) |
| `extract-taste`, `photographing-software` | Two MIT-licensed skills from `ibelick/skills`: measure the look of a site or picture, and render software on a realistic device in a 3D room |
| `game-telemetry` | MIT-licensed game telemetry and onboarding funnel kit for three.js and React/TypeScript/Capacitor games: typed event hooks, PostHog `/batch/` + optional R2 mirror pipeline, D1-D90 retention/CVR/ARPU SQL, automated pipeline tests and statistically gated live-feedback agent hillclimbing |
| `monetization-surfaces` | Instruments paywalls, surfaced offers, reengagement modals and push notifications with live PostHog experiments against CVR, revenue or retention |
| `player-identity` | Persistent guest IDs, optional verified accounts and shared PostHog, telemetry and monetization identity for three.js and React/TypeScript/Capacitor games |
| `referral-attribution` | Referral and campaign link capture for three.js and Capacitor games, joined on the shared telemetry install ID; server-only Meta web conversions and native attribution setup |

The slash-command syntax shown here is for Claude Code. Codex also ships the skills and skill-routing, after-edit and stop hooks; Antigravity ships the same three hooks. Other agents can use the method from `AGENTS.md` and `skills/threejs-game/SKILL.md`.

## The hooks (Claude Code)

| Hook | What it does for you |
|---|---|
| On prompt submit | Routes matching prompts to the relevant paprika3d skills before the agent starts coding |
| After each batch of edits | Reruns the checks saved with `interact`'s `save` and rechecks the page's `Lighting:` and `Surfaces:` lines on the reloaded page; it speaks only when one starts or stops failing. Once per session it says a three.js page the agent wrote has not been opened |
| On the first stop | States once the edits never played or looked at and the faults still open |

## The files it puts in your project

| File | Written by | What it is |
|---|---|---|
| `geo.js` | `open` | Procedural geometry with Manifold built in: booleans, hull, extrude, revolve, seeded scatter |
| `fx.js`, `fx.d.ts`, `navmesh.js` | `open` | Sound effects made in code, canvas textures, particle bursts with colour/size/opacity curves, sprite looks, streams, presets and `trail()` (sized on WebGPU), a first-load stage (tone mapping, environment, shadowed light, resize), metre-scale texture coordinates, placement rules, a reference picture's camera, Gerstner water with opt-in ripples and `disturb()` that things float on, wind-swayed grass, leaf and conifer-needle cards (WebGPU or WebGL), `post` (bloom, depth of field, ambient occlusion, motion blur, grading, vignette, outline, SMAA/FXAA, pixelate, toon and LUT on WebGL or WebGPU), `fx.d.ts` TypeScript definitions, `navmesh.js` walkable mesh baking and pathfinding with navcat, and `handoff` / `unrealScript` for Unreal Engine 5 |
| `game-state.js`, `physics-worker.js` | the agent, as the skill says | Game state in typed arrays with a generated `window.__game`, rewind, and Rapier physics in a worker (trimesh, heightfield and convex hull colliders, character controller, and hinge, weld and ball joints) |
| `paprika-mp.js`, `paprika-mp.d.ts` | the agent, as the skill says | Multiplayer client SDK and TypeScript definitions for games published on `paprika3d.app` (copied from the folder `open` names): private friend rooms, public lobbies, quickmatch, ranked Elo, dual WebRTC DataChannels with WebSocket relay failover and host migration |
| `three-runtime.js` | `perf` with `optimize: true` | The switches it keeps, read from `game-runtime.json` |

`geo.js`, `fx.js`, `fx.d.ts` and `navmesh.js` are written on the first open and replaced only when the plugin's copy changes (never by an older version); leave them in place.

## Where runs go

`paprika3d/runs/<time>/`: one folder per open. Each open deletes the pictures and clips (.png, .gif, .mp4) of all but the newest 10 run folders, keeping `run.json`, `last-test.json` and every other file; a folder written to in the last hour is left whole. Saved baselines live in `paprika3d/baselines/`. Add `paprika3d/` to the project's `.gitignore`.

## The asset library

`asset_search` reaches a hosted library at `assets.keeno.dev`, with over 89,000 assets:

| Kind | Count | Licence | Source |
|---|---|---|---|
| Models | 84,249 | CC BY 4.0 or CC0 | Objaverse (web-ready), Hugging Face packs, SimReady, Kenney, the Smithsonian, KayKit, Poly Haven, Gobkit; 574 AI-generated, from Scenario's 3D Collection |
| PBR textures | 3,747 | CC0 | |
| HDRI skies | 1,434 | CC0 | |

- `pick` puts the file in `assets/` (`public/assets/` with Vite) and replies with the code that loads it, a model at its real-world size.
- A CC BY model's credit line goes into `CREDITS.md`, as the licence requires.
- The `threejs-game` skill and the tool descriptions have the agent search here before it builds a character, vehicle, building, prop, texture or sky in code, as `paprika-make`'s picking round does; code builds what no search finds.
