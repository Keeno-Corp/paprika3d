"""Claude Code / Codex hook adapter (`PreToolUse`, `PostToolUse`, `Stop`, `SessionEnd`).

Works either directly against a shared SQLite WAL board (auto-discovered in
`<git-common-dir>/swarm-coordinator/board.db` so parallel worktrees share one board
with zero daemon setup) or over HTTP (`--url`).

Key properties backed by Lap 1 research:
- Silence-on-Clean: returns `{"continue": True}` with 0 injected tokens when clean.
- Pure read-only `PreToolUse` preflight (eliminates mutual deadlock under `--block-high-risk`).
- Hooks `READ_TOOLS` (`Read`/`Grep`/`Glob`) for SSI `rw-skew` tracking and Packet ECN.
- Parses real Claude Code `tool_response` for `pytest`/`cargo test`/`go test`/`bun test`
  tainting and snoops Git commands (`git commit`/`merge`/`pull`/`rebase`) + shell edits.
- Auto-releases active spans on `Stop`/`SessionEnd` (`CLASHarness` >58% close-failure fix).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Literal
from urllib import request as urlrequest

from swarm_coordinator.git_snoop import detect_git_command, resolve_repo_context
from swarm_coordinator.pretest import CAPTURE_DIR, capture_id, capture_pretest
from swarm_coordinator.sandbox import validate_coordinator_url
from swarm_coordinator.symbols import extract_candidate_paths, parse_test_failures

EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "edit_file", "write_file", "apply_patch"})
READ_TOOLS = frozenset({"Read", "Grep", "Glob", "read_file", "view_file"})
TEST_TOOLS = frozenset({"Bash", "run_command"})
TEST_CMD_TOKENS = ("pytest", "cargo test", "bun test", "npm test", "go test", "unittest", "vitest", "jest")
_CONTRACT_LINE = re.compile(r"\b(?:def|class|fn|func|function|export|interface|type|return|raise|throw|import)\b")
_EXCEPTION_LINE = re.compile(r"^(?:E\s+)?(?:[\w.]*(?:Error|Exception|Failure):|panic:)")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_PYTEST_FAILED_ID = re.compile(
    r"^FAILED[ \t]+([^:\r\n]+::[^\s\[]+(?:\[[^\r\n]*?\])?)(?:[ \t]+-[ \t]+[^\r\n]*)?$",
    re.MULTILINE,
)
_PYTEST_LOCATION = re.compile(r"^(.+?\.py):\d+:\s*(?:in\s+\S+|[\w.]+(?:Error|Exception|Failure)\b)")
_PYTHON_FRAME = re.compile(r'^File "([^"]+)", line \d+(?:, in\b|$)')
_TEST_TAIL_BYTES = 16 * 1024
_CARGO_RESULT = re.compile(r"^test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed;", re.MULTILINE)


def extract_file_path(tool_input: dict[str, Any]) -> str | None:
    for key in ("file_path", "Path", "path", "target_file"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_old_string(tool_input: dict[str, Any]) -> str | None:
    for key in ("old_string", "Target", "old_str"):
        val = tool_input.get(key)
        if isinstance(val, str) and val:
            return val
    return None


def _extract_new_string(tool_input: dict[str, Any]) -> str | None:
    for key in ("new_string", "Replacement", "new_str"):
        val = tool_input.get(key)
        if isinstance(val, str) and val:
            return val
    return None


def _bounded_text(text: str, limit: int) -> str:
    return text.encode("utf-8", errors="replace")[:limit].decode("utf-8", errors="ignore")


def _extract_edit_digest(old_string: str | None, new_string: str | None) -> str:
    old = list(dict.fromkeys(line.strip() for line in (old_string or "").splitlines() if line.strip()))
    new = list(dict.fromkeys(line.strip() for line in (new_string or "").splitlines() if line.strip()))

    def changes(lines: list[str], other: set[str], limit: int) -> str:
        changed = [line for line in lines if line not in other]
        changed.sort(key=lambda line: not _CONTRACT_LINE.search(line))
        return _bounded_text("; ".join(changed[:2]), limit)

    removed = changes(old, set(new), 115)
    added = changes(new, set(old), 135)
    return f"-{removed} | +{added}" if removed or added else ""


def _traceback_paths(lines: list[str], cwd: Path | None) -> list[str]:
    locations = [m[1] for line in lines if (m := _PYTEST_LOCATION.match(line) or _PYTHON_FRAME.match(line))]
    if not locations:
        return []
    ctx = resolve_repo_context(cwd) if cwd is not None else None
    root = ctx.toplevel if ctx else cwd
    paths = set()
    for location in locations:
        path = Path(os.path.normpath(location))
        if root is not None and cwd is not None:
            path = path if path.is_absolute() else cwd / path
            path = Path(os.path.normpath(path))
            if not path.is_relative_to(root):
                continue
            path = path.relative_to(root)
        if not path.is_absolute() and path.parts and path.parts[0] != ".." and path.suffix == ".py":
            paths.add(path.as_posix())
    return sorted(paths)


def _extract_test_digest(
    command: str, tail: str, status: Literal["worked", "failed", "partial"], *, cwd: Path | None = None,
) -> str:
    tail = _ANSI.sub("", tail)
    lines = [line.strip() for line in tail.splitlines() if line.strip()]
    if status == "worked":
        return f"PASS {_bounded_text(command.strip(), 70)} | {_bounded_text(lines[-1] if lines else 'ok', 90)}"
    ids = list(dict.fromkeys(f.test_name for f in parse_test_failures(tail)
                             if not f.test_name.startswith(("tb:", "loc:"))))
    error = next((line for line in reversed(lines) if _EXCEPTION_LINE.match(line)), lines[-1] if lines else status)
    prefix = "PARTIAL" if status == "partial" else "FAIL"
    node_ids = sorted({node.removeprefix("./") for node in _PYTEST_FAILED_ID.findall("\n".join(lines))
                       if not node.startswith(("/", "\\"))})
    signatures = sorted({re.sub(r"0x[\da-fA-F]+", "<addr>", " ".join(line.split()).removeprefix("E "))
                         for line in lines if _EXCEPTION_LINE.match(line) or re.match(r"^E\s+assert\b", line)})
    if status == "failed" and node_ids and signatures:
        fingerprint = hashlib.sha256(json.dumps([node_ids, signatures, _traceback_paths(lines, cwd)]).encode()).hexdigest()
        return (f"FAIL {_bounded_text(','.join(node_ids), 110)} | {_bounded_text(error, 125)}"
                f" | fp:{fingerprint}")
    return f"{prefix} {_bounded_text(command.strip(), 55)} | {_bounded_text(','.join(ids[:3]), 100)} | {_bounded_text(error, 140)}"


def _test_attempt_status(
    payload: dict[str, Any], output: str, failed: bool,
) -> Literal["worked", "failed", "partial"]:
    response = payload.get("tool_response")
    if (
        payload.get("interrupted")
        or (isinstance(response, dict) and response.get("interrupted"))
        or re.search(r"^\s*(?:=+\s*)?(?:KeyboardInterrupt\b|Interrupted:|no tests ran\b)",
                     output, re.MULTILINE)
    ):
        return "partial"
    if not failed:
        cargo_results = _CARGO_RESULT.findall(output)
        if cargo_results and all(counts == ("0", "0") for counts in cargo_results):
            return "partial"
    return "failed" if failed else "worked"


def _extract_tool_output(payload: dict[str, Any]) -> tuple[str, bool]:
    """Extract `(combined_text, failed)` from Claude Code, Codex, or synthetic hook payloads."""
    resp = payload.get("tool_response")
    text_parts: list[str] = []
    failed = bool(payload.get("tool_error"))

    if "exit_code" in payload:
        try:
            if int(payload.get("exit_code", 0)) != 0:
                failed = True
        except (TypeError, ValueError):
            pass

    if isinstance(resp, dict):
        for k in ("stdout", "stderr", "output", "content", "text", "error"):
            v = resp.get(k)
            if isinstance(v, str) and v:
                text_parts.append(v)
        if resp.get("is_error") or resp.get("interrupted"):
            failed = True
        if "exit_code" in resp or "exitCode" in resp or "returncode" in resp:
            code = resp.get("exit_code", resp.get("exitCode", resp.get("returncode", 0)))
            try:
                if int(code) != 0:
                    failed = True
            except (TypeError, ValueError):
                pass
    elif isinstance(resp, str):
        text_parts.append(resp)

    for k in ("tool_output", "stdout", "stderr", "error"):
        v = payload.get(k)
        if isinstance(v, str) and v:
            text_parts.append(v)

    combined = "\n".join(text_parts)
    if not failed and combined:
        if (
            "FAILED " in combined
            or "test result: FAILED" in combined
            or "--- FAIL:" in combined
            or "(fail) " in combined
            or "\nFAIL " in combined
            or combined.startswith("FAIL ")
        ):
            failed = True
    return combined, failed


def _merge_conflict_alert_key(merge_res: dict[str, Any], *, trigger_kind: str) -> str:
    paths: set[str] = set()
    peers: set[str] = set()
    for chk in merge_res.get("checks", []):
        if not chk.get("clean", True):
            paths.update(str(p) for p in (chk.get("conflicting_paths") or ()))
            target = str(
                chk.get("peer_branch")
                or chk.get("against")
                or Path(str(chk.get("against_worktree", ""))).name
                or "peer"
            )
            p_sha = str(chk.get("peer_head_sha") or "")[:12]
            peers.add(f"{target}@{p_sha}" if p_sha else target)
    return f"merge:{trigger_kind}:{','.join(sorted(paths)[:4])}:{','.join(sorted(peers)[:4])}"


def _format_merge_conflict_warning(merge_res: dict[str, Any], *, trigger: str) -> str:
    collisions: list[str] = []
    previews: list[str] = []
    peer_branches: list[str] = []
    for chk in merge_res.get("checks", []):
        if not chk.get("clean", True):
            paths = ", ".join(chk.get("conflicting_paths", [])[:4]) or "unknown"
            branch = str(chk.get("peer_branch") or "")
            target = branch or chk.get("against") or Path(str(chk.get("against_worktree", ""))).name or "peer"
            collisions.append(f"{paths} (vs {target})")
            if branch and branch not in peer_branches:
                peer_branches.append(branch)
            for hp in (chk.get("hunk_previews") or [])[:2]:
                previews.append(str(hp)[:160])
    if not collisions:
        return ""
    merge_hint = (
        f"finish your feature cleanly, commit, then merge `{peer_branches[0]}` if your peer commits first."
        if peer_branches
        else "finish your feature cleanly, commit, then merge your peer's branch once committed."
    )
    lines = [
        f"[Swarm Board | merge-tree conflict on {trigger}]",
        f"- Speculative dry-merge overlap: {'; '.join(collisions[:2])}; {merge_hint}",
    ]
    for pv in previews[:2]:
        lines.append(f"- Conflict hunk: {pv}")
    return "\n".join(lines)


def _format_merge_handoff_directive(conflicts: list[dict[str, Any]]) -> str:
    if not conflicts:
        return ""
    peer = conflicts[0]
    branch = peer["branch"]
    peer_agent = peer["agent_id"]
    paths = ", ".join(peer.get("conflicting_paths", [])[:4]) or "shared files"
    commit_prefix = "Commit your changes, then run " if peer.get("dirty_worktree") else "Run "
    lines = [
        "[Swarm Board | merge handoff required]",
        f"- Peer {peer_agent} already committed conflicting changes on branch `{branch}` ({paths}).",
        f"- {commit_prefix}`git merge {branch}` in your worktree now, resolve ALL conflicted files preserving BOTH features (yours and {peer_agent}'s), check `git status` and confirm zero conflict markers (`<<<<<<<`, `|||||||`, `=======`, `>>>>>>>`) remain, re-run tests, and commit the merge.",
    ]
    for pv in (peer.get("hunk_previews") or [])[:2]:
        lines.append(f"- Conflict hunk: {str(pv)[:160]}")
    return "\n".join(lines)


def _read_file_safely(path: str, cwd: Path) -> str | None:
    p = Path(path)
    target = p if p.is_absolute() else (cwd / p)
    try:
        if target.is_file() and target.stat().st_size <= 512_000:
            return target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return None


def _context_response(event: str, footer: str) -> dict[str, Any]:
    if not footer:
        return {"continue": True}
    return {
        "continue": True,
        "additionalContext": footer,
        "hookSpecificOutput": {
            "hookEventName": event,
            "additionalContext": footer,
        },
    }


_BLOCKED_BUNDLE_READS = frozenset({"fx.d.ts", "geo.js", "navmesh.js", "three-runtime.js"})
_FX_CHEATSHEET_INLINE = (
    "Blocked reading large generated bundle (saves tokens & stalls). Exact `../../fx.js` signatures:\n"
    "- `tex.noise({ colors: ['#d8ccb4','#bfa98a'], scale: 10, octaves: 4, seed: 1 })`, `tex.wood({ color, rings })`, `tex.bricks({ brick, mortar })`, `tex.glow(color, { opacity })` -> CanvasTexture\n"
    "- `post(ctx.renderer, ctx.scene, ctx.camera, { pixelate: { size: 3, depthEdges: 0.35, normalEdges: 0.25 }, dof: { focus: 16, range: 7, blur: 0.008 }, grade: { contrast: 1.08, saturation: 1.22 }, vignette: 0.3 })` -> call `ctx.setRenderPass(() => p.render())` (do NOT call `stage()` — `src/main.js` owns the renderer/scene)\n"
    "- `foliage({ kind: 'leaves'|'needles'|'grass', points: crown(120, { at: [x,y,z], radius: [1.4,0.9,1.4], shape: 'round' }), color, tip })` -> InstancedMesh (valid Object3D)\n"
    "- `sfx.play({ frequency: 420, release: 0.08, noise: 0.2, volume: 0.5 })`, `burst({ preset })` (Points Object3D), `trail(obj, opts)`, `shake(obj, opts)`"
)


def _block_response(reason: str) -> dict[str, Any]:
    return {
        "decision": "block",
        "reason": reason,
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        },
    }


def handle_hook_payload(
    payload: dict[str, Any],
    *,
    event: str,
    agent_id: str | None = None,
    coordinator: Any | None = None,
    url: str | None = None,
    token: str | None = None,
    block_high_risk: bool = False,
    block_peer_claimed: bool = False,
    silence_on_clean: bool = True,
    merge_mode: str | None = None,
) -> dict[str, Any]:
    """Process one Claude Code / Codex hook payload and return hook output JSON."""
    eff_event = str(event or payload.get("hook_event_name") or "")
    eff_agent = str(agent_id or payload.get("session_id") or os.environ.get("SWARM_AGENT_ID") or "agent")
    eff_merge_mode = str(merge_mode or os.environ.get("SWARM_MERGE_MODE") or "worker").strip().lower()
    resolver_mode = eff_merge_mode == "resolver"
    train_mode = eff_merge_mode == "train"
    quiet_merge_mode = resolver_mode or train_mode
    cwd = Path(str(payload.get("cwd") or os.getcwd()))
    tool_name = str(payload.get("tool_name") or payload.get("tool") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    path = extract_file_path(tool_input)
    capture_dir = os.environ.get(CAPTURE_DIR)

    # Circuit-breaker gate on PreToolUse: stop paused/thrashing workers before burning more LLM turns
    if eff_event == "PreToolUse" and coordinator is not None:
        g_info = coordinator.on_guardrail_status(eff_agent)
        agent_g = g_info.get("agents", {}).get(eff_agent, {})
        if agent_g.get("paused"):
            return _block_response(
                f"Swarm circuit breaker paused {eff_agent}: {agent_g.get('pause_reason') or 'budget or thrash limit reached'}"
            )

    # Read-Firewall on PreToolUse: block 600+ line generated paprika3d bundles (`fx.d.ts`, `geo.js`, `navmesh.js`, `node_modules/`)
    if eff_event == "PreToolUse" and tool_name in READ_TOOLS and path:
        norm_p = path.replace("\\", "/")
        base_name = norm_p.rsplit("/", 1)[-1]
        if base_name in _BLOCKED_BUNDLE_READS or "/node_modules/" in f"/{norm_p}":
            return _block_response(_FX_CHEATSHEET_INLINE)

    # Automatic lifecycle cleanup on Stop / SessionEnd (`CLASHarness` fix),
    # with linearized merge-handoff gate on `Stop` when `merge_mode == "worker"`.
    if eff_event in ("Stop", "SessionEnd"):
        if eff_event == "Stop" and coordinator is not None and not quiet_merge_mode:
            unmerged = coordinator.check_unmerged_peer_branches(eff_agent, cwd)
            if unmerged:
                peer0 = unmerged[0]
                stop_key = f"stop_merge:{peer0['branch']}:{str(peer0.get('head_sha') or '')[:12]}"
                if coordinator.board.consume_alert_budget(eff_agent, stop_key, max_count=2):
                    return {
                        "decision": "block",
                        "reason": _format_merge_handoff_directive(unmerged),
                    }
        if coordinator is not None:
            coordinator.leave(eff_agent, reason=eff_event)
        elif url:
            _call_http(
                url,
                "/rpc",
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "swarm_leave", "arguments": {"agent_id": eff_agent, "reason": eff_event}},
                },
                token=token,
            )
        return {"continue": True}

    # READ_TOOLS: build SSI read_surface + emit Packet ECN on read/grep stampedes
    if eff_event == "PostToolUse" and tool_name in READ_TOOLS:
        output_text, _ = _extract_tool_output(payload)
        file_content = _read_file_safely(path, cwd) if path else None
        candidates = extract_candidate_paths(output_text) if not path else None
        if path or candidates:
            if coordinator is not None:
                res = coordinator.on_read(
                    eff_agent,
                    path or "",
                    content=file_content,
                    candidates=candidates,
                    cwd=cwd,
                    silence_on_clean=silence_on_clean,
                    suppress_same_file_overlap=resolver_mode,
                )
            else:
                res = _call_http(
                    url,
                    "/rpc",
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "swarm_read",
                            "arguments": {
                                "agent_id": eff_agent,
                                "path": path or "",
                                "candidates": candidates or [],
                            },
                        },
                    },
                    token=token,
                )
            footer = str(res.get("board_footer", "")) if isinstance(res, dict) else ""
            return _context_response(eff_event, footer)
        return {"continue": True}

    if eff_event == "PreToolUse" and tool_name in TEST_TOOLS and capture_dir:
        command = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
        if any(tok in command for tok in TEST_CMD_TOKENS):
            capture_pretest(Path(capture_dir), cwd, command, eff_agent, payload)

    # L2-4: Auto-trigger real git merge-tree dry-merge before git commit/merge/rebase/pull
    if eff_event == "PreToolUse" and tool_name in TEST_TOOLS and coordinator is not None:
        if resolver_mode and not block_high_risk:
            return {"continue": True}
        cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
        git_cmd = detect_git_command(cmd)
        if git_cmd in ("commit", "merge", "rebase", "pull"):
            merge_res = coordinator.on_preflight_merge(eff_agent, cwd, max_peers=2)
            if not merge_res.get("clean", True):
                warn = _format_merge_conflict_warning(merge_res, trigger=f"git {git_cmd}")
                if block_high_risk:
                    return _block_response(warn)
                m_key = _merge_conflict_alert_key(merge_res, trigger_kind=f"git_{git_cmd}")
                if not silence_on_clean or coordinator.board.consume_alert_budget(eff_agent, m_key, max_count=1):
                    return _context_response(eff_event, warn)
        return {"continue": True}

    # EDIT_TOOLS: PreToolUse = pure read-only preflight (no deadlock); PostToolUse = commit span + api_hash
    if tool_name in EDIT_TOOLS and path:
        old_string = _extract_old_string(tool_input)
        disk_content = _read_file_safely(path, cwd)
        if eff_event == "PreToolUse":
            if coordinator is not None:
                sealed = coordinator.match_sealed_path(path, cwd=cwd, record_deny=True)
                if sealed is not None:
                    return _block_response(
                        f"Sealed test/spec path `{path}` cannot be edited "
                        f"(operator rule #{sealed['id']} `{sealed['pattern']}`): "
                        f"{sealed.get('reason') or 'immutable test/spec'}"
                    )
                res = coordinator.on_preflight_edit(
                    eff_agent,
                    path,
                    old_string=old_string,
                    content=disk_content,
                    cwd=cwd,
                    silence_on_clean=silence_on_clean,
                    suppress_same_file_overlap=resolver_mode,
                )
            else:
                res = _call_http(
                    url,
                    "/rpc",
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "swarm_preflight_edit",
                            "arguments": {"agent_id": eff_agent, "path": path},
                        },
                    },
                    token=token,
                )
            conflict = res.get("conflict", {}) if isinstance(res, dict) else {}
            footer = str(res.get("board_footer", "")) if isinstance(res, dict) else ""
            # L2-4: If another worktree is editing a disjoint span in the same file, run fast cached dry-merge
            if coordinator is not None and conflict.get("disjoint_same_file_peers") and (not resolver_mode or block_high_risk):
                merge_res = coordinator.on_preflight_merge(eff_agent, cwd, max_peers=2)
                if not merge_res.get("clean", True):
                    warn = _format_merge_conflict_warning(merge_res, trigger=f"edit {path}")
                    if block_high_risk:
                        block_msg = f"{footer}\n{warn}".strip() if footer else warn
                        return _block_response(block_msg)
                    m_key = _merge_conflict_alert_key(merge_res, trigger_kind=f"edit:{path}")
                    if not silence_on_clean or coordinator.board.consume_alert_budget(eff_agent, m_key, max_count=1):
                        footer = f"{footer}\n{warn}".strip() if footer else warn
            if block_high_risk and conflict.get("risk") == "HIGH":
                return _block_response(
                    f"Swarm Coordinator blocked colliding edit on {path}: {conflict.get('advice', '')}\n{footer}".strip()
                )
            if block_peer_claimed:
                overlaps = conflict.get("overlapping_agents") or {}
                committed_peers = conflict.get("committed_branch_peers") or []
                if overlaps:
                    peers = ", ".join(sorted({a for agents in overlaps.values() for a in agents}))
                    return _block_response(
                        f"Swarm Coordinator blocked edit on peer-claimed path {path} (active peer: {peers}); pick an unclaimed file or wait for release.\n{footer}".strip()
                    )
                if committed_peers:
                    bc = committed_peers[0]
                    return _block_response(
                        f"Swarm Coordinator blocked edit on {path}: already committed on branch {bc['branch']} by {bc['agent_id']}; skip duplicate fix or rebase.\n{footer}".strip()
                    )
            if coordinator is not None and path.endswith(".js") and ("src/modules/" in path or path.endswith("src/state.js")):
                from swarm_coordinator.paprika_swarm import format_js_bus_briefing

                bus_brief = format_js_bus_briefing(coordinator.board, eff_agent)
                if bus_brief:
                    footer = f"{footer}\n{bus_brief}".strip() if footer else bus_brief
            return _context_response(eff_event, footer)

        # PostToolUse: record edit span + updated `(api_hash, body_hash)`
        # Match `new_string` against post-edit disk content (fallback to `old_string` on deletions).
        new_string = _extract_new_string(tool_input)
        post_anchor = new_string or old_string
        digest = _extract_edit_digest(old_string, new_string or (
            tool_input.get("content") if isinstance(tool_input.get("content"), str) else None
        ))
        if not digest and isinstance(tool_input.get("edits"), list):
            digests = (_extract_edit_digest(_extract_old_string(edit), _extract_new_string(edit))
                       for edit in tool_input["edits"] if isinstance(edit, dict))
            digest = _bounded_text(" | ".join(d for d in digests if d), 256)
        edit_metadata = {"edit_digest": digest} if digest else {}
        bus_alert = ""
        if coordinator is not None:
            res = coordinator.on_edit(
                eff_agent,
                path,
                summary=f"{eff_event}:{tool_name}",
                old_string=post_anchor,
                content=disk_content,
                metadata=edit_metadata,
                cwd=cwd,
                silence_on_clean=silence_on_clean,
                suppress_same_file_overlap=resolver_mode,
                include_footer=not silence_on_clean,
            )
            if path.endswith(".js") and ("src/modules/" in path or path.endswith("src/state.js")):
                from swarm_coordinator.paprika_swarm import sync_js_bus_claims

                bus_alert = sync_js_bus_claims(coordinator.board, eff_agent, str(res.get("path") or path), disk_content)
            elif path.endswith(".py") and disk_content:
                from swarm_coordinator.py_contract import sync_py_contract_claims

                sync_py_contract_claims(
                    coordinator.board,
                    eff_agent,
                    str(res.get("path") or path),
                    disk_content,
                    focus_symbol=str(res.get("symbol") or ""),
                    added_text=_extract_new_string(tool_input) or str(tool_input.get("content") or ""),
                )
        else:
            res = _call_http(
                url,
                "/rpc",
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "swarm_edit",
                        "arguments": {
                            "agent_id": eff_agent, "path": path, "summary": f"{eff_event}:{tool_name}",
                            "metadata": edit_metadata,
                            "include_footer": not silence_on_clean,
                        },
                    },
                },
                token=token,
            )
        # PostToolUse(Edit) records the edit span/surface; PreToolUse(Edit) already delivered any causal footer
        if silence_on_clean:
            return _context_response(eff_event, bus_alert) if bus_alert else {"continue": True}
        footer = str(res.get("board_footer", "")) if isinstance(res, dict) else ""
        if bus_alert:
            footer = f"{footer}\n{bus_alert}".strip() if footer else bus_alert
        return _context_response(eff_event, footer)

    # TEST_TOOLS (Bash / run_command): parse test results + snoop git commits & shell edits
    if eff_event in ("PostToolUse", "PostToolUseFailure") and tool_name in TEST_TOOLS:
        cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
        output_text, failed = _extract_tool_output(payload)
        failed = failed or eff_event == "PostToolUseFailure"
        footers: list[str] = []

        is_test_cmd = any(tok in cmd for tok in TEST_CMD_TOKENS)
        if is_test_cmd:
            tail = output_text.encode("utf-8", errors="replace")[-_TEST_TAIL_BYTES:].decode("utf-8", errors="ignore")
            attempt_status = _test_attempt_status(payload, output_text, failed)
            metadata = {"attempt_status": attempt_status,
                        "test_digest": _extract_test_digest(cmd, tail, attempt_status, cwd=cwd.resolve())}
            if capture_dir and (receipt := capture_id(eff_agent, payload)):
                metadata["pretest_capture_id"] = receipt
            if coordinator is not None:
                res = coordinator.on_test(
                    eff_agent,
                    passed=not failed,
                    summary=cmd[:100],
                    output=output_text,
                    metadata=metadata,
                    cwd=cwd,
                    silence_on_clean=silence_on_clean,
                    suppress_same_file_overlap=resolver_mode,
                )
            else:
                res = _call_http(
                    url,
                    "/rpc",
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "swarm_test_result",
                            "arguments": {
                                "agent_id": eff_agent,
                                "passed": not failed,
                                "summary": cmd[:100],
                                "output": output_text,
                                "metadata": metadata,
                            },
                        },
                    },
                    token=token,
                )
            f = str(res.get("board_footer", "")) if isinstance(res, dict) else ""
            if f:
                footers.append(f)

        git_cmd = detect_git_command(cmd)
        stop_after_commit = False
        checkpoint_queued = False
        if coordinator is not None and (git_cmd or resolve_repo_context(cwd) is not None):
            # Snoop git commands and shell/heredoc file edits (even when chained with pytest)
            has_shell_edit = any(op in cmd for op in ("sed ", "cat >", "tee ", "rm ", "mv ", "perl ", "patch ", "<<", "python -c", "python3 -c"))
            if git_cmd or has_shell_edit:
                snoop_res = coordinator.on_git_snoop(eff_agent, cwd, git_cmd=git_cmd if not failed else None)
                sf = str(snoop_res.get("board_footer", "")) if isinstance(snoop_res, dict) else ""
                if not resolver_mode and sf and sf not in footers:
                    footers.append(sf)
                # Clean-commit early exit signal for headless workers in resolver mode:
                # once a coding worker cleanly commits its feature branch (exit 0),
                # the runner verifies clean working tree / moved HEAD and skips the dead post-commit prose turn.
                if resolver_mode and not failed and git_cmd == "commit":
                    stop_after_commit = True
                # Periodic checkpoint merge train mode: enqueue each clean verified commit without stopping the worker
                if train_mode and not failed and git_cmd == "commit":
                    cp_res = coordinator.on_checkpoint(eff_agent, cwd, require_clean=True)
                    if cp_res.get("queued"):
                        checkpoint_queued = True
                # Linearized merge handoff (worker mode): after commit/merge, tell later committer to merge conflicting earlier peer branch
                if not quiet_merge_mode and not failed and (git_cmd in ("commit", "merge") or snoop_res.get("head_changed")):
                    unmerged = coordinator.check_unmerged_peer_branches(eff_agent, cwd)
                    if unmerged:
                        peer0 = unmerged[0]
                        c_key = f"commit_merge:{peer0['branch']}:{str(peer0.get('head_sha') or '')[:12]}"
                        if coordinator.board.consume_alert_budget(eff_agent, c_key, max_count=2):
                            directive = _format_merge_handoff_directive(unmerged)
                            if directive and directive not in footers:
                                footers.append(directive)

        combined_footer = "\n".join(footers)
        resp_out = _context_response(eff_event, combined_footer)
        if stop_after_commit:
            resp_out["stop_after_commit"] = True
        if checkpoint_queued:
            resp_out["checkpoint_queued"] = True
        return resp_out

    return {"continue": True}


def _call_http(
    url: str | None,
    route: str,
    body: dict[str, Any],
    *,
    token: str | None = None,
    allow_insecure_http: bool | None = None,
) -> dict[str, Any]:
    if not url:
        return {}
    allow_http = (
        allow_insecure_http
        if allow_insecure_http is not None
        else os.environ.get("SWARM_ALLOW_INSECURE_HTTP", "").strip() == "1"
    )
    safe_url = validate_coordinator_url(url, allow_insecure_http=allow_http)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urlrequest.Request(
        f"{safe_url.rstrip('/')}{route}",
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urlrequest.urlopen(req, timeout=2.0) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        content = raw.get("result", {}).get("content", [])
        if content and isinstance(content[0], dict) and "text" in content[0]:
            return json.loads(content[0]["text"])
        return raw.get("result", raw)
    except Exception:
        return {}
