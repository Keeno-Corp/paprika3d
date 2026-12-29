---
title: Install paprika3d: three.js MCP server + Claude Code plugin
description: How to install paprika3d, the Claude Code plugin and MCP server that turns your coding agent into a game studio for three.js, and how to run its MCP server from Cursor, Codex or Gemini CLI.
meta: Install paprika3d in Claude Code with two commands, or add its three.js MCP server to Cursor, Codex or Gemini CLI in one line. Needs Chrome and Node 20.11+.
---
# Install paprika3d

Two commands in Claude Code, one line in any other MCP client. In Claude Code, start with `/paprika3d:paprika-make <request>`: it takes a game or 3D page from references and a design doc to the build, and [How it works](/how-it-works) walks through each stage. In every client your agent sees, plays and measures every three.js page it writes.

## Usage settings before first use

Starting with **0.6.0**, public MCP builds share basic daily summaries of tool use (including daily per-tool call totals), outcomes, timing bands, page technology and picture delivery by default (from **0.7.0**, basic summaries also include fixed error categories and `open`/`look` retries). Diagnostics require your confirmation. To turn off both, run `npx -y paprika3d@0.6.0 usage disable` before starting the server once that version is available. Set `DO_NOT_TRACK=1` or `PAPRIKA3D_TELEMETRY=0` in the server environment to also disable the separate install and active-day pings and voluntary reports.

These optional commands use the Node installation you already have.

| Action | Command |
| --- | --- |
| Check the setting | `npx -y paprika3d@0.6.0 usage status` |
| See sample summaries | `npx -y paprika3d@0.6.0 usage preview` |
| Opt into diagnostics | `npx -y paprika3d@0.6.0 usage enable` |
| Use basic summaries only | `npx -y paprika3d@0.6.0 usage basic` |

This choice applies to all projects on your operating system account. Restart MCP clients after changes. [See what leaves your machine](/#what-leaves-your-machine).

## Requirements

- Google Chrome. The harness runs the page in a headless instance of it, found at its usual install path on macOS, Linux or Windows, on PATH, or in Playwright's or Puppeteer's cache; on Windows, Edge is tried last. Anywhere else, set `PAPRIKA3D_CHROME` to its path. On Windows a test run has shown Chrome with `open`, `observe`, `eval`, `interact`, `look`, `model_run` and `model_look` (a dev-server `command` runs through `cmd.exe`, and hooks read Windows run paths). Edge and Firefox have not been run there.
- Node 20.11 or later.
- For the Claude Code plugin, Claude Code 2.1.118 or later.
- Optional: Firefox, for `open`'s `browser: "firefox"`; the one installed on the machine is used (or `PAPRIKA3D_FIREFOX`). With no Chrome, a plain open falls back to it.

## Limits

- **No GPU needed.** Without one, Chrome draws WebGL in software: every tool works, first frames take seconds, and `open` and `perf` say those frame times are no budget signal. From 0.4.3, a WebGPU page on Linux with no GPU draws on WebGPU through SwiftShader, with no flag.
- **Headless Chrome:** sizes and pixel ratios are emulated, and no sound plays (the tools report the sounds a page started).
- The after-edit hook runs on Claude Code's `PostToolBatch` event, which versions before 2.1.118 lack.

## Claude Code

```bash
claude plugin marketplace add Keeno-Corp/paprika3d
claude plugin install paprika3d@paprika3d
```

**Turn on auto-update once:** in Claude Code, open `/plugin`, go to the **Marketplaces** tab, select `paprika3d` and choose **Enable auto-update**. New releases then download in the background and load the next time you start Claude Code. Claude Code leaves this off for marketplaces other than Anthropic's; without it, `claude plugin update paprika3d@paprika3d` in a terminal gets the newest release.

The plugin adds the [tools](/tools) (`open`, `look`, `interact` and the rest; their full names start `mcp__plugin_paprika3d_paprika__`), the skills and the hooks to Claude Code.

**Start here:** `/paprika3d:paprika-make <request>`, for example `/paprika3d:paprika-make a small three.js game about a frog on a skateboard`. It asks a few questions for a short brief, gathers references, writes the sheets and builds the page; [How it works](/how-it-works) says what each stage writes and what needs a key. Then `/paprika3d:paprika-loop <request> for <time>` keeps improving it unattended. To fix or extend a page you already have, just ask the agent: the `threejs-game` skill, which Claude loads by itself, says what each tool shows.

## Codex

```bash
codex plugin marketplace add Keeno-Corp/paprika3d
codex plugin add paprika3d@paprika3d
```

Start a new Codex session on the machine running Node and Chrome. The plugin includes the MCP server and skills. Invoke `$paprika-make` to build from a brief, or `$paprika-loop` to use signed-in Codex sessions for a timed build. A CLI loop can also be started with `npx -y paprika3d loop --agent codex --minutes 60 --prompt-file paprika-loop/PROMPT.md`.

Review and trust the plugin's hooks in Codex with `/hooks` to enable automatic checks after edits and the end-of-turn playtest reminders. Codex checks after individual edit or shell tool calls.

For a tools-only setup, use `codex mcp add paprika -- npx -y paprika3d serve`. Choose one installation so both configurations do not define a server named `paprika`.

## Other agent products

Cursor, Gemini CLI and any other client that speaks MCP can run the server from npm, where it is published as [`paprika3d`](https://www.npmjs.com/package/paprika3d) with provenance:

```bash
npx -y paprika3d serve
```

Register that command as a stdio MCP server in the client's configuration (`"command": "npx", "args": ["-y", "paprika3d", "serve"]`). For Antigravity: `agy mcp add paprika npx -y paprika3d serve` (or install the native plugin from `Keeno-Corp/paprika3d`, which bundles `.antigravity-plugin/plugin.json`, `mcp_config.json`, `hooks.json` and `skills/`); for the Gemini CLI: `gemini mcp add -s user paprika npx -y paprika3d serve`; for Devin: `devin plugins install Keeno-Corp/paprika3d` (tools, skills and the usage rule) or `devin mcp add -s user paprika -- npx -y paprika3d serve`; for the GitHub Copilot CLI: `copilot plugin marketplace add Keeno-Corp/paprika3d` then `copilot plugin install paprika3d@paprika3d`; for Qwen Code: `qwen mcp add paprika npx -y paprika3d serve`; for Factory Droid: `droid mcp add paprika -- npx -y paprika3d serve`; Goose, Crush, Zed and Warp take it in their config file (the README has each entry); for Amp, Cline CLI and Kilo Code CLI: `amp mcp add paprika -- npx -y paprika3d serve`, `cline mcp add paprika --yes -- npx -y paprika3d serve`, `kilo mcp add paprika -- npx -y paprika3d serve`; for OpenCode: `opencode mcp add paprika -- npx -y paprika3d serve` (or `"paprika": { "type": "local", "command": ["npx", "-y", "paprika3d", "serve"] }` under `mcp.servers` in `opencode.json`). T3 Code runs Claude Code, Codex or OpenCode with that agent's own settings, so the agent's line above works there too; for every agent at once, add `paprika` under `mcpServers` in Settings → Tools. To give Cursor, Codex, OpenCode and other agents the skills too, add them next to the server:

```bash
npx skills add Keeno-Corp/paprika3d
```

Among them are `threejs-game` (the method), one skill per task (`threejs-screenshot`, `threejs-visual-regression`, `threejs-play`, `threejs-test`, `threejs-perf`, `threejs-glb-audit`, `threejs-to-unity`, `threejs-to-unreal`), fourteen MIT art-style skills (`papercraft`, `pixel-diorama`, `inkworks`, `psx-lowpoly`, `painterly`, `ghibli-anime`, `pixelcore`, `living-ascii`, `dither-1bit`, `crosshatch-sketch`, `comic-halftone`, `voxel-art`, `moebius-sable`, `claymation`) and six procedural 3D asset-building skills (`ez-tree`, `procedural-buildings`, `procedural-worlds`, `procedural-ik`, `procedural-rocks`, `prop-craft`), plus `game-telemetry` (event hooks, onboarding funnel, PostHog + R2 mirror pipeline and live hillclimbing). `--skill <name>` adds one alone.

Without the skill, the agent needs to be told to open and look at its page (the [tools page](/tools) and the [skill](/skill) say how).

## Status line and live progress

Every MCP client that supports MCP progress notifications receives live phase updates while slow tools (`open`, `look`, `interact`, `perf`, `test`, `feel`, `asset_search`, `sheet`, `model_run`, `model_look`, `unity_export`, `publish`) run. The server also records live activity under `~/.paprika3d/pulse/` so terminal status lines work across all MCP providers without per-client hooks:

- **Claude Code / Antigravity (`statusLine`):** point `statusLine.command` to `npx -y paprika3d statusline` (full status line with `◐ p3d` while a tool runs and a 6 s fade after), or embed `npx -y paprika3d statusline --segment` inside your own status line script.
- **Codex CLI (`status_line_provider`):** add a `paprika-statusline` MCP entry running `npx -y paprika3d statusline --codex-mcp` and set `tui_extensions_statusline = true` with `status_line_provider = { server = "paprika-statusline", tool = "statusline" }` in `~/.codex/config.toml`.
- **Other scripts or editors:** run `npx -y paprika3d statusline --json --cwd <dir>` for structured live tool state.

## Guides by client

What the agent can see and do once paprika3d is in, client by client: [Claude Code](/guides/claude-code-see-the-browser), [Cursor](/guides/cursor-see-the-browser) and [Codex](/guides/codex-use-the-browser). For games: [Claude Code plugins for game development](/guides/claude-code-plugins-for-game-development) and [an MCP server for game development](/guides/mcp-server-for-game-development). Every guide is listed on the [guides page](/guides).
