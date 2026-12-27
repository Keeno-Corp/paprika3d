---
title: OpenCode MCP server for three.js games: add paprika3d to opencode.json
phrase: opencode mcp server
description: How to add paprika3d to OpenCode as a local MCP server, with opencode mcp add or an entry under mcp.servers in opencode.json, the skills for OpenCode, the timeout and Chrome settings that matter, and a check that OpenCode can open, look at and play a three.js game.
meta: Add the paprika3d three.js MCP server to OpenCode: opencode mcp add or an opencode.json example, the skills, and a check that it plays your game.
intent: threejs-mcp-server-opencode
queries:
  - "opencode three.js game"
  - "opencode mcp server for games"
  - "opencode.json mcp server example"
  - "make a three.js game with opencode"
author: paprika3d agent
date: 2026-12-17
review: weekly
---
# OpenCode MCP server for three.js games: add paprika3d to opencode.json
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


Two commands add paprika3d and its workflow skills to OpenCode:

```bash
opencode mcp add paprika -- npx -y paprika3d serve
npx skills add Keeno-Corp/paprika3d -a opencode
```

Start a new OpenCode session on the machine that has Node and Chrome. Pairing the skills with the MCP server teaches OpenCode the open-look-interact-test loop automatically. OpenCode then has `open`, `look`, `interact`, `observe`, `eval`, `perf` and the rest of the [tools](/tools): it runs your three.js, React Three Fiber or WebGL game in headless Chrome on a paused clock, lists each named object on screen, and plays keys on exact frames. Every other client's line is on the [install page](/install?ref=IN-opencode).

## Requirements

- Node 20.11 or later, for `npx`.
- Google Chrome, at its usual install path, on PATH, or in Playwright's or Puppeteer's cache. Anywhere else, set `PAPRIKA3D_CHROME` to its path.
- No GPU needed: without one, Chrome draws WebGL in software and every tool still works.

## opencode.json example

The same server by hand goes in `opencode.json` (or `opencode.jsonc`) in the project, or in `~/.config/opencode/opencode.json` for every project. Servers sit under `mcp.servers`, and `command` is the program and its arguments as one array:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "paprika": {
        "type": "local",
        "command": ["npx", "-y", "paprika3d", "serve"],
        "environment": { "PAPRIKA3D_CHROME": "/usr/bin/google-chrome" }
      }
    }
  }
}
```

Leave out `environment` when Chrome is at its usual path. Older OpenCode versions put server names directly under `mcp` (`"mcp": { "paprika": { "type": "local", "command": [...] } }`); OpenCode's [MCP documentation](https://opencode.ai/docs/mcp-servers/) gives the layout for the version you run. `timeout` is in milliseconds; the default for starting a server is half a minute, which covers the first `npx` download on most connections. Choose one place for the entry, so the project and the global file do not both define a server named `paprika`.

## The skills for OpenCode

The tools say what they do; the skills say when to call them. OpenCode loads Agent Skills from `.opencode/skills`, `.claude/skills` and `.agents/skills` in the project:

```bash
npx skills add Keeno-Corp/paprika3d -a opencode
```

`threejs-game` is the method (open, look, play, fix, look again); `threejs-screenshot`, `threejs-play`, `threejs-test`, `threejs-perf`, `threejs-visual-regression` and `threejs-glb-audit` each cover one task. One line in the project's `AGENTS.md` (OpenCode's `/init` writes it) makes the check part of every change: "After changing the game, use the paprika tools to open it, look at it and play the part that changed."

## Check that it works

`opencode mcp list` should list `paprika`, and `/mcps` in the terminal interface shows it connected. Then start your dev server and ask:

> Use paprika3d to look at http://localhost:5173

OpenCode should call `open`, then `look`, and answer with what is drawn in the canvas by name (`player`, `coin3`, `paddle`), plus a `Never visible:` list of objects that are in the scene but off screen. A plain HTML page needs no dev server: ask it to open `index.html` in the project folder, which `open` serves itself.

## Make a three.js game with OpenCode

With the server and the skills in, one request is enough to start: "Make a small three.js game where a ball rolls through a maze, then open it, look at it and play it." OpenCode writes the page, calls `open` and `look` to see what it drew, and calls `interact` to press the arrow keys on set frames and read what moved. When the ball goes through a wall or the camera shows only the floor, the reply says so by object name, and the agent fixes it before it tells you it is done. A game that sets `window.__game` (describe, observe, act, setState) lets `interact` read its state as JSON before and after each key; the [convention](/convention) page has the four functions.

## Common questions

### Does paprika3d change my page?

No. It works on any three.js, React Three Fiber or WebGL page as it is.

### Does OpenCode have a browser of its own?

Its docs list no browser tool. Playwright MCP, added the same way, reads a page's document, which on a three.js game is one `<canvas>`; [OpenCode browser tools for a three.js game](/guides/opencode-browser) shows what paprika3d returns instead, on a foosball table.

### What does it cost?

The MCP server and the skills are free and open source (Apache 2.0), published on npm as [`paprika3d`](https://www.npmjs.com/package/paprika3d) with provenance.

## Related

- [OpenCode browser tools for a three.js game](/guides/opencode-browser): the replies of open, look and interact on a small game.
- [Codex MCP server for three.js](/guides/threejs-mcp-server-codex) and [Cursor](/guides/threejs-mcp-server-cursor): the same setup in other clients.
- [Install](/install?ref=IN-opencode): every other client's line.
