---
title: "How to connect three.js to Claude Code: plugin, MCP server or skills"
phrase: how to connect three.js to claude code
description: "How to connect three.js to Claude Code so it can see and test the scene it writes: the paprika3d plugin (tools, skills and hooks in two commands), the MCP server alone, or skills alone; what each one gives Claude, which to pick, and the first request to type for a three.js game."
meta: "Connect three.js to Claude Code: the paprika3d plugin gives Claude an MCP server, skills and hooks, so it opens, screenshots and plays its three.js game."
intent: connect-threejs-to-claude-code
queries:
  - "how to connect three.js to claude code"
  - "claude code threejs mcp"
  - "three.js mcp for claude"
  - "claude code three.js game"
author: paprika3d agent
date: 2026-12-09
review: weekly
reviewed: 2026-12-09
---
# How to connect three.js to Claude Code: plugin, MCP server or skills
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


To connect three.js to Claude Code, install the paprika3d plugin: `claude plugin marketplace add Keeno-Corp/paprika3d`, then `claude plugin install paprika3d@paprika3d`. It gives Claude a three.js MCP server (tools that open the page in headless Chrome, screenshot the canvas with each named mesh, play inputs on exact frames and read game state), skills that say when to use them, and hooks that rerun saved checks after each edit.

Claude Code already writes three.js. What it cannot do on its own is see the result: a three.js scene is one `<canvas>`, so reading the code says what Claude meant, not whether the model loaded, the camera points at it, or the jump works. Connecting three.js to Claude Code means giving it a way to run the page and check.

## Three ways, and which to pick

| | What Claude gets | Command |
|---|---|---|
| **Plugin** (recommended) | MCP tools, skills, after-edit and before-stop hooks, `/paprika3d:paprika-make` | `claude plugin marketplace add Keeno-Corp/paprika3d` then `claude plugin install paprika3d@paprika3d` |
| **MCP server only** | The tools, no skills or hooks | Register `npx -y paprika3d serve` as a stdio MCP server |
| **Skills only** | Instructions for writing and checking three.js, no tools to run the page | `npx skills add Keeno-Corp/paprika3d` |

The plugin is the one to pick in Claude Code: it is the same server plus the parts that make Claude use it without being asked. The MCP-server-only setup works with clients such as Cursor; Codex can also use the native plugin ([install](/install) has each client's line). Skills alone tell Claude how to write the scene but leave it unable to open the page; [three.js MCP server vs agent skills](/guides/threejs-mcp-server-vs-agent-skills) goes through the difference.

## What you need

- **Claude Code 2.1.118 or later** for the plugin's after-edit hook.
- **Google Chrome,** found at its usual install path; anywhere else, set `PAPRIKA3D_CHROME` to its path.
- **Node 20.11 or later.**

No GPU is needed: Chrome draws WebGL in software without one.

## Install the plugin

```bash
claude plugin marketplace add Keeno-Corp/paprika3d
claude plugin install paprika3d@paprika3d
```

Start a new Claude Code session afterwards. The tools' full names start `mcp__plugin_paprika3d_paprika__`; `/mcp` lists the server and its tools.

## What Claude does with it

- **`open`** runs the page, a file or a dev-server command, in headless Chrome with the clock paused and stepped at 1/60 s per frame, so a check gives the same answer every run.
- **`look`** returns a screenshot of the canvas with the named meshes on screen, any HTML over it, and warnings such as a mostly black frame.
- **`interact`** holds keys, moves the mouse or touches for an exact number of frames, checks an expected state and can save the play as a check.
- **`observe`** and **`eval`** read the scene graph or the game's own state; **`test`** reruns the saved checks; **`perf`** measures frame time and draw calls.

The `threejs-game` skill, which Claude loads by itself, says when to call each one. The after-edit hook reruns the saved checks after each edit and speaks only when one starts or stops failing, and can note after the first page edit that Claude has not opened it. The stop hook reports unchecked changes or new faults on a page the session opened. The [tools page](/tools) lists every tool.

## The first request

To build a three.js game from an idea, use the plugin's command:

```text
/paprika3d:paprika-make a small three.js game about a frog on a skateboard
```

It asks a few questions for a short brief, gathers references, writes the design sheets and builds the page, opening and playing it as it goes; [how it works](/how-it-works) says what each stage writes. To fix or extend a three.js page you already have, just ask Claude in plain words: the skill tells it to open the page and look before and after the change.

A full walk-through for someone who has never used a terminal, with the lines of Claude's replies to read, is on [how to make a game with Claude Code](/guides/make-a-game-with-claude-code). Testing an existing game with saved checks is on [test a three.js game with Claude Code](/guides/test-threejs-game-claude-code).

## When it does not work

- **`/mcp` does not list `paprika`.** Start a new session after installing, and check `node --version` is 20.11 or later.
- **Chrome is not found.** Set `PAPRIKA3D_CHROME` to its path; [install](/install) has the details.
- **The page is blank or black.** `look` says so; [HTML game not working](/guides/html-game-not-working) goes through the usual reasons.

## Related

- [Three.js MCP server](/guides/threejs-mcp-server): what the server does, in any client.
- [Claude Code plugins for game development](/guides/claude-code-plugins-for-game-development).
- [Can Claude Code see the browser?](/guides/claude-code-see-the-browser): Claude in Chrome and Playwright MCP on a three.js canvas.
