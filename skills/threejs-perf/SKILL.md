---
name: threejs-perf
description: Profile a three.js or WebGL page from a coding agent - frame time (fps), draw calls, triangles and asset size against a budget, and which objects or settings cost the frame. Use when it stutters, has low fps or loads slowly. paprika3d's perf tool.
---

# Profile a three.js page

After `open`, `perf` measures the frame against a budget (`desktop` by default; `site` for a 3D website, timing first draw and counting script/asset MB):

- `costs: true` lists triangles, shadow casters, draw calls and texture MB by named group.
- `variants` compares changes on a fresh page in one call: `{ label: "no trees", hide: ["trees"] }`, `pixelRatio`, `code` (`renderer`, `scene`), or `query`.
- `throttle: 4` slows JS as on a weak laptop.
- `ready: "window.gameReady === true"` (Chrome) times cold-visit playable readiness (synchronous, side-effect-free expression polled up to 10 s after first draw; budget uses first draw).
- `network` (also on `open`) times a cold load: `"broadband"` (20 Mbps / 40 ms), `"fast-4g"`, `"slow-4g"`, `"3g"`, or `{ downKbps, upKbps, latencyMs }`. On software WebGL judge bytes only.

`perf` with `optimize: true` tries `@paprika3d/three-runtime` switches when over budget, keeps those that help (picture-changing `resolution`/`lod` are marked `lookChanged`) and writes `game-runtime.json` (`../threejs-game/references/optimize.md`).

A `Slow start` line is usually shader compiles: draw a plain first frame, then add effects (shadows, `foliage()`, `water()`, `post()`) in separate `renderer.compileAsync` batches (`../threejs-game/references/optimize.md`, Load time).

If `open` and `perf` are missing, install the paprika3d MCP server: `npx -y paprika3d serve` (stdio), https://paprika3d.com/docs/install?ref=skill.

Use `scenario` with a local check ID for 30–600 frames of timed key holds, clicks, taps or waits. Assert the phase first and the outcome next. Prefix deliberate menu IDs with menu-.
