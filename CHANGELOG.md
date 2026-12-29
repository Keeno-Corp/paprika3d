# Changelog

## 0.9.2 (2026-12-29)

- The Claude Code plugin tells you once per release how to update when a newer paprika3d is out. With auto-update off, the MCP server checks `registry.npmjs.org` for the latest paprika3d version at most once a day, without an API key or any data about you or your project. Set `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0` to turn off the check.
- Solo and swarm 3D reviews use the same judge rubric: play with the real controls, compare like for like, and distinguish missing evidence from a failed check. Broad swarm reviews can split the brief across isolated judges reviewing the same revision.
- Reproduce a saved play's failure and compare the failing play across Git revisions, or measure frame times during active input instead of idle frames. Paprika loops can use that evidence in reviews.
- Opt into plateau recovery or blind A/B to test alternatives when a loop stalls. Swarm recovery retests an isolated worker rollback before discarding a mixed result.
- `asset_search` can rank models by visual style. Pass `styleRef` with the id of a model you already found, or with a picture in your project such as `refs/01.jpg`, and `styleWeight` to set how much style counts against the words of the query. A model id sends no file. A picture is uploaded to assets.keeno.dev for that search, only when you pass one, and is not kept.
- When a loop's score drops, it compares the two builds on the same inputs and rolls back only for a failure it can reproduce. A completed blind tie keeps the newer build. An interrupted loop keeps its unfinished build and finishes a pending review before making new edits. When the game is a folder of a larger repo, `paprika-loop` commits only that folder and tags `paprika-loop/<folder>/best`.
- On a game that already has saved checks, `paprika-loop-swarm` runs them before the parallel work starts and can spend one wave on a repeatable failure. Its report lists each wave's contributions and separates a saved commit, a verified merge and the version selected for play. A swarm agent that is still working is no longer treated as stalled, and a silent one gets 240 s before it is.
- In a project that uses three.js for only one part, the Claude Code skill reminder appears when your prompt names something of a scene or a game, not on every request to build or fix.
- The TextGeometry guide now has copy-paste code to center, align and update 3D text. Guides for building games with Cursor, open-world and two-player games, and fixing dark glTF models now include install instructions. Guides for z-fighting, selective bloom, CSG subtraction, camera shake, GLSL debugging, `setState` in `useFrame`, enemy following, strategy games, a Minecraft clone and GitHub Copilot now have copy-paste code.

## 0.9.1 (2026-12-27)

- `interact` with `record: "review"` shows up to 4.8 s of play as labelled pictures, 10 for each game second, so your agent can spot a flash, a limb that snaps or a body through the floor. In a test on one scene, agents found 12 of 12 such faults this way and none of 12 in the four pictures `record: true` shows.
- `open` answers at once when a server returns an error page or the page has no script, instead of waiting 10 to 40 s for a game that cannot start.
- When another Vite server that shares the same `node_modules` replaces its dependency cache (504 Outdated Optimize Dep), `open` with a `command` starts the dev server again once and names the lasting fix, a `cacheDir` of its own.
- Basic usage summaries say why an `open` failed: page missing, code error, file missing, dev server failed, no scene, or a busy host. They still leave out arguments, project names and screenshots. Run `paprika3d usage disable` to turn summaries off, or set `DO_NOT_TRACK=1` before launch.
- Faster `npx` installs and MCP startup: bundled skills now ship in one archive instead of hundreds of files, the embedded Rapier physics worker is compressed, Node compile caching is enabled, and `paprika3d serve` answers MCP tool, prompt and skill discovery before loading browser or tool runtimes.
- Standalone MCP clients now receive `initialize` instructions covering the `open`, `look`, `interact` and `test` loop and the `paprika-make` prompt. `open` points to `model_audit` when a loaded `.glb` or `.gltf` model exceeds the 4 MB site budget, and missing-page or missing-file errors explain how to call `open`.
- On Windows, headless Chrome 136 and newer launches cleanly when `USERPROFILE` is overridden in a sandboxed shell, and concurrent `state.json` updates retry transient `EPERM` lock contention.
- Headless Chrome now launches with `--disable-audio-output` so exited browsers on macOS do not leave audio streams open in `coreaudiod`.
- `paprika-loop-swarm` gives a worker's rejected change one more try on the updated game, and after each wave repairs listeners for events that no code sends.
- Full swarm reviews use the same criteria as `paprika-loop`. Quick checks between them can suggest fixes, but no longer change the score or roll work back. Reviews by a Codex Astra model get up to 15 minutes, and a Codex review that is cut off is asked once more for its verdict.

## 0.9.0 (2026-12-25)

- Run a browser play from a fresh page reload at each simulated FPS and see which rates pass. A state-driven controller can choose held keys each frame, and `watch` summarizes how selected state paths change.
- Inspect a mesh's material and texture color spaces with `eval`, without an overlay. Preview emission, opacity and transparency in the edit journal, list changes as three.js code, or undo them without touching source files.
- The three.js game skill explains how to match three.js, React and React Three Fiber versions and pick the right initialization for WebGL or WebGPU.
- Follow long tool calls with MCP progress notifications in clients that request them. The `paprika3d statusline` command also provides live updates in Claude Code, Antigravity and Codex.
- Run a swarm on an existing game without reinitializing the project. Each run has its own folder and status record with wave pictures and results, and you can request a stop from outside the run.
- Basic usage summaries now include daily per-tool call totals. They do not include arguments, project names or screenshots. Run `paprika3d usage disable` to turn off summaries, or set `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0` before launch to also turn off install and activity pings.
- **Removed 11 general UI skills:** `baseline-ui`, `component-canvas`, `create-canvas`, `create-design-md`, `filming-software`, `fixing-accessibility`, `fixing-metadata`, `fixing-motion-performance`, `improve-ui`, `session-reels` and `ui-skills-root`. They are still available from [ibelick/skills](https://github.com/ibelick/skills). `device-frames` is now a reference inside `photographing-software`, and the three.js game skill has short guidance for HUDs, menus and text over the canvas. The plugin now has 42 skills.
- `model_audit` rejects GLB files three.js cannot load, and offers a smaller version only when it would help.
- `look` leaves pixels covered by page elements out of its surface readings, and reports three.js warnings that arrive after the page opened. A missing three.js file now gets a hint naming the actual cause.
- `interact` hover on a group's name goes to the group's largest part on screen.
- Pages opened from a remote URL stay open when you edit local files, and slow software-rendered frames are waited for.
- `paprika-loop` judges reach the places a brief names by playing to them, not by setting game state.
- On macOS and Linux, a Godot, Unity or Unreal engine opened with `open` now closes when the process that opened it is killed.

## 0.8.0 (2026-12-17)

- **Multiplayer SDK (`paprika-mp.js`):** Added a zero-dependency browser multiplayer SDK with WebRTC dual-channel transport, automatic WebSocket failover, rooms and lobbies, host migration, ranked quickmatch with Elo leaderboards, and hardened same-origin multiplayer endpoints for published `paprika3d.app` games.
- **Browser-free `headless()` runner:** Added `headless()` to `game-state.js` with worker-safe Rapier physics so game rules, timing, and physics invariants can be checked deterministically in Bun or Node without launching a browser.
- **Fault-only page-QA in `look`:** `look` and `look { viewports }` now surface horizontal overflow, broken `<img>`/`<video>` media, and failed webfonts across three.js, raw WebGL, zero-size canvas, and `noScreenDraw` pages, while adding zero output on clean pages.
- **3D product-hero reference, 14-style contact sheet, and binary MCP skill images:** Added `skills/threejs-game/references/site-hero.md` (MIT-attributed 3D product-hero framing, scroll passthrough, reduced-motion, and fluted-glass backdrop recipes), a 14-style visual contact sheet (`skills/threejs-game/media/styles-sheet.jpg`), and binary base64 `image/*` support for MCP `resources/read` skill resources.
- **Cleaner `paprika-make`, `paprika-loop`, and `paprika-loop-swarm` flow:** New `paprika-loop` and `paprika-loop-swarm` projects now preface with `paprika-make`'s brief phase while existing projects skip re-initialization when iterating; `paprika-make` replaced per-file code watermarks with a single first-delivery chat credit line and capped non-blocking critic items to two concrete fixes.

## 0.7.0 (2026-12-16)

- **Windows and Codex reliability:** `open` now retries transient headless Chrome `net::ERR_ABORTED` navigation aborts on Windows and falls back to SwiftShader software WebGL on Windows machines without usable hardware WebGL (set `PAPRIKA3D_GPU=1` to require hardware GPU). Fixed atomic `state.json` lock/rename races on Windows (`EPERM`/`EACCES`/`EBUSY`), Windows path normalization in hooks and `open`, telemetry file creation flags on Windows, and Codex CLI/plugin hook execution.
- **Basic daily usage includes fixed error categories and retries:** Public MCP builds now record fixed error categories (`refused`, `noPage`, `timeout`, `browser`, `cancelled`, `otherError`) and `open`/`look` retry/recovery flags in the default Basic tier so release regressions are visible without opt-in diagnostics. No raw error text, arguments, screenshots, or project names are sent. Set `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0` in the server environment, or run `paprika3d usage disable`, to opt out.
- **Engine bridges (`open { engine }`):** `open` now supports launching and inspecting Godot, Unity, and Unreal projects through native engine bridges in addition to browser/three.js pages.
- **New skills and swarm loop:** Added `2d-game`, `paprika-loop-2d`, `paprika-loop-swarm` (multi-worker parallel iteration loop), `game-telemetry`, `monetization-surfaces`, `player-identity`, `referral-attribution`, and `playable-ads`.
- **Enterprise strict flag:** Added `PAPRIKA3D_ENTERPRISE_STRICT=1` to enforce full enterprise lockdown separately from plain enterprise builds that share anonymous counts unless opted out via `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0`.

## 0.6.0 (2026-12-15)

- Public MCP builds share basic daily counts of tool use, replies, latency bands, page technology and picture delivery by default. No extra install step is required. To opt out before first use, set `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0` in the server environment. Run `paprika3d usage disable` to stop just the summaries and optional diagnostics. Only `paprika3d usage enable` with your confirmation turns on diagnostics. See `paprika3d usage preview` and the README for the exact scope, retention and controls.

## 0.5.2 (2026-12-14)

- `send_feedback` descriptions and opt-out refusals stay strictly voluntary across both plugin and standalone MCP installs, without suggesting automatic GitHub issue creation.
- `look` camera and multi-camera views now preserve per-pass clear color, `overrideMaterial`, and full-screen quad materials so `fx` `post()` ambient occlusion renders lit views instead of black frames. WebGPU `look` isolates cut-pass objects on a dedicated layer so sprites parented under drawn meshes and bursts stay visible, while gating ID passes on screen draws and shader links.
- Improved server, browser, and timing reliability: resource-scoped queues and publish/model locks, cooperative stall aborts with early software-renderer detection, Vite timer and reload isolation, pipeline-windowed `perf` timing, cross-platform hook IPC fixes, phone input and Codex launch fixes, and stricter `asset_search` format filtering.

## 0.5.1 (2026-12-14)

- You can keep building without feedback prompts after a tool error or at the end of a session. The bundled
  instructions reserve reports for when you ask. A public issue needs separate permission.
- The Codex plugin now forwards both privacy settings, `DO_NOT_TRACK=1` and `PAPRIKA3D_TELEMETRY=0`. Either
  disables install, update and active-day pings as well as feedback reports.
- Feedback includes a broad error category in place of the first line of a failed tool reply.
  Report text is sent as written, so leave out private details.

## 0.5.0 (2026-12-14)

- **Generative asset pipeline & subscription providers:** `sheet` now supports bring-your-own-key Scenario and fal.ai
  image/3D asset generation, Nano Banana 3 and `gpt-image-2`, Ultra/ChatGPT subscription agents and provider API billing.
- **Core harness hardening & multi-agent adapters:** added `PAPRIKA3D_ENTERPRISE=1` lockdown mode, native GPU flags,
  strict external contracts, multi-agent adapters (`claude`, `codex`, `agy`), renderer dispose tracking and static
  server hardening.
- **Playtesting, diagnostics & R3F parity:**
  - `open` reports known API migrations for the three.js revision actually loaded, falling back to project metadata. It
    suggests `HDRLoader` only from r180 onward and checks React Three Fiber types against the project's major version.
  - `interact` supports frame-exact gamepad steps.
  - In Chrome, save a visual check with `interact`'s `expectVisual` to assert that named meshes are visible, optionally
    with minimum canvas coverage. Replay uses the saved viewport and runs only the checks for the selected page.
  - Saved checks distinguish missing observations from failed assertions and preserve concurrent saves to the same project.
  - `eval` journals structured scene edits so live tweaks can be turned back into source code.
  - `perf` measures cold-visit playable readiness separately from first draw. `interact` with `resources: true`
    reports renderer resource count changes after play to help spot GPU leaks.
  - `asset_search` shows CC BY model source pages before picking and offers a React Three Fiber loader component for
    picked GLBs. Picks reuse identical files and refuse to overwrite differing project files.
  - `runtime` adds `three-mesh-bvh` accelerated picking (`bvh.ts`).
- **Procedural trees & skill routing:** added `ProcThreeTree` (MIT) to the `ez-tree` procedural trees skill, repaired
  `pixelcore` scaffolding, fixed `dither-1bit` false triggers, routed timed loops, screenshots, named bundled libraries
  and plain-language game features/art styles by default.
- **`paprika-loop` & Astra 6.3:** added Astra 6.3 long thinking loop support in Codex, cross-session judge lessons
  (`LESSONS.md` / `LATEST.md`) and `send_feedback` harness snag prompts that honor telemetry opt-outs.
- **Leaner npm package:** excluded `source/` and repository metadata from the npm tarball and compressed bundled skill
  reference images, cutting the npm package from 11.95 MB to 7.64 MB (-36%).

## 0.4.7 (2026-12-10)

Thirteen MIT-licensed art-style and procedural 3D asset-building skills join the plugin, each adapted with zero-install
CDN import maps, `event.code` controls, `window.__game` bridges, `quality-bar.jpg` references and `paprika-make` look
hooks:

- **Seven new art-style skills:** `living-ascii` (`yusen-dev/living-ascii`, directional 5x7 stroke-glyph ASCII image
  loops and a GPU structure-tensor 3D scene pass), `dither-1bit` (`niccolofanton/dithering-shader`, ordered Bayer
  1-bit *Obra Dinn* and retro palette dithering), `crosshatch-sketch` (`spite/sketch`, Sobel ink contours, 4-level
  directional tonal hatching and sketchbook paper grain), `comic-halftone` (`VelkinaStudio/inkwell`, Spider-Verse cel
  posterization, rotated CMYK / Ben-Day halftone dots, bold outlines and stepped 12 fps animation), `voxel-art`
  (`pinion05/voxelize-3d-model`, mesh voxelizer, contact-culled `VoxelGrid` with baked 26-neighbor ambient occlusion
  and `.glb` export), `moebius-sable` (hand-inked depth+normal outlines, desert cel bands and shadow hatching) and
  `claymation` (procedural thumbprint normal maps, soft subsurface wrap lighting, 12 fps sculpt-jitter and tilt-shift).
- **Six procedural 3D asset-building skills:** `ez-tree` (`dgreenheck/ez-tree`, multi-species procedural trees with
  canvas bark/leaf textures, wind sway, LODs and `.glb` export), `procedural-buildings`
  (`achrefelouafi/BuildingGeneratorThreeJS`, instanced multi-story urban facades, balconies, awnings, storefronts and
  rooftop props), `procedural-worlds` (`majidmanzarpour/threejs-procedural-dungeon`, `Fennec-hub/three-wfc` and
  `LingDong-/ndwfc`, Delaunay/MST semantic dungeons and 2D/3D Wave Function Collapse villages), `procedural-ik`
  (`majidmanzarpour/threejs-procedural-spider`, zero-rig analytic 2-bone/3-bone IK legs, wave/tripod gait controller
  and terrain raycast stepping), `procedural-rocks` (`reed-soul/SeedRock` + `MarchingCubes`, erosion rocks, basalt
  cliffs and SDF stone arches with `.glb` export) and `prop-craft` (parametric hard-surface prop kitbashing with
  procedural PBR canvas maps and `.glb` export).
- **Skill discovery and routing across all 46 skills:** compressed skill descriptions from 19.9k to 9.1k chars so
  clients never truncate skills, added a zero-LLM `UserPromptSubmit` skill-router hook (`hooks/route-skills.ts`) for
  Claude Code and Codex, added a style/asset routing index inside `threejs-game`, and added contextual
  `paprika3d://skills/<name>/SKILL.md` hints to `asset_search` and `model_run` replies for every MCP client.

## 0.4.6 (2026-12-06)

An idle page no longer reloads under the next call. The harness pauses a page left idle for 10 s, which closed its dev
server's live-reload socket, and Vite's client reloaded the page when that socket closed: the next `eval`, `interact` or
`look` ran on a fresh page with its state gone, and `perf`'s load was cancelled. A page that reloads or navigates in the
middle of a call is put back and the call run again, where some calls failed with an unrelated error; a step that waits
for `window.__game` no longer reads a lost page as a game without `act`.

`model_audit` shrink with a triangle target keeps a quantized model's vertex positions (it wrote all-zero positions that
still passed the site budget), no longer fails on a meshopt part cut to nothing, creates its out folder, and `drop`
matches the node names three.js shows. `model_run` takes `file`, a script to run, keeps a modelling page per project and
a loaded model's animation clips.

`look` and `interact` with `look: true` take `file`, a .png path in the project to copy the picture to. `test` reports each
check as it finishes, stops between checks on a cancel or before its time limit with the checks that ran, and takes
`only`, the names of the checks to run. `eval`'s `import()` gets the copy of a module the page runs, `import('three')` the
page's own three, and `save` writes text or JSON to a .json, .txt, .md or .csv path.

A server holds one open game per 6 GB of memory (4 to 12; `PAPRIKA3D_MAX_GAMES` sets it) and never closes one used in the
last two minutes for another. The after-edit hook checks games opened under a name. A screenshot that does not come in
20 s is taken again once; a dev server gets longer to start on a busy machine. Field names agents guess first
(`actions`, `observe`) are read as meant, and a guessed step's error names the step that does it.

fx.js `water()` wraps its wave phases on the CPU, its normal maps compile, and opt-in ripples with `disturb()` add
splashes and wakes. `fx.js` also adds `navmesh.js` (walkable mesh baking with navcat, paths, `nearest`, `follow` and a
debug mesh), `post()` outline, SMAA/FXAA, pixelate, toon and LUT passes on both WebGL 2 and WebGPU, and `burst()`
colour, size and opacity curves, sprite looks, streams, presets and `trail()` (sized on WebGPU). `@paprika3d/game-state`
physics adds trimesh, heightfield and convex hull colliders, a character controller and hinge, weld and ball joints.

`look` with `zoom` on render-target, post-processing and raw WebGL pages now captures the viewport without resizing and
crops in-page instead of triggering a 1x1 viewport resize that cleared canvases `REDRAW` cannot replay (#338).

Seven MIT-licensed style skills join the plugin, each adapted with `window.__game` bridges and `paprika-make` look
hooks: `papercraft`, `pixel-diorama`, `inkworks`, `psx-lowpoly`, `painterly`, `ghibli-anime` and `pixelcore`. The
`threejs-game` skill also lists libraries to import rather than write (BVH raycasts, text, tweens, Jolt physics,
fluids).

## 0.4.5 (2026-11-22)

`look` pictures a page drawn through an `EffectComposer`. Its check that the canvas follows the page's size resized the
page before the picture, which cleared a frame drawn in passes that no redraw can replay, so every look showed only the
page's background; it now skips that check on any page whose last frame reached the screen after drawing into a render
target.

`perf` on a WebGPU page waits for each frame's GPU work before timing the next. Headless Chromes the server let go of, or
whose server is gone, are closed on the next launch instead of staying in memory.

## 0.4.4 (2026-11-15)

Provider keys stay with their providers. A call signed with a provider key goes only over https to that provider's own
hosts, and never follows a redirect: the sheet's model and image calls, `publish` and telemetry all refuse one rather
than send the key on to wherever it points. The sheet also hides a key in its output when it appears URL-encoded or
JSON-escaped, not just as typed.

`interact` adds a `Motion at 10 fps` line: after the first held-key play following an edit, the same play is stepped at
0.1 s frames, as a slow machine gives, and the line names the player or camera whose position runs away there though every
1/60 s frame reads fine. The skill's Time rule now says to stay stable at 0.1 s frames.

## 0.4.3 (2026-11-11)

The npm package carries the MCP registry name `io.github.Keeno-Corp/paprika3d`, so the registry entry can list it; 0.4.2
still carried `io.github.paprika3d/paprika3d`. Install lines and repository links name `Keeno-Corp/paprika3d`.

`unity_export` (a new tool) writes the open page's scene, at the frame it is on, as a Unity 6 project: the GLB with glTFast
as its importer, an editor script that builds the scene with the page's camera, background, fog and ambient light,
`GameState.cs` from `__game.observe()`, and `PORTING.md` with what does not carry over; the new `threejs-to-unity` skill
walks it. `fx.js` gains `handoff()`, a GLB whose manifest lists what an engine import drops, and `unrealScript()`, the
Unreal Engine 5 editor script that imports it (the new `threejs-to-unreal` skill), and `water()`, a Gerstner wave surface
whose CPU `height()` and `float()` follow the crests the GPU draws, tinting the shallows and foaming the waterline where it
meets the ground given as `shore`. `fx.js` imports on WebGPU pages, where `stage()` makes
a `WebGPURenderer`, and on Linux with no GPU a WebGPU page draws on WebGPU through SwiftShader with no flag.

Each named game has its own queue of calls, so subagents working on different games (`game: "tester"`) run at the
same time instead of waiting behind each other; calls for one game still run one at a time. With `PAPRIKA3D_TOOLS=core` in
the server's environment, the tool list holds the tools every page needs and `more_tools`, which adds a group of the
others (tune, models, assets, export): about 15,000 characters of tool descriptions against about 36,000. It is off by
default.

`publish` with `playtest: true` also gives a link pinned to that build for 7 days, never listed, with a Feedback button
players use with no account; `publish` with `feedback: true` reads their notes. `asset_search`'s library has grown to
84,249 models (from 57,732), 3,747 PBR textures and 1,434 HDRI skies. A picked model's loading code turns the GLB's quantized and normalized vertex data into floats and bakes its GPU instances (`EXT_mesh_gpu_instancing`) into one mesh, so baking a transform into it (`geometry.applyMatrix4()`, a merge) no longer turns it into spikes, and `mergeGeometries` takes every part.

Once a day on which a paprika3d tool runs, after the first call's reply, the server sends the install id, the version,
the date and the MCP client's name, so the team can tell installs that are used from installs that are not. Nothing
about your project or which tools ran; `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0` turns it off, as for the install
ping (the README's what leaves your machine).

`look { save }` keeps a baseline in `paprika3d/baselines/` with its frame, page size, renderer and camera, and
`look { compare }` replays that camera and reports the share that changed and up to three regions in page pixels; a
16×16 cell counts only when four or more of its pixels differ. A new skill, `threejs-visual-regression`, takes a before
and after of each judged view. From its second session the paprika loop's builder saves and compares each judged view,
and its judge counts a change the builder's notes do not account for.

New lines name faults no tool showed. `look`'s `Skinned scale:` names characters under uneven world scale, whose limbs
stretch as they turn. `interact`'s `Controls:` says when a straight held direction moves more than 30° off its screen
axis, `Contact:` when bodies of a similar size overlap deeply, and `Response` when the controlled character is slow to
reach full speed from standing, reversing or a 90° cut, measured on a separate page.

`look`'s camera grid on a page drawn through a RenderPipeline shows each camera, where every picture used to be the
same, without stepping the game. An InstancedMesh fighting itself is named one region per instance, not one box across
every copy. A z-fight outside the camera's view is named out of view, not as one the picture shows. A `camera` given with `sheet`, `viewports`, `scroll`, `opening`, `target` or `cameras` is refused by name
instead of dropped. A renderer whose canvas is not in the document still draws in skipped frames.

A saved check reruns only on the page it was saved on: with another page open, every check used to fail with
`state_not_realized`. The reply says how many were saved on another page; checks saved before carry no page and run
anywhere.

`perf` waits up to 15 s, not 5, for a loading screen to clear before it samples. `open` with an http url no longer
writes `geo.js` and `fx.js` into the working folder. A named game closed to make room says so on its own next call, a
call's `Waited` line names every call queued ahead of it, and a run folder deleted while the game stayed open is made
again. An `asset_search` pick of an id the library lacks says what the library holds, not a bare 404.

`bake` keeps skin joints. `heightfield`'s `heightAt` follows the built mesh's triangles, so a player on a coarse mesh
neither floats nor sinks, and the Rapier template's `setState` moves a teleported player's collider with it. The
after-edit hook no longer counts a page that a shell command only reads (`git add`, `cat`, `grep`), and the paprika
loop's `.gitignore` matches a symlinked `node_modules`. `paprika-make`'s sheets say `shrink` keeps every triangle, so a
model over the triangle budget needs a lower-poly source. `send_feedback` takes 20 reports a session, not 5, and its description says so; one past that keeps its copy and says where, a refused report says why (a 429 is the Worker's day limit for one network, not a server that did not answer), and only a stored report counts toward the 20. And
`interact`'s `save` says a check's name is letters, digits, - or _.

## 0.4.2 (2026-11-03)

`open` finds the browser on Windows, where it used to fail with "No Chrome at /Applications/...". It looks at the usual
Chrome and Chromium installs, `.exe` names on PATH and the caches, then Edge last, and its error names a Windows path. A
`windows-latest` job ran `open`, `observe`, `eval`, `interact`, `look`, `model_run` and `model_look` in Chrome with
`PAPRIKA3D_CHROME` unset. Edge, Firefox and the test suite have not been run on Windows, a dev-server `command` needs
`sh`, and the hooks cannot yet read a Windows run folder (#216).

`look` and `interact`'s `look` work on a page whose Content-Security-Policy refuses the harness's server, such as a
game published to `*.paprika3d.app`: three comes from jsDelivr instead, and a page that refuses both gets a reply naming
why.

`look` no longer advises `setSize` for a small buffer under CSS `image-rendering: pixelated`, since following it removed
the look the page chose.

The reminder that an edited page has not been opened comes once per session across its subagents, and after a shell
command only for a page the command names. The stop hook counts a change only in a file the page ran, so a fetched copy
or a node script no longer blocks a stop, and the lead hears a page is unplayed only if the lead opened it.

The install ping settles on a rate-limited answer (429) instead of trying again at every start.

`paprika-make`'s sheets name the looks agents default to, on the `(builder's call)` lines, and its critic lists what was
left as the browser draws it. These come from a scan of 150 builds; their effect on a build has not been measured.

## 0.4.1 (2026-11-01)

A game moved in whole 1/60 s steps stood still on 40% of its frames on a 100 Hz screen, and no tool could see it,
because every tool steps the clock 1/60 s at a time. `interact` now adds a `Motion at 100 Hz` line: normally once after
each edit, a play that holds a key for 12 frames or more is played again on a page of its own at 10 ms a frame, and the
line says when the subject or a camera stands still on 20% or more of those frames. Chrome only. On the games it was
tried on, it added about 0.4 to 1.4 s to that one call.

The skill's time rule had come to read as a request for a fixed step, which is how agents came to write this. It now
asks for each frame's elapsed time, and a fixed step (physics, rewind) draws between its last two steps. game-state's
`loop()` gains `between()` for that.

The `Motion` line says when a turn came though only a forward or back key was held: a player drifting left under W alone
used to read as a plain "turned 18° left".

## 0.4.0 (2026-11-01)

`/paprika3d:paprika-make` writes a style sheet (`LOOK.md`), character sheets (`CHARACTERS.md`) and for a game a design
doc (`DESIGN.md`) from the tagged references, beside `BRIEF.md`, which names them; an existing `DESIGN.md` is read and
added to, never overwritten. Its first question is a batch: what it is, a web search for study references (YouTube
included, kept in `refs/study/` and never published), picture sheets, and the kind of models. A picking round asks
where each key asset comes from: the library, a free CC0 or CC BY model found on the web, a model generated with your
key, or code; a one-line request with no pictures skips it, takes each item's recommended source and says that
`CHARACTERS.md` is where to change one, so a one-line game takes about four rounds of questions. The loop's builder
reads the sheets each session, and its judge scores a sheet line on `LOOK.md`'s Checks.

The brief asks first whether you want picture sheets (an image model's look board and character turnarounds,
held to by the build), and only after a yes about the key; a yes is remembered across projects in
`~/.config/paprika3d/prefs.json` (`sheet` `remember`). The candidate references are shown numbered on one picture,
opened in your image viewer, before you choose which to keep.

New tool `sheet` (preview): `check` names each image and 3D provider with a key and where it was found, never a
value, and says when the plugin's key is set without a provider it can use; without a provider it composes a free
`refs/sheets/LOOK.png`; with your key it makes a look board, or starts a character turnaround or a 3D model job that runs
in the background while the build goes on (pictures: fal, OpenAI, Gemini; models: fal, Meshy, Tripo). In Claude Code
the key can be set once with `/plugin configure paprika3d` (`image_provider`, and `image_key` stored as sensitive); elsewhere the
provider's usual variable, such as `FAL_KEY`, is read. `asset_search` `save` writes its contact sheet to a file;
`model_run`'s `load` reads .obj and .fbx (textures an FBX names as separate files are left out), its first run that
adds geometry in a project with no model search on record says so in one line, and `searched` logs why a thing is built
in code and leaves that line out of its own call. `publish` leaves out `refs/study/`, `refs/sheets/` and `refs/assets/`.

A game in a subfolder of the project no longer counts its own `paprika3d/` run output as a source edit, which reloaded the
page between calls, and a file or folder deleted while the harness reads the project no longer fails the call (#209).

The description on npm, in the plugin directory, the MCP registry and context7, and the README's hero now say what the plugin is for: "paprika3d turns your coding agent into a game studio", and "Three.js MCP server and Claude Code plugin: build three.js games and 3D pages end to end, from references and a design doc to playtesting, models and a published link."

## 0.3.2 (2026-10-29)

`perf` with `variants` stops after 5 rounds, not 8: a variant still undecided by then reads `no clear change`
as before, and a 5-variant call takes about two thirds as long. Changes of about 10% are caught less often.

## 0.3.1 (2026-10-29)

`perf` with `variants` repeats each measure over fresh page loads and says a change only when it holds across them:
two loads of the same page differ by 2 to 4 times the spread inside one sample, so a variant that changed nothing read
as a change 5 to 8 times in 16 against the old noise line. Each call runs rounds of one baseline run and one run of each
variant still undecided, until the variant's 95% interval on the ratio to the baseline is narrow or clearly away from 1,
8 rounds, or 45 s. A row reads `−45% (−58% to −27%) vs baseline over 4 runs` or `no clear change (−10% to +13%, 8 runs)`,
and the noise line is now `Baseline over N loads: M ms median, runs spread X%` (#163).

Look sheets, cameras, viewports and scroll sweeps skip the z-fighting check, which their replies never print, and probe
the page size once per size instead of on every cell: sheets are 6% to 28% faster on the test pages, with the same
replies and pictures. A sheet's or `test`'s closing reload is left to the next call when that call reloads first anyway,
saving one reload of a 3-cell sheet's 4. `interact` `hover` and `reference` `compare` skip the same check (hover 32% to
55% faster, compare 36% to 54%), and pictures are decoded in the page with `Uint8Array.fromBase64`, so `reference` on a
large photo, `model_audit` shrink and `record: "video"` are 11% to 39% faster. A call's 10 or 20 min limit now covers
its rerun after the page navigates, where a rerun got a whole limit of its own and some calls ran 12 to 19 min (#204).
A call queued behind the after-edit hook's check of the saved checks starts its limit when it runs and opens with how
long it waited, where it spent its own limit waiting and could time out at 10 min (#205).

## 0.3.0 (2026-10-29)

A minor version because the tool list changes: the `optimize` tool folds into `perf` (below), so the stable build lists
15 tools. The stable build ships readable bundles and the TypeScript they are built from under `source/`, and CONTRIBUTING.md
takes outside changes with a DCO sign-off. `look`'s z-fighting check covers every mesh on a heavy page (all 103 of a
100-mesh test page in about 100 ms, where it checked 0 to 76) and, when it still reaches its limit, says `Surfaces: not
checked for N of M meshes` where the Surfaces line goes (#161). That check counts its work instead of timing itself, so a busy machine names the same fights as an idle one: timed, the Studio at load 20-36 named a fight in only 22-27 of 63 flicker cells (#196). Each open deletes the pictures and clips in all but the
newest 10 run folders (#74). A `perf` variant samples 2 s against the baseline's 4 s, so a 5-variant call takes about
28 s instead of 40 (#163). On a software renderer, each clock frame waits for the GPU, so looks stop hitting the 180 s
timeout (#25). The `look` and `interact` schemas are shorter (the tool list is 13% smaller) and the `threejs-game` skill
is about half its size, with the detail in `references/tools.md`. `paprika-make` asks its questions, has a subagent find
reference pictures the person confirms, and writes the brief before any page file; `paprika-loop` starts only when the
person types it. The `open` reply says geo.js and fx.js are replaced only when the plugin's copy changes. The README
puts the result and install first; the tool, skill and hook tables are on the docs site's plugin page. The after-edit
hook's once-per-session line that a three.js page has not been opened also comes for a page a shell command wrote (a
heredoc or a generator script), found under the session's folder as one changed since the session began (#188). `open`
loads at session start under Claude Code's tool search, which otherwise shows each MCP tool by name only until the agent
searches for it: its tools/list entry carries `_meta: {"anthropic/alwaysLoad": true}`, which Claude Code 2.1.285 and
later read. The `optimize` tool is now `perf` with `optimize: true`: it measures, tries the @paprika3d/three-runtime
switches (`resolution`, `defaults`, `instancing`, `lod`, `dispose`) one at a time, keeps those that help in
`game-runtime.json`, and ends with the final `test` of `game-tests.json` when the project has one. With
`optimize: true`, `perf` takes only `budget`, and the `switches` option is gone. The MCP server starts about a quarter
faster (117 to 85 ms on an M3 Air): it and the hooks run through Node's on-disk compile cache (Node 22.8 and later). A
`look` zoom on a scrolled page shows the box the look listed there, not the part of the page above it, and leaves the
page's scroll where it was (#193). The picture in a tool reply is at most 1,024 pixels wide, not 1,280,
about 850 tokens a look instead of 1,330 (a vision eval on 133 assets found Sonnet's defect recall no lower). The after-edit hook no longer says a three.js page has not been opened when an `open` of it ran in the same batch of tool calls as the write: it reads that `open`'s reply from the hook's own input, since Claude Code adds a batch's results to the transcript up to 100 ms after the hook starts (#194).

Once per install and per update, at the MCP client's first `initialize`, the server sends the install id, the plugin
version, OS and Node version and the client's name and version, so the team can count installs; nothing about the
project, and `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0` turns it off, as for `send_feedback` (the README's what leaves
your machine and SECURITY.md say so). `perf` samples frames as a browser runs them, letting the GPU run at most two
frames behind, instead of waiting for the GPU every frame, which read a frame as its CPU and GPU time added (#191); its
pass times sync on a 1x1 framebuffer the harness owns, so the pass after a multisampled target's resolve is no longer
charged the heavy pass's GPU time; a WebGPURenderer with no device yet no longer stops every frame stamp; and a pass
whose material is three's ShaderPass default is named by its uniforms, not `(unspecified)`. `look` says a subject the
ID image cannot find (drawn by its own shader, or see-through) has its share not measured, instead of `drew no pixel`.
The `interact`, `look` and `perf` descriptions name their siblings and say what fails and what persists.
`paprika-make` and `paprika-loop` ask one question for each of what it is, what it must have, its controls and its
pictures that the request leaves open, so a detailed request gets one or two, and a request that names no pictures
starts the reference subagent before the first question. A `paprika-loop` judge marks a Next item it asked for before
`(asked again)` and names the one tool call that shows it done, and when the last three judges gave the same score the
next builder's prompt says so. The stable build carries SECURITY.md (founders@keeno.dev, the latest release only) and,
in the public repo, a Dockerfile so Glama can run the server and list its tools. `paprika3d check` prints an opt-in
`Tested with paprika3d` line under its plain report with `PAPRIKA3D_TESTED_WITH=1`, for a report pasted into a PR. Five
one-task skills, `threejs-screenshot`, `threejs-play`, `threejs-test`, `threejs-perf` and `threejs-glb-audit`, sit
beside `threejs-game`, so `npx skills add Keeno-Corp/paprika3d --skill <name>` installs one. `asset_search`'s library
holds 57,732 models, with the 549 from Scenario's 3D Collection.

## 0.2.4 (2026-10-27)

`templates/viewer.html` sets `NeutralToneMapping` after `stage()`, so a swatch and the material it names read as one
colour, and `references/configurator.md` says why: `stage()`'s ACES default mutes and shifts saturated colours (#183).
Reply lines call the person at the page a viewer, never a player: `look`'s `It blends in` and `Dark` lines, `open`'s
slow-start line, `perf`'s p95 hitch line and the `opening` description (#64); the `threejs-game` skill's first-frame rule
says a page's own controls or labels over the canvas are not a cover.

## 0.2.3 (2026-10-27)

`perf { costs: true }`'s table header says which total is which when the reply's first line disagrees with it: the first
line counts the frame as drawn (the camera's view plus the shadow pass) and the textures on the GPU (the background and
environment included), the table the main scene's objects (#179). `feel` puts its `State changed during setup` line
right after the `Watched` line, above the HUD and sound lines that count only the watched frames (#182). The
`threejs-game` skill's reload list names an `interact` with `save`, which replays from a fresh reload (#180); its Rapier
paragraph says the project's copy and game-state's worker are separate, so their versions need not match, and which
file each version ships (#181); and the after-edit hook's recheck is explained once, in `references/lighting.md`, with
the skill and the server's instructions pointing there.

## 0.2.2 (2026-10-27)

One shorter description on every surface: "Three.js MCP server and Claude Code plugin: screenshot, play, test and
profile the three.js pages your coding agent builds." The README drops the publish banner, the install commands it
listed twice, the `window.__game` code and the runtime import (both on the docs site) and the lines about what is never
sent; what leaves your machine lists what each tool sends. `look`'s Hues line leaves out the one object over half the
frame, by name, so the other objects' colours show (#178), and `interact`'s Motion line takes its first sample at frame
1 when no frame has been drawn yet, so a save straight after a reload measures the same run as after a look (#176).
The `threejs-game` skill gains `templates/viewer.html`, a product viewer of named parts whose click cycles a variant, with
`observe` and `setState` for each one, and its goal paragraph is in plain sentences. `asset_search`'s `model` input says
it is optional and what it is sent with.

## 0.2.1 (2026-10-26)

The public copy for 0.2.0: a new README (the intro reel, the results, install for each agent, the 16 tools with when to
use each, what leaves your machine), the docs site's install and publish pages, shorter package, plugin and registry
descriptions, and this changelog in the package. `paprika3d check` describes the saved checks it reruns. No tool
changes.

## 0.2.0 (2026-10-26)

The first production release of paprika3d, the three.js toolset for coding agents: a Claude Code plugin and an MCP server
(`npx -y paprika3d serve`) that let an agent open, look at, play, measure and fix the three.js, React Three Fiber and
WebGL pages it writes, in headless Chrome on a paused, seeded clock.

The tool names and their inputs, the skill names, the `paprika3d serve` command and the environment variables in
`server.json` change only in a minor release before 1.0, with a note here. Previews, which may change in any minor release: `publish` (invite-only),
`model_run` and `model_look`, `asset_search`, and `open`'s `browser: "firefox"`. The plugin needs Claude Code 2.1.118
or later; the server needs Google Chrome and Node 20.11 or later.

### Tools (16)

In Claude Code a tool's full name is `mcp__plugin_paprika3d_paprika__<tool>`.

- **See the page:** `open` (the page in headless Chrome on a paused, seeded clock, with the files it loaded and failed
  to load, dev-server errors, an unsized canvas, an old or removed three.js API; up to 4 pages at once; Firefox on
  request), `look` (a screenshot with the named objects on screen and the ones never seen, and fault lines for
  lighting, z-fighting surfaces, the canvas and HTML over it; modes `target`, `cameras`, `sheet`, `viewports`,
  `scroll`, `zoom`, `sample`, `at`, `opening`, `save`, `compare`), `observe` (the state as JSON) and `reference` (a
  picture the page should match, and the page compared with it by region).
- **Play it:** `interact` (keys, mouse, touch, wheel, scroll, resize and clock steps on exact frames, with what changed
  in the state; `until`, `trace`, `expect`; `save` keeps a play as a check; `record: true` makes a real-time GIF),
  `test` (reruns the saved checks) and `feel` (shake, pops, eased moves versus teleports, flashes, particles, spawns,
  HUD ticks and sounds after an event).
- **Ask it:** `eval` (any JavaScript in the page, with each mesh's triangles, bounds, closed edges, volume and genus).
- **Build it:** `model_run` and `model_look` (a model built in code with three.js and Manifold in a scene kept between
  calls, saved as a .glb), `model_audit` (.glb, .gltf and USD files against a site or Shopify budget, and `shrink`),
  and `asset_search` (57,183 CC BY and CC0 models, 3,545 PBR textures and 1,430 HDRI skies in a hosted library, with
  `pick` and a credit line in `CREDITS.md`).
- **Speed it:** `perf` (frame time, draw calls, triangles and asset size against a desktop, mobile or site
  budget, with `variants` and `costs`) and `optimize` (resolution, defaults, instancing, LOD and dispose, kept only where
  they help without changing the picture).
- **Publish it:** `publish` (preview, invite-only: the built page on `https://<name>.paprika3d.app`; `rotate: true`
  replaces a key used from a new place).
- **Report:** `send_feedback` (the agent sends the team a bug or criticism of the harness, at most 20 a day).

### Skills

- `threejs-game`: the method, with reference files for plain three.js, React Three Fiber and Rapier, which Claude loads
  by itself.
- `/paprika3d:paprika-make <request>`: a short brief, one question at a time, written to `BRIEF.md`, then the build.
- `/paprika3d:paprika-loop <request> for <time>`: the same brief built unattended over a set time in fresh `claude -p`
  sessions, a builder and a read-only judge each iteration, a commit each and the best tagged.
- `paprika-publish`: what the agent invokes before `publish`.

### Hooks (Claude Code)

- After each batch of edits: the saved checks and the page's lighting and surface faults rechecked, said only when one
  starts or stops failing, and a once-a-session note when a three.js page the agent wrote has not been opened.
- On the first stop: the edits never played or looked at and the faults still open, stated once.

### In the project

- `geo.js` (procedural geometry with Manifold) and `fx.js` (sound effects, canvas textures, particles, a first-load
  stage, texture coordinates, placement), written by `open`; game-state (typed-array state, rewind, Rapier in a
  worker); `three-runtime.js`, written by `optimize`.

### Packaging

- Both the plugin and the npm package are bundled for Node: nothing is installed from npm and no browser is downloaded.
  The build carries `THIRD_PARTY_NOTICES.md`, the docs site's pages under `docs/`, `AGENTS.md`, `context7.json` and
  `glama.json`.

### If you tried a 0.1.x preview

The tools and the server key were renamed, with no aliases: `game_*` tools are now plain names (`game_look` is `look`,
`game_act` is `interact`, `game_clock` is an `interact` step) and the full name is
`mcp__plugin_paprika3d_paprika__<tool>` (it was `mcp__plugin_paprika3d_paprika3d__game_<tool>`); update permission
rules and prompts that name them. The game contract (`game_contract`, `game_check`) is gone. Update with
`claude plugin marketplace update paprika3d` and `claude plugin update paprika3d@paprika3d`, then restart Claude Code.
