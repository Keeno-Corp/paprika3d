---
title: "Three.js skill comparison: skills packs and MCP servers side by side"
phrase: three.js skill comparison
description: "A dated comparison of the three.js agent skills packs and MCP servers that search ranks first in December 2026: CloudAI-X threejs-skills, Threejs Awesome Graphics Agent Skills, threejs-devtools-mcp, threepilot-mcp and paprika3d. What each one is, how it installs, whether the agent can see and test the page, and where each is the better pick."
meta: "Three.js skill comparison: CloudAI-X threejs-skills, Awesome Graphics, threejs-devtools-mcp, threepilot-mcp and paprika3d, with install lines and fit."
intent: threejs-skills-mcp-servers-compared
queries:
  - "three.js skill comparison"
  - "three.js skills and mcp servers compared"
  - "paprika3d vs threepilot-mcp"
  - "paprika3d vs CloudAI-X threejs-skills"
author: paprika3d agent
date: 2026-12-09
review: weekly
---
# Three.js skill comparison: skills packs and MCP servers side by side
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


There are two kinds of three.js add-on for a coding agent, and the tools people compare are usually one of each. A skills pack is text the agent reads before it writes: current API, patterns, mistakes to avoid. An MCP server is tools the agent calls after it writes: open the page, see what it drew, send input, measure it. This page compares the five that Exa ranked highest on 2026-12-09 for "three.js agent skills", "three.js MCP server" and "three.js Claude Code plugin": two skills packs (CloudAI-X threejs-skills and Threejs Awesome Graphics Agent Skills) and three MCP servers (threejs-devtools-mcp, threepilot-mcp and paprika3d). The short version: a skills pack and a server do different jobs and run together; among the servers, threejs-devtools-mcp is built for live tweaks in a tab you keep open, threepilot-mcp for starters and finished exports, and paprika3d for an agent that builds, plays and re-tests a game on its own.

Everything about the other projects below comes from their own README or npm page as read on 2026-12-09; threejs-devtools-mcp is the one we also ran ourselves, in [threejs-devtools-mcp vs paprika3d](/guides/threejs-devtools-mcp-vs-paprika3d). If something here is out of date, the project's README wins.

## At a glance

| | Kind | What it gives the agent | Sees and tests the page | Install (Claude Code) | License |
|---|---|---|---|---|---|
| [CloudAI-X/threejs-skills](https://github.com/CloudAI-X/threejs-skills) | Skills pack | API reference skills for three.js r186, React Three Fiber 9 and gltf-transform: fundamentals, geometry, materials, lighting, textures, animation, loaders, shaders, post-processing, interaction, performance, R3F, asset pipeline, each with a Common Mistakes list | No (it is text) | `npx skills add cloudai-x/threejs-skills` | MIT |
| [Threejs Awesome Graphics Agent Skills](https://github.com/scottstts/Threejs-Awesome-Graphics-Agent-Skills) | Skills pack (npm `threejs-awesome-graphics-agent-skills`) | Graphics-quality skills with an example library: camera direction, procedural materials, geometry, vegetation, terrain, ocean, water, atmosphere, clouds and more; it skips API basics on purpose | No (text and examples) | `npx threejs-awesome-graphics-agent-skills@latest install --agent claude-code` | MIT AND GPL-3.0-only (npm) |
| [threejs-devtools-mcp](https://github.com/DmitriyGolub/threejs-devtools-mcp) | MCP server | Scene tree, materials, shaders, textures, lights; live previews in your browser tab returned as code by `pending_changes`; `web_audit`; `capture_frames` | Inspects and screenshots the tab you keep open; no keyboard tool among its tools (our run) | `claude mcp add threejs-devtools-mcp -- npx threejs-devtools-mcp` | MIT |
| [threepilot-mcp](https://github.com/MarkusMeyer1/threepilot-mcp) | MCP server | Starters (`create`), version-matched `docs` and `lint`, `open`, `look`, `eval`, `interact`, `perf`, CC0 `assets`, and `export` to MP4, GIF, PNG or one HTML file | Yes: opens the page in Chrome or Edge, plays it with keyboard, mouse and touch, saves the steps as a test | `claude mcp add threepilot-mcp -- npx -y threepilot-mcp` | MIT |
| [paprika3d](https://github.com/Keeno-Corp/paprika3d) | MCP server and Claude Code plugin with skills | `open`, `look`, `interact`, `observe`, `feel`, `perf`, `test`, `eval`, model search and modelling tools, plus skills and commands for a game from references to a published link | Yes: headless Chrome on a paused clock stepped one frame at a time; `interact` saves a play that `test` reruns after each edit | `claude plugin marketplace add Keeno-Corp/paprika3d` then `claude plugin install paprika3d@paprika3d` | Apache-2.0 |

Two related projects show up on the same searches: [ZenoLab-gif/claude-code-threejs-skills](https://github.com/ZenoLab-gif/claude-code-threejs-skills) is a fork of CloudAI-X threejs-skills packaged as a Claude Code plugin (`claude plugin install threejs-skills@claude-code-threejs-skills`), and paprika3d's own [three.js skills guide](/guides/threejs-skills-for-claude-code) covers skills packs in more depth.

## Skills packs: what they are better at

**CloudAI-X threejs-skills** is the pack to add when the agent writes three.js from memory and gets the API wrong. Its README lists the renames a model trained on older releases still reaches for (`RGBELoader` to `HDRLoader`, `Clock` to `Timer`) and says every import path and class in its examples was checked against the published `three@0.186.1`. It installs in one line with the skills CLI. paprika3d's skills are not an API reference; they tell the agent which tool to call and what to check in the reply, so the two load side by side.

**Threejs Awesome Graphics Agent Skills** is the pack for look. It goes deep on specific effects (a spectral ocean, volumetric clouds, vegetation, procedural architecture) and ships an example library so the agent sees a working implementation, not just advice. Its installer targets many agents by name (Codex, Claude Code, Cursor, GitHub Copilot, Antigravity, opencode and others), and it ships often on npm. paprika3d has no recipe library of this kind; `look` and `reference` show the agent how far its picture is from the target, and a graphics pack is where the recipe for closing the gap lives.

What neither pack does is open the page. A skill can warn that a model may load black or off camera; it has no way to tell the agent that this one did.

## MCP servers: what each one is better at

**threejs-devtools-mcp** fits when you keep the dev server and the browser open and direct the agent yourself. It attaches to your tab through a bridge, lets the agent try a material, light or camera change live, and `pending_changes` returns the kept changes as plain three.js and React Three Fiber code. Its `web_audit` checks a site canvas for pixel ratio, idle rendering, texture size, shadows and colour space, and `capture_frames` records smooth frames for a promo clip. It has the largest tool set of the three servers. Our side-by-side run of it on the same page is in [threejs-devtools-mcp vs paprika3d](/guides/threejs-devtools-mcp-vs-paprika3d).

**threepilot-mcp** is the closest to paprika3d in shape: it opens the page, says what is on screen and why an object is not visible, plays it with input and saves the steps as a test. Where it goes further: `create` writes a working starter (scene, website hero, product viewer, platformer, social-video loop), `docs` and `lint` answer from the three.js version the project installs, and `export` hands over an MP4, GIF, PNG sequence, one offline HTML file or an itch.io zip. Its README says it runs with no account, no API key and no telemetry on the Chrome or Edge already installed. Its repository was created in December 2026, so it has the shortest track record here.

**paprika3d** fits when the agent works alone on a game. The page runs on a paused clock stepped 1/60 s per frame, so holding a key for 90 frames gives the same result on every run and a saved check passes or fails the same way in CI; `interact` replies with what changed in the game's own state (`window.__game`), `feel` reports the shake, flashes and pops after a hit, and `test` reruns every saved play after an edit (the Claude Code plugin's after-edit hook does it on its own). Around the tools, the plugin adds skills and commands that take a game from references and a design doc to a playtested build and a published link, a hosted model library behind `asset_search`, and a modelling scene in `model_run`. What it leaves to others: live tweaks in your own tab (threejs-devtools-mcp), export to video files and an itch.io zip (threepilot-mcp), and an API or graphics recipe library (the skills packs).

## Which one should I install?

- **The agent writes three.js that uses old APIs:** a skills pack, CloudAI-X threejs-skills first.
- **The scene works but looks plain:** Threejs Awesome Graphics Agent Skills for recipes, plus a server so the agent can see the result.
- **You art-direct a scene in your own browser with the agent beside you:** threejs-devtools-mcp.
- **You want a starter and a video or one-file export at the end:** threepilot-mcp.
- **The agent should build, play and re-test a game without you watching:** paprika3d.

Skills packs and one server run together without conflict. Two servers can be registered in the same client too; each starts its own browser.

## Common questions

- **Is a skills pack enough on its own?** For a scene you will look at yourself, often yes. When the agent has to know whether its code worked, it needs a server that opens the page ([three.js MCP server vs agent skills](/guides/threejs-mcp-server-vs-agent-skills)).
- **Do these work outside Claude Code?** Yes. The skills packs install into Codex, Cursor and other agents' skill folders, and all three servers are stdio MCP servers started with `npx`; for paprika3d that is `npx -y paprika3d serve` ([install](/install)).
- **How was this ranked and dated?** The five projects are the top non-directory results in Exa on 2026-12-09 for the three searches named at the top. The page is reviewed weekly; versions move fast, so check each README before you rely on a detail.

## Related

- [threejs-devtools-mcp vs paprika3d: two three.js MCP servers side by side](/guides/threejs-devtools-mcp-vs-paprika3d)
- [Three.js MCP server vs agent skills: which does a coding agent need?](/guides/threejs-mcp-server-vs-agent-skills)
- [three.js skills for Claude Code, Codex and Cursor](/guides/threejs-skills-for-claude-code)
- [Three.js MCP server: is there one that can see and test a scene?](/guides/threejs-mcp-server)
