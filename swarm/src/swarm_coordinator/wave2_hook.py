"""Live Wave 2 query bridge; no model dependencies in worker hooks."""

import ast
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import rmtree
from time import perf_counter_ns
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from swarm_coordinator.behavioral_claims import python_proposal_evidence
from swarm_coordinator.git_snoop import _run_git, first_parent_edit_paths, resolve_repo_context
from swarm_coordinator.hooks import (
    EDIT_TOOLS, READ_TOOLS, TEST_CMD_TOKENS, TEST_TOOLS, _block_response, _context_response, _extract_new_string,
    _extract_old_string, _read_file_safely, extract_file_path,
)
from swarm_coordinator.import_graph import (
    is_structural_js, js_edit_call_evidence, js_evidence, js_file_structural_calls, python_edit_call_evidence,
    python_evidence, python_repair_call_evidence, task_references,
)
from swarm_coordinator.js_contract import (
    JS_PROPOSAL_CALL_BYTES, JS_PROPOSAL_CALL_LIMIT, JS_SUFFIXES, extract_js_contract_surfaces, js_tokens,
)
from swarm_coordinator.middleware import git_js_paths, untracked_js_paths
from swarm_coordinator.pretest import capture_id
from swarm_coordinator.py_contract import extract_py_contract_surfaces
from swarm_coordinator.sandbox import DEFAULT_ENV_ALLOWLIST, LOOPBACK_HOSTS
from swarm_coordinator.symbols import locate_edit_span


DECISION_HOOK_TOKEN_ENV = "SWARM_DECISION_HOOK_TOKEN"
DECISION_HTTP_TIMINGS_ENV = "SWARM_DECISION_HTTP_TIMINGS"
_DECISION_TIMEOUT_S = 10
_PRE_EDIT_DECISION_TIMEOUT_S = 30
_PYTHON_REPAIR_BYTES_PER_PATH = 32_768


def decision_hook_token(token=None):
    if token:
        return token
    return os.environ.get(DECISION_HOOK_TOKEN_ENV) or os.environ.get("SWARM_ORACLE_TOKEN") or None


def _shell_path_state(root, paths):
    state = {}
    for path in paths:
        try:
            info = (root / path).lstat()
        except OSError:
            state[path] = None
            continue
        state[path] = [info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    return state


def _shell_js_state(root):
    dirty = git_js_paths(root, "diff", "--name-only", "--no-renames", "-z", "HEAD", "--")
    return {
        "dirty": _shell_path_state(root, dirty) if dirty is not None else None,
        "untracked": _shell_path_state(root, untracked_js_paths(root)),
    }


def _head_commit(root):
    head = _run_git(["rev-parse", "--verify", "HEAD^{commit}"], cwd=root)
    return head.stdout.strip() if head.returncode == 0 else ""


def _clean_structural_calls(root, calls, *, exclude_targets=()):
    targets = tuple(dict.fromkeys(call[0] for call in calls))
    if not targets:
        return []
    status = _run_git(["--literal-pathspecs", "status", "--porcelain=v1", "-z",
                       "--no-renames", "--untracked-files=all", "--ignored", "--", *targets],
                      cwd=root, errors="surrogateescape")
    if status.returncode != 0:
        return []
    changed = {entry[3:] for entry in status.stdout.split("\0") if entry}
    changed.update(exclude_targets)
    return [call for call in calls if call[0] not in changed]


def _bounded_python_repair_calls(root, path, source):
    remaining = _PYTHON_REPAIR_BYTES_PER_PATH
    selected = []
    for call in python_repair_call_evidence(path, source, repo_root=root):
        size = len(json.dumps([path, *call])) + 2
        if size <= remaining:
            selected.append(call)
            remaining -= size
    return _clean_structural_calls(root, selected)


def _bounded_js_repair_calls(root, path, source, changed_calls):
    if len(source) > 512_000 or any(len(token) > 128 for token in js_tokens(source)):
        return _clean_structural_calls(root, changed_calls), []
    calls = js_file_structural_calls(path, source, repo_root=root, limit=JS_PROPOSAL_CALL_LIMIT + 1)
    if len(calls) > JS_PROPOSAL_CALL_LIMIT or len(json.dumps(calls)) > JS_PROPOSAL_CALL_BYTES:
        return _clean_structural_calls(root, changed_calls), []
    clean = _clean_structural_calls(root, [*calls, *changed_calls])
    clean_targets = {call[0] for call in clean}
    return ([call for call in changed_calls if call[0] in clean_targets],
            [call for call in calls if call[0] in clean_targets])


def _agent_state_dir(root, common_dir, agent):
    scope = sha256(os.fsencode(root) + b"\0" + str(agent).encode()).hexdigest()
    return common_dir / "swarm-decision-untracked" / scope


def _record_join_head(ctx, agent, head):
    if ctx is None or not head:
        return
    directory = _agent_state_dir(ctx.toplevel, ctx.common_dir, agent)
    marker = directory / "join_head"
    if marker.exists():
        return
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, head.encode("ascii"))
        finally:
            os.close(fd)
    except OSError:
        pass


def _read_join_head(ctx, agent):
    if ctx is not None:
        marker = _agent_state_dir(ctx.toplevel, ctx.common_dir, agent) / "join_head"
        try:
            value = marker.read_text(encoding="ascii").strip()
            if value:
                return value
        except OSError:
            pass
    return os.environ.get("SWARM_BASE_HEAD", "").strip()


def _session_changed_code_paths(root, join_head, head, *, limit=16):
    paths = []
    seen = set()

    def add_paths(raw, *, only=None):
        for path in raw.split("\0"):
            if (not path or path in seen or (only is not None and path not in only)
                    or not (is_structural_js(path) or path.endswith(".py"))):
                continue
            try:
                if not (root / path).is_file():
                    continue
            except OSError:
                continue
            seen.add(path)
            paths.append(path)
            if len(paths) >= limit:
                return True
        return False

    if join_head and head and join_head != head:
        edits = first_parent_edit_paths(root, join_head, head)
        if edits:
            res = _run_git(["diff", "--name-only", "--no-renames", "-z", join_head, head, "--"],
                           cwd=root, errors="surrogateescape")
            if res.returncode == 0 and add_paths(res.stdout, only=edits):
                return paths
    dirty = _run_git(["diff", "--name-only", "--no-renames", "-z", "HEAD", "--"], cwd=root, errors="surrogateescape")
    if dirty.returncode == 0 and add_paths(dirty.stdout):
        return paths
    untracked = _run_git(["ls-files", "--others", "--exclude-standard", "-z"], cwd=root, errors="surrogateescape")
    if untracked.returncode == 0:
        add_paths(untracked.stdout)
    return paths


def _stop_structural_calls(root, join_head, head, *, python_repairs, changed_python_providers, limit=16):
    changed_paths = _session_changed_code_paths(root, join_head, head, limit=limit)
    if not changed_paths:
        return []
    changed_set = set(changed_paths)
    collected = []
    for rel_path in changed_paths:
        try:
            content = (root / rel_path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if len(content) > 512_000:
            continue
        js = is_structural_js(rel_path)
        if len(collected) < limit:
            calls = (js_file_structural_calls(rel_path, content, repo_root=root, limit=8) if js
                     else python_edit_call_evidence(rel_path, None, content, repo_root=root))
            clean = _clean_structural_calls(root, calls, exclude_targets=changed_set)
            collected.extend([rel_path, *call] for call in clean[:limit - len(collected)])
        if not js:
            clean = _bounded_python_repair_calls(root, rel_path, content)
            changed_python_providers.update(call[0] for call in clean if call[0] in changed_set)
            python_repairs.extend([rel_path, *call] for call in clean)
    return collected


def shell_js_changes(payload, cwd, event, agent):
    tool = str(payload.get("tool_name") or payload.get("tool") or "")
    if tool not in TEST_TOOLS and event != "SessionEnd":
        return None
    agent = str(agent or payload.get("session_id") or os.environ.get("SWARM_AGENT_ID") or "agent")
    identifier = capture_id(agent, payload)
    if identifier is None and event != "SessionEnd":
        return None
    ctx = resolve_repo_context(cwd)
    if ctx is not None:
        root, common_dir = ctx.toplevel, ctx.common_dir
    else:
        try:
            repo = _run_git(["rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"], cwd=cwd)
        except OSError:
            return None
        paths = repo.stdout.splitlines()
        if repo.returncode != 0 or len(paths) != 2:
            return None
        root, common_dir = (Path(path).resolve() for path in paths)
    directory = _agent_state_dir(root, common_dir, agent)
    if event == "SessionEnd":
        rmtree(directory, ignore_errors=True)
        return None
    receipt = directory / f"{identifier}.json"
    try:
        if event == "PreToolUse":
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            state = {**_shell_js_state(root), "head": _head_commit(root)}
            receipt.write_text(json.dumps(state), encoding="utf-8")
        elif event in ("PostToolUse", "PostToolUseFailure"):
            try:
                before = json.loads(receipt.read_text(encoding="utf-8"))
            finally:
                receipt.unlink(missing_ok=True)
            if isinstance(before, dict) and isinstance(before.get("untracked"), dict):
                after = _shell_js_state(root)
                changed = [path for path, state in after["untracked"].items()
                           if state != before["untracked"].get(path)]
                if isinstance(before.get("dirty"), dict) and after["dirty"] is not None:
                    old_dirty, dirty = before["dirty"], after["dirty"]
                    changed.extend(path for path, state in dirty.items()
                                   if path not in old_dirty or state != old_dirty[path])
                    changed.extend(path for path in old_dirty if path not in dirty)
                head_before, head_after = before.get("head"), _head_commit(root)
                return changed, bool(head_before is not None and head_after and head_before != head_after)
    except (OSError, ValueError):
        pass
    return None


def decision_sandbox_env_allowlist(base=DEFAULT_ENV_ALLOWLIST):
    """Return a sandbox env allowlist extended with the read-only Decision hook token."""
    if DECISION_HOOK_TOKEN_ENV in base:
        return tuple(base)
    return (*base, DECISION_HOOK_TOKEN_ENV)


def _post(url, payload, *, token=None, timings=None, timeout=_DECISION_TIMEOUT_S):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(url, data=json.dumps(payload).encode(), headers=headers)
    if timings:
        start = perf_counter_ns()
        with urlopen(req, timeout=timeout) as response:
            body = response.read()
            elapsed_ms = (perf_counter_ns() - start) / 1_000_000
            request_id = response.headers.get("X-Swarm-Decision-Request-Id")
        if request_id and request_id.isascii() and request_id.isdecimal():
            try:
                with open(timings, "ab", buffering=0) as stream:
                    stream.write(f"{request_id} {elapsed_ms}\n".encode())
            except OSError:
                pass
        return json.loads(body)
    with urlopen(req, timeout=timeout) as response:
        return json.load(response)


def compile_worker_context(url, *, agent, task, paths, head_sha="", token=None):
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError("Wave 2 context requires a loopback endpoint")
    try:
        result = _post(url, {"agent_id": agent, "query": task[:1024], "paths": paths, "head_sha": head_sha},
                       token=decision_hook_token(token))
    except (OSError, ValueError):
        return ""
    suffix = result.get("suffix") if isinstance(result, dict) else None
    return suffix if isinstance(suffix, str) else ""


def _parameter_defaults(source, symbol):
    owner, _, name = symbol.rpartition(".")
    nodes = ast.parse(source).body
    if owner:
        nodes = [member for cls in nodes if isinstance(cls, ast.ClassDef) and cls.name == owner
                 for member in cls.body]
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            args = node.args
            return (tuple(map(ast.dump, args.defaults)),
                    tuple(ast.dump(default) if default is not None else None for default in args.kw_defaults))
    return None


def _signature_edit(source, symbol, old, new, *, replace_all):
    if new is None or not source or (not replace_all and source.count(old) != 1):
        return None
    updated = source.replace(old, new, -1 if replace_all else 1)
    signatures = [
        [s["signature"] for s in extract_py_contract_surfaces(text, focus_symbol=symbol)
         if s["symbol"] == symbol and s["kind"] == "function"]
        for text in (source, updated)
    ]
    before, after = signatures
    if len(before) != 1 or len(after) != 1 or max(len(before[0]), len(after[0])) > 200:
        return None
    edit = {"before": before[0], "after": after[0]}
    if before == after:
        if _parameter_defaults(source, symbol) == _parameter_defaults(updated, symbol):
            return None
        edit["defaults_changed"] = True
    return edit


def _js_signature_edit(source, updated):
    signatures = [
        {s["symbol"]: s["signature"] for s in extract_js_contract_surfaces(text) if s["kind"] == "function"}
        for text in (source, updated)
    ]
    before, after = signatures
    changed = [symbol for symbol in before.keys() & after.keys() if before[symbol] != after[symbol]]
    if len(changed) == 1:
        symbol, = changed
        return symbol, {"before": before[symbol], "after": after[symbol]}
    return "", None


def _replacement(inputs):
    return next((value for key in ("new_string", "Replacement", "new_str")
                 if isinstance(value := inputs.get(key), str)), None)


def _edited_source(source, edits):
    if source is None or not edits:
        return None
    for edit in edits:
        old, new = _extract_old_string(edit), _replacement(edit)
        if not old or new is None or old not in source:
            return None
        replace_all = edit.get("replace_all") is True
        if not replace_all and source.count(old) != 1:
            return None
        source = source.replace(old, new, -1 if replace_all else 1)
    return source


def _unchanged_write(path, content):
    try:
        proposed = content.encode("utf-8")
        with path.open("rb") as current:
            return current.read(len(proposed) + 1) == proposed
    except (OSError, UnicodeError):
        return False


def apply_decision(url, payload, cwd, event, agent, v0, *, token=None, snooped_paths=None, timings=None,
                   _snooped_path=False):
    tool = str(payload.get("tool_name") or payload.get("tool") or "")
    inputs = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    post_tool = event == "PostToolUse" or (event == "PostToolUseFailure" and tool in TEST_TOOLS)
    if snooped_paths and post_tool:
        ctx = resolve_repo_context(cwd)
        js_paths = list(dict.fromkeys(p for p in snooped_paths if p.endswith(JS_SUFFIXES)))
        if ctx and js_paths:
            for path in js_paths[:12]:
                v0 = apply_decision(
                    url, {**payload, "tool_input": {**inputs, "file_path": str(ctx.toplevel / path)}},
                    cwd, event, agent, v0, token=token, timings=timings, _snooped_path=True,
                )
            return v0
    path = extract_file_path(inputs)
    command = str(inputs.get("command", ""))
    paths = []
    symbols = []
    ctx = None
    signature_edit = None
    source = None
    if event == "PreToolUse" and tool in EDIT_TOOLS and path:
        ctx = resolve_repo_context(cwd)
        root = ctx.toplevel if ctx else cwd
        try:
            paths = [str((cwd / path).resolve().relative_to(root))]
        except ValueError:
            return v0
        kind = "edit"
        anchor = _extract_old_string(inputs)
        if anchor:
            source = _read_file_safely(path, cwd)
            _, _, symbol = locate_edit_span(paths[0], source, old_string=anchor)
            symbols = [symbol] if symbol else []
            if symbols and paths[0].endswith(".py"):
                replacement = _replacement(inputs)
                signature_edit = _signature_edit(source, symbol, anchor, replacement,
                                                 replace_all=inputs.get("replace_all") is True)
        summary = str(inputs.get("new_string") or inputs.get("content") or inputs.get("edits") or "")[:512]
    elif event == "PreToolUse" and tool == "Bash" and any(t in command for t in TEST_CMD_TOKENS):
        kind, summary = "test", command[:512]
    elif event == "Stop" and not payload.get("stop_hook_active"):
        kind, summary = "stop", "worker handoff"
    elif post_tool and (tool in READ_TOOLS or tool in EDIT_TOOLS or tool in TEST_TOOLS):
        if path:
            ctx = resolve_repo_context(cwd)
            root = ctx.toplevel if ctx else cwd
            try:
                paths = [str((cwd / path).resolve().relative_to(root))]
            except ValueError:
                paths = []
        kind = "post_tool"
        summary = (command or str(inputs.get("pattern") or path or tool))[:512]
    else:
        return v0
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError("Wave 2 decisions require a loopback endpoint")
    query = {
        "agent_id": str(agent or payload.get("session_id") or os.environ.get("SWARM_AGENT_ID") or "agent"),
        "kind": kind,
        "tool_name": tool,
        "paths": paths,
        "symbols": symbols,
        "summary": summary,
        "v0_visible": bool(v0.get("additionalContext") or v0.get("decision") == "block"),
        "v0_blocked": v0.get("decision") == "block",
    }
    if _snooped_path:
        query["transient_focus"] = True
    if signature_edit:
        query["signature_edit"] = signature_edit
    if paths and paths[0].endswith((".py", *JS_SUFFIXES)):
        js = paths[0].endswith(JS_SUFFIXES)
        evidence_key, collect = ("js_evidence", js_evidence) if js else ("python_evidence", python_evidence)
        replacement = inputs.get("content")
        updated = None
        if kind == "edit" and tool in {"Write", "write_file"} and isinstance(replacement, str):
            query[evidence_key] = collect(paths[0], replacement, full_write=True)
            source, updated = _read_file_safely(path, cwd), replacement
            if source is not None and len(updated) <= 512_000 and _unchanged_write(cwd / path, updated):
                query["unchanged_source"] = True
            if js:
                symbol, edit = _js_signature_edit(source, updated)
                if edit:
                    query.update(symbols=[symbol], signature_edit=edit)
        else:
            if source is None:
                source = _read_file_safely(path, cwd)
            raw_edits = inputs.get("edits")
            edits = raw_edits if isinstance(raw_edits, list) else [inputs]
            updated = (_edited_source(source, edits) if kind == "edit"
                       and all(isinstance(edit, dict) for edit in edits) else None)
            if updated is not None and updated == source:
                query["unchanged_source"] = True
            if js and updated is not None:
                query[evidence_key] = collect(paths[0], updated, full_write=True)
                symbol, edit = _js_signature_edit(source, updated)
                if edit:
                    query.update(symbols=[symbol], signature_edit=edit)
            elif js and kind == "post_tool" and source is not None:
                query[evidence_key] = collect(paths[0], source, full_write=True)
            else:
                snippets = []
                if kind == "edit":
                    for edit in edits:
                        if isinstance(edit, dict):
                            snippet = _extract_new_string(edit) or edit.get("content")
                            if isinstance(snippet, str):
                                snippets.append(snippet)
                query[evidence_key] = collect(paths[0], source, *snippets)
        if updated is not None:
            if js:
                context, calls = js_edit_call_evidence(paths[0], source, updated, repo_root=root)
                if context:
                    query["js_call_context"] = context
            else:
                calls = python_edit_call_evidence(paths[0], source, updated, repo_root=root)
                if kind == "edit" and payload.get("behavioral_claims") is True:
                    query["python_behavioral_calls"] = python_proposal_evidence(paths[0], source, updated, repo_root=root)
                if ctx and (repairs := _bounded_python_repair_calls(root, paths[0], updated)):
                    query["python_repair_calls"] = repairs
            if js and ctx and is_structural_js(paths[0]):
                calls, query["js_repair_calls"] = _bounded_js_repair_calls(root, paths[0], updated, calls)
            elif calls and ctx:
                calls = _clean_structural_calls(root, calls)
            if calls and ctx:
                query["structural_calls"] = calls
    task = os.environ.get("SWARM_TASK", "")
    if task:
        query["task_references"] = task_references(task[:16_384])
    ctx = ctx or resolve_repo_context(cwd)
    head = _head_commit(ctx.toplevel) if ctx else ""
    if head:
        query["head_sha"] = head
        if kind != "stop":
            _record_join_head(ctx, query["agent_id"], head)
    if kind == "stop" and ctx:
        join_head = _read_join_head(ctx, query["agent_id"])
        if join_head:
            query["join_head"] = join_head
        python_repairs = []
        changed_python_providers = set()
        if stop_calls := _stop_structural_calls(ctx.toplevel, join_head, head, python_repairs=python_repairs,
                                               changed_python_providers=changed_python_providers):
            query["stop_structural_calls"] = stop_calls
        if python_repairs:
            query["stop_python_repair_calls"] = python_repairs
        if changed_python_providers:
            query["stop_changed_python_providers"] = sorted(changed_python_providers)
    try:
        result = _post(url, query, token=decision_hook_token(token),
                       timings=timings or os.environ.get(DECISION_HTTP_TIMINGS_ENV),
                       timeout=_PRE_EDIT_DECISION_TIMEOUT_S if kind == "edit" else _DECISION_TIMEOUT_S)
    except (OSError, ValueError):
        if post_tool:
            return v0
        reason = "Wave 2 policy unavailable; abort this treatment."
        return _block_response(reason) if event == "PreToolUse" else {"decision": "block", "reason": reason}
    if v0.get("decision") == "block":
        return v0
    action = result["action"]
    message = result["text"]
    if action == "BLOCK_EDIT" and kind == "edit":
        return _block_response(message)
    if action == "HANDOFF_MERGE" and kind == "stop":
        return {"decision": "block", "reason": message + "\nCheck the implicated peer contract and commit any fix for the merge train before stopping."}
    if action in ("WARN_BRIEF", "WARN_PROVENANCE", "WARN_OWNERSHIP") and (event == "PreToolUse" or post_tool) and message:
        return {**v0, **_context_response(event, "\n".join(filter(None, (v0.get("additionalContext"), message))))}
    return v0
