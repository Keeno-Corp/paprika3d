---
name: threejs-test
description: Test a three.js or WebGL game a coding agent builds - keep a play as a check with its expected state, rerun every check from a fresh reload, see which one an edit broke. Use to test a three.js game or page. paprika3d's interact and test tools.
---

# Test a three.js game

1. Play the feature once with `interact` and add `expect` and `save`: `interact { steps: [{ key: "Space" }], expect: { "player.y": [1.5, 3] }, save: "jump" }`. `expect` keys are dotted paths into the state; a value is a number, string or boolean (equal), `[min, max]` (a range), a list of values (one of them; `[null]` is null), `[]` (an empty list) or `null` (exists, whatever its value). The check is written to `game-tests.json` in the project when every entry holds.
2. `test` reruns every check saved on the open page, each from a fresh reload at frame 0, one line each: `✓ jump`, or `✗ jump:` with the value seen and the one expected.

The Claude Code after-edit hook rechecks the page and announces changes. A launch failure reports `launch_failed`. Checks read `window.__game` as described in `../threejs-game/SKILL.md`.

For intermittent bugs, map the symptom to trusted controls and a named observation. Confirm ambiguous expectations. On static games run `paprika3d reproduce --check ID` with synthetic setup and optionally `--fixture FILE` or `--seeds 2,3`. Distinguish nearby variants from the original. Use `paprika3d diagnose --case ID --base REF --control CHECK` at the Git root. Confirm expectation changes and get approval before promoting a fix with `reproduce --promote ID --as NAME`. Private cases expire after 30 days or use `reproduce --purge ID`.

If open and test are missing, install the MCP server with `npx -y paprika3d serve` (stdio), https://paprika3d.com/docs/install?ref=skill.
