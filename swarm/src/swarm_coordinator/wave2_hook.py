"""Live Wave 2 query bridge; no model dependencies in worker hooks."""

import ast
import difflib
from fnmatch import fnmatch
from functools import lru_cache
from hashlib import sha256
from http.client import HTTPConnection, HTTPException, RemoteDisconnected
import json
import os
from pathlib import Path
from shutil import rmtree
import socket
import sqlite3
import threading
import time
from time import perf_counter_ns
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

_DEFAULT_URLOPEN = urlopen
_LOOPBACK_CONN_LOCAL = threading.local()

from swarm_coordinator.behavioral_claims import python_proposal_evidence
from swarm_coordinator.behavioral_claims import SOURCE_LIMIT as _PYTHON_PROPOSAL_LIMIT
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
from swarm_coordinator.runtime_trace import (
    load_runtime_trace,
    python_static_import_edges_star_safe,
    runtime_evidence_for_path,
    runtime_trace_path_for,
)
from swarm_coordinator.sandbox import DEFAULT_ENV_ALLOWLIST, LOOPBACK_HOSTS
from swarm_coordinator.symbols import locate_edit_span
from swarm_coordinator.test_observations import observation_path


DECISION_HOOK_TOKEN_ENV = "SWARM_DECISION_HOOK_TOKEN"
DECISION_HTTP_TIMINGS_ENV = "SWARM_DECISION_HTTP_TIMINGS"
DEGRADED_TELEMETRY_LOG_ENV = "SWARM_DEGRADED_TELEMETRY_LOG"
SEALED_PATHS_ENV = "SWARM_SEALED_PATHS"
_DECISION_TIMEOUT_S = 10
_PRE_EDIT_DECISION_TIMEOUT_S = 30
_LOOPBACK_CONNECT_TIMEOUT_S = 2.0
_LOOPBACK_FAST_READ_TIMEOUT_S = 5.0
_PYTHON_REPAIR_BYTES_PER_PATH = 32_768
_TEST_OBSERVATION_FILE_LIMIT = 1024 * 1024

_DEGRADED_POLICY_TIMEOUT_LOCK = threading.Lock()
_DEGRADED_POLICY_TIMEOUT_COUNT = 0
_DEGRADED_POLICY_TIMEOUT_EVENTS: list[dict] = []


def degraded_policy_timeout_count() -> int:
    with _DEGRADED_POLICY_TIMEOUT_LOCK:
        return _DEGRADED_POLICY_TIMEOUT_COUNT


def degraded_policy_timeout_events() -> list[dict]:
    with _DEGRADED_POLICY_TIMEOUT_LOCK:
        return list(_DEGRADED_POLICY_TIMEOUT_EVENTS)


def reset_degraded_policy_timeout_telemetry() -> None:
    global _DEGRADED_POLICY_TIMEOUT_COUNT
    with _DEGRADED_POLICY_TIMEOUT_LOCK:
        _DEGRADED_POLICY_TIMEOUT_COUNT = 0
        _DEGRADED_POLICY_TIMEOUT_EVENTS.clear()


def _record_degraded_policy_timeout(
    *,
    agent_id: str,
    event: str,
    kind: str,
    tool_name: str,
    paths: list[str],
    is_new_file: bool,
    error: str,
) -> dict:
    global _DEGRADED_POLICY_TIMEOUT_COUNT
    record = {
        "event_type": "degraded_policy_timeout",
        "ts": time.time(),
        "agent_id": agent_id,
        "event": event,
        "kind": kind,
        "tool_name": tool_name,
        "paths": list(paths),
        "is_new_file": bool(is_new_file),
        "error": error,
    }
    with _DEGRADED_POLICY_TIMEOUT_LOCK:
        _DEGRADED_POLICY_TIMEOUT_COUNT += 1
        _DEGRADED_POLICY_TIMEOUT_EVENTS.append(record)
        if len(_DEGRADED_POLICY_TIMEOUT_EVENTS) > 512:
            del _DEGRADED_POLICY_TIMEOUT_EVENTS[: len(_DEGRADED_POLICY_TIMEOUT_EVENTS) - 512]
    log_path = os.environ.get(DEGRADED_TELEMETRY_LOG_ENV, "").strip()
    if log_path:
        try:
            with open(log_path, "ab", buffering=0) as stream:
                stream.write((json.dumps(record, sort_keys=True) + "\n").encode("utf-8"))
        except OSError:
            pass
    return record


def _path_matches_sealed_pattern(rel_path: str, pattern: str) -> bool:
    norm = rel_path.replace("\\", "/").strip().lstrip("./")
    pat = pattern.replace("\\", "/").strip().lstrip("./")
    if not norm or not pat:
        return False
    if norm == pat or fnmatch(norm, pat):
        return True
    if pat.endswith("/") and norm.startswith(pat):
        return True
    if "/" not in pat and fnmatch(norm.rsplit("/", 1)[-1], pat):
        return True
    return False


def _load_sqlite_sealed_patterns(cwd: Path, ctx) -> list[str]:
    candidates: list[Path] = []
    env_db = os.environ.get("SWARM_COORDINATOR_DB", "").strip()
    if env_db:
        candidates.append(Path(env_db))
    if ctx is not None:
        default_db = getattr(ctx, "default_db_path", None)
        if default_db is not None:
            candidates.append(Path(default_db))
        if getattr(ctx, "common_dir", None) is not None:
            candidates.append(Path(ctx.common_dir) / "swarm-coordinator" / "board.db")
            candidates.append(Path(ctx.common_dir) / "swarm-coordinator.db")
    candidates.append(cwd / ".swarm" / "board.db")
    for db_path in candidates:
        if not db_path.is_file():
            continue
        conn = None
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.2)
            rows = conn.execute(
                "SELECT pattern FROM operator_rules WHERE kind = 'seal_test' ORDER BY id ASC"
            ).fetchall()
            return [str(r[0]) for r in rows if r and r[0]]
        except sqlite3.Error:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
    return []


def _is_operator_sealed_path(paths: list[str], *, cwd: Path, ctx, sealed_paths=None) -> bool:
    if not paths:
        return False
    patterns: list[str] = []
    if sealed_paths:
        patterns.extend(str(p).strip() for p in sealed_paths if str(p).strip())
    env_pats = os.environ.get(SEALED_PATHS_ENV, "").strip()
    if env_pats:
        patterns.extend(p.strip() for p in env_pats.split(",") if p.strip())
    patterns.extend(_load_sqlite_sealed_patterns(cwd, ctx))
    if not patterns:
        return False
    return any(_path_matches_sealed_pattern(rel, pat) for rel in paths for pat in patterns)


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


class _LoopbackHTTPConn:
    """Fast HTTP/1.1 loopback keep-alive client avoiding http.client/email.parser GIL overhead."""

    __slots__ = ("host", "port", "timeout", "connect_timeout", "sock", "_buf")

    def __init__(
        self,
        host: str,
        port: int,
        timeout: float,
        *,
        connect_timeout: float = _LOOPBACK_CONNECT_TIMEOUT_S,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.connect_timeout = connect_timeout
        self.sock: socket.socket | None = None
        self._buf = bytearray()

    def _ensure_connected(self) -> socket.socket:
        if self.sock is not None:
            self.sock.settimeout(self.timeout)
            return self.sock
        conn_timeout = min(self.timeout, self.connect_timeout)
        if self.host in ("127.0.0.1", "localhost"):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(conn_timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            try:
                sock.connect(("127.0.0.1", self.port))
            except OSError:
                sock.close()
                if self.host == "127.0.0.1":
                    raise
                sock = socket.create_connection((self.host, self.port), timeout=conn_timeout)
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
            sock.settimeout(self.timeout)
        else:
            sock = socket.create_connection((self.host, self.port), timeout=conn_timeout)
            sock.settimeout(self.timeout)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        self.sock = sock
        self._buf.clear()
        return sock

    def post(
        self, target: str, body_bytes: bytes, headers: dict[str, str]
    ) -> tuple[int, str, dict[str, str], bytes, bool]:
        sock = self._ensure_connected()
        host_hdr = f"{self.host}:{self.port}" if self.port != 80 else self.host
        hdr_lines = [
            f"POST {target} HTTP/1.1",
            f"Host: {host_hdr}",
            f"Content-Length: {len(body_bytes)}",
        ]
        for k, v in headers.items():
            hdr_lines.append(f"{k}: {v}")
        raw_req = ("\r\n".join(hdr_lines) + "\r\n\r\n").encode("latin-1") + body_bytes
        sock.sendall(raw_req)

        buf = self._buf
        while True:
            sep = buf.find(b"\r\n\r\n")
            if sep != -1:
                break
            chunk = sock.recv(65536)
            if not chunk:
                raise RemoteDisconnected("Remote end closed connection without response")
            buf.extend(chunk)

        head_bytes = bytes(buf[:sep])
        del buf[: sep + 4]
        lines = head_bytes.split(b"\r\n")
        status_parts = lines[0].decode("latin-1").split(" ", 2)
        if len(status_parts) < 2 or not status_parts[0].startswith("HTTP/"):
            raise HTTPException(f"Bad status line: {lines[0]!r}")
        version = status_parts[0]
        status = int(status_parts[1])
        reason = status_parts[2] if len(status_parts) > 2 else ""

        resp_headers: dict[str, str] = {}
        resp_headers_ci: dict[str, str] = {}
        for line in lines[1:]:
            colon = line.find(b":")
            if colon > 0:
                k = line[:colon].decode("latin-1").strip()
                v = line[colon + 1 :].decode("latin-1").strip()
                resp_headers[k] = v
                resp_headers_ci[k.lower()] = v

        conn_hdr = resp_headers_ci.get("connection", "").lower()
        will_close = ("close" in conn_hdr) or (version == "HTTP/1.0" and "keep-alive" not in conn_hdr)

        cl_str = resp_headers_ci.get("content-length")
        if cl_str is not None:
            cl = int(cl_str)
            while len(buf) < cl:
                chunk = sock.recv(65536)
                if not chunk:
                    raise RemoteDisconnected("Incomplete HTTP response body")
                buf.extend(chunk)
            body = bytes(buf[:cl])
            del buf[:cl]
        else:
            # Read until EOF if no Content-Length (HTTP/1.0 fallback)
            will_close = True
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf.extend(chunk)
            body = bytes(buf)
            buf.clear()

        return status, reason, resp_headers, body, will_close

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
        self._buf.clear()


def _get_loopback_conn(host: str, port: int, timeout: float) -> _LoopbackHTTPConn:
    pool: dict[tuple[str, int], _LoopbackHTTPConn] | None = getattr(_LOOPBACK_CONN_LOCAL, "conns", None)
    if pool is None:
        pool = {}
        _LOOPBACK_CONN_LOCAL.conns = pool
    key = (host, port)
    conn = pool.get(key)
    if conn is None:
        conn = _LoopbackHTTPConn(host, port, timeout=timeout)
        pool[key] = conn
    else:
        conn.timeout = timeout
    return conn


def _drop_loopback_conn(host: str, port: int) -> None:
    pool: dict[tuple[str, int], _LoopbackHTTPConn] | None = getattr(_LOOPBACK_CONN_LOCAL, "conns", None)
    if pool is None:
        return
    conn = pool.pop((host, port), None)
    if conn is not None:
        try:
            conn.close()
        except OSError:
            pass


@lru_cache(maxsize=64)
def _parse_url_cached(url: str):
    return urlsplit(url)


def _post_loopback_keepalive(parsed, url: str, body_bytes: bytes, headers: dict[str, str], *, timeout: float):
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    ka_headers = {**headers, "Connection": "keep-alive"}
    last_exc: Exception | None = None
    attempt_timeout = min(float(timeout), _LOOPBACK_FAST_READ_TIMEOUT_S)
    for attempt in range(2):
        conn = _get_loopback_conn(host, port, attempt_timeout)
        try:
            status, reason, resp_headers, body, will_close = conn.post(target, body_bytes, ka_headers)
            if will_close:
                _drop_loopback_conn(host, port)
            if status >= 400:
                raise HTTPError(url, status, reason, resp_headers, None)  # type: ignore[arg-type]
            return body, resp_headers
        except HTTPError:
            raise
        except TimeoutError:
            _drop_loopback_conn(host, port)
            raise
        except (RemoteDisconnected, HTTPException, BrokenPipeError, ConnectionResetError, OSError) as exc:
            _drop_loopback_conn(host, port)
            last_exc = exc
            if attempt == 1:
                raise
    raise last_exc  # pragma: no cover


def _post(url, payload, *, token=None, timings=None, timeout=_DECISION_TIMEOUT_S, capture_request_id=False):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body_bytes = json.dumps(payload).encode()
    parsed = _parse_url_cached(url)
    use_keepalive = (
        urlopen is _DEFAULT_URLOPEN
        and parsed.scheme == "http"
        and parsed.hostname in LOOPBACK_HOSTS
    )
    start = perf_counter_ns() if timings else None
    if use_keepalive:
        body, resp_headers = _post_loopback_keepalive(parsed, url, body_bytes, headers, timeout=timeout)
        elapsed_ms = (perf_counter_ns() - start) / 1_000_000 if start is not None else None
        request_id = resp_headers.get("X-Swarm-Decision-Request-Id") if timings or capture_request_id else None
    else:
        req = Request(url, data=body_bytes, headers=headers)
        with urlopen(req, timeout=timeout) as response:
            body = response.read()
            elapsed_ms = (perf_counter_ns() - start) / 1_000_000 if start is not None else None
            request_id = response.headers.get("X-Swarm-Decision-Request-Id") if timings or capture_request_id else None
    trace_id = request_id if request_id and request_id.isascii() and request_id.isdecimal() else None
    if timings and trace_id:
        try:
            with open(timings, "ab", buffering=0) as stream:
                stream.write(f"{trace_id} {elapsed_ms}\n".encode())
        except OSError:
            pass
    result = json.loads(body)
    if capture_request_id and trace_id and isinstance(result, dict):
        result["decision_request_id"] = int(trace_id)
    return result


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


def _read_edit_snapshot(path, cwd, *, preserve_newlines):
    if not preserve_newlines:
        return _read_file_safely(path, cwd)
    target = cwd / path
    try:
        if target.is_file():
            with target.open("rb") as stream:
                source = stream.read(_PYTHON_PROPOSAL_LIMIT + 1)
            if len(source) <= _PYTHON_PROPOSAL_LIMIT:
                return source.decode("utf-8")
    except (OSError, UnicodeError):
        pass
    return None


def _caller_diff_snippet(before, after, *, path="", max_chars=960):
    if not isinstance(before, str) or not isinstance(after, str) or before == after:
        return ""
    lines = list(difflib.unified_diff(
        before.splitlines(), after.splitlines(),
        fromfile=f"a/{path}" if path else "a",
        tofile=f"b/{path}" if path else "b",
        n=2, lineterm="",
    ))
    return "\n".join(lines)[:max_chars]


def _collect_python_runtime_evidence(root, agent, focus_path, *, source=None, runtime_trace_path=None):
    out = {}
    if not focus_path or not focus_path.endswith(".py"):
        return out
    trace_file = runtime_trace_path or os.environ.get("SWARM_RUNTIME_TRACE_OUT")
    if not trace_file and root is not None and agent:
        candidate = runtime_trace_path_for(root, agent)
        if candidate.is_file():
            trace_file = candidate
    trace = load_runtime_trace(trace_file) if trace_file else None
    rt_imports = set()
    rt_calls = []
    if root is not None and trace is not None and not trace.is_empty():
        projected = runtime_evidence_for_path(trace, focus_path, repo_root=root)
        rt_imports.update(projected.get("runtime_imports") or ())
        rt_calls = list(projected.get("runtime_calls") or ())
    st_imports, st_syms = ([], {})
    if root is not None:
        st_imports, st_syms = python_static_import_edges_star_safe(root, focus_path, source=source)
    rt_imports.update(st_imports)
    if rt_imports:
        out["python_runtime_imports"] = sorted(rt_imports)[:128]
    if rt_calls:
        out["python_runtime_calls"] = rt_calls[:128]
    if st_syms:
        out["python_static_imported_symbols"] = st_syms
    return out


def _test_file_digests(root, paths):
    if not isinstance(paths, list):
        return {}
    root = Path(root).resolve()
    digests = {}
    for candidate in paths[:8]:
        if not observation_path(candidate):
            continue
        path = root / candidate
        try:
            if path.resolve() != path or not path.is_file():
                continue
            with path.open("rb") as file:
                data = file.read(_TEST_OBSERVATION_FILE_LIMIT + 1)
            if len(data) <= _TEST_OBSERVATION_FILE_LIMIT:
                digests[candidate] = sha256(data).hexdigest()
        except (OSError, RuntimeError, ValueError):
            continue
    return digests


def fetch_early_peer_deltas(
    url,
    root,
    agent,
    paths,
    *,
    kind="read",
    tool_name="read_file",
    source=None,
    runtime_trace_path=None,
    token=None,
    timings=None,
    timeout=5.0,
    worker_turn=None,
    pre_edit_test_observations=False,
):
    """Advisory early peer-delta query on read/test before the caller writes."""
    if not url or not paths:
        return None
    clean_paths = [p for p in paths if isinstance(p, str) and p.endswith(".py")]
    if not clean_paths:
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS:
        return None
    agent_str = str(agent or os.environ.get("SWARM_AGENT_ID") or "agent")
    head_sha = _head_commit(root)
    hook_tok = decision_hook_token(token)
    timings_path = timings or os.environ.get(DECISION_HTTP_TIMINGS_ENV)
    req_timeout = min(float(timeout), _DECISION_TIMEOUT_S)
    warn_blocks = []
    matched_seqs = []
    request_ids = []
    last_resp = None
    first_reason = None
    first_seq = None
    for idx, focus in enumerate(clean_paths[:8]):
        focus_source = source if (idx == 0 and source is not None) else None
        if focus_source is None:
            try:
                focus_source = (Path(root) / focus).read_text(encoding="utf-8", errors="replace")
            except OSError:
                focus_source = None
        query = {
            "agent_id": agent_str,
            "kind": kind,
            "tool_name": tool_name,
            "paths": [focus],
            "symbols": [],
            "summary": focus[:512],
            "head_sha": head_sha,
        }
        if worker_turn is not None:
            query["turn"] = worker_turn
        if pre_edit_test_observations:
            query["pre_edit_test_observations"] = True
        if focus_source is not None:
            query["python_evidence"] = python_evidence(focus, focus_source)
        ev = _collect_python_runtime_evidence(
            root,
            agent_str,
            focus,
            source=focus_source,
            runtime_trace_path=runtime_trace_path,
        )
        if ev.get("python_runtime_imports"):
            query["python_runtime_imports"] = ev["python_runtime_imports"][:128]
        if ev.get("python_runtime_calls"):
            query["python_runtime_calls"] = ev["python_runtime_calls"][:128]
        if ev.get("python_static_imported_symbols"):
            query["python_static_imported_symbols"] = ev["python_static_imported_symbols"]
        for _ in range(2 if pre_edit_test_observations else 1):
            try:
                resp = _post(
                    url,
                    query,
                    token=hook_tok,
                    timings=timings_path,
                    timeout=req_timeout,
                    capture_request_id=True,
                )
            except (OSError, ValueError):
                break
            if not isinstance(resp, dict):
                break
            last_resp = resp
            if resp.get("action") == "WARN_BRIEF" and resp.get("text"):
                warn_blocks.append(str(resp["text"]))
                if resp.get("decision_request_id") is not None:
                    request_ids.append(resp["decision_request_id"])
                if first_seq is None:
                    first_seq = resp.get("source_seq")
                if first_reason is None:
                    first_reason = resp.get("match_reason")
                for s in resp.get("matched_seqs") or ():
                    if s not in matched_seqs:
                        matched_seqs.append(s)
            if "test_file_digests" in query or not pre_edit_test_observations:
                break
            digests = _test_file_digests(root, resp.get("test_observation_paths"))
            if not digests or _head_commit(root) != head_sha:
                break
            query["test_file_digests"] = digests
    if warn_blocks:
        return {
            **(last_resp or {}),
            "action": "WARN_BRIEF",
            "text": "\n".join(warn_blocks),
            "source_seq": first_seq,
            "early_peer_delta": True,
            "matched_seqs": matched_seqs,
            "decision_request_ids": request_ids,
            "match_reason": first_reason,
        }
    return last_resp


def recheck_behavioral_edit(
    url, root, agent, path, before, after, *, token=None, timings=None, timeout, runtime_trace_path=None,
    worker_turn=None,
):
    calls = python_proposal_evidence(path, before, after, repo_root=root)
    rt_ev = _collect_python_runtime_evidence(
        root, agent, path, source=after, runtime_trace_path=runtime_trace_path
    )
    diff = _caller_diff_snippet(before or "", after, path=path)
    if not calls and not rt_ev and not (path.endswith(".py") and diff):
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError("Wave 2 decisions require a loopback endpoint")
    payload = {
        "agent_id": agent,
        "kind": "behavioral_recheck",
        "tool_name": "behavioral_recheck",
        "paths": [path],
        "head_sha": _head_commit(root),
        "python_behavioral_calls": calls,
        "python_evidence": python_evidence(path, after),
    }
    if worker_turn is not None:
        payload["turn"] = worker_turn
    if diff:
        payload["caller_diff"] = diff
    payload.update(rt_ev)
    return _post(url, payload, token=decision_hook_token(token), timings=timings or os.environ.get(DECISION_HTTP_TIMINGS_ENV),
        timeout=min(timeout, _PRE_EDIT_DECISION_TIMEOUT_S))


def apply_decision(url, payload, cwd, event, agent, v0, *, token=None, snooped_paths=None, timings=None,
                   preserve_edit_newlines=False, _snooped_path=False, runtime_trace_path=None, worker_turn=None,
                   sealed_paths=None):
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
            source = _read_edit_snapshot(path, cwd, preserve_newlines=preserve_edit_newlines)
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
    if worker_turn is not None:
        query["turn"] = worker_turn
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
                source = _read_edit_snapshot(path, cwd, preserve_newlines=preserve_edit_newlines)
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
                if kind == "edit":
                    diff = _caller_diff_snippet(source or "", updated, path=paths[0])
                    if diff:
                        query["caller_diff"] = diff
                if ctx and (repairs := _bounded_python_repair_calls(root, paths[0], updated)):
                    query["python_repair_calls"] = repairs
            if js and ctx and is_structural_js(paths[0]):
                calls, query["js_repair_calls"] = _bounded_js_repair_calls(root, paths[0], updated, calls)
            elif calls and ctx:
                calls = _clean_structural_calls(root, calls)
            if calls and ctx:
                query["structural_calls"] = calls
        if not js:
            rt_ev = _collect_python_runtime_evidence(
                root,
                query["agent_id"],
                paths[0],
                source=updated if updated is not None else source,
                runtime_trace_path=runtime_trace_path,
            )
            query.update(rt_ev)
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
    timings_path = timings or os.environ.get(DECISION_HTTP_TIMINGS_ENV)
    t_decision0 = perf_counter_ns() if timings_path else None
    try:
        result = _post(url, query, token=decision_hook_token(token),
                       timings=timings_path,
                       timeout=_PRE_EDIT_DECISION_TIMEOUT_S if kind == "edit" else _DECISION_TIMEOUT_S)
    except (OSError, ValueError) as exc:
        if post_tool:
            return v0
        if v0.get("decision") == "block":
            return v0
        if event == "PreToolUse" and kind == "edit" and isinstance(exc, OSError) and not isinstance(exc, HTTPError):
            if not _is_operator_sealed_path(paths, cwd=cwd, ctx=ctx, sealed_paths=sealed_paths):
                if timings_path and t_decision0 is not None:
                    elapsed_ms = (perf_counter_ns() - t_decision0) / 1_000_000
                    try:
                        with open(timings_path, "ab", buffering=0) as stream:
                            stream.write(f"timeout {elapsed_ms}\n".encode())
                    except OSError:
                        pass
                root_dir = ctx.toplevel if ctx else cwd
                is_new_file = bool(paths) and all(not (root_dir / p).exists() for p in paths)
                _record_degraded_policy_timeout(
                    agent_id=str(query.get("agent_id") or agent or ""),
                    event=event,
                    kind=kind,
                    tool_name=tool,
                    paths=paths,
                    is_new_file=is_new_file,
                    error=f"{type(exc).__name__}: {exc}",
                )
                return {**v0, "degraded_policy_timeout": True}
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
