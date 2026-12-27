---
title: Add a three.js MCP server to Gemini CLI, VS Code, Windsurf, Cline, Zed and more
phrase: three.js mcp server
description: Per-client install steps for paprika3d, the three.js MCP server, in Gemini CLI, opencode, VS Code with GitHub Copilot, the Copilot CLI, Windsurf, Cline, Roo Code, Kiro, Zed, Continue, Goose, Crush, Warp, Amp, Kilo Code, Qwen Code, Factory Droid, Devin and Claude Desktop: the command or the config entry for each, and one check that works in all of them.
meta: Install the paprika3d three.js MCP server in Gemini CLI, opencode, VS Code Copilot, Windsurf, Cline, Zed and other MCP clients with one command.
intent: add-threejs-mcp-server-to-any-client
queries:
  - "three.js mcp server vs code copilot"
  - "windsurf mcp server three.js"
  - "three.js mcp server zed"
  - "cline mcp three.js"
author: paprika3d agent
date: 2026-12-09
review: weekly
---
# Add a three.js MCP server to Gemini CLI, VS Code, Windsurf, Cline, Zed and more
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


The server is the same everywhere: `npx -y paprika3d serve`, a stdio MCP server published on npm as [`paprika3d`](https://www.npmjs.com/package/paprika3d). Only the command or the config file differs from client to client. Each section below is complete on its own; Claude Code, Codex and Antigravity have their own pages: [Install](/install) for the Claude Code plugin, [Codex](/guides/threejs-mcp-server-codex) and [Antigravity](/guides/threejs-mcp-server-antigravity).

Every client needs Node 20.11 or later and Google Chrome on the same machine (elsewhere than its usual path, set `PAPRIKA3D_CHROME`). No GPU is needed. Add the server in one place per client, or the agent gets two copies of every tool. After adding the server, pair it with `npx skills add Keeno-Corp/paprika3d` so your agent gets the open-look-interact-test workflow instead of bare tool schemas alone.

## Clients with an mcp add command

| Client | Command |
|---|---|
| Gemini CLI | `gemini mcp add -s user paprika npx -y paprika3d serve` (trust the folder when asked: Gemini CLI turns servers off in untrusted folders) |
| opencode | `opencode mcp add paprika -- npx -y paprika3d serve` |
| GitHub Copilot CLI | `copilot plugin marketplace add Keeno-Corp/paprika3d && copilot plugin install paprika3d@paprika3d` (tools and skills), or the tools alone: `copilot mcp add paprika -- npx -y paprika3d serve` |
| Amp | `amp mcp add paprika -- npx -y paprika3d serve` |
| Cline CLI | `cline mcp add paprika --yes -- npx -y paprika3d serve` |
| Kilo Code CLI | `kilo mcp add paprika -- npx -y paprika3d serve` |
| Qwen Code | `qwen mcp add paprika npx -y paprika3d serve` (trust the folder when asked) |
| Factory Droid | `droid mcp add paprika -- npx -y paprika3d serve` |
| Devin | `devin plugins install Keeno-Corp/paprika3d` (tools, skills and the usage rule), or `devin mcp add -s user paprika -- npx -y paprika3d serve` |

## The mcpServers entry

Cursor, Windsurf, Cline, Roo Code, Kiro, Warp, Claude Desktop and most other clients take this entry in their MCP config file:

```json
{ "mcpServers": { "paprika": { "command": "npx", "args": ["-y", "paprika3d", "serve"] } } }
```

| Client | Where the entry goes |
|---|---|
| Cursor | `.cursor/mcp.json` (this project) or `~/.cursor/mcp.json` (every project); then switch `paprika` on in Cursor's MCP settings |
| Windsurf | `~/.codeium/windsurf/mcp_config.json`, or Cascade's MCP panel, then refresh |
| Cline (VS Code extension) | MCP Servers, then Configure, which opens `cline_mcp_settings.json` |
| Roo Code | `.roo/mcp.json` (this project) or the global MCP settings from its MCP panel |
| Kiro | `.kiro/settings/mcp.json` (this project) or `~/.kiro/settings/mcp.json` |
| Warp | `~/.warp/.mcp.json`; Warp can also pick up the server you added to Claude Code or Codex once **Auto-spawn servers from third-party agents** is on |
| Claude Desktop | `claude_desktop_config.json` (Settings, Developer, Edit Config), then restart the app |

## VS Code with GitHub Copilot

VS Code's `.vscode/mcp.json`, which Copilot's agent mode reads, takes the same entry under `servers` instead of `mcpServers`:

```json
{ "servers": { "paprika": { "command": "npx", "args": ["-y", "paprika3d", "serve"] } } }
```

Or from a terminal, for every workspace:

```bash
code --add-mcp '{"name":"paprika","command":"npx","args":["-y","paprika3d","serve"]}'
```

Then pick **Agent** in the Copilot chat and check that the paprika tools are ticked in the tools list.

## Zed

In `~/.config/zed/settings.json`:

```json
{ "context_servers": { "paprika": { "command": "npx", "args": ["-y", "paprika3d", "serve"] } } }
```

## Continue

In `~/.continue/config.yaml`, or as its own file in `.continue/mcpServers/` in the project:

```yaml
mcpServers:
  - name: paprika
    command: npx
    args: ["-y", "paprika3d", "serve"]
```

Continue calls MCP tools in agent mode only.

## opencode by hand

Under `mcp.servers` in the project's `opencode.json` (opencode 1.19 and 2.x both read this layout):

```json
{ "mcp": { "servers": { "paprika": { "type": "local", "command": ["npx", "-y", "paprika3d", "serve"] } } } }
```

`opencode mcp list` should then show `paprika connected`.

## Goose and Crush

- **Goose:** in `~/.config/goose/config.yaml`; `goose plugin install https://github.com/Keeno-Corp/paprika3d` adds the skills, not the server:

  ```yaml
  extensions:
    paprika:
      enabled: true
      type: stdio
      name: paprika
      cmd: npx
      args: ["-y", "paprika3d", "serve"]
      timeout: 300
  ```

- **Crush:** under `mcp` in `crush.json` (the project) or `~/.config/crush/crush.json`. Crush waits 10 s for a server by default, less than a first `npx` download, hence the `timeout`:

  ```json
  { "mcp": { "paprika": { "type": "stdio", "command": "npx", "args": ["-y", "paprika3d", "serve"], "timeout": 300 } } }
  ```

## Add the skills

The tools answer what is on screen; the skills tell the agent when to call them. In any agent that reads skills:

```bash
npx skills add Keeno-Corp/paprika3d
```

`-a cursor`, `-a opencode` or `-a codex` names the agent; `--skill threejs-game` adds the method alone. Without the skills, tell the agent to open and look at its page after each change.

## Check that it works

Start your dev server and ask the agent:

> Use paprika3d to look at http://localhost:5173

It should call `open`, then `look`, and answer with what is drawn in the canvas by name, plus a `Never visible:` list of objects in the scene but off screen. If it answers from a screenshot alone, the server is not loaded: check that `paprika` is on in the client's MCP list and that `npx -y paprika3d serve` starts in a terminal. If the first `open` times out, the `npx` download took longer than the client's tool timeout: raise it, or run `npx -y paprika3d serve` once by hand first.

## Related

- [Three.js MCP server](/guides/threejs-mcp-server): a walkthrough that opens a page, finds a missing coin and checks the fix.
- [Tools](/tools): every tool and what it returns.
- [Windsurf browser preview on a three.js game](/guides/windsurf-browser-preview) and [Cline's browser tool](/guides/cline-browser-tool): what each client's own browser sees next to `look`.
