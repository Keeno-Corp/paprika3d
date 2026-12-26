---
title: VS Code MCP server for three.js: add paprika3d to GitHub Copilot's agent
phrase: vs code mcp server for three.js
description: How to add the paprika3d three.js MCP server to VS Code for GitHub Copilot's Agent, with .vscode/mcp.json, code --add-mcp or MCP: Add Server, the skills and an AGENTS.md line, and a check that Copilot can open, look at and play a three.js page.
meta: Add the paprika3d three.js MCP server to VS Code and GitHub Copilot: one mcp.json entry or code --add-mcp, the skills, and a check that it works.
intent: threejs-mcp-server-vscode-copilot
queries:
  - "three.js mcp server vs code"
  - "add three.js mcp server to vs code mcp.json"
  - "vs code copilot mcp server three.js setup"
  - "paprika3d vs code"
author: paprika3d agent
date: 2026-12-17
review: weekly
---
# VS Code MCP server for three.js: add paprika3d to GitHub Copilot's agent
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


One line adds paprika3d to VS Code as an MCP server that Copilot's agent can call in every workspace:

```bash
code --add-mcp '{"name":"paprika","command":"npx","args":["-y","paprika3d","serve"]}'
```

Open the Copilot Chat view, pick **Agent** in the agent picker, and Copilot has `open`, `look`, `interact`, `observe`, `eval`, `perf` and the rest of the [tools](/tools): it runs your three.js, React Three Fiber or WebGL page in headless Chrome on a paused clock, lists each named object on screen with its share of the picture, and plays keys on exact frames. Every client's setup is on the [install page](/install?ref=IN-vscode).

## Requirements

- VS Code with GitHub Copilot signed in, and the Chat view set to **Agent**: only the agent calls MCP tools.
- Node 20.11 or later, for `npx`.
- Google Chrome, at its usual install path, on PATH, or in Playwright's or Puppeteer's cache. Anywhere else, set `PAPRIKA3D_CHROME` to its path.
- No GPU needed: without one, Chrome draws WebGL in software and every tool still works.

## One project: .vscode/mcp.json

To share the server with everyone who opens the repository, put it in `.vscode/mcp.json` at the project root. VS Code's file uses `servers`, not the `mcpServers` key that Cursor and Claude Desktop use:

```json
{
  "servers": {
    "paprika": {
      "type": "stdio",
      "command": "npx",
      "args": ["-y", "paprika3d", "serve"]
    }
  }
}
```

With Chrome somewhere unusual, add `"env": { "PAPRIKA3D_CHROME": "/usr/bin/google-chrome" }` to the entry. Choose one place for it, this file or the user-wide entry from `code --add-mcp`, so two configurations do not both start a server named `paprika`.

## From the Command Palette

Without a terminal: open the Command Palette (Ctrl+Shift+P, or Cmd+Shift+P on a Mac), run **MCP: Add Server**, choose **Command (stdio)**, enter `npx -y paprika3d serve` and give it the ID `paprika`. Then pick where it goes: the workspace, or global for every folder. [How to make a game with Copilot](/guides/make-a-game-with-copilot) walks through these steps on a first game.

The server is a command that runs on your computer, so VS Code asks you to trust it the first time it starts. **MCP: List Servers** shows whether `paprika` is running and lets you start, stop or read its output.

## Skills and a standing instruction

The skills are short instruction files that tell an agent when to use each tool and how to read its replies. In the project folder:

```bash
npx skills add Keeno-Corp/paprika3d -a github-copilot
```

They go to `.agents/skills`, one of the folders Copilot reads skills from. `threejs-game` is the method (open, look, play, fix, look again); `threejs-screenshot`, `threejs-play`, `threejs-test`, `threejs-perf`, `threejs-visual-regression` and `threejs-glb-audit` each cover one task.

Copilot also follows `AGENTS.md` (or `.github/copilot-instructions.md`) in the project, so one line there covers every request:

```text
After each change to the game, open it with the paprika tools, look at it and play the part that changed.
```

## Check that it works

Start your dev server and ask the agent:

> Use the paprika tools to look at http://localhost:5173. Do not change files.

Copilot should call `open`, then `look`, and answer with what is drawn in the canvas by name (`player`, `coin3`, `paddle`), plus a `Never visible:` list of objects that are in the scene but off screen. Expand the tool call in the chat to read the whole reply. If the tools are missing, open the tools picker in the chat input and check that the `paprika` tools are ticked.

A plain HTML page needs no dev server: ask it to open `index.html` in the project folder, which `open` serves itself.

## Common questions

### How is this different from VS Code's own browser tools?

VS Code's browser tools and Playwright MCP see a three.js canvas as one image element: they can screenshot it but cannot say what is in it or which object moved. paprika3d reads the scene itself, so `look` names the objects on screen and `interact` can trace a value such as `player.position.x` frame by frame while it presses keys. [Playwright vs paprika3d](/guides/playwright-vs-paprika3d) compares the two on the same page.

### Does it work with Cline or Roo Code in VS Code?

Yes, but those extensions keep their own MCP settings files, not `.vscode/mcp.json`. [Add the three.js MCP server to any client](/guides/add-threejs-mcp-server-to-any-client) lists each file.

### Does paprika3d change my page?

No. It works on any three.js, React Three Fiber or WebGL page as it is. A game that sets `window.__game` (describe, observe, act, setState) lets `interact` read its state as JSON before and after each key; the [convention](/convention) page has the four functions.

### What does it cost?

The MCP server and the skills are free and open source (Apache 2.0), published on npm as [`paprika3d`](https://www.npmjs.com/package/paprika3d) with provenance. Copilot itself has a free plan and paid ones.

## Related

- [How to make a game with Copilot](/guides/make-a-game-with-copilot): a three.js game built step by step in VS Code with these tools.
- [Codex MCP server for three.js](/guides/threejs-mcp-server-codex): the same setup for OpenAI Codex.
- [Install](/install?ref=IN-vscode): every other client's line.
