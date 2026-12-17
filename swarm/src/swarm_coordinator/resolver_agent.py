"""Zero-dependency single-pass LLM merge resolver for `CheckpointMergeTrain` and CLI dogfooding.

Uses Python stdlib (`urllib.request`) against OpenRouter or any OpenAI-compatible chat completions API.
Implements the proven CooperBench Lap 1-5 resolver design:
- `ResolveHunks` (only attached when conflict hunks exist; omitted in semantic-repair mode)
- Safe path-confined `Read`, `Edit`, `MultiEdit` (with Python `ast.parse` preflight), and `Grep`
- Automatic post-edit verification loop (zero dead turns after markers clear and tests pass)
- Verify-gated reasoning effort escalation (`low -> medium` ONLY after a verification failure)
- Anthropic top-level `cache_control` + OpenRouter `x-session-id` sticky routing
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Callable
from urllib import error as urlerror
from urllib import request as urlrequest

from swarm_coordinator.board import _path_matches_pattern
from swarm_coordinator.merge_resolver import (
    apply_hunk_resolutions,
    find_conflict_hunks,
    list_conflict_marker_paths,
)
from swarm_coordinator.symbols import extract_file_surface

DEFAULT_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

RESOLVER_HUNK_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "ResolveHunks",
        "description": (
            "Resolve one or more labeled diff3 conflict hunks (`H1`, `H2`, ...) directly by stable hunk ID. "
            "Use mode='ours', 'theirs', or 'ours+theirs' for zero-code resolution; "
            "mode='patch_ours' or 'patch_theirs' with compact `edits: [{old, new}]` for large hunks; "
            "or mode='replace' with ONLY the merged lines for small custom hunks (no conflict markers)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "resolutions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "mode": {
                                "type": "string",
                                "enum": ["ours", "theirs", "ours+theirs", "patch_ours", "patch_theirs", "replace"],
                            },
                            "text": {"type": "string"},
                            "edits": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "old": {"type": "string"},
                                        "new": {"type": "string"},
                                    },
                                    "required": ["old", "new"],
                                },
                            },
                        },
                        "required": ["id", "mode"],
                    },
                }
            },
            "required": ["resolutions"],
        },
    },
}

BASE_RESOLVER_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "Read",
            "description": "Read a file inside the integration worktree with 1-based line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "offset": {"type": "integer", "default": 1},
                    "limit": {"type": "integer", "default": 600},
                },
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Edit",
            "description": "Replace one exact substring in a file inside the integration worktree.",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                },
                "required": ["file_path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "MultiEdit",
            "description": "Atomically apply multiple exact substring edits across one or more files (with Python AST preflight).",
            "parameters": {
                "type": "object",
                "properties": {
                    "edits": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "file_path": {"type": "string"},
                                "old_string": {"type": "string"},
                                "new_string": {"type": "string"},
                            },
                            "required": ["file_path", "old_string", "new_string"],
                        },
                    }
                },
                "required": ["edits"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Grep",
            "description": "Search for a regex pattern in repo files inside the integration worktree.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string", "default": "."},
                },
                "required": ["pattern"],
            },
        },
    },
]

HttpPostFn = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]
VerifyFn = Callable[[], dict[str, Any]]


def _default_http_post(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urlrequest.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urlerror.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Resolver HTTP {exc.code}: {detail}") from exc


def _resolve_api_config(
    api_key: str | None = None,
    base_url: str | None = None,
) -> tuple[str, str]:
    eff_key = (
        api_key
        or os.environ.get("OPENROUTER_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()
    if not eff_key:
        raise ValueError(
            "No API key found for --resolver-model. Set OPENROUTER_API_KEY (or OPENAI_API_KEY with --api-base)."
        )
    if base_url:
        eff_url = base_url.rstrip("/")
        if not eff_url.endswith("/chat/completions"):
            eff_url = f"{eff_url}/chat/completions"
    elif os.environ.get("OPENROUTER_API_KEY") or not os.environ.get("OPENAI_BASE_URL"):
        eff_url = DEFAULT_OPENROUTER_URL
    else:
        eff_url = os.environ["OPENAI_BASE_URL"].rstrip("/")
        if not eff_url.endswith("/chat/completions"):
            eff_url = f"{eff_url}/chat/completions"
    return eff_url, eff_key


def _safe_path(root: Path, rel: str) -> Path:
    fp = (root / str(rel)).resolve()
    root_res = root.resolve()
    if fp != root_res and not str(fp).startswith(str(root_res) + os.sep):
        raise ValueError(f"path escapes worktree: {rel}")
    return fp


def _strip_line_prefixes(text: str) -> str:
    return "\n".join(re.sub(r"^\s*\d+:\s?", "", ln) for ln in text.splitlines())


def _rel_worktree_path(wt: Path, fp: Path) -> str:
    return str(fp.resolve().relative_to(wt.resolve())).replace("\\", "/")


def _match_sealed_pattern(rel: str, sealed_patterns: tuple[str, ...] | list[str]) -> str | None:
    for pat in sealed_patterns:
        if pat and _path_matches_pattern(rel, pat):
            return str(pat)
    return None


def _check_pinned_content(
    rel: str,
    content: str,
    contract_pins: tuple[dict[str, Any], ...] | list[dict[str, Any]],
) -> str | None:
    if not contract_pins:
        return None
    matching = [r for r in contract_pins if _path_matches_pattern(rel, str(r.get("pattern") or ""))]
    if not matching:
        return None
    surf = extract_file_surface(rel, content)
    sym_map = surf.symbol_map()
    for rule in matching:
        sym = str(rule.get("symbol") or "").strip()
        want_sig = str(rule.get("pinned_sig_hash") or "").strip()
        want_con = str(rule.get("pinned_contract_hash") or "").strip()
        if sym:
            s_obj = sym_map.get(sym)
            if s_obj is None:
                return f"Contract pin violation: symbol {rel}::{sym} removed"
            if want_sig and s_obj.sig_hash != want_sig:
                return f"Contract pin violation: signature drifted on {rel}::{sym} ({s_obj.signature})"
            if want_con and s_obj.contract_hash != want_con:
                return f"Contract pin violation: contract drifted on {rel}::{sym}"
        elif want_sig and surf.api_hash != want_sig:
            return f"Contract pin violation: API hash drifted on {rel}"
    return None


def _exec_resolver_tool(
    wt: Path,
    name: str,
    args: dict[str, Any],
    *,
    sealed_patterns: tuple[str, ...] | list[str] = (),
    contract_pins: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
) -> tuple[str, bool]:
    """Execute one safe resolver tool; returns `(output_text, mutated_files)`."""
    if name == "Read":
        fp = _safe_path(wt, str(args.get("file_path") or ""))
        if not fp.is_file():
            return f"Error: file not found: {args.get('file_path')}", False
        lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        off = max(1, int(args.get("offset") or 1))
        lim = max(1, min(2000, int(args.get("limit") or 600)))
        chunk = lines[off - 1 : off - 1 + lim]
        out = "\n".join(f"{off + i}: {ln}" for i, ln in enumerate(chunk))
        return out[:24000], False

    if name == "Edit":
        fp = _safe_path(wt, str(args.get("file_path") or ""))
        if not fp.is_file():
            return f"Error: file not found: {args.get('file_path')}", False
        rel = _rel_worktree_path(wt, fp)
        hit_pat = _match_sealed_pattern(rel, sealed_patterns)
        if hit_pat is not None:
            return f"Error: sealed test/spec path {rel!r} cannot be edited (rule {hit_pat!r}, rolled back)", False
        cur = fp.read_text(encoding="utf-8", errors="replace")
        old_s = str(args.get("old_string") or "")
        new_s = str(args.get("new_string") or "")
        if old_s and old_s in cur:
            nxt = cur.replace(old_s, new_s, 1)
        else:
            stripped = _strip_line_prefixes(old_s)
            if stripped and stripped in cur:
                nxt = cur.replace(stripped, new_s, 1)
            else:
                return f"Error: old_string not found in {args.get('file_path')}", False
        if fp.suffix == ".py":
            try:
                ast.parse(nxt)
            except SyntaxError as exc:
                return f"Error: Python SyntaxError line {exc.lineno}: {exc.msg} (rolled back)", False
        pin_err = _check_pinned_content(rel, nxt, contract_pins)
        if pin_err is not None:
            return f"Error: {pin_err} (rolled back)", False
        fp.write_text(nxt, encoding="utf-8")
        return f"Edited {args.get('file_path')}.", True

    if name == "MultiEdit":
        edits = args.get("edits")
        if not isinstance(edits, list) or not edits:
            return "Error: edits must be a non-empty list", False
        staged: dict[Path, str] = {}
        for idx, item in enumerate(edits):
            if not isinstance(item, dict):
                return f"Error: edits[{idx}] must be an object", False
            fp = _safe_path(wt, str(item.get("file_path") or ""))
            if not fp.is_file():
                return f"Error: file not found: {item.get('file_path')}", False
            rel = _rel_worktree_path(wt, fp)
            hit_pat = _match_sealed_pattern(rel, sealed_patterns)
            if hit_pat is not None:
                return f"Error: edits[{idx}] targets sealed test/spec path {rel!r} (rule {hit_pat!r}, rolled back)", False
            cur = staged.get(fp) if fp in staged else fp.read_text(encoding="utf-8", errors="replace")
            old_s = str(item.get("old_string") or "")
            new_s = str(item.get("new_string") or "")
            if old_s and old_s in cur:
                nxt = cur.replace(old_s, new_s, 1)
            else:
                stripped = _strip_line_prefixes(old_s)
                if stripped and stripped in cur:
                    nxt = cur.replace(stripped, new_s, 1)
                else:
                    return f"Error: edits[{idx}] old_string not found in {item.get('file_path')} (rolled back)", False
            staged[fp] = nxt
        for fp, content in staged.items():
            if fp.suffix == ".py":
                try:
                    ast.parse(content)
                except SyntaxError as exc:
                    return f"Error: Python SyntaxError in {fp.name}:{exc.lineno}: {exc.msg} (rolled back)", False
            rel = _rel_worktree_path(wt, fp)
            pin_err = _check_pinned_content(rel, content, contract_pins)
            if pin_err is not None:
                return f"Error: {pin_err} (rolled back)", False
        for fp, content in staged.items():
            fp.write_text(content, encoding="utf-8")
        return f"Applied {len(edits)} edit(s) across {len(staged)} file(s).", True

    if name == "Grep":
        pat = str(args.get("pattern") or "")
        target = _safe_path(wt, str(args.get("path") or "."))
        if not pat:
            return "Error: empty pattern", False
        proc = subprocess.run(
            ["git", "grep", "-n", "-E", pat, "--", str(target.relative_to(wt.resolve())) if target != wt.resolve() else "."],
            cwd=str(wt),
            capture_output=True,
            text=True,
            check=False,
        )
        return (proc.stdout or "(no matches)")[:6500], False

    return f"Error: unsupported tool {name!r}", False


def run_llm_merge_resolver(
    worktree: Path,
    brief: str,
    merge_state: dict[str, Any],
    *,
    model: str,
    verify_fn: VerifyFn | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    reasoning_effort: str = "low",
    max_turns: int = 6,
    timeout: float = 90.0,
    session_id: str | None = None,
    http_post: HttpPostFn | None = None,
) -> dict[str, Any]:
    """Run a bounded single-pass LLM conflict or semantic-repair resolver inside `worktree`."""
    post_fn = http_post or _default_http_post
    if http_post is None:
        eff_url, eff_key = _resolve_api_config(api_key=api_key, base_url=base_url)
    else:
        eff_url = base_url or DEFAULT_OPENROUTER_URL
        eff_key = api_key or "test-key"

    wt = Path(worktree).resolve()
    sealed_patterns = tuple(str(p) for p in (merge_state.get("sealed_patterns") or ()) if str(p).strip())
    contract_pins = tuple(merge_state.get("contract_pins") or ())
    live_hunks = find_conflict_hunks(wt, list(merge_state.get("conflicting_paths") or []))
    stable_ids: dict[tuple[str, str], str] = {
        (h.path, h.fingerprint): h.hunk_id for h in live_hunks if h.hunk_id and h.fingerprint
    }

    tools = list(BASE_RESOLVER_TOOLS)
    if live_hunks:
        tools.insert(0, RESOLVER_HUNK_TOOL)
        sys_msg = (
            "You are a fast, concise single-pass Git merge resolver. "
            "Every conflict hunk has a stable ID `[HUNK H1]`, `[HUNK H2]`, ... in your prompt. "
            "Call `ResolveHunks` in Turn 1 for ALL hunks (`mode='ours'`, `'theirs'`, `'ours+theirs'`, "
            "`'patch_ours'`/`'patch_theirs'` with compact `edits`, or `'replace'` for small custom hunks). "
            "Use `Edit`/`MultiEdit` only if a non-conflict line also needs adjustment. Emit no prose; "
            "once zero conflict markers remain, the merge train automatically runs verification and commits."
        )
    else:
        sys_msg = (
            "You are a fast, concise post-merge semantic repair resolver. "
            "Zero conflict markers remain, but post-merge verification failed. "
            "Diagnose the failure from the merged files and branch diffs in your prompt and fix it in Turn 1 "
            "using `Edit` or `MultiEdit`, preserving both features cleanly. Emit no prose."
        )

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": brief},
    ]

    is_anthropic = "anthropic" in model.lower() or "claude" in model.lower()
    headers = {
        "Authorization": f"Bearer {eff_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/Keeno-Corp/paprika3d",
        "X-Title": "swarm-coordinator-merge-train",
    }
    if session_id:
        headers["x-session-id"] = session_id

    verify_failed = False
    turns = 0
    prompt_tokens = 0
    completion_tokens = 0
    cached_tokens = 0
    reported_cost_usd = 0.0
    effort_history: list[str] = []

    for turn in range(max(1, int(max_turns))):
        turns = turn + 1
        eff = ("medium" if reasoning_effort == "low" else reasoning_effort) if verify_failed else reasoning_effort
        effort_history.append(eff)

        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "tools": tools,
            "temperature": 0.0,
        }
        if eff:
            body["reasoning"] = {"effort": eff}
        if is_anthropic:
            body["cache_control"] = {"type": "ephemeral"}

        resp = post_fn(eff_url, headers, body, timeout)
        usage = resp.get("usage") or {}
        prompt_tokens += int(usage.get("prompt_tokens", 0) or 0)
        completion_tokens += int(usage.get("completion_tokens", 0) or 0)
        cached_tokens += int((usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0)
        if usage.get("cost") is not None:
            try:
                reported_cost_usd += float(usage["cost"])
            except (TypeError, ValueError):
                pass

        choice = (resp.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        messages.append(msg)
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            break

        mutated = False
        for tc in tool_calls:
            fn = tc.get("function") or {}
            tname = str(fn.get("name") or "")
            try:
                targs = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                targs = {}

            if tname == "ResolveHunks":
                res_list = targs.get("resolutions") if isinstance(targs.get("resolutions"), list) else []
                sealed_hunk_ids = {
                    h.hunk_id for h in live_hunks if _match_sealed_pattern(h.path, sealed_patterns) is not None
                }
                filtered_res = [
                    r for r in res_list if not (isinstance(r, dict) and str(r.get("hunk_id") or "") in sealed_hunk_ids)
                ]
                blocked_count = len(res_list) - len(filtered_res)
                h_out = apply_hunk_resolutions(wt, live_hunks, filtered_res) if filtered_res else {"applied": 0}
                if blocked_count:
                    h_out["blocked_sealed_hunks"] = blocked_count
                if h_out.get("applied"):
                    mutated = True
                    live_hunks = find_conflict_hunks(wt, id_by_key=stable_ids)
                    for h in live_hunks:
                        if h.hunk_id and h.fingerprint:
                            stable_ids.setdefault((h.path, h.fingerprint), h.hunk_id)
                out_text = json.dumps(h_out)
            else:
                try:
                    out_text, did_edit = _exec_resolver_tool(
                        wt,
                        tname,
                        targs,
                        sealed_patterns=sealed_patterns,
                        contract_pins=contract_pins,
                    )
                    if did_edit:
                        mutated = True
                        live_hunks = find_conflict_hunks(wt, id_by_key=stable_ids)
                except Exception as exc:  # noqa: BLE001
                    out_text = f"Error: {tname} failed: {exc!r}"

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id", f"call_{turn}"),
                    "content": out_text[:24000],
                }
            )

        rem_markers = list_conflict_marker_paths(wt)
        if mutated and not rem_markers:
            if verify_fn is None:
                break
            v_res = verify_fn()
            if v_res.get("passed"):
                break
            verify_failed = True
            fail_out = str(v_res.get("output") or "")[:2500]
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Zero conflict markers remain, but verification (`{v_res.get('cmd', 'tests')}`, "
                        f"exit {v_res.get('returncode')}) failed:\n```\n{fail_out}\n```\n"
                        "Fix the integration bug using `Edit` or `MultiEdit`."
                    ),
                }
            )

    return {
        "model": model,
        "turns": turns,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cached_tokens": cached_tokens,
        "reported_cost_usd": round(reported_cost_usd, 6),
        "effort_history": effort_history,
        "remaining_markers": list_conflict_marker_paths(wt),
    }


def make_llm_resolver_callback(
    model: str,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    reasoning_effort: str = "low",
    max_turns: int = 6,
    timeout: float = 90.0,
    http_post: HttpPostFn | None = None,
) -> Callable[[Path, str, dict[str, Any], str | None, VerifyFn | None], dict[str, Any]]:
    """Build a resolver callback pluggable directly into `CheckpointMergeTrain.process_one` / `drain`."""

    def _callback(
        wt: Path,
        brief: str,
        merge_state: dict[str, Any],
        verification_failure: str | None,
        verify_fn: VerifyFn | None = None,
    ) -> dict[str, Any]:
        del verification_failure  # already embedded in `brief`
        branch = str(merge_state.get("conflicted_branch") or "checkpoint")
        return run_llm_merge_resolver(
            wt,
            brief,
            merge_state,
            model=model,
            verify_fn=verify_fn,
            api_key=api_key,
            base_url=base_url,
            reasoning_effort=reasoning_effort,
            max_turns=max_turns,
            timeout=timeout,
            session_id=f"merge-train:{branch}",
            http_post=http_post,
        )

    return _callback
