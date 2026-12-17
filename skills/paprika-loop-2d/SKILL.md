---
name: paprika-loop-2d
description: "Run a timed, unattended paprika3d builder/judge loop for a 2D canvas game. React, TypeScript, Phaser or PixiJS, playtesting on desktop and phone, and Capacitor packaging."
---

# Run a 2D game loop

Use only when the person wants an unattended build. Confirm before starting paid agent sessions. Read [2d-game](../2d-game/SKILL.md) for the build and browser checks.

1. Write `paprika-loop/PROMPT.md` in the game's folder before starting. Leave an existing brief intact unless the person asks to change it. Include the goal, numbered must-haves, look references, controls, target devices/orientations and store expectations. Resolve open creative choices with the person before the loop starts. Record permissions for web study or paid assets explicitly; missing permission is not consent.
2. From the game folder, start the driver in the background (60 minutes if no duration was given):

   `npx -y paprika3d loop --2d --minutes 60 --prompt-file paprika-loop/PROMPT.md`

   For an installed plugin use `node ${CLAUDE_PLUGIN_ROOT}/src/cli.js` in place of `npx -y paprika3d`; from a clone use `bun run /absolute/path/to/paprika3d/src/cli.ts`. The loop needs git and a signed-in agent CLI. Pass `--model` or `--agent claude|agy|codex` when requested.
3. Report where to watch, then stop. The person can edit `paprika-loop/PROMPT.md` during the loop. `PROGRESS.md` and `loop.json` record iterations; `REPORT.md` names the best commit when the loop ends. Do not poll or edit the game while its builders own it. Do not upload builds or submit them to a store.
