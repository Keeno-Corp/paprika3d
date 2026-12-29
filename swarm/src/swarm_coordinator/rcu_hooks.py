"""RCU overlay hook wrapper around ``swarm_coordinator.hooks.handle_hook_payload``.

Keeps ``hooks.py`` byte-for-byte compatible with frozen Track F preregistration
pins while exposing the Pillar 1 generation-pinned RCU read-through and
test-green / commit-verified publication lifecycle for hook-driven workers.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

from swarm_coordinator.git_snoop import detect_git_command, normalize_repo_path
from swarm_coordinator.hooks import (
    READ_TOOLS,
    TEST_CMD_TOKENS,
    TEST_TOOLS,
    _extract_tool_output,
    _test_attempt_status,
    handle_hook_payload as _base_handle_hook_payload,
)
from swarm_coordinator.rcu_overlay import (
    RCUOverlayStore,
    rcu_overlay_enabled_from_env,
    resolve_read_through_file,
)
from swarm_coordinator.symbols import compute_abi_surface
from swarm_coordinator.witness_abi import (
    WitnessABIStore,
    format_witness_briefing,
    witness_abi_enabled_from_env,
)


def _git_modified_paths(cwd: str, *, committed: bool) -> list[str]:
    """Return repo-relative modified paths without publishing an RCU overlay."""
    try:
        if committed:
            proc = subprocess.run(
                ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if proc.returncode != 0:
                return []
            return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc.returncode != 0:
            return []
        paths: list[str] = []
        for ln in proc.stdout.splitlines():
            if len(ln) >= 4:
                p = ln[3:].strip()
                if " -> " in p:
                    p = p.split(" -> ", 1)[1].strip()
                if p:
                    paths.append(p)
        return paths
    except (OSError, subprocess.SubprocessError):
        return []


def _git_parent_sha(cwd: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD~1"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def apply_rcu_hook_overlay(
    payload: dict[str, Any],
    *,
    result: dict[str, Any],
    event: str,
    agent_id: str | None = None,
    rcu_overlay: bool | None = None,
) -> dict[str, Any]:
    """Apply Pillar 1 RCU read-through notices, Pillar 2 witnesses/ABI epochs, and verified-gate publication."""
    eff_rcu_overlay = rcu_overlay_enabled_from_env() if rcu_overlay is None else bool(rcu_overlay)
    eff_witness = witness_abi_enabled_from_env() if rcu_overlay is None else bool(rcu_overlay)
    if not eff_rcu_overlay and not eff_witness:
        return result

    eff_event = str(event or payload.get("hook_event_name") or "")
    if eff_event != "PostToolUse":
        return result

    eff_agent = str(agent_id or payload.get("session_id") or os.environ.get("SWARM_AGENT_ID") or "agent")
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    cwd = str(payload.get("cwd") or os.getcwd())

    rcu_store = RCUOverlayStore.for_worktree(cwd)
    if rcu_store is None:
        return result
    witness_store = WitnessABIStore.for_worktree(cwd) if eff_witness else None

    if tool_name in READ_TOOLS:
        path = str(tool_input.get("file_path") or tool_input.get("path") or "")
        if path:
            rel_read = normalize_repo_path(path, cwd=cwd)
            shadow_path, rcu_gen = resolve_read_through_file(
                cwd,
                rel_read,
                store=rcu_store,
                agent_id=eff_agent,
                require_import_edge=True,
            )
            notes: list[str] = []
            if shadow_path is not None and eff_rcu_overlay:
                notes.append(
                    f"[Swarm RCU overlay gen {rcu_gen}] `{rel_read}` has a verified peer update "
                    f"(read-only): {shadow_path}"
                )
            if witness_store is not None and rel_read:
                # Track per-worker read-set (path, abi_hash, exact read_rcu_gen) and surface witnesses.
                target_file = shadow_path if shadow_path is not None else (os.path.join(cwd, rel_read))
                exact_read_rcu_gen = int(rcu_gen) if shadow_path is not None else 0
                if os.path.isfile(target_file):
                    try:
                        with open(target_file, encoding="utf-8", errors="replace") as fh:
                            surf = compute_abi_surface(rel_read, fh.read())
                        witness_store.record_worker_read(
                            eff_agent,
                            rel_read,
                            file_abi_hash=surf.file_abi_hash,
                            symbol_abi_hashes=surf.symbol_abi_hashes,
                            read_rcu_gen=exact_read_rcu_gen,
                        )
                    except OSError:
                        pass
                if shadow_path is not None:
                    w_entries = witness_store.query_for_caller(eff_agent, [rel_read])
                    w_text = format_witness_briefing(w_entries)
                    if w_text:
                        notes.append(w_text)
            if notes:
                combined_note = "\n".join(notes)
                hso = result.get("hookSpecificOutput")
                if isinstance(hso, dict):
                    existing = str(hso.get("additionalContext") or "")
                    hso["additionalContext"] = f"{existing}\n{combined_note}".strip() if existing else combined_note
                else:
                    result = {
                        "continue": True,
                        "hookSpecificOutput": {
                            "hookEventName": eff_event,
                            "additionalContext": combined_note,
                        },
                    }
        return result

    if tool_name in TEST_TOOLS:
        cmd = str(tool_input.get("command") or tool_input.get("cmd") or "")
        output, failed = _extract_tool_output(payload)
        cmd_lower = cmd.lower()
        if not failed and any(tok in cmd_lower for tok in TEST_CMD_TOKENS):
            attempt_status = _test_attempt_status(cmd, output, failed=failed)
            if attempt_status == "worked":
                try:
                    pub_paths: list[str] = []
                    rcu_gen = 0
                    if eff_rcu_overlay:
                        pub = rcu_store.publish(cwd, agent_id=eff_agent, trigger="test_green")
                        if pub.published and pub.published_paths:
                            pub_paths = list(pub.published_paths)
                            rcu_gen = pub.generation
                    elif witness_store is not None:
                        pub_paths = _git_modified_paths(cwd, committed=False)
                    if witness_store is not None and pub_paths:
                        witness_store.publish_from_trace(
                            cwd,
                            agent_id=eff_agent,
                            modified_paths=pub_paths,
                            rcu_generation=rcu_gen,
                            trace_collected=False,
                        )
                except OSError:
                    pass
        elif not failed and detect_git_command(cmd) == "commit":
            try:
                pub_paths = []
                rcu_gen = 0
                if eff_rcu_overlay:
                    pub = rcu_store.publish(cwd, agent_id=eff_agent, trigger="commit_verified")
                    if pub.published and pub.published_paths:
                        pub_paths = list(pub.published_paths)
                        rcu_gen = pub.generation
                elif witness_store is not None:
                    pub_paths = _git_modified_paths(cwd, committed=True)
                if witness_store is not None and pub_paths:
                    witness_store.publish_from_trace(
                        cwd,
                        agent_id=eff_agent,
                        modified_paths=pub_paths,
                        base_sha=_git_parent_sha(cwd),
                        rcu_generation=rcu_gen,
                        trace_collected=False,
                    )
            except OSError:
                pass

    return result


def handle_rcu_hook_payload(
    payload: dict[str, Any],
    *,
    event: str,
    coordinator: str | None = None,
    agent_id: str | None = None,
    token: str | None = None,
    block_peer_claimed: bool = False,
    silence_on_clean: bool = True,
    merge_mode: str | None = None,
    rcu_overlay: bool | None = None,
) -> dict[str, Any]:
    """Delegate to ``hooks.handle_hook_payload`` and apply Pillar 1 RCU overlay hooks."""
    result = _base_handle_hook_payload(
        payload,
        event=event,
        coordinator=coordinator,
        agent_id=agent_id,
        token=token,
        block_peer_claimed=block_peer_claimed,
        silence_on_clean=silence_on_clean,
        merge_mode=merge_mode,
    )
    return apply_rcu_hook_overlay(
        payload,
        result=result,
        event=event,
        agent_id=agent_id,
        rcu_overlay=rcu_overlay,
    )
