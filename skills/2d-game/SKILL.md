---
name: 2d-game
description: "Build, playtest or profile flat 2D canvas games with paprika3d. React + TypeScript + Phaser, deterministic play and screenshots, and Capacitor for iOS and Android. PixiJS projects reuse the same harness."
---

# Build and test a 2D game

Start with the requested game feel, must-have interactions, supported orientations and device targets. For a new game use [the React/TypeScript/Vite + Phaser scaffold](references/scaffold.md). Keep React in charge of the shell and Phaser in charge of the simulation and canvas. Keep an existing PixiJS engine rather than rewriting it.

1. Run the dev server with `open` (`cwd` is the absolute project path, `command: "npm run dev -- --host 127.0.0.1"`). If the tools aren't installed, run `npx -y paprika3d serve` as an MCP server.
2. Use `look` to see the actual frame and try a phone viewport. Play keyboard, mouse and real browser touch steps with `interact`; wait a known number of frames, read `observe`, and save important behaviors with `interact`'s `expect` and `save`. Replay them with `test`. See [the harness workflow](references/harness.md) for state, timing, performance and 2D limits.
3. Check [touch, safe areas and scaling](references/mobile.md) before locking the layout. For app stores, [wrap the built web app with Capacitor](references/capacitor.md) and verify the installed app on target hardware. Do not upload or submit without authorization.
