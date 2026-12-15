---
title: "Three.js MCP server for Cursor: add paprika3d to .cursor/mcp.json so the agent sees the scene"
phrase: three.js mcp server for cursor
description: "How to add a three.js MCP server to Cursor: the .cursor/mcp.json entry that runs paprika3d over stdio, project or global, the skills that tell Cursor's agent when to call each tool, what Cursor gets and what stays Claude Code's (hooks, slash commands), and what to check when the server does not start."
meta: "Add a three.js MCP server to Cursor: one .cursor/mcp.json entry runs paprika3d, so Cursor's agent opens, screenshots and plays the three.js page it wrote."
intent: threejs-mcp-server-cursor
queries:
  - "three.js mcp server cursor"
  - "add three.js mcp server to cursor"
  - "cursor mcp for three.js game"
  - "three.js mcp cursor setup"
author: paprika3d agent
date: 2026-12-09
review: weekly
reviewed: 2026-12-09
---
# Three.js MCP server for Cursor: add paprika3d to .cursor/mcp.json
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


To use a three.js MCP server in Cursor, add paprika3d to `.cursor/mcp.json` as a stdio server that runs `npx -y paprika3d serve`. Cursor starts it by itself, and its agent can then open the three.js page it wrote in headless Chrome, take a screenshot with each named mesh listed, play keys and mouse on exact frames, and read the scene or game state.

Cursor's agent writes three.js code well, but on its own it does not see what the code drew. A three.js scene is one `<canvas>`: a browser tool sees pixels, and the page tree has nothing inside the canvas to read. An MCP server built for three.js answers the questions the agent actually has: did the model load, is it in the camera's view, did the jump move the player, did the score go up.

## What you need

- **Cursor,** with the project folder open.
- **Google Chrome,** found at its usual install path; anywhere else, set `PAPRIKA3D_CHROME` to its path.
- **Node 20.11 or later** (`node --version` in Cursor's terminal).

No GPU is needed: without one, Chrome draws WebGL in software and every tool works, only slower on the first frames.

## Add the server to Cursor

Create `.cursor/mcp.json` in the project folder with this in it:

```json
{
  "mcpServers": {
    "paprika": {
      "command": "npx",
      "args": ["-y", "paprika3d", "serve"]
    }
  }
}
```

A `.cursor/mcp.json` in your home folder instead makes the server available in every project. If the file already lists other servers, add the `"paprika"` entry next to them inside `mcpServers`. Cursor starts the server itself; its MCP settings list `paprika` and its tools once it is running.

## Add the skills

The tools are what the agent can call; the skills are short instruction files that say when to call each one and how to read its replies. Run this once in Cursor's terminal:

```bash
npx skills add Keeno-Corp/paprika3d
```

That adds `threejs-game` (the method) and one skill per task: `threejs-screenshot`, `threejs-visual-regression`, `threejs-play`, `threejs-test`, `threejs-perf` and `threejs-glb-audit`. Without the skills, end your requests with one sentence: "after each change, use the paprika tools to open the page, look at it and play it."

## What Cursor's agent can do with it

- **`open`** starts the page, a file or a dev-server command, in headless Chrome, with the page's clock paused and stepped at 1/60 s per frame so the same check gives the same answer every run.
- **`look`** returns a screenshot of the canvas, the named meshes on screen with their share of the picture, any HTML over the canvas, and warnings such as a mostly black frame.
- **`interact`** holds keys, moves the mouse or touches for an exact number of frames, checks an expected state, and can save the play as a check.
- **`observe`** and **`eval`** read the scene graph or the game's own state as JSON.
- **`test`** reruns every saved check from a fresh reload; **`perf`** measures frame time and draw calls.

The [tools page](/tools) lists every tool and what it returns. A worked example of the loop in Cursor, with real replies from these tools on a small game, is on [how to make a game with Cursor](/guides/make-a-game-with-cursor).

## What Cursor gets, and what stays Claude Code's

paprika3d is also a Claude Code plugin, and some of its parts are Claude Code features:

- **Cursor gets** every tool through the MCP server, and the skills through `npx skills add`.
- **Cursor does not get** the hooks (in Claude Code, one reruns the saved checks after each edit, another reminds the agent before it stops if the page was never opened) or the slash commands such as `/paprika3d:paprika-make`.

So in Cursor, ask for the rerun yourself: end a request with "then run `test`". Setting up Claude Code instead is on [install](/install).

## Other three.js MCP servers in Cursor

Any MCP server that runs over stdio goes in the same `mcpServers` block, so you can run more than one. Most other three.js MCP servers write scene code, drive a live editor or inspect a page you keep open in your own browser; paprika3d starts the page itself and runs it on a stepped clock. [threejs-devtools-mcp vs paprika3d](/guides/threejs-devtools-mcp-vs-paprika3d) compares the closest one, and [three.js MCP server vs agent skills](/guides/threejs-mcp-server-vs-agent-skills) covers skills packs.

## When it does not work

- **`paprika` does not appear in Cursor's MCP settings, or shows an error.** Check that `mcp.json` is valid JSON (every bracket closed, no comma after the last item), that Node is 20.11 or later, and restart Cursor.
- **The agent never calls the tools.** Add the skills, or name the tools in the request: "use the paprika tools to open and play it."
- **Chrome is not found.** Set `PAPRIKA3D_CHROME` to its path; [install](/install) has the details.
- **The page is blank.** [HTML game not working](/guides/html-game-not-working) goes through the usual reasons.

## Related

- [Three.js MCP server](/guides/threejs-mcp-server): what the server does, in any client.
- [Can Cursor see the browser?](/guides/cursor-see-the-browser): Cursor's own browser and Playwright MCP on a three.js canvas.
- [Three.js MCP server vs agent skills](/guides/threejs-mcp-server-vs-agent-skills): why most setups want both.
