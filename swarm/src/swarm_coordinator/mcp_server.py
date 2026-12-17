"""BYOA Swarm Coordinator MCP Server (stdio + authenticated HTTP + /status UI).

Security defaults (per rea RISKS.md):
- Binds strictly to `127.0.0.1` by default.
- Refuses to bind to non-loopback addresses unless a bearer `token` is configured.
- Rejects cross-origin browser requests (`Origin` header) on mutating RPC endpoints.
"""

from __future__ import annotations

import base64
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import sys
from typing import Any, TextIO
from urllib.parse import urlsplit

from swarm_coordinator.git_http import SessionGitRemote
from swarm_coordinator.middleware import CoordinatorMiddleware

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "swarm_share",
        "description": "Share a provenance-backed discovery, claim, or decision (s³ minimal write; preserves competing claims instead of overwriting).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "topic": {"type": "string"},
                "claim": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}},
                "evidence": {"type": "string", "default": ""},
                "metadata": {"type": "object"},
                "predicate_key": {"type": "string"},
            },
            "required": ["agent_id", "topic", "claim"],
        },
    },
    {
        "name": "swarm_query",
        "description": "Query shared claims, disagreements, API skew, and active peer status (s³ + MIGRO deferred-selectivity read).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "topic": {"type": "string", "default": ""},
                "query": {"type": "string", "default": ""},
                "paths": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["agent_id"],
        },
    },
    {
        "name": "swarm_preflight_merge",
        "description": "Run fast (~20ms) real `git merge-tree` dry-merge against target branch and/or active peer worktrees.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "repo_root": {"type": "string"},
                "target_ref": {"type": "string"},
                "peer_worktrees": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["agent_id", "repo_root"],
        },
    },
    {
        "name": "swarm_join",
        "description": "Register an agent (and optional git worktree/branch) with the swarm coordinator.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "role": {"type": "string", "default": "worker"},
                "worktree": {"type": "string", "default": ""},
                "branch": {"type": "string", "default": ""},
            },
            "required": ["agent_id"],
        },
    },
    {
        "name": "swarm_leave",
        "description": "Release an agent's active edit spans and focus entries.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "reason": {"type": "string", "default": "leave"},
            },
            "required": ["agent_id"],
        },
    },
    {
        "name": "swarm_read",
        "description": "Record a file/grep read for SSI rw-skew tracking and Packet ECN hotspot hints.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "path": {"type": "string", "default": ""},
                "candidates": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["agent_id"],
        },
    },
    {
        "name": "swarm_preflight_edit",
        "description": "Strictly read-only edit preflight checking symbol spans, SSI rw-skew, and test taints.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "path": {"type": "string"},
                "symbol": {"type": "string", "default": ""},
                "base_epoch": {"type": "integer"},
            },
            "required": ["agent_id", "path"],
        },
    },
    {
        "name": "swarm_edit",
        "description": "Record a file/symbol edit and receive conflict risk + causal board footer.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "path": {"type": "string"},
                "symbol": {"type": "string", "default": ""},
                "summary": {"type": "string", "default": ""},
                "base_epoch": {"type": "integer"},
                "start_line": {"type": "integer", "default": 0},
                "end_line": {"type": "integer", "default": 0},
                "metadata": {"type": "object"},
                "include_footer": {"type": "boolean", "default": True},
            },
            "required": ["agent_id", "path"],
        },
    },
    {
        "name": "swarm_test_result",
        "description": "Record a worker's test pass/fail outcome and optional runner output for causal tainting.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "passed": {"type": "boolean"},
                "summary": {"type": "string", "default": ""},
                "paths": {"type": "array", "items": {"type": "string"}},
                "output": {"type": "string", "default": ""},
                "metadata": {"type": "object"},
            },
            "required": ["agent_id", "passed"],
        },
    },
    {
        "name": "swarm_publish",
        "description": "Run atomic publish preflight; commits cleanly or returns rebase directive if stale.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "updates": {"type": "object", "additionalProperties": {"type": ["string", "null"]}},
                "base_epoch": {"type": "integer"},
                "summary": {"type": "string", "default": ""},
            },
            "required": ["agent_id", "updates"],
        },
    },
    {
        "name": "swarm_retract",
        "description": "Retract a broken or outdated claim with an audit reason (peer governance rollback).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "claim_id": {"type": "integer"},
                "reason": {"type": "string", "default": ""},
            },
            "required": ["agent_id", "claim_id"],
        },
    },
    {
        "name": "swarm_sync",
        "description": "Update an agent's base_epoch after pulling/rebasing on the latest shared epoch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "epoch": {"type": "integer"},
            },
            "required": ["agent_id"],
        },
    },
    {
        "name": "swarm_status",
        "description": "Inspect current epoch, active agents, touched paths, disagreements, test taints, and recent merges.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "swarm_briefing",
        "description": "Fetch a bounded causal coordination briefing (plus 270M neural oracle readout when attached).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "query": {"type": "string", "default": ""},
                "focus_paths": {"type": "array", "items": {"type": "string"}},
                "focus_symbols": {"type": "array", "items": {"type": "string"}},
                "kind": {"type": "string"},
                "query_mode": {"type": "string"},
            },
            "required": ["agent_id"],
        },
    },
    {
        "name": "swarm_checkpoint",
        "description": "Enqueue a verified worker commit (either local `worktree`, or remote `branch` + `commit_sha` already pushed to Git remote) onto the serialized checkpoint merge train.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "worktree": {"type": "string", "default": ""},
                "branch": {"type": "string", "default": ""},
                "commit_sha": {"type": "string", "default": ""},
                "paths": {"type": "array", "items": {"type": "string"}},
                "require_clean": {"type": "boolean", "default": True},
            },
            "required": ["agent_id"],
        },
    },
    {
        "name": "swarm_train_status",
        "description": "Inspect checkpoint merge-train integration_head, epoch, queue counts, and recent landings/rejections.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "swarm_report_usage",
        "description": "Report worker LLM spend (USD) and turns to enforce per-agent and swarm budget circuit breakers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "cost_usd": {"type": "number", "default": 0.0},
                "turns": {"type": "integer", "default": 1},
            },
            "required": ["agent_id"],
        },
    },
    {
        "name": "swarm_guardrail_status",
        "description": "Inspect per-agent and swarm spend, turns, consecutive failure streaks, and circuit-breaker pause state.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
            },
        },
    },
    {
        "name": "swarm_pin_datum",
        "description": "Pin a non-destructive operator datum (`authority='operator'`) scoped to paths without retracting peer claims.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string"},
                "claim": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}},
                "evidence": {"type": "string", "default": ""},
            },
            "required": ["topic", "claim"],
        },
    },
    {
        "name": "swarm_add_rule",
        "description": "Add an operator `seal_test` (frozen test/spec glob) or `pin_contract` (merge-time AST signature pin) rule.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["seal_test", "pin_contract"]},
                "pattern": {"type": "string"},
                "symbol": {"type": "string", "default": ""},
                "pinned_sig_hash": {"type": "string", "default": ""},
                "pinned_contract_hash": {"type": "string", "default": ""},
                "reason": {"type": "string", "default": ""},
            },
            "required": ["kind", "pattern"],
        },
    },
    {
        "name": "swarm_remove_rule",
        "description": "Remove an operator rule by numeric ID.",
        "inputSchema": {
            "type": "object",
            "properties": {"rule_id": {"type": "integer"}},
            "required": ["rule_id"],
        },
    },
    {
        "name": "swarm_list_rules",
        "description": "List active `seal_test` and `pin_contract` operator rules with deny counts.",
        "inputSchema": {
            "type": "object",
            "properties": {"kind": {"type": "string"}},
        },
    },
    {
        "name": "swarm_sync_hold",
        "description": "Engage or release the Oscilloscope Sync Damper propagation hold.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "held": {"type": "boolean"},
                "reason": {"type": "string", "default": ""},
            },
            "required": ["held"],
        },
    },
    {
        "name": "swarm_sync_triggers",
        "description": "Configure structural triggers that automatically arm the Oscilloscope Sync Damper hold.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hold_on_llm_resolver": {"type": "boolean"},
                "hold_on_paths": {"type": "array", "items": {"type": "string"}},
                "hold_on_reject_streak": {"type": "integer"},
            },
        },
    },
    {
        "name": "swarm_tombstones",
        "description": "List active monotonic checkpoint tombstones and attached sticky invariants.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 50}},
        },
    },
    {
        "name": "swarm_configure_lanes",
        "description": "Configure path prefixes for parallel Phase 3 merge-train lanes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prefixes": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["prefixes"],
        },
    },
]


MINIMAL_TOOL_NAMES = frozenset({"swarm_share", "swarm_query", "swarm_preflight_merge", "swarm_retract"})
MINIMAL_TOOL_DEFINITIONS: list[dict[str, Any]] = [t for t in TOOL_DEFINITIONS if t["name"] in MINIMAL_TOOL_NAMES]


def dispatch_mcp_request(
    mw: CoordinatorMiddleware,
    req: dict[str, Any],
    *,
    minimal_tools: bool = True,
) -> dict[str, Any]:
    """Handle one JSON-RPC 2.0 MCP request against `CoordinatorMiddleware`."""
    req_id = req.get("id")
    method = str(req.get("method", ""))
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def err(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        return ok(
            {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "swarm-coordinator", "version": "0.2.0"},
                "capabilities": {"tools": {}},
            }
        )
    if method == "notifications/initialized":
        return ok({})
    if method == "tools/list":
        return ok({"tools": MINIMAL_TOOL_DEFINITIONS if minimal_tools else TOOL_DEFINITIONS})
    if method == "tools/call":
        name = str(params.get("name", ""))
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            payload = _call_tool(mw, name, args)
        except (KeyError, ValueError, TypeError) as exc:
            return err(-32602, f"invalid arguments for {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            return err(-32603, f"internal tool error in {name}: {exc}")
        return ok({"content": [{"type": "text", "text": json.dumps(payload, sort_keys=True)}]})
    return err(-32601, f"unknown method: {method}")


def _call_tool(mw: CoordinatorMiddleware, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "swarm_share":
        return mw.on_share(
            str(args["agent_id"]),
            str(args["topic"]),
            str(args["claim"]),
            paths=list(args.get("paths") or ()),
            evidence=str(args.get("evidence", "")),
            metadata=dict(args.get("metadata") or {}),
            predicate_key=str(args.get("predicate_key") or ""),
        )
    if name == "swarm_query":
        return mw.on_query(
            str(args["agent_id"]),
            topic=str(args.get("topic", "")),
            paths=list(args.get("paths") or ()),
            query=str(args.get("query", "")),
        )
    if name == "swarm_preflight_merge":
        return mw.on_preflight_merge(
            str(args["agent_id"]),
            str(args["repo_root"]),
            target_ref=args.get("target_ref"),
            peer_worktrees=list(args.get("peer_worktrees") or ()),
        )
    if name == "swarm_join":
        return mw.join(
            str(args["agent_id"]),
            role=str(args.get("role", "worker")),
            worktree=str(args.get("worktree", "")),
            branch=str(args.get("branch", "")),
        )
    if name == "swarm_leave":
        return mw.leave(str(args["agent_id"]), reason=str(args.get("reason", "leave")))
    if name == "swarm_read":
        return mw.on_read(
            str(args["agent_id"]),
            str(args.get("path", "")),
            candidates=list(args.get("candidates") or ()),
        )
    if name == "swarm_preflight_edit":
        return mw.on_preflight_edit(
            str(args["agent_id"]),
            str(args["path"]),
            symbol=str(args.get("symbol", "")),
            base_epoch=args.get("base_epoch"),
        )
    if name == "swarm_edit":
        return mw.on_edit(
            str(args["agent_id"]),
            str(args["path"]),
            symbol=str(args.get("symbol", "")),
            summary=str(args.get("summary", "")),
            base_epoch=args.get("base_epoch"),
            start_line=int(args.get("start_line", 0)),
            end_line=int(args.get("end_line", 0)),
            metadata=dict(args.get("metadata") or {}),
            include_footer=bool(args.get("include_footer", True)),
        )
    if name == "swarm_test_result":
        return mw.on_test(
            str(args["agent_id"]),
            passed=bool(args["passed"]),
            summary=str(args.get("summary", "")),
            paths=list(args.get("paths") or ()),
            output=str(args.get("output", "")),
            metadata=dict(args.get("metadata") or {}),
        )
    if name == "swarm_publish":
        return mw.on_publish(
            str(args["agent_id"]),
            dict(args["updates"]),
            base_epoch=args.get("base_epoch"),
            summary=str(args.get("summary", "")),
        )
    if name == "swarm_retract":
        return mw.on_retract(
            str(args["agent_id"]),
            int(args["claim_id"]),
            reason=str(args.get("reason", "")),
        )
    if name == "swarm_sync":
        return mw.sync(str(args["agent_id"]), epoch=args.get("epoch"))
    if name == "swarm_status":
        return mw.status()
    if name == "swarm_briefing":
        return mw.briefing(
            str(args["agent_id"]),
            query=str(args.get("query", "")),
            focus_paths=list(args.get("focus_paths") or ()),
            focus_symbols=list(args.get("focus_symbols") or ()),
            kind=str(args.get("kind") or ""),
            query_mode=str(args.get("query_mode") or ""),
        )
    if name == "swarm_checkpoint":
        return mw.on_checkpoint(
            str(args["agent_id"]),
            str(args.get("worktree", "")),
            branch=str(args.get("branch", "")),
            commit_sha=str(args.get("commit_sha", "")),
            paths=list(args.get("paths") or ()),
            require_clean=bool(args.get("require_clean", True)),
        )
    if name == "swarm_train_status":
        return mw.on_train_status(limit=int(args.get("limit", 20)))
    if name == "swarm_report_usage":
        return mw.on_report_usage(
            str(args["agent_id"]),
            cost_usd=float(args.get("cost_usd", 0.0)),
            turns=int(args.get("turns", 1)),
        )
    if name == "swarm_guardrail_status":
        aid = args.get("agent_id")
        return mw.on_guardrail_status(agent_id=str(aid) if aid else None)
    if name == "swarm_pin_datum":
        return mw.on_pin_datum(
            str(args["topic"]),
            str(args["claim"]),
            paths=list(args.get("paths") or ()),
            evidence=str(args.get("evidence", "")),
        )
    if name == "swarm_add_rule":
        return mw.on_add_operator_rule(
            str(args["kind"]),
            str(args["pattern"]),
            symbol=str(args.get("symbol", "")),
            pinned_sig_hash=str(args.get("pinned_sig_hash", "")),
            pinned_contract_hash=str(args.get("pinned_contract_hash", "")),
            reason=str(args.get("reason", "")),
        )
    if name == "swarm_remove_rule":
        return mw.on_remove_operator_rule(int(args["rule_id"]))
    if name == "swarm_list_rules":
        k = args.get("kind")
        return mw.on_list_operator_rules(kind=str(k) if k else None)
    if name == "swarm_sync_hold":
        return mw.on_set_sync_hold(bool(args["held"]), reason=str(args.get("reason", "")))
    if name == "swarm_sync_triggers":
        return mw.on_configure_sync_triggers(
            hold_on_llm_resolver=args.get("hold_on_llm_resolver"),
            hold_on_paths=args.get("hold_on_paths"),
            hold_on_reject_streak=args.get("hold_on_reject_streak"),
        )
    if name == "swarm_tombstones":
        return mw.on_list_tombstones(limit=int(args.get("limit", 50)))
    if name == "swarm_configure_lanes":
        return mw.on_configure_lanes(list(args.get("prefixes") or ()))
    raise ValueError(f"unknown tool {name!r}")


def serve_stdio(
    mw: CoordinatorMiddleware,
    *,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    minimal_tools: bool = True,
) -> None:
    """Serve newline-delimited JSON-RPC MCP requests over stdio."""
    for line in stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
        else:
            resp = dispatch_mcp_request(mw, req, minimal_tools=minimal_tools)
        stdout.write(json.dumps(resp) + "\n")
        stdout.flush()


def _render_status_html(snap: dict[str, Any]) -> str:
    rows = []
    for aid, info in snap.get("agents", {}).items():
        paths = ", ".join(
            f"{p} ({sym})" if sym else p for p, sym in sorted(info.get("active_paths", {}).items())
        ) or "-"
        test_st = info.get("last_test_status") or "-"
        branch = info.get("branch") or "-"
        rows.append(
            f"<tr><td>{html.escape(aid)}</td><td>{html.escape(str(info.get('role', '')))}</td>"
            f"<td>{html.escape(branch)}</td><td>{info.get('base_epoch', 0)}</td>"
            f"<td>{html.escape(paths)}</td><td>{html.escape(test_st)}</td></tr>"
        )
    table = "".join(rows) or "<tr><td colspan='6'>No active agents</td></tr>"

    dis_items = []
    for d in snap.get("disagreements", []):
        sides = " vs ".join(
            f"<b>{html.escape(c['agent_id'])}</b>: {html.escape(c['claim'])}" for c in d.get("claims", [])
        )
        dis_items.append(f"<li><code>{html.escape(d['topic'])}</code> — {sides}</li>")
    dis_html = f"<h2>Active Disagreements</h2><ul>{''.join(dis_items)}</ul>" if dis_items else ""

    taint_items = [
        f"<li><code>{html.escape(t['test_name'])}</code> ({html.escape(t['path'])}) — {html.escape(t['agent_id'])}</li>"
        for t in snap.get("test_taints", [])
    ]
    taint_html = f"<h2>Active Test Taints</h2><ul>{''.join(taint_items)}</ul>" if taint_items else ""

    guard = snap.get("guardrails") or {}
    g_agents = guard.get("agents") or {}
    paused_items = [
        f"<li><b>{html.escape(aid)}</b>: {html.escape(str(info.get('pause_reason') or 'paused'))} "
        f"(spent=${float(info.get('spent_usd') or 0.0):.3f}, fails={int(info.get('consecutive_failures') or 0)})</li>"
        for aid, info in sorted(g_agents.items())
        if info.get("paused")
    ]
    guard_html = f"<h2>Paused Workers (Circuit Breaker)</h2><ul>{''.join(paused_items)}</ul>" if paused_items else ""
    swarm_spent = float(guard.get("swarm_spent_usd") or 0.0)

    op = snap.get("operator") or {}
    damper = op.get("sync_damper") or {}
    damper_html = ""
    if damper.get("held"):
        damper_html = (
            "<div style='border:2px solid #b45309;background:#fef3c7;padding:10px 12px;margin:12px 0'>"
            f"<b>SYNC DAMPER HELD</b> — {html.escape(str(damper.get('reason') or 'operator hold'))} "
            "(commits still verify on integration; worker sync fan-out paused until released)</div>"
        )

    tomb_items = [
        f"<li><code>#{t['queue_id']}</code> revert <code>{html.escape(str(t.get('revert_sha') or '')[:8])}</code> — "
        f"{html.escape(str(t.get('reason') or 'reverted'))}"
        + (f" | invariant: <code>{html.escape(str(t['invariant_cmd']))}</code>" if t.get("invariant_cmd") else "")
        + "</li>"
        for t in (op.get("tombstones") or [])
    ]
    tomb_html = f"<h2>Active Tombstones</h2><ul>{''.join(tomb_items)}</ul>" if tomb_items else ""

    rule_items = [
        f"<li><code>{html.escape(str(r['kind']))}</code> <code>{html.escape(str(r['pattern']))}"
        + (f"::{html.escape(str(r['symbol']))}" if r.get("symbol") else "")
        + f"</code> (denies={int(r.get('deny_count') or 0)})"
        + (f" — {html.escape(str(r['reason']))}" if r.get("reason") else "")
        + "</li>"
        for r in (op.get("rules") or [])
    ]
    rule_html = f"<h2>Operator Rules (Seals &amp; Contract Pins)</h2><ul>{''.join(rule_items)}</ul>" if rule_items else ""

    datum_items = [
        f"<li><code>{html.escape(str(d['topic']))}</code>: {html.escape(str(d['claim']))} "
        f"({html.escape(', '.join(d.get('paths') or []))})</li>"
        for d in (op.get("datums") or [])
    ]
    datum_html = f"<h2>Pinned Operator Datums</h2><ul>{''.join(datum_items)}</ul>" if datum_items else ""

    lane_q = op.get("queued_by_lane") or {}
    lane_heads = op.get("lane_heads") or {}
    lane_html = ""
    if lane_q or lane_heads:
        q_str = ", ".join(f"{k}: {v}" for k, v in sorted(lane_q.items())) or "none"
        h_str = ", ".join(f"{k}@{str(v)[:8]}" for k, v in sorted(lane_heads.items())) or "none"
        lane_html = f"<h2>Merge-Train Lanes</h2><p>Queued: <code>{html.escape(q_str)}</code> | Heads: <code>{html.escape(h_str)}</code></p>"

    return (
        "<!doctype html><html><head><meta charset='utf-8'><meta http-equiv='refresh' content='5'>"
        "<title>Swarm Coordinator</title>"
        "<style>body{font-family:monospace;padding:20px;max-width:980px;background:#fafaf8;color:#1b1b18}"
        "table{border-collapse:collapse;width:100%;margin-top:12px}"
        "th,td{border:1px solid #ccc;padding:6px 10px;text-align:left}th{background:#eee}</style></head><body>"
        f"<h1>Swarm Coordinator ({html.escape(str(snap.get('board_id', 'default')))})</h1>"
        f"<p>Epoch: <b>{snap.get('epoch', 0)}</b> | Active agents: <b>{snap.get('active_agents', 0)}</b> | "
        f"Published: <b>{snap.get('accepted_publishes', 0)}</b> | Blocked stale: <b>{snap.get('blocked_publishes', 0)}</b> | "
        f"Swarm spend: <b>${swarm_spent:.3f}</b> | Events: <b>{snap.get('logged_events', 0)}</b> | Oracle attached: <b>{snap.get('oracle_attached', False)}</b></p>"
        f"{damper_html}"
        "<table><thead><tr><th>Agent</th><th>Role</th><th>Branch</th><th>Base Epoch</th><th>Active Spans</th><th>Tests</th></tr></thead>"
        f"<tbody>{table}</tbody></table>{guard_html}{lane_html}{tomb_html}{rule_html}{datum_html}{dis_html}{taint_html}</body></html>"
    )


def create_http_server(
    mw: CoordinatorMiddleware,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: str | None = None,
    minimal_tools: bool = True,
    session_git: SessionGitRemote | None = None,
) -> ThreadingHTTPServer:
    """Create the authenticated HTTP MCP + status + optional `/git/` session bare remote server."""
    if host not in LOOPBACK_HOSTS and not (token and token.strip()):
        raise ValueError("Refusing non-loopback bind without a bearer token (--token or SWARM_COORDINATOR_TOKEN).")

    expected_token = token.strip() if token else None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _check_auth(self, *, allow_basic: bool = False) -> bool:
            if expected_token is None:
                return True
            header = self.headers.get("Authorization", "")
            if header.startswith("Bearer "):
                supplied = header[7:].strip()
                if hmac.compare_digest(supplied, expected_token):
                    return True
                self._send_json(403, {"error": "invalid bearer token"})
                return False
            if allow_basic and header.startswith("Basic "):
                try:
                    decoded = base64.b64decode(header[6:].strip()).decode("utf-8", errors="replace")
                    _, _, pwd = decoded.partition(":")
                    if hmac.compare_digest(pwd, expected_token):
                        return True
                except Exception:
                    pass
                self._send_json(403, {"error": "invalid credentials"})
                return False
            if allow_basic:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="swarm-session-git"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
            self._send_json(401, {"error": "missing bearer token"})
            return False

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _handle_git(self, method: str, body: bytes = b"") -> None:
            if session_git is None:
                self._send_json(404, {"error": "session git remote not enabled"})
                return
            if not self._check_auth(allow_basic=True):
                return
            parts = urlsplit(self.path)
            git_path_info = parts.path[len("/git") :] if parts.path.startswith("/git") else parts.path
            code, hdrs, resp_body = session_git.handle_http_request(
                method=method,
                path_info=git_path_info,
                query_string=parts.query,
                content_type=self.headers.get("Content-Type", ""),
                body=body,
            )
            self.send_response(code)
            has_len = False
            for k, v in hdrs.items():
                if k.lower() == "content-length":
                    has_len = True
                self.send_header(k, v)
            if not has_len:
                self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/git/"):
                self._handle_git("GET")
                return
            if self.path == "/health":
                self._send_json(200, {"ok": True, "epoch": mw.status()["epoch"]})
                return
            if not self._check_auth():
                return
            if self.path == "/status.json":
                self._send_json(200, mw.status())
                return
            if self.path in ("/", "/status"):
                page = _render_status_html(mw.status()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.headers.get("Origin"):
                self._send_json(403, {"error": "browser cross-origin requests refused"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            if self.path.startswith("/git/"):
                self._handle_git("POST", body=raw)
                return
            if not self._check_auth():
                return
            if self.path not in ("/rpc", "/mcp"):
                self._send_json(404, {"error": "not found"})
                return
            try:
                req = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                self._send_json(400, {"error": f"invalid JSON: {exc}"})
                return
            self._send_json(200, dispatch_mcp_request(mw, req, minimal_tools=minimal_tools))

    return ThreadingHTTPServer((host, int(port)), Handler)
