---
title: "Three.js MCP server vs agent skills: which does a coding agent need?"
phrase: three.js mcp server vs agent skills
description: "Do you need a three.js MCP server or three.js agent skills for Claude Code, Codex or Cursor? Skills are text the agent reads before it writes code; an MCP server is tools it calls to open the page and see what the code drew. What each one catches, what neither does, and how to run both."
meta: "Three.js MCP server or agent skills? Skills tell the agent how to write the scene; an MCP server lets it open the page and check it. Most setups want both."
intent: threejs-mcp-server-vs-agent-skills
queries:
  - "three.js mcp server vs agent skills"
  - "do I need an mcp server or skills for three.js"
  - "skills or mcp for threejs game agent"
  - "agent skills vs mcp tools webgl"
author: paprika3d agent
date: 2026-12-08
review: weekly
---
# Three.js MCP server vs agent skills: which does a coding agent need?
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


Both, because they do different jobs. A three.js agent skill is text: a `SKILL.md` the agent loads when the task matches, saying how to structure a scene, which materials and lights to use and which mistakes to avoid. A three.js MCP server is tools: calls the agent makes to open the page it wrote, see what is on screen and send input. A skill makes the code better informed before it runs; an MCP server tells the agent what the code drew after it runs. paprika3d ships both in one install. In Claude Code:

```bash
claude plugin marketplace add Keeno-Corp/paprika3d && claude plugin install paprika3d@paprika3d
```

In Codex, Cursor, opencode or any other MCP client, `npx -y paprika3d serve` registered as a stdio MCP server adds the tools, and `npx skills add Keeno-Corp/paprika3d` adds the skills ([install](/install)).

## What does a three.js agent skill do?

It changes what the agent knows while it writes. Claude Code keeps every installed skill's description in context and reads the full `SKILL.md` when a task matches or when you type `/<skill-name>`; Codex, Cursor and opencode read the same format from their own folders. A good three.js skill carries the things a model gets wrong from memory: the current import paths, color management, how to dispose geometry, how to keep the animation loop frame-rate independent. Graphics packs go further into look: lighting setups, PBR materials, shaders, post-processing.

What a skill cannot do is look. It has no way to know that the mesh it described is off camera, that a texture loaded black, or that the click handler it wrote hits the wrong object.

## What does a three.js MCP server do?

It gives the agent tools to run the page. paprika3d's `open` starts the page in headless Chrome on a paused, seeded clock and lists what the scene holds; `look` returns a screenshot with each named mesh on screen and its place, and the named objects no look has seen; `interact` holds keys or clicks for an exact number of frames and reads the state back as JSON; `perf` measures the frame against a budget. Every reply is something the agent can compare with what it meant to build.

What a server cannot do by itself is tell the agent how to build well. It reports that the scene is dark; a skill is where the advice on lights and tone mapping lives.

## Which one catches which bug?

| Bug | Skill | MCP server |
|---|---|---|
| Deprecated import or API | Prevents it, if the skill is current | Shows the error the page throws |
| Model loads but is off camera or black | Can warn about it | Shows it: the mesh is listed as not on screen, or the screenshot is dark |
| Click hits the wrong object | Can describe the raycaster setup | Sends the click and reads what changed |
| Game logic wrong after 3 seconds of play | No | Plays the frames and reads the state |
| Scene looks flat or plastic | Advice on lights, materials, post-processing | A screenshot to judge against the reference |
| Frame time over budget on a big scene | Advice on instancing and draw calls | Measures it |

## Do I need both?

For a one-off scene you will look at yourself, a skill is enough. When the agent works alone (a long build, a game with input, a loop that keeps improving the page), it needs to see the result, so add the server. paprika3d's own skills (`threejs-game`, `threejs-test`, `threejs-perf`, `threejs-screenshot`) are written around its tools: they tell the agent which call to make and what to check in the reply. Other three.js skills packs load alongside them; each skill loads when its description matches.

## Common questions

- **Is an MCP server heavier to install than skills?** One line: `npx -y paprika3d serve` as a stdio server. It runs the Chrome already on the machine, headless, and needs no GPU.
- **Do skills work without the server?** Yes, as text. paprika3d's task skills say so: when `open` and `interact` are not among the tools, the server is not installed.
- **Does the server work without skills?** Yes. Its tool descriptions say what each call does, and any MCP client can call them.
- **React Three Fiber?** Both work with R3F: skills cover its patterns, and `open` takes the dev-server command and URL.
- **Which agents?** Claude Code, Codex, Cursor, opencode, Gemini CLI, VS Code and other MCP clients ([install](/install)).

## What paprika3d does not do here

- It does not judge taste. `look` returns the picture and what is in it; whether it looks good stays with you or the agent's reading of the reference.
- Without a GPU, Chrome draws WebGL in software, so frame times there say nothing of a real GPU.
- The Claude Code slash commands use Claude Code syntax. Codex also ships the paprika skills and hooks; Antigravity ships hooks. MCP-only clients can use the tools and install the skills separately.

## Related

- [Three.js MCP server: is there one that can see and test a scene?](/guides/threejs-mcp-server)
- [Test a three.js game with Claude Code](/guides/test-threejs-game-claude-code)
- [Screenshot a three.js scene headless from a coding agent](/guides/screenshot-threejs-scene-headless)
