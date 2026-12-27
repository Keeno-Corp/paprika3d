---
title: Antigravity MCP server for three.js: install paprika3d in Google Antigravity
phrase: antigravity mcp server
description: How to add paprika3d, the three.js MCP server, to Google Antigravity in one command or one mcp_config.json entry, how to add its skills and the native Antigravity plugin, and how to check that the agent can open, look at and play a three.js page.
meta: Add the paprika3d three.js MCP server to Google Antigravity: one agy command or an mcp_config.json entry, plus skills, and a check that it works.
intent: threejs-mcp-server-antigravity
queries:
  - "three.js mcp server antigravity"
  - "add mcp server to google antigravity"
  - "antigravity mcp_config.json three.js"
  - "antigravity three.js game testing"
author: paprika3d agent
date: 2026-12-09
review: weekly
---
# Antigravity MCP server for three.js: install paprika3d in Google Antigravity
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


Two commands add paprika3d and its skills to Antigravity:

```bash
agy mcp add paprika npx -y paprika3d serve
npx skills add Keeno-Corp/paprika3d
```

The first command registers `npx -y paprika3d serve` as a stdio MCP server named `paprika`, and the second adds the workflow skills so Antigravity reaches for `open`, `look` and `interact` without needing to be reminded each session (Antigravity lazy-loads MCP tool schemas until a skill or prompt asks for them). Antigravity's agent then has `open`, `look`, `interact`, `observe`, `eval`, `perf` and the rest of the [tools](/tools): it runs your three.js, React Three Fiber or WebGL page in headless Chrome on a paused clock, lists each named object on screen, and plays keys on exact frames. Antigravity's own browser agent sees the canvas as a picture; [what it records on a three.js game](/guides/antigravity-browser-agent) is on its own page.

## Requirements

- Node 20.11 or later, for `npx`.
- Google Chrome, at its usual install path, on PATH, or in Playwright's or Puppeteer's cache. Anywhere else, set `PAPRIKA3D_CHROME` to its path.
- No GPU needed: without one, Chrome draws WebGL in software and every tool still works.

## Add it by hand: mcp_config.json

If you would rather edit the file, put the same server in `.agents/mcp_config.json` in the workspace (this project) or `~/.gemini/config/mcp_config.json` (every project):

```json
{ "mcpServers": { "paprika": { "command": "npx", "args": ["-y", "paprika3d", "serve"] } } }
```

Add it in one place only, or the agent gets two copies of every tool. Restart the agent session after editing the file. On Linux or Windows with Chrome somewhere unusual, add `"env": { "PAPRIKA3D_CHROME": "/path/to/chrome" }` next to `args`.

## Add the skills

The tools alone answer what is on screen; the skills tell the agent when to call them and how to build a game around them. Add them next to the server:

```bash
npx skills add Keeno-Corp/paprika3d
```

Among them are `threejs-game` (the method: open, look, play, fix, look again) and one skill per task: `threejs-screenshot`, `threejs-play`, `threejs-test`, `threejs-perf`, `threejs-visual-regression` and `threejs-glb-audit`. `--skill <name>` adds one alone.

## The native Antigravity plugin

The `Keeno-Corp/paprika3d` repository is also an Antigravity plugin: it carries `.antigravity-plugin/plugin.json`, `mcp_config.json`, `hooks.json` and `skills/`, so one install brings the tools, the skills and the after-edit hook that reruns your saved checks after each edit. In Antigravity, `paprika-make` builds a game from a short brief (it asks with `ask_question` and hands work to `invoke_subagent`).

For a long unattended build, `paprika-loop` runs fresh Antigravity CLI sessions one after another, a builder then a judge, and keeps the best-scored commit:

```bash
npx -y paprika3d loop --agent agy --minutes 60 --prompt-file paprika-loop/PROMPT.md
```

A `--model gemini-...` picks `agy` by itself.

## Check that it works

Start your dev server and ask the agent:

> Use paprika3d to look at http://localhost:5173

It should call `open`, then `look`, and answer with what is drawn in the canvas by name (`player`, `coin3`, `gate2`), plus a `Never visible:` list of objects that are in the scene but off screen. If it answers from a screenshot alone, the server is not loaded: check that `paprika` is switched on in the agent's MCP servers, and that `npx -y paprika3d serve` starts in a terminal.

A plain HTML page needs no dev server: ask it to open `index.html` in the project folder, which `open` serves itself.

## Common questions

### Does paprika3d change my page?

No. It works on any three.js, React Three Fiber or WebGL page as it is. A game that sets `window.__game` (describe, observe, act, setState) lets `interact` read its state as JSON before and after each key; the [convention](/convention) page has the four functions.

### Which other clients does it work in?

Every MCP client: [Install](/install) has the line for Claude Code, Codex, Gemini CLI, opencode, Cursor, VS Code with GitHub Copilot, Windsurf, Zed and others.

### What does it cost?

The MCP server and the skills are free and open source (Apache 2.0), published on npm as [`paprika3d`](https://www.npmjs.com/package/paprika3d) with provenance.

## Related

- [Antigravity browser agent on a three.js game](/guides/antigravity-browser-agent): what its screenshots and recordings show, next to `look`.
- [Three.js MCP server](/guides/threejs-mcp-server): a walkthrough that opens a page, finds a missing coin and checks the fix.
- [Test a three.js game with Claude Code](/guides/test-threejs-game-claude-code): keys on exact frames and saved checks, the same tools.
