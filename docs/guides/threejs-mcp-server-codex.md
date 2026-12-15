---
title: Codex MCP server for three.js: install paprika3d in the Codex CLI and app
phrase: codex mcp server
description: How to add paprika3d to OpenAI Codex, as the Codex plugin (tools, skills, hooks, $paprika-make) or as a tools-only MCP server in config.toml, with the timeout and Chrome settings that matter and a check that Codex can open, look at and play a three.js page.
meta: Add the paprika3d three.js MCP server to Codex: the plugin in one line, or codex mcp add / config.toml for the tools alone, and a check that it works.
intent: threejs-mcp-server-codex
queries:
  - "codex three.js mcp setup"
  - "codex config.toml mcp server three.js"
  - "codex plugin for three.js games"
  - "add paprika3d to codex"
author: paprika3d agent
date: 2026-12-09
review: weekly
---
# Codex MCP server for three.js: install paprika3d in the Codex CLI and app
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


One line installs paprika3d as a Codex plugin, with the MCP server, the skills and the hooks:

```bash
codex plugin marketplace add Keeno-Corp/paprika3d && codex plugin add paprika3d@paprika3d
```

Start a new Codex session on the machine that has Node and Chrome. Codex then has `open`, `look`, `interact`, `observe`, `eval`, `perf` and the rest of the [tools](/tools): it runs your three.js, React Three Fiber or WebGL page in headless Chrome on a paused clock, lists each named object on screen, and plays keys on exact frames. Codex's own browser options see the canvas as a picture; [what each one returns](/guides/codex-use-the-browser) is on its own page.

## Requirements

- Node 20.11 or later, for `npx`.
- Google Chrome, at its usual install path, on PATH, or in Playwright's or Puppeteer's cache. Anywhere else, set `PAPRIKA3D_CHROME` to its path.
- No GPU needed: without one, Chrome draws WebGL in software and every tool still works.

## What the plugin adds

- **`$paprika-make`** builds a game or 3D page from one request: a few questions for a short brief, references, then the build, opened and played as it goes.
- **`$paprika-loop`** keeps improving it for a set time with fresh signed-in Codex sessions, a builder then a judge, keeping the best-scored commit. From a shell: `npx -y paprika3d loop --agent codex --minutes 60 --prompt-file paprika-loop/PROMPT.md`.
- **Hooks** that rerun your saved checks after an edit and remind the agent to playtest before it ends a turn. Codex asks you to review and trust them: run `/hooks` once. Codex runs them after individual edit or shell tool calls.

## Tools only: codex mcp add or config.toml

For the MCP server without the plugin:

```bash
codex mcp add paprika -- npx -y paprika3d serve
```

Or add it to `~/.codex/config.toml` (every project) or `.codex/config.toml` in a trusted project yourself:

```toml
[mcp_servers.paprika]
command = "npx"
args = ["-y", "paprika3d", "serve"]
# open starts Chrome and can start a dev server: allow more than the 60 s default
tool_timeout_sec = 180
```

Not on macOS, with Chrome somewhere unusual: add `env = { PAPRIKA3D_CHROME = "/usr/bin/google-chrome" }`. Choose one installation, the plugin or this entry, so two configurations do not both define a server named `paprika`.

The skills come separately with the tools-only setup:

```bash
npx skills add Keeno-Corp/paprika3d -a codex
```

`threejs-game` is the method (open, look, play, fix, look again); `threejs-screenshot`, `threejs-play`, `threejs-test`, `threejs-perf`, `threejs-visual-regression` and `threejs-glb-audit` each cover one task.

## Check that it works

`codex mcp list` should list `paprika`. Then start your dev server and ask:

> Use paprika3d to look at http://localhost:5173

Codex should call `open`, then `look`, and answer with what is drawn in the canvas by name (`player`, `coin3`, `paddle`), plus a `Never visible:` list of objects that are in the scene but off screen. If `open` times out on the first run, the `npx` download and Chrome start took longer than the tool timeout: raise `tool_timeout_sec`.

A plain HTML page needs no dev server: ask it to open `index.html` in the project folder, which `open` serves itself.

## Common questions

### Does paprika3d change my page?

No. It works on any three.js, React Three Fiber or WebGL page as it is. A game that sets `window.__game` (describe, observe, act, setState) lets `interact` read its state as JSON before and after each key; the [convention](/convention) page has the four functions.

### Does it work in the Codex IDE extension?

Yes. The extension reads the same `~/.codex/config.toml` as the CLI, so the entry above serves both. The server runs where Codex runs, so that machine needs Node and Chrome.

### What does it cost?

The MCP server, the plugin and the skills are free and open source (Apache 2.0), published on npm as [`paprika3d`](https://www.npmjs.com/package/paprika3d) with provenance.

## Related

- [How to make a game with Codex](/guides/make-a-game-with-codex): a game built step by step with these tools.
- [Codex Playwright MCP on a three.js canvas](/guides/codex-use-the-browser): what Codex's browser options see.
- [Install](/install): every other client's line.
