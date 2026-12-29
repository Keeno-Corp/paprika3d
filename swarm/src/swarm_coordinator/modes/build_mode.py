"""Post-Milestone 5 Swarm Mode 1: Fitted General Software Build Swarm.

Builds on top of the merged Pillar 1-4 shared-state stack without modifying
``cloud_board_server.py``, ``reports/``, or any frozen prereg-pinned files:

- **Plan Decomposer (``decompose_build_plan``):** Converts a structured (dict/JSON)
  or natural-language broad branching software plan into parallel worker units
  with explicit disjoint owned file sets, read-only dependency edges, and
  Pillar 3 ``(file, symbol)`` lease pre-declarations.
- **Cross-Stack Contract Sync (``CrossStackContractExtractor``):** Combines
  ``ts_shared_state_extractor.py`` (TypeScript/JS interfaces, exported types,
  functions, classes, routes) and ``symbols.py`` (Python schemas, signatures,
  ABI hashes) to publish shared contract updates to the Pillar 4 HTTP board and
  Pillar 1 RCU overlay, with Pillar 2 early-cutoff ABI checks (0 FP on private
  body/comment-only edits) and Pillar 3 decaying dead-end repulsion on failing
  ``bun test`` / ``bunx tsc --noEmit`` / ``pytest`` runs.
- **Visual / Browser Verification Hook (``run_visual_smoke_check``):** Cleanly
  gated (disabled by default for ``$0`` headless CI) HTTP 200 + DOM marker +
  optional console-error smoke verification for web UI builds.
- **Build Swarm Orchestrator (``run_build_swarm``):** Spins up a local Pillar 4
  CoW lock-free ``DecisionBoardSlot`` HTTP server + Pillar 1 ``RCUOverlayStore``
  + Pillar 2 ``WitnessABIStore`` + Pillar 3 affordance routes, dispatches N
  parallel workers in private ``git worktree``s, merges verified worktrees, and
  runs the composed integration suite + optional visual smoke check.

Strictly ``bun``/``bunx`` ONLY for JS/TS toolchains (never ``npm``/``npx``),
``$0`` external API spend (Claude Code OAuth or local pluggable transports).
"""

from __future__ import annotations

import ast
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, field
import fnmatch
import hashlib
from html.parser import HTMLParser
import importlib.util
import inspect
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Sequence

if TYPE_CHECKING:
    from swarm_coordinator.cloud_board_server import CloudBoardPool
import urllib.error
import urllib.parse
import urllib.request

from swarm_coordinator.affordance_field import (
    extract_normalized_test_digest,
    normalize_path,
    normalize_symbol,
)
from swarm_coordinator.decision_board import make_decision_slot_factory
from swarm_coordinator.import_graph import GitImportGraph
from swarm_coordinator.merge_resolver import (
    list_conflict_marker_paths,
    try_ast_disjoint_merge,
)
from swarm_coordinator.rcu_overlay import (
    RCUOverlayPlan,
    RCUOverlayStore,
    RCUPinnedGeneration,
    RemoteRCUOverlayClient,
    _NoRedirectHandler,
    _WIRE_LOOPBACK_HOSTS,
    _build_no_redirect_opener,
    build_rcu_pytest_env,
    caller_owned_paths,
    resolve_read_through_file,
    resolve_unowned_imported_dependencies,
)
from swarm_coordinator.sandbox import LocalWorktreeSandbox, SandboxPolicy
from swarm_coordinator.symbols import (
    compute_abi_surface,
    diff_abi_surfaces,
    extract_file_surface,
)
from swarm_coordinator.witness_abi import WitnessABIStore, format_witness_briefing

# ---------------------------------------------------------------------------
# Constants & Toolchain Guardrails
# ---------------------------------------------------------------------------

TS_EXTENSIONS = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"})
PY_EXTENSIONS = frozenset({".py"})
SHARED_BARREL_FILENAMES = frozenset({
    "index.ts",
    "index.tsx",
    "index.mts",
    "index.cts",
    "index.js",
    "index.jsx",
    "index.mjs",
    "index.cjs",
    "mod.rs",
    "lib.rs",
    "__init__.py",
})
FORBIDDEN_JS_TOOLS = frozenset({"npm", "npx", "yarn", "pnpm"})
ALLOWED_CHECK_BINARIES = frozenset({"bun", "bunx", "pytest", "python", "python3", "tsc"})


def _is_shared_barrel_path(path: str) -> bool:
    norm = normalize_path(path)
    return bool(norm) and PurePosixPath(norm).name.lower() in SHARED_BARREL_FILENAMES


_TS_BARREL_REEXPORT_RE = re.compile(
    r"^\s*export\s+(?P<type_kw>type\s+)?\{(?P<body>[^}]*)\}\s*(?:from\s+['\"][^'\"]+['\"])?\s*;?\s*$",
    re.MULTILINE | re.DOTALL,
)
_TS_LOCAL_EXPORT_RE = re.compile(
    r"^\s*export\s+(?:declare\s+)?(?:async\s+)?(?P<kind>function|const|let|var|class|interface|type|enum)\s+(?P<name>[A-Za-z_$][\w$]*)\b",
    re.MULTILINE,
)


def _duplicate_js_ts_barrel_exports(path: str, source: str) -> list[str]:
    """Return sorted duplicate exported names in a JS/TS barrel file, if any.

    Local TypeScript function overloads and value/type declaration merges are
    deduplicated so valid overloads never abort barrel merges.
    """
    if PurePosixPath(normalize_path(path)).suffix.lower() not in TS_EXTENSIONS:
        return []
    local_values: set[str] = set()
    local_types: set[str] = set()
    for m in _TS_LOCAL_EXPORT_RE.finditer(source or ""):
        kind = m.group("kind")
        name = m.group("name")
        if kind in ("interface", "type"):
            local_types.add(name)
        else:
            local_values.add(name)

    seen_reexport_values: set[str] = set()
    seen_reexport_types: set[str] = set()
    dups: set[str] = set()

    for m in _TS_BARREL_REEXPORT_RE.finditer(source or ""):
        stmt_is_type = bool(m.group("type_kw"))
        for raw_spec in m.group("body").split(","):
            spec = raw_spec.strip()
            if not spec:
                continue
            spec_is_type = stmt_is_type
            if spec.startswith("type "):
                spec_is_type = True
                spec = spec[5:].strip()
            parts = re.split(r"\s+as\s+", spec, maxsplit=1)
            exported_name = (parts[1] if len(parts) == 2 else parts[0]).strip()
            if not exported_name:
                continue
            if spec_is_type:
                if exported_name in local_types or exported_name in seen_reexport_types:
                    dups.add(exported_name)
                else:
                    seen_reexport_types.add(exported_name)
            else:
                if exported_name in local_values or exported_name in seen_reexport_values:
                    dups.add(exported_name)
                else:
                    seen_reexport_values.add(exported_name)
    return sorted(dups)

_EXCLUDED_WALK_DIRS = frozenset({
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
    ".next",
    "dist",
    "build",
})

_FILE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])"
    r"([A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:ts|tsx|mts|cts|js|jsx|mjs|cjs|py|json|html|css|sql|md))"
    r"(?![A-Za-z0-9_./-])"
)
_BACKTICK_SYMBOL_RE = re.compile(r"`([A-Za-z_$][A-Za-z0-9_$.]{1,63})(?:\([^`]*\))?`")
_ROUTE_LITERAL_RE = re.compile(r"""['"](/[A-Za-z0-9_./:{}-]{2,80})['"]""")
_TS_FIELD_RE = re.compile(r"^\s*(?:readonly\s+)?([A-Za-z_$][\w$]*)\??\s*:\s*([^;,\n]+)", re.MULTILINE)
_PY_FIELD_RE = re.compile(r"^\s+([A-Za-z_][\w]*)\s*:\s*([^\n=#]+)", re.MULTILINE)
_DEPENDENCY_PHRASE_RE = re.compile(
    r"(?i)(?:depends\s+on|reads?|consumes?|imports?|uses?|against)\s+([^;\n]+)"
)

_STOP_SYMBOLS = frozenset({
    "str", "int", "float", "bool", "bytes", "dict", "list", "tuple", "set", "None",
    "True", "False", "Any", "string", "number", "boolean", "object", "void", "null",
    "undefined", "unknown", "never", "Promise", "Record", "Array", "Partial", "Readonly",
    "bun", "bunx", "tsc", "pytest", "python", "python3", "test", "tests", "run",
})

_TS_EXTRACTOR_CACHE: Any | None = None
_TS_EXTRACTOR_LOCK = threading.Lock()


def _load_ts_extractor() -> Any:
    """Dynamically load ``swarm-coordinator/scripts/ts_shared_state_extractor.py``."""
    global _TS_EXTRACTOR_CACHE
    if _TS_EXTRACTOR_CACHE is not None:
        return _TS_EXTRACTOR_CACHE
    with _TS_EXTRACTOR_LOCK:
        if _TS_EXTRACTOR_CACHE is not None:
            return _TS_EXTRACTOR_CACHE
        existing = sys.modules.get("ts_shared_state_extractor")
        if existing is not None:
            _TS_EXTRACTOR_CACHE = existing
            return existing
        script_path = Path(__file__).resolve().parents[3] / "scripts" / "ts_shared_state_extractor.py"
        if not script_path.is_file():
            raise FileNotFoundError(f"ts_shared_state_extractor.py not found at {script_path}")
        spec = importlib.util.spec_from_file_location("ts_shared_state_extractor", str(script_path))
        if spec is None or spec.loader is None:
            raise ImportError(f"Unable to load spec for {script_path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["ts_shared_state_extractor"] = mod
        spec.loader.exec_module(mod)
        _TS_EXTRACTOR_CACHE = mod
        return mod


def _validate_command_toolchain(cmd: Sequence[str], *, worker_tool: bool = False) -> tuple[str, ...]:
    """Validate that a check/build command never invokes forbidden tools (npm/npx).

    When ``worker_tool=True`` (untrusted model-supplied ``run_check`` calls),
    restrict to safe test/typecheck invocations only (no arbitrary host commands
    or ``-c``/``-e``/``--eval`` code execution).
    """
    cleaned = tuple(str(part).strip() for part in cmd if str(part).strip())
    if not cleaned:
        raise ValueError("Empty command is not allowed")
    exe_raw = cleaned[0]
    exe = Path(exe_raw).name.lower()
    if exe in FORBIDDEN_JS_TOOLS:
        raise ValueError(
            f"Forbidden JS toolchain command '{exe_raw}': Mode 1 Build Swarm enforces bun/bunx ONLY."
        )
    if worker_tool:
        if "/" in exe_raw or "\\" in exe_raw or exe not in ALLOWED_CHECK_BINARIES:
            raise ValueError(
                f"Command '{exe_raw}' is not allowed in worker run_check; allowed: {sorted(ALLOWED_CHECK_BINARIES)}"
            )
        lower_args = [a.lower() for a in cleaned[1:]]
        if any(a in ("-c", "-e", "--eval", "--print", "exec", "run", "x", "install", "add") for a in lower_args):
            raise ValueError(f"Unsafe subcommand/flag in worker run_check: {' '.join(cleaned)}")
        if exe == "bun":
            if not lower_args or lower_args[0] != "test" or "-p" in lower_args:
                raise ValueError("Worker run_check only allows 'bun test ...'")
        elif exe == "bunx":
            if len(lower_args) < 1 or lower_args[0] != "tsc" or "--noemit" not in lower_args or "-p" in lower_args:
                raise ValueError("Worker run_check only allows 'bunx tsc --noEmit ...'")
        elif exe in ("python", "python3"):
            if len(lower_args) < 2 or lower_args[0] != "-m" or lower_args[1] != "pytest":
                raise ValueError("Worker run_check only allows 'python -m pytest ...'")
            for idx, arg in enumerate(lower_args[2:], start=2):
                if arg == "-p":
                    nxt = lower_args[idx + 1] if idx + 1 < len(lower_args) else ""
                    if not nxt.startswith("no:"):
                        raise ValueError("Worker pytest -p only allows disabling plugins ('-p no:...')")
                elif arg.startswith("-p") and not arg.startswith("-pno:"):
                    raise ValueError("Worker pytest -p only allows disabling plugins ('-p no:...')")
        elif exe == "pytest":
            for idx, arg in enumerate(lower_args):
                if arg == "-p":
                    nxt = lower_args[idx + 1] if idx + 1 < len(lower_args) else ""
                    if not nxt.startswith("no:"):
                        raise ValueError("Worker pytest -p only allows disabling plugins ('-p no:...')")
                elif arg.startswith("-p") and not arg.startswith("-pno:"):
                    raise ValueError("Worker pytest -p only allows disabling plugins ('-p no:...')")
        elif exe == "tsc":
            if "--noemit" not in lower_args:
                raise ValueError("Worker run_check only allows 'tsc --noEmit ...'")
    return cleaned


def _resolve_worktree_path(root: Path, raw: str) -> tuple[Path, str]:
    """Resolve ``raw`` strictly inside ``root``, rejecting traversal and symlink escapes."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("path is required")
    if Path(text).is_absolute() or text.startswith(("/", "\\")):
        raise ValueError(f"Absolute paths are forbidden: {text}")
    parts = PurePosixPath(text.replace("\\", "/")).parts
    if any(p == ".." for p in parts):
        raise ValueError(f"Path traversal is forbidden: {text}")
    norm = normalize_path(text)
    if not norm:
        raise ValueError(f"Invalid relative path: {text}")
    resolved_root = root.resolve()
    candidate = (resolved_root / norm).resolve()
    if not candidate.is_relative_to(resolved_root):
        raise ValueError(f"Path escapes worktree root: {text}")
    resolved_rel = normalize_path(str(candidate.relative_to(resolved_root)))
    if not resolved_rel:
        raise ValueError(f"Path resolves to worktree root: {text}")
    return candidate, resolved_rel


def _percentile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 4)
    idx = max(0, min(len(ordered) - 1, int(round((q / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 4)


def _approx_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def _run_git(cwd: Path, *args: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        timeout=timeout,
        check=False,
    )


def _git_common_dir(repo: Path) -> Path:
    """Return the resolved git common directory (works in both normal repos and linked worktrees)."""
    proc = _run_git(repo, "rev-parse", "--git-common-dir")
    if proc.returncode == 0 and proc.stdout.strip():
        raw = Path(proc.stdout.strip())
        return raw.resolve() if raw.is_absolute() else (repo / raw).resolve()
    return (repo / ".git").resolve()


@dataclass(frozen=True)
class LeaseDeclaration:
    """Pillar 3 ``(file, symbol)`` lease pre-declaration for a build unit."""

    path: str
    symbol: str = ""
    ttl_s: float = 120.0

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "symbol": self.symbol, "ttl_s": self.ttl_s}


@dataclass(frozen=True)
class VisualVerificationConfig:
    """Optional gated visual / browser smoke check for web UI builds."""

    enabled: bool = False
    url: str = ""
    start_command: tuple[str, ...] = ()
    ready_timeout_s: float = 10.0
    expected_status: int = 200
    required_dom_markers: tuple[str, ...] = ()
    forbid_text_markers: tuple[str, ...] = ("Uncaught", "ReferenceError", "TypeError", "SyntaxError")
    check_console_errors: bool = True
    cwd: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "url": self.url,
            "start_command": list(self.start_command),
            "ready_timeout_s": self.ready_timeout_s,
            "expected_status": self.expected_status,
            "required_dom_markers": list(self.required_dom_markers),
            "forbid_text_markers": list(self.forbid_text_markers),
            "check_console_errors": self.check_console_errors,
            "cwd": self.cwd,
        }


@dataclass(frozen=True)
class VisualSmokeResult:
    """Structured result of the optional visual / browser smoke hook."""

    skipped: bool
    passed: bool
    url: str = ""
    http_status: int = 0
    matched_markers: tuple[str, ...] = ()
    missing_markers: tuple[str, ...] = ()
    forbidden_hits: tuple[str, ...] = ()
    console_errors: tuple[str, ...] = ()
    browser_engine: str = "none"
    latency_ms: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "skipped": self.skipped,
            "passed": self.passed,
            "url": self.url,
            "http_status": self.http_status,
            "matched_markers": list(self.matched_markers),
            "missing_markers": list(self.missing_markers),
            "forbidden_hits": list(self.forbidden_hits),
            "console_errors": list(self.console_errors),
            "browser_engine": self.browser_engine,
            "latency_ms": round(self.latency_ms, 3),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class BuildWorkerUnit:
    """One parallel worker unit decomposed from a broad branching software plan."""

    unit_id: str
    title: str
    layer: str  # contracts | backend | frontend | integration | tests | module
    role: str  # provider | consumer | integrator | control
    owned_files: tuple[str, ...]
    read_only_deps: tuple[str, ...] = ()
    depends_on_units: tuple[str, ...] = ()
    lease_declarations: tuple[LeaseDeclaration, ...] = ()
    instructions: str = ""
    check_commands: tuple[tuple[str, ...], ...] = ()
    wave: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "title": self.title,
            "layer": self.layer,
            "role": self.role,
            "owned_files": list(self.owned_files),
            "read_only_deps": list(self.read_only_deps),
            "depends_on_units": list(self.depends_on_units),
            "lease_declarations": [ld.to_dict() for ld in self.lease_declarations],
            "instructions": self.instructions,
            "check_commands": [list(c) for c in self.check_commands],
            "wave": self.wave,
        }


@dataclass(frozen=True)
class BuildPlan:
    """Decomposed broad branching software build plan."""

    plan_id: str
    title: str
    summary: str
    units: tuple[BuildWorkerUnit, ...]
    shared_contract_files: tuple[str, ...] = ()
    integration_commands: tuple[tuple[str, ...], ...] = ()
    visual_check: VisualVerificationConfig = field(default_factory=VisualVerificationConfig)
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "title": self.title,
            "summary": self.summary,
            "units": [u.to_dict() for u in self.units],
            "shared_contract_files": list(self.shared_contract_files),
            "integration_commands": [list(c) for c in self.integration_commands],
            "visual_check": self.visual_check.to_dict(),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class CrossStackContractSnapshot:
    """Extracted contract surface for a TypeScript/JS or Python module."""

    path: str
    language: str  # typescript | python | other
    api_hash: str
    body_hash: str
    abi_hash: str
    exported_symbols: tuple[str, ...]
    routes: tuple[str, ...]
    signatures: Mapping[str, str]
    contract_fields: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "language": self.language,
            "api_hash": self.api_hash,
            "body_hash": self.body_hash,
            "abi_hash": self.abi_hash,
            "exported_symbols": list(self.exported_symbols),
            "routes": list(self.routes),
            "signatures": dict(self.signatures),
            "contract_fields": {k: list(v) for k, v in self.contract_fields.items()},
        }


@dataclass(frozen=True)
class CrossStackContractDiff:
    """Pillar 2 early-cutoff ABI + cross-stack contract delta between two revisions."""

    path: str
    language: str
    early_cutoff: bool
    abi_changed: bool
    changed_symbols: tuple[str, ...]
    added_symbols: tuple[str, ...]
    removed_symbols: tuple[str, ...]
    contract_claims: tuple[str, ...]
    abi_hash_before: str
    abi_hash_after: str
    route_changes: tuple[str, ...] = ()
    field_deltas: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "language": self.language,
            "early_cutoff": self.early_cutoff,
            "abi_changed": self.abi_changed,
            "changed_symbols": list(self.changed_symbols),
            "added_symbols": list(self.added_symbols),
            "removed_symbols": list(self.removed_symbols),
            "contract_claims": list(self.contract_claims),
            "abi_hash_before": self.abi_hash_before,
            "abi_hash_after": self.abi_hash_after,
            "route_changes": list(self.route_changes),
            "field_deltas": list(self.field_deltas),
        }


@dataclass(frozen=True)
class BuildSwarmResult:
    """Full structured result of a Mode 1 Build Swarm run."""

    arm: str
    plan_id: str
    n_workers: int
    composed_passed: bool
    integration_checks: tuple[dict[str, Any], ...]
    visual_smoke: VisualSmokeResult
    worker_results: tuple[dict[str, Any], ...]
    merge_results: tuple[dict[str, Any], ...]
    cleanliness_violations: tuple[dict[str, Any], ...]
    telemetry: Mapping[str, Any]
    wall_time_s: float
    external_api_spend_usd: float = 0.0
    integration_branch: str = ""
    integration_commit: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm": self.arm,
            "plan_id": self.plan_id,
            "n_workers": self.n_workers,
            "composed_passed": self.composed_passed,
            "integration_branch": self.integration_branch,
            "integration_commit": self.integration_commit,
            "integration_checks": list(self.integration_checks),
            "visual_smoke": self.visual_smoke.to_dict(),
            "worker_results": list(self.worker_results),
            "merge_results": list(self.merge_results),
            "cleanliness_violations": list(self.cleanliness_violations),
            "telemetry": dict(self.telemetry),
            "wall_time_s": round(self.wall_time_s, 3),
            "external_api_spend_usd": round(self.external_api_spend_usd, 6),
        }


# ---------------------------------------------------------------------------
# Broad Branching Plan Decomposer
# ---------------------------------------------------------------------------


def _infer_layer(text: str, files: Sequence[str], *, title: str = "") -> str:
    head = (title or text).lower()
    joined_files = " ".join(f.lower() for f in files)
    if (files and all("integration" in f.lower() or "e2e" in f.lower() for f in files)) or any(
        k in head for k in ("integration test", "e2e", "end-to-end", "smoke test")
    ):
        return "integration"
    if (files and all(_is_test_path(f) for f in files)) or any(
        k in head for k in ("test suite", "unit test", "pytest", "bun test")
    ):
        return "tests"
    if any(any(tok in f.lower() for tok in ("contract", "schema", "types", "shared/")) for f in files) or any(
        k in head for k in ("contract", "schema", "shared type", "types/", "interface", "protocol")
    ):
        return "contracts"
    if any(
        any(tok in f.lower() for tok in ("frontend", "client", "ui", "web", ".tsx", ".jsx", ".html"))
        for f in files
    ) or any(k in head for k in ("frontend", "client", "ui", "browser", "component", "view", "web")):
        return "frontend"
    if any(any(tok in f.lower() for tok in ("backend", "server", "api", "service", ".py")) for f in files) or any(
        k in head for k in ("backend", "server", "api", "service", "handler", "router", "worker")
    ):
        return "backend"
    if ".tsx" in joined_files or ".jsx" in joined_files:
        return "frontend"
    return "module"


def _is_test_path(rel_path: str) -> bool:
    norm = normalize_path(rel_path)
    if not norm:
        return False
    parts = PurePosixPath(norm).parts
    name = parts[-1]
    if any(p in ("tests", "test", "__tests__") for p in parts[:-1]):
        return True
    return (
        name.startswith("test_")
        or name.endswith(("_test.py", ".test.ts", ".spec.ts", ".test.tsx", ".spec.tsx", ".test.js", ".spec.js"))
    )


def _extract_symbols_for_leases(
    files: Sequence[str],
    instructions: str,
    repo_root: Path | None,
    *,
    shared_barrels: frozenset[str] | set[str] = frozenset(),
) -> list[LeaseDeclaration]:
    """Derive Pillar 3 ``(file, symbol)`` lease pre-declarations."""
    mentioned_symbols: list[str] = []
    for match in _BACKTICK_SYMBOL_RE.finditer(instructions or ""):
        sym = match.group(1).strip()
        if sym and sym not in _STOP_SYMBOLS and "/" not in sym and "." not in sym[-4:]:
            if sym not in mentioned_symbols:
                mentioned_symbols.append(sym)

    ts_ext = _load_ts_extractor()
    declarations: list[LeaseDeclaration] = []
    seen: set[tuple[str, str]] = set()

    for rel in files:
        norm = normalize_path(rel)
        if not norm:
            continue
        is_shared_barrel = norm in shared_barrels
        file_symbols: list[str] = []
        if repo_root is not None and not is_shared_barrel:
            full = repo_root / norm
            if full.is_file():
                try:
                    src = full.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    src = ""
                ext = PurePosixPath(norm).suffix.lower()
                if ext in TS_EXTENSIONS:
                    surf = ts_ext.extract_ts_surface(norm, src)
                    surf_names = [s.name for s in surf.symbols if s.exported] or [s.name for s in surf.symbols]
                    matched = [s for s in mentioned_symbols if s in surf_names]
                    file_symbols = matched[:4] if matched else surf_names[:3]
                elif ext in PY_EXTENSIONS:
                    surf = extract_file_surface(norm, src)
                    surf_names = [s.name for s in surf.symbols]
                    matched = [s for s in mentioned_symbols if s in surf_names]
                    file_symbols = matched[:4] if matched else surf_names[:3]
        if not file_symbols and mentioned_symbols:
            file_symbols = mentioned_symbols[:2]
        if file_symbols:
            for sym in file_symbols:
                key = (norm, normalize_symbol(sym))
                if key not in seen:
                    seen.add(key)
                    declarations.append(LeaseDeclaration(path=norm, symbol=key[1]))
        elif not is_shared_barrel:
            key = (norm, "")
            if key not in seen:
                seen.add(key)
                declarations.append(LeaseDeclaration(path=norm, symbol=""))
    return declarations


def _parse_nl_plan_sections(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Parse a natural-language / Markdown broad branching plan into raw unit specs."""
    lines = textwrap.dedent(text).splitlines()
    title = "General Software Build Plan"
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# ") and title == "General Software Build Plan":
            title = line[2:].strip()
            continue
        heading_match = re.match(r"^(?:##+|[-*•]|\d+[.)])\s+(.+)$", line)
        is_top_item = heading_match is not None and not raw_line.startswith(("    ", "\t"))
        if is_top_item and heading_match is not None:
            body = heading_match.group(1).strip()
            # Split "Unit Name: description" if present
            if ":" in body:
                head, rest = body.split(":", 1)
                head = head.strip("*` ")
                rest = rest.strip()
            else:
                head, rest = body.strip("*` "), body
            current = {
                "title": head[:80] or f"Unit {len(sections) + 1}",
                "lines": [body],
                "instructions": rest or body,
            }
            sections.append(current)
        elif current is not None:
            current["lines"].append(line)
            current["instructions"] = current["instructions"] + "\n" + line
        else:
            current = {
                "title": f"Unit {len(sections) + 1}",
                "lines": [line],
                "instructions": line,
            }
            sections.append(current)

    if not sections:
        sections.append({"title": title, "lines": [text.strip()], "instructions": text.strip()})
    return title, sections


def _parse_visual_config(raw: Any) -> VisualVerificationConfig:
    if isinstance(raw, VisualVerificationConfig):
        return raw
    if not isinstance(raw, Mapping):
        return VisualVerificationConfig(enabled=False)
    start_raw = raw.get("start_command") or ()
    if isinstance(start_raw, str):
        start_cmd = tuple(start_raw.split())
    else:
        start_cmd = tuple(str(x) for x in start_raw if str(x).strip())
    if start_cmd:
        start_cmd = _validate_command_toolchain(start_cmd)
    return VisualVerificationConfig(
        enabled=bool(raw.get("enabled", False)),
        url=str(raw.get("url") or "").strip(),
        start_command=start_cmd,
        ready_timeout_s=float(raw.get("ready_timeout_s", 10.0)),
        expected_status=int(raw.get("expected_status", 200)),
        required_dom_markers=tuple(str(m) for m in (raw.get("required_dom_markers") or ()) if str(m).strip()),
        forbid_text_markers=tuple(
            str(m)
            for m in (
                raw.get("forbid_text_markers")
                if raw.get("forbid_text_markers") is not None
                else ("Uncaught", "ReferenceError", "TypeError", "SyntaxError")
            )
            if str(m).strip()
        ),
        check_console_errors=bool(raw.get("check_console_errors", True)),
        cwd=str(raw["cwd"]) if raw.get("cwd") else None,
    )


def _normalize_commands(raw_cmds: Any) -> tuple[tuple[str, ...], ...]:
    if not raw_cmds:
        return ()
    out: list[tuple[str, ...]] = []
    for item in raw_cmds:
        if isinstance(item, str):
            parts = tuple(item.split())
        elif isinstance(item, Sequence):
            parts = tuple(str(p) for p in item if str(p).strip())
        else:
            continue
        if parts:
            out.append(_validate_command_toolchain(parts))
    return tuple(out)


def decompose_build_plan(
    plan: str | Mapping[str, Any],
    *,
    repo_root: Path | str | None = None,
    max_workers: int | None = None,
) -> BuildPlan:
    """Decompose a structured or natural-language broad branching plan into parallel worker units.

    Guarantees:
    - Explicit disjoint ``owned_files`` across parallel worker units.
    - Explicit ``read_only_deps`` and ``depends_on_units`` dependency edges.
    - Pillar 3 ``(file, symbol)`` ``lease_declarations`` pre-declared per unit.
    - Strict ``bun``/``bunx`` toolchain enforcement (rejects ``npm``/``npx``).
    """
    root = Path(repo_root).resolve() if repo_root is not None else None

    if isinstance(plan, str):
        stripped = plan.strip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, Mapping):
                    return decompose_build_plan(parsed, repo_root=root, max_workers=max_workers)
            except json.JSONDecodeError:
                pass
        plan_title, raw_sections = _parse_nl_plan_sections(plan)
        plan_dict: dict[str, Any] = {
            "title": plan_title,
            "summary": stripped[:240],
            "units": raw_sections,
        }
    elif isinstance(plan, Mapping):
        plan_dict = dict(plan)
    else:
        raise TypeError(f"Unsupported plan type: {type(plan).__name__}")

    raw_units = list(plan_dict.get("units") or plan_dict.get("tasks") or plan_dict.get("modules") or ())
    if not raw_units:
        raise ValueError("Build plan must contain at least one unit/task/module")
    if max_workers is not None and max_workers > 0:
        raw_units = raw_units[: int(max_workers)]

    explicit_shared = [
        normalize_path(p)
        for p in (plan_dict.get("shared_contract_files") or plan_dict.get("shared_contracts") or ())
        if normalize_path(p)
    ]

    # First pass: extract candidate owned files, read-only deps, and layers.
    provisional: list[dict[str, Any]] = []
    file_owner: dict[str, str] = {}
    file_owners: dict[str, list[str]] = defaultdict(list)
    shared_barrels: set[str] = set()

    for idx, raw in enumerate(raw_units, start=1):
        if not isinstance(raw, Mapping):
            raw = {"title": str(raw), "instructions": str(raw)}
        unit_id = str(raw.get("unit_id") or raw.get("id") or f"u{idx}").strip()
        title = str(raw.get("title") or unit_id).strip()
        instructions = str(raw.get("instructions") or raw.get("task") or title).strip()

        raw_owned = [normalize_path(p) for p in (raw.get("owned_files") or ()) if normalize_path(p)]
        raw_deps = [normalize_path(p) for p in (raw.get("read_only_deps") or ()) if normalize_path(p)]

        if not raw_owned:
            # Parse file paths from natural-language instructions.
            dep_mentioned: set[str] = set()
            for dep_match in _DEPENDENCY_PHRASE_RE.finditer(instructions):
                for fp in _FILE_PATH_RE.findall(dep_match.group(1)):
                    norm = normalize_path(fp)
                    if norm:
                        dep_mentioned.add(norm)
            all_paths = [normalize_path(fp) for fp in _FILE_PATH_RE.findall(instructions) if normalize_path(fp)]
            dedup_all = list(dict.fromkeys(all_paths))
            for p in dedup_all:
                if p in dep_mentioned and p not in raw_deps:
                    raw_deps.append(p)
                elif p not in raw_owned:
                    raw_owned.append(p)
            if not raw_owned and dedup_all:
                raw_owned.append(dedup_all[0])

        layer = str(raw.get("layer") or _infer_layer(instructions, raw_owned, title=title)).strip().lower()
        role = str(raw.get("role") or "").strip().lower()
        if not role:
            if layer == "contracts":
                role = "provider"
            elif layer in ("integration", "tests"):
                role = "integrator"
            else:
                role = "consumer"

        provisional.append({
            "unit_id": unit_id,
            "title": title,
            "layer": layer,
            "role": role,
            "owned_files": list(dict.fromkeys(raw_owned)),
            "read_only_deps": list(dict.fromkeys(raw_deps)),
            "depends_on_units": [str(d).strip() for d in (raw.get("depends_on_units") or raw.get("depends_on") or ()) if str(d).strip()],
            "raw_leases": list(raw.get("lease_declarations") or ()),
            "instructions": instructions,
            "check_commands": _normalize_commands(raw.get("check_commands")),
        })

    # Prioritize contracts/provider units when resolving any accidental file-ownership overlap,
    # while allowing additive barrel files (`index.ts`, `mod.rs`, `__init__.py`, ...) to be
    # co-owned and merged deterministically via `merge_resolver.try_ast_disjoint_merge`.
    layer_priority = {"contracts": 0, "backend": 1, "frontend": 1, "module": 2, "tests": 3, "integration": 4}
    for item in sorted(provisional, key=lambda u: layer_priority.get(u["layer"], 2)):
        uid = item["unit_id"]
        kept_owned: list[str] = []
        for fpath in item["owned_files"]:
            existing_owner = file_owner.get(fpath)
            if existing_owner is None:
                file_owner[fpath] = uid
                file_owners[fpath].append(uid)
                kept_owned.append(fpath)
            elif existing_owner != uid and _is_shared_barrel_path(fpath):
                shared_barrels.add(fpath)
                if uid not in file_owners[fpath]:
                    file_owners[fpath].append(uid)
                kept_owned.append(fpath)
            elif existing_owner != uid:
                # Demote duplicate mention to read-only dependency!
                if fpath not in item["read_only_deps"]:
                    item["read_only_deps"].append(fpath)
                if existing_owner not in item["depends_on_units"]:
                    item["depends_on_units"].append(existing_owner)
        item["owned_files"] = kept_owned

    # Identify shared contract files.
    shared_contracts: list[str] = list(dict.fromkeys(explicit_shared))
    for item in provisional:
        if item["layer"] == "contracts" or item["role"] == "provider":
            for fpath in item["owned_files"]:
                if fpath not in shared_contracts:
                    shared_contracts.append(fpath)

    # Wire cross-unit read-only dependency edges (including repo import graph when available).
    repo_files: set[str] = set()
    tsconfig: dict[str, Any] | None = None
    workspace_pkgs: dict[str, str] = {}
    ts_ext = _load_ts_extractor()
    if root is not None and root.is_dir():
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _EXCLUDED_WALK_DIRS]
            for fn in filenames:
                rel = normalize_path(os.path.relpath(Path(dirpath) / fn, root))
                if rel:
                    repo_files.add(rel)
        try:
            tsconfig = ts_ext.load_tsconfig_for_repo(root)
            workspace_pkgs = ts_ext.discover_workspace_packages(root)
        except Exception:
            tsconfig = None
            workspace_pkgs = {}

    for item in provisional:
        uid = item["unit_id"]
        owned_set = set(item["owned_files"])
        # Auto-discover TS/JS and Python imports for existing owned files in repo_root.
        if root is not None:
            for fpath in item["owned_files"]:
                full = root / fpath
                suffix = PurePosixPath(fpath).suffix.lower()
                if full.is_file() and suffix in TS_EXTENSIONS:
                    try:
                        src = full.read_text(encoding="utf-8", errors="replace")
                        for edge in ts_ext.extract_ts_imports(src):
                            for target in ts_ext.resolve_ts_import(
                                edge.specifier,
                                fpath,
                                repo_files,
                                tsconfig=tsconfig,
                                workspace_packages=workspace_pkgs,
                            ):
                                norm_t = normalize_path(target)
                                if norm_t and norm_t not in owned_set and norm_t not in item["read_only_deps"]:
                                    item["read_only_deps"].append(norm_t)
                    except OSError:
                        pass
                elif full.is_file() and suffix in PY_EXTENSIONS:
                    try:
                        src = full.read_text(encoding="utf-8", errors="replace")
                        for target in _discover_python_imports(src, fpath, repo_files):
                            norm_t = normalize_path(target)
                            if norm_t and norm_t not in owned_set and norm_t not in item["read_only_deps"]:
                                item["read_only_deps"].append(norm_t)
                    except OSError:
                        pass

        # Consumer / integrator units automatically see shared contract files as read-only deps
        # unless they already own them.
        if item["layer"] in ("backend", "frontend", "integration", "tests"):
            for sc in shared_contracts:
                if sc not in owned_set and sc not in item["read_only_deps"]:
                    item["read_only_deps"].append(sc)

        # Convert non-barrel read_only_deps owned by another unit into depends_on_units edges.
        for dep_path in item["read_only_deps"]:
            if dep_path in owned_set or dep_path in shared_barrels:
                continue
            for owner in file_owners.get(dep_path, ()):
                if owner and owner != uid and owner not in item["depends_on_units"]:
                    item["depends_on_units"].append(owner)

    # Second pass: add inferred shared-barrel read_only_deps edges only when they do not
    # create a dependency cycle that would reverse declared build order.
    by_uid = {item["unit_id"]: item for item in provisional}

    def _depends_transitively(src_uid: str, target_uid: str) -> bool:
        stack = list(by_uid.get(src_uid, {}).get("depends_on_units") or ())
        seen_u: set[str] = set()
        while stack:
            cur = stack.pop()
            if cur == target_uid:
                return True
            if cur in seen_u or cur not in by_uid:
                continue
            seen_u.add(cur)
            stack.extend(by_uid[cur].get("depends_on_units") or ())
        return False

    for item in provisional:
        uid = item["unit_id"]
        owned_set = set(item["owned_files"])
        for dep_path in item["read_only_deps"]:
            if dep_path in owned_set or dep_path not in shared_barrels:
                continue
            for owner in file_owners.get(dep_path, ()):
                if (
                    owner
                    and owner != uid
                    and owner not in item["depends_on_units"]
                    and not _depends_transitively(owner, uid)
                ):
                    item["depends_on_units"].append(owner)

    # Compute topological wave numbers (0 = independent/providers, 1+ = dependents).
    unit_ids = {item["unit_id"] for item in provisional}
    deps_map = {
        item["unit_id"]: [d for d in item["depends_on_units"] if d in unit_ids and d != item["unit_id"]]
        for item in provisional
    }
    waves: dict[str, int] = {}

    def _compute_wave(uid: str, visiting: set[str]) -> int:
        if uid in waves:
            return waves[uid]
        if uid in visiting:
            return 0
        visiting.add(uid)
        parents = deps_map.get(uid) or []
        w = 0 if not parents else max(_compute_wave(p, visiting) + 1 for p in parents)
        visiting.discard(uid)
        waves[uid] = w
        return w

    for item in provisional:
        _compute_wave(item["unit_id"], set())

    final_units: list[BuildWorkerUnit] = []
    for item in provisional:
        leases: list[LeaseDeclaration] = []
        if item["raw_leases"]:
            for rl in item["raw_leases"]:
                if isinstance(rl, LeaseDeclaration):
                    leases.append(rl)
                elif isinstance(rl, Mapping):
                    p = normalize_path(str(rl.get("path") or ""))
                    if p:
                        leases.append(
                            LeaseDeclaration(
                                path=p,
                                symbol=normalize_symbol(rl.get("symbol")),
                                ttl_s=float(rl.get("ttl_s", 120.0)),
                            )
                        )
        else:
            leases = _extract_symbols_for_leases(
                item["owned_files"],
                item["instructions"],
                root,
                shared_barrels=shared_barrels,
            )

        final_units.append(
            BuildWorkerUnit(
                unit_id=item["unit_id"],
                title=item["title"],
                layer=item["layer"],
                role=item["role"],
                owned_files=tuple(item["owned_files"]),
                read_only_deps=tuple(dict.fromkeys(p for p in item["read_only_deps"] if p not in item["owned_files"])),
                depends_on_units=tuple(dict.fromkeys(deps_map[item["unit_id"]])),
                lease_declarations=tuple(leases),
                instructions=item["instructions"],
                check_commands=item["check_commands"],
                wave=waves.get(item["unit_id"], 0),
            )
        )

    plan_title = str(plan_dict.get("title") or "Mode 1 Build Plan").strip()
    plan_id = str(plan_dict.get("plan_id") or f"build-{_short_hash(plan_title + json.dumps([u.unit_id for u in final_units]))[:8]}")
    return BuildPlan(
        plan_id=plan_id,
        title=plan_title,
        summary=str(plan_dict.get("summary") or plan_title).strip(),
        units=tuple(final_units),
        shared_contract_files=tuple(shared_contracts),
        integration_commands=_normalize_commands(plan_dict.get("integration_commands")),
        visual_check=_parse_visual_config(plan_dict.get("visual_check")),
        metadata=dict(plan_dict.get("metadata") or {}),
    )


# ---------------------------------------------------------------------------
# Cross-Stack TypeScript + Python Contract Extractor & Early-Cutoff ABI
# ---------------------------------------------------------------------------


class CrossStackContractExtractor:
    """Unified TypeScript/JS + Python contract extractor with Pillar 2 early-cutoff ABI."""

    def __init__(self) -> None:
        self._ts = _load_ts_extractor()

    def detect_language(self, path: str) -> str:
        ext = PurePosixPath(normalize_path(path)).suffix.lower()
        if ext in TS_EXTENSIONS:
            return "typescript"
        if ext in PY_EXTENSIONS:
            return "python"
        return "other"

    def extract_snapshot(self, path: str, source: str) -> CrossStackContractSnapshot:
        norm = normalize_path(path)
        lang = self.detect_language(norm)
        routes = tuple(sorted(set(_ROUTE_LITERAL_RE.findall(source or ""))))

        if lang == "typescript":
            surf = self._ts.extract_ts_surface(norm, source or "")
            exported_list = [s.name for s in surf.symbols if s.exported]
            sigs = {s.name: s.signature for s in surf.symbols if s.exported}
            # Early-cutoff ABI hash over exported symbols AND barrel re-exports (`export { ... } from`, `export * from`)
            abi_items: list[tuple[str, str, str, str]] = [
                (s.name, s.kind, s.sig_hash, s.contract_hash)
                for s in surf.symbols
                if s.exported
            ]
            seen_exported = set(exported_list)
            for edge in surf.imports:
                if not edge.is_reexport:
                    continue
                type_prefix = "type " if edge.is_type_only else ""
                if edge.names == ("*",):
                    sym_name = f"*:{edge.specifier}"
                    sig = f"export {type_prefix}* from '{edge.specifier}'"
                    if sym_name not in seen_exported:
                        seen_exported.add(sym_name)
                        exported_list.append(sym_name)
                        sigs[sym_name] = sig
                        abi_items.append((sym_name, "reexport", _short_hash(sig), ""))
                else:
                    for rname in edge.names:
                        if not rname or rname in seen_exported:
                            continue
                        sig = f"export {type_prefix}{{ {rname} }} from '{edge.specifier}'"
                        seen_exported.add(rname)
                        exported_list.append(rname)
                        sigs[rname] = sig
                        abi_items.append((rname, "reexport", _short_hash(sig), ""))
            abi_items.sort()
            exported = tuple(exported_list)
            abi_hash = _short_hash(json.dumps({"items": abi_items, "routes": routes}, sort_keys=True))
            contract_fields = self._extract_ts_fields(source or "", exported)
            return CrossStackContractSnapshot(
                path=norm,
                language=lang,
                api_hash=surf.api_hash,
                body_hash=surf.body_hash,
                abi_hash=abi_hash,
                exported_symbols=exported,
                routes=routes,
                signatures=sigs,
                contract_fields=contract_fields,
            )

        if lang == "python":
            surf = extract_file_surface(norm, source or "")
            abi = compute_abi_surface(norm, source or "")
            exported = tuple(s.name for s in surf.symbols if not s.name.startswith("_"))
            sigs = {s.name: s.signature for s in surf.symbols if not s.name.startswith("_")}
            contract_fields = self._extract_py_fields(source or "")
            return CrossStackContractSnapshot(
                path=norm,
                language=lang,
                api_hash=surf.api_hash,
                body_hash=surf.body_hash,
                abi_hash=abi.file_abi_hash,
                exported_symbols=exported,
                routes=routes,
                signatures=sigs,
                contract_fields=contract_fields,
            )

        h = _short_hash(source or "")
        return CrossStackContractSnapshot(
            path=norm,
            language=lang,
            api_hash=h,
            body_hash=h,
            abi_hash=h,
            exported_symbols=(),
            routes=routes,
            signatures={},
        )

    @staticmethod
    def _extract_ts_fields(source: str, exported_names: Sequence[str]) -> dict[str, tuple[str, ...]]:
        out: dict[str, tuple[str, ...]] = {}
        for name in exported_names:
            pattern = re.compile(
                rf"export\s+(?:interface|type)\s+{re.escape(name)}\b[^{{]*\{{([^}}]*)\}}",
                re.MULTILINE | re.DOTALL,
            )
            m = pattern.search(source)
            if not m:
                continue
            fields = tuple(
                dict.fromkeys(fm.group(1).strip() for fm in _TS_FIELD_RE.finditer(m.group(1)))
            )
            if fields:
                out[name] = fields
        return out

    @staticmethod
    def _extract_py_fields(source: str) -> dict[str, tuple[str, ...]]:
        out: dict[str, tuple[str, ...]] = {}
        class_re = re.compile(r"^class\s+([A-Za-z_][\w]*)\b[^:]*:\s*\n((?:[ \t]+[^\n]*\n?)*)", re.MULTILINE)
        for m in class_re.finditer(source):
            cls_name = m.group(1)
            body = m.group(2)
            fields = tuple(
                dict.fromkeys(
                    fm.group(1).strip()
                    for fm in _PY_FIELD_RE.finditer(body)
                    if not fm.group(1).startswith("_")
                )
            )
            if fields:
                out[cls_name] = fields
        return out

    @staticmethod
    def normalize_field_name(name: str) -> str:
        """Normalize camelCase and snake_case field identifiers to canonical snake_case."""
        s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name.strip())
        s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
        return s2.lower()

    @classmethod
    def _diff_contract_fields(
        cls,
        norm_path: str,
        before_fields: Mapping[str, tuple[str, ...]],
        after_fields: Mapping[str, tuple[str, ...]],
    ) -> tuple[tuple[str, ...], list[str], list[str]]:
        """Compute field-level deltas across TS interfaces/types and Python classes/dataclasses."""
        deltas: list[str] = []
        claims: list[str] = []
        changed_types: list[str] = []
        all_names = sorted(set(before_fields.keys()) | set(after_fields.keys()))
        for type_name in all_names:
            bf = list(before_fields.get(type_name) or ())
            af = list(after_fields.get(type_name) or ())
            bf_set = set(bf)
            af_set = set(af)
            removed = [f for f in bf if f not in af_set]
            added = [f for f in af if f not in bf_set]
            if not removed and not added:
                continue
            changed_types.append(type_name)
            tokens: list[str] = []
            for f in removed:
                deltas.append(f"{type_name}:-{f}")
                canon = cls.normalize_field_name(f)
                if canon != f:
                    tokens.append(f"-{f} ({canon})")
                else:
                    tokens.append(f"-{f}")
            for f in added:
                deltas.append(f"{type_name}:+{f}")
                canon = cls.normalize_field_name(f)
                if canon != f:
                    tokens.append(f"+{f} ({canon})")
                else:
                    tokens.append(f"+{f}")
            claims.append(f"field_delta: {type_name}({', '.join(tokens)}) ({norm_path})")
        return tuple(deltas), claims, changed_types

    def diff_contract(
        self,
        path: str,
        before: str,
        after: str,
        *,
        test_diffs: Mapping[str, tuple[str, str]] | None = None,
    ) -> CrossStackContractDiff:
        norm = normalize_path(path)
        lang = self.detect_language(norm)
        snap_before = self.extract_snapshot(norm, before or "")
        snap_after = self.extract_snapshot(norm, after or "")

        before_routes = set(snap_before.routes)
        after_routes = set(snap_after.routes)
        route_changes = tuple(
            sorted(
                [f"+route:{r}" for r in after_routes - before_routes]
                + [f"-route:{r}" for r in before_routes - after_routes]
            )
        )
        field_deltas, field_claims, field_changed_types = self._diff_contract_fields(
            norm, snap_before.contract_fields, snap_after.contract_fields
        )

        if lang == "typescript":
            changed_syms, claims = self._ts.format_ts_contract_claims(
                norm, before or "", after or "", test_diffs=test_diffs
            )
            before_exp = set(snap_before.exported_symbols)
            after_exp = set(snap_after.exported_symbols)
            added = tuple(sorted(after_exp - before_exp))
            removed = tuple(sorted(before_exp - after_exp))
            abi_changed = snap_before.abi_hash != snap_after.abi_hash or bool(route_changes) or bool(field_deltas)
            # Filter changed symbols to exported surface for early-cutoff decision
            exported_changed = tuple(
                dict.fromkeys(
                    [s for s in changed_syms if s in before_exp or s in after_exp]
                    + [t for t in field_changed_types if t in before_exp or t in after_exp]
                )
            )
            early_cutoff = not abi_changed and not added and not removed
            if early_cutoff:
                claims = []
                exported_changed = ()
            else:
                claims = list(field_claims) + list(claims)
                if route_changes:
                    claims.append(f"api_route_delta: {', '.join(route_changes)} ({norm})")
            return CrossStackContractDiff(
                path=norm,
                language=lang,
                early_cutoff=early_cutoff,
                abi_changed=abi_changed,
                changed_symbols=exported_changed,
                added_symbols=added,
                removed_symbols=removed,
                contract_claims=tuple(claims[:16]),
                abi_hash_before=snap_before.abi_hash,
                abi_hash_after=snap_after.abi_hash,
                route_changes=route_changes,
                field_deltas=field_deltas,
            )

        if lang == "python":
            abi_before = compute_abi_surface(norm, before or "")
            abi_after = compute_abi_surface(norm, after or "")
            abi_diff = diff_abi_surfaces(abi_before, abi_after)
            abi_changed = bool(abi_diff.abi_changed) or bool(route_changes) or bool(field_deltas)
            early_cutoff = not abi_changed
            claims: list[str] = []
            changed_syms_py = tuple(
                dict.fromkeys([*abi_diff.changed_abi_symbols, *field_changed_types])
            )
            if not early_cutoff:
                claims.extend(field_claims)
                for sym in (*abi_diff.changed_abi_symbols, *abi_diff.added_symbols):
                    sig = snap_after.signatures.get(sym, sym)
                    claims.append(f"py_contract: PY_CONTRACT {sig} ({norm})")
                for sym in abi_diff.removed_symbols:
                    claims.append(f"py_contract: PY_CONTRACT removed {sym} ({norm})")
                if route_changes:
                    claims.append(f"api_route_delta: {', '.join(route_changes)} ({norm})")
            return CrossStackContractDiff(
                path=norm,
                language=lang,
                early_cutoff=early_cutoff,
                abi_changed=abi_changed,
                changed_symbols=changed_syms_py,
                added_symbols=tuple(abi_diff.added_symbols),
                removed_symbols=tuple(abi_diff.removed_symbols),
                contract_claims=tuple(claims[:16]),
                abi_hash_before=abi_before.file_abi_hash,
                abi_hash_after=abi_after.file_abi_hash,
                route_changes=route_changes,
                field_deltas=field_deltas,
            )

        changed = snap_before.abi_hash != snap_after.abi_hash or bool(field_deltas)
        return CrossStackContractDiff(
            path=norm,
            language=lang,
            early_cutoff=not changed,
            abi_changed=changed,
            changed_symbols=tuple(field_changed_types),
            added_symbols=(),
            removed_symbols=(),
            contract_claims=tuple(field_claims[:16]),
            abi_hash_before=snap_before.abi_hash,
            abi_hash_after=snap_after.abi_hash,
            route_changes=route_changes,
            field_deltas=field_deltas,
        )


# ---------------------------------------------------------------------------
# Cross-Stack Pillar 1 RCU Overlay (TypeScript + Python)
# ---------------------------------------------------------------------------


def resolve_cross_stack_rcu_overlay(
    worktree: Path | str,
    rcu_store: RCUOverlayStore | None,
    *,
    agent_id: str,
    seed_paths: Sequence[str] = (),
    read_only_deps: Sequence[str] = (),
    extra_owned: Iterable[str] = (),
    base_sha: str | None = None,
) -> tuple[int, dict[str, Path]]:
    """Resolve generation-pinned read-only peer files for both Python AND TypeScript/JS.

    Strictly excludes any file owned by the caller (dirty in worktree or in
    ``extra_owned``) and any file published by ``agent_id`` itself.
    """
    if rcu_store is None:
        return 0, {}
    pinned = rcu_store.pin_generation()
    if pinned is None or not pinned.files:
        return 0, {}

    root = Path(worktree).resolve()
    owned = caller_owned_paths(root, extra_owned=extra_owned, base_sha=base_sha)
    overlaid: dict[str, Path] = {}

    # 1. Python import-graph RCU resolution via Pillar 1 core.
    py_seeds = [normalize_path(p) for p in seed_paths if normalize_path(p).endswith(".py")]
    if py_seeds:
        try:
            plan = resolve_unowned_imported_dependencies(
                root,
                pinned,
                seed_paths=py_seeds,
                agent_id=agent_id,
                extra_owned=owned,
                base_sha=base_sha,
            )
            for rel, rcu_file in plan.overlaid_files.items():
                if rel not in owned:
                    overlaid[rel] = rcu_file
        except Exception:
            pass

    # 2. TypeScript/JS import + re-export resolution via ts_shared_state_extractor.
    ts_ext = _load_ts_extractor()
    ts_seeds = [
        normalize_path(p)
        for p in (*seed_paths, *read_only_deps)
        if PurePosixPath(normalize_path(p)).suffix.lower() in TS_EXTENSIONS
    ]
    if ts_seeds:
        repo_files: set[str] = set(pinned.files.keys())
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _EXCLUDED_WALK_DIRS]
            for fn in filenames:
                rel = normalize_path(os.path.relpath(Path(dirpath) / fn, root))
                if rel:
                    repo_files.add(rel)
        try:
            tsconfig = ts_ext.load_tsconfig_for_repo(root)
            workspace_pkgs = ts_ext.discover_workspace_packages(root)
        except Exception:
            tsconfig = None
            workspace_pkgs = {}

        queue = list(dict.fromkeys(ts_seeds))
        visited: set[str] = set()
        while queue:
            cur = queue.pop(0)
            if cur in visited:
                continue
            visited.add(cur)
            entry = pinned.files.get(cur)
            if entry is not None and not entry.deleted and entry.agent_id != agent_id and cur not in owned:
                rcu_path = pinned.file_path(cur)
                if rcu_path is not None:
                    overlaid[cur] = rcu_path
            src_path = overlaid.get(cur) or (root / cur)
            if src_path.is_file():
                try:
                    src_text = src_path.read_text(encoding="utf-8", errors="replace")
                    for edge in ts_ext.extract_ts_imports(src_text):
                        for target in ts_ext.resolve_ts_import(
                            edge.specifier,
                            cur,
                            repo_files,
                            tsconfig=tsconfig,
                            workspace_packages=workspace_pkgs,
                        ):
                            norm_t = normalize_path(target)
                            if norm_t and norm_t not in visited:
                                queue.append(norm_t)
                except OSError:
                    pass

    # 3. Explicit declared read_only_deps (cross-stack TS <-> Python contracts, JSON schemas, etc.)
    for dep in read_only_deps:
        norm = normalize_path(dep)
        if not norm or norm in owned:
            continue
        entry = pinned.files.get(norm)
        if entry is not None and not entry.deleted and entry.agent_id != agent_id:
            rcu_path = pinned.file_path(norm)
            if rcu_path is not None:
                overlaid[norm] = rcu_path

    return pinned.generation, overlaid


def read_file_with_cross_stack_rcu(
    worktree: Path | str,
    rel_path: str,
    *,
    rcu_store: RCUOverlayStore | None,
    agent_id: str,
    read_only_deps: Sequence[str] = (),
    extra_owned: Iterable[str] = (),
    base_sha: str | None = None,
) -> tuple[Path, int, bool]:
    """Resolve ``rel_path`` to either the RCU peer snapshot or the local worktree file.

    Returns ``(resolved_path, rcu_generation, is_rcu_overlay)``.
    Never mutates the caller's worktree.
    """
    root = Path(worktree).resolve()
    local_path, norm = _resolve_worktree_path(root, rel_path)
    if rcu_store is None:
        return local_path, 0, False

    owned = caller_owned_paths(root, extra_owned=extra_owned, base_sha=base_sha)
    if norm in owned:
        return local_path, 0, False

    pinned = rcu_store.pin_generation()
    if pinned is None:
        return local_path, 0, False

    entry = pinned.files.get(norm)
    if entry is not None and not entry.deleted and entry.agent_id != agent_id:
        rcu_file = pinned.file_path(norm)
        if rcu_file is not None:
            return rcu_file, pinned.generation, True

    # Fallback to Pillar 1 Python read-through helper if applicable.
    if norm.endswith(".py"):
        try:
            rt_path, gen = resolve_read_through_file(
                root,
                norm,
                pinned,
                seed_paths=[norm, *read_only_deps],
                agent_id=agent_id,
                extra_owned=owned,
                base_sha=base_sha,
            )
            if rt_path != local_path:
                return rt_path, gen, True
        except Exception:
            pass

    return local_path, pinned.generation, False


@contextmanager
def _shadow_rcu_run_dir(worktree: Path, overlaid_files: Mapping[str, Path]):
    """Materialize a temporary read-only shadow directory for running ``bun test`` / ``tsc``
    with Pillar 1 peer overlays while keeping ``worktree`` 100% clean."""
    if not overlaid_files:
        yield worktree
        return

    with tempfile.TemporaryDirectory(prefix="swarm-rcu-shadow-") as tmp:
        shadow_root = Path(tmp)
        for dirpath, dirnames, filenames in os.walk(worktree):
            rel_dir = Path(dirpath).relative_to(worktree)
            # Symlink heavy read-only vendor dirs like node_modules instead of copying
            pruned: list[str] = []
            for d in dirnames:
                if d == ".git":
                    continue
                if d == "node_modules":
                    src_nm = Path(dirpath) / d
                    dst_nm = shadow_root / rel_dir / d
                    dst_nm.parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(src_nm, dst_nm)
                    continue
                if d in ("__pycache__", ".pytest_cache"):
                    continue
                pruned.append(d)
            dirnames[:] = pruned
            (shadow_root / rel_dir).mkdir(parents=True, exist_ok=True)
            for fn in filenames:
                rel_file = normalize_path(str(rel_dir / fn))
                dst = shadow_root / rel_dir / fn
                if rel_file in overlaid_files:
                    shutil.copyfile(overlaid_files[rel_file], dst)
                else:
                    shutil.copyfile(Path(dirpath) / fn, dst)

        # Ensure any newly peer-created overlaid files (not yet in base worktree) are present.
        for rel_file, rcu_src in overlaid_files.items():
            dst = shadow_root / rel_file
            if not dst.exists() and rcu_src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(rcu_src, dst)

        yield shadow_root


# ---------------------------------------------------------------------------
# Optional Visual / Browser Verification Hook (Gated)
# ---------------------------------------------------------------------------


class _DOMCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: set[str] = set()
        self.ids: set[str] = set()
        self.classes: set[str] = set()
        self.text_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.add(tag.lower())
        for k, v in attrs:
            if not v:
                continue
            if k == "id":
                self.ids.add(v)
            elif k == "class":
                for cls in v.split():
                    self.classes.add(cls)

    def handle_data(self, data: str) -> None:
        if data:
            self.text_chunks.append(data)


def _match_dom_marker(marker: str, html: str, dom: _DOMCollector) -> bool:
    m = marker.strip()
    if not m:
        return True
    if m.startswith("#"):
        return m[1:] in dom.ids or f'id="{m[1:]}"' in html or f"id='{m[1:]}'" in html
    if m.startswith("."):
        return m[1:] in dom.classes
    if m.startswith("<") and m.endswith(">"):
        tag = m[1:-1].strip().lower()
        return tag in dom.tags
    return m in html or m in " ".join(dom.text_chunks)


def run_visual_smoke_check(
    config: VisualVerificationConfig,
    *,
    workdir: Path | str | None = None,
) -> VisualSmokeResult:
    """Run the optional visual/browser verification hook.

    Cleanly gated: when ``config.enabled`` is False, returns immediately with
    ``skipped=True, passed=True`` so ``$0`` headless CI runs work out of the box.
    """
    if not config.enabled:
        return VisualSmokeResult(
            skipped=True,
            passed=True,
            url=config.url,
            browser_engine="none",
            reason="visual_check_disabled",
        )

    t0 = time.perf_counter()
    proc: subprocess.Popen[str] | None = None
    run_cwd = config.cwd or (str(workdir) if workdir is not None else None)

    try:
        if config.start_command:
            validated_cmd = _validate_command_toolchain(config.start_command)
            proc = subprocess.Popen(
                list(validated_cmd),
                cwd=run_cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )

        if not config.url:
            return VisualSmokeResult(
                skipped=False,
                passed=False,
                browser_engine="none",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                reason="missing_url",
            )

        deadline = time.monotonic() + max(0.5, float(config.ready_timeout_s))
        http_status = 0
        body = ""
        last_err = ""
        while time.monotonic() <= deadline:
            try:
                req = urllib.request.Request(config.url, method="GET")
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    http_status = int(resp.status)
                    body = resp.read().decode("utf-8", errors="replace")
                    last_err = ""
                    break
            except urllib.error.HTTPError as exc:
                http_status = int(exc.code)
                body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
                last_err = f"HTTP {exc.code}"
                break
            except Exception as exc:
                last_err = str(exc)
                if proc is not None and proc.poll() is not None:
                    break
                time.sleep(0.1)

        if http_status == 0:
            return VisualSmokeResult(
                skipped=False,
                passed=False,
                url=config.url,
                http_status=0,
                browser_engine="stdlib_html",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                reason=f"connection_failed: {last_err}",
            )

        dom = _DOMCollector()
        try:
            dom.feed(body)
        except Exception:
            pass

        matched: list[str] = []
        missing: list[str] = []
        for marker in config.required_dom_markers:
            if _match_dom_marker(marker, body, dom):
                matched.append(marker)
            else:
                missing.append(marker)

        forbidden_hits = [m for m in config.forbid_text_markers if m and m in body]
        console_errors: list[str] = []
        browser_engine = "stdlib_html"

        if config.check_console_errors:
            # Optional headless check if console.error(...) is rendered statically or via error overlay
            for err_tok in ("console.error(", "UnhandledPromiseRejection", "Hydration failed"):
                if err_tok in body:
                    console_errors.append(f"static_dom_error:{err_tok}")

        passed = (
            http_status == int(config.expected_status)
            and not missing
            and not forbidden_hits
            and not console_errors
        )
        reason = "ok" if passed else (
            f"status={http_status} (expected {config.expected_status}), "
            f"missing={len(missing)}, forbidden={len(forbidden_hits)}, console_errors={len(console_errors)}"
        )
        return VisualSmokeResult(
            skipped=False,
            passed=passed,
            url=config.url,
            http_status=http_status,
            matched_markers=tuple(matched),
            missing_markers=tuple(missing),
            forbidden_hits=tuple(forbidden_hits),
            console_errors=tuple(console_errors),
            browser_engine=browser_engine,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            reason=reason,
        )
    finally:
        if proc is not None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Pillar 4 Local HTTP Board Server + Lock-Wait Instrumentation
# ---------------------------------------------------------------------------


class _InstrumentedLock:
    """Drop-in wrapper around ``DecisionBoardSlot.lock`` recording wait times (ms)."""

    def __init__(self, inner: Any | None = None) -> None:
        self._inner = inner if inner is not None else threading.RLock()
        self._rec_lock = threading.Lock()
        self.wait_ms: list[float] = []

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        t0 = time.perf_counter_ns()
        acquired = self._inner.acquire(blocking, timeout) if timeout != -1 else self._inner.acquire(blocking)
        wait_ms = (time.perf_counter_ns() - t0) / 1e6
        if acquired:
            with self._rec_lock:
                self.wait_ms.append(wait_ms)
        return acquired

    def release(self) -> None:
        self._inner.release()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()

    def snapshot_stats(self) -> dict[str, Any]:
        with self._rec_lock:
            samples = list(self.wait_ms)
        return {
            "acquisitions": len(samples),
            "p50_ms": _percentile(samples, 50.0),
            "p95_ms": _percentile(samples, 95.0),
            "max_ms": round(max(samples), 4) if samples else 0.0,
        }


class _DeterministicHashEncoder:
    """Zero-dependency $0 deterministic bi-encoder for standalone local Pillar 4 boards."""

    dim = 64

    def encode(self, texts: Sequence[str]) -> Any:
        import numpy as np

        rows = []
        for text in texts:
            vec = np.zeros(self.dim, dtype=np.float32)
            tokens = re.findall(r"[A-Za-z0-9_]+", (text or "").lower())
            for tok in tokens:
                digest = hashlib.sha256(tok.encode("utf-8")).digest()
                idx = digest[0] % self.dim
                sign = 1.0 if (digest[1] & 1) == 0 else -1.0
                vec[idx] += sign
            norm = float(np.linalg.norm(vec))
            if norm > 0.0:
                vec /= norm
            rows.append(vec)
        return np.stack(rows, axis=0) if rows else np.zeros((0, self.dim), dtype=np.float32)


class _DeterministicNoApiScorer:
    """Zero-API deterministic scorer for $0 Mode 1 Build Swarm runs."""

    read_limit: int = 8
    use_behavioral_generate: bool = False
    gemini_calls: int = 0
    estimated_cost_usd: float = 0.0
    last_provider: str = "scorer-disabled"

    def score(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"action": "ALLOW", "reason": "deterministic_no_api"}

    def __call__(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return self.score()


class BuildSwarmBoardServer:
    """Context manager serving Mode 1 via the unified `SwarmSidecarServer`."""

    def __init__(
        self,
        repo_path: Path | str,
        *,
        db_path: Path | str | None = None,
        rcu_store: RCUOverlayStore | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
        enable_smat_lifecycle: bool = False,
    ) -> None:
        self.repo_path = Path(repo_path).resolve()
        self.db_path = Path(db_path).resolve() if db_path else None
        self.rcu_store = rcu_store or RCUOverlayStore.for_worktree(self.repo_path)
        self.host = host
        self.port = port
        self.enable_smat_lifecycle = bool(enable_smat_lifecycle)
        self.admin_token = secrets.token_hex(16)
        self.hook_token = secrets.token_hex(16)
        self.inst_locks: list[Any] = []
        self._sidecar: Any = None
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self.pool: CloudBoardPool | None = None
        self.base_url: str = ""

    def __enter__(self) -> BuildSwarmBoardServer:
        from swarm_coordinator.sidecar import SwarmSidecarServer

        self._sidecar = SwarmSidecarServer(
            mode="build",
            board_id="default",
            repo_path=self.repo_path,
            db_path=self.db_path,
            rcu_store=self.rcu_store,
            host=self.host,
            port=self.port,
            admin_token=self.admin_token,
            hook_token=self.hook_token,
            enable_smat_lifecycle=self.enable_smat_lifecycle,
        ).start()
        self.pool = self._sidecar.pool
        self._server = self._sidecar._server
        self._thread = self._sidecar._thread
        self.inst_locks = self._sidecar.inst_locks
        self.base_url = self._sidecar.base_url
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._sidecar is not None:
            self._sidecar.close()

    @property
    def sidecar(self) -> Any:
        return self._sidecar

    def client(self, *, admin: bool = False, board_id: str | None = None) -> Any:
        if self._sidecar is None:
            raise RuntimeError("BuildSwarmBoardServer is not started")
        return self._sidecar.client(admin=admin, board_id=board_id, mode="build")

    def lock_wait_stats(self) -> dict[str, Any]:
        if self._sidecar is not None:
            return self._sidecar.lock_wait_stats()
        return {"acquisitions": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}


# ---------------------------------------------------------------------------
# Pillar 3 + Pillar 4 HTTP Client with Telemetry
# ---------------------------------------------------------------------------


_SENSITIVE_SUBPROCESS_ENV_KEYS: tuple[str, ...] = (
    "SWARM_COORDINATOR_ADMIN_TOKEN",
    "SWARM_ADMIN_TOKEN",
    "SWARM_BOARD_TOKEN_SECRET",
    "SWARM_SIDECAR_TOKEN",
    "SWARM_SIDECAR_HOOK_TOKEN",
    "SWARM_COORDINATOR_TOKEN",
    "SWARM_COORDINATOR_HOOK_TOKEN",
    "CLOUDFLARE_API_TOKEN",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
)


class InstrumentedRemoteRCUClient(RemoteRCUOverlayClient):
    """RemoteRCUOverlayClient with thread-safe aggregate latency and push/pull/retract telemetry."""

    def __init__(
        self,
        base_url: str,
        *,
        board_id: str = "default",
        token: str | None = None,
        timeout_s: float = 15.0,
        allow_insecure_http: bool = False,
        telemetry_sink: dict[str, Any] | None = None,
        telemetry_lock: threading.Lock | None = None,
    ) -> None:
        super().__init__(
            base_url,
            board_id=board_id,
            token=token,
            timeout_s=timeout_s,
            allow_insecure_http=allow_insecure_http,
        )
        self._tel_lock = telemetry_lock or threading.Lock()
        self._tel: dict[str, Any] = telemetry_sink if telemetry_sink is not None else {
            "pushes": 0,
            "pulls": 0,
            "retracts": 0,
            "conflicts": 0,
            "remote_generation": 0,
            "store_epoch": "",
            "latencies_ms": [],
        }

    def _record_op(self, op: str, elapsed_ms: float, result: Mapping[str, Any]) -> None:
        with self._tel_lock:
            self._tel["latencies_ms"].append(float(elapsed_ms))
            if op == "push":
                self._tel["pushes"] = int(self._tel.get("pushes", 0)) + 1
                self._tel["conflicts"] = int(self._tel.get("conflicts", 0)) + len(result.get("conflicts") or ())
            elif op == "pull":
                self._tel["pulls"] = int(self._tel.get("pulls", 0)) + 1
            elif op == "retract":
                self._tel["retracts"] = int(self._tel.get("retracts", 0)) + 1
            gen = int(result.get("generation") or 0)
            if gen > int(self._tel.get("remote_generation", 0)):
                self._tel["remote_generation"] = gen
            epoch = str(result.get("store_epoch") or "").strip()
            if epoch:
                self._tel["store_epoch"] = epoch

    def push_delta(self, delta_payload: Mapping[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter_ns()
        res = super().push_delta(delta_payload)
        self._record_op("push", (time.perf_counter_ns() - t0) / 1e6, res)
        return res

    def retract(
        self,
        *,
        agent_id: str,
        paths: Sequence[str],
        trigger: str = "test_green",
    ) -> dict[str, Any]:
        t0 = time.perf_counter_ns()
        res = super().retract(agent_id=agent_id, paths=paths, trigger=trigger)  # type: ignore[arg-type]
        self._record_op("retract", (time.perf_counter_ns() - t0) / 1e6, res)
        return res

    def pull_delta(
        self,
        *,
        since_generation: int = 0,
        since_epoch: str | None = None,
        include_content: bool = True,
        paths: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter_ns()
        res = super().pull_delta(
            since_generation=since_generation,
            since_epoch=since_epoch,
            include_content=include_content,
            paths=paths,
        )
        self._record_op("pull", (time.perf_counter_ns() - t0) / 1e6, res)
        return res

    def snapshot_telemetry(self) -> dict[str, Any]:
        with self._tel_lock:
            lats = list(self._tel.get("latencies_ms") or ())
            return {
                "pushes": int(self._tel.get("pushes", 0)),
                "pulls": int(self._tel.get("pulls", 0)),
                "retracts": int(self._tel.get("retracts", 0)),
                "conflicts": int(self._tel.get("conflicts", 0)),
                "remote_generation": int(self._tel.get("remote_generation", 0)),
                "store_epoch": str(self._tel.get("store_epoch") or ""),
                "http_calls": len(lats),
                "http_p50_ms": _percentile(lats, 50.0),
                "http_p95_ms": _percentile(lats, 95.0),
                "http_max_ms": round(max(lats), 4) if lats else 0.0,
            }


class RemoteBoardSession:
    """Manages ephemeral per-board ``swb1`` scoped token minting and automatic revocation on exit."""

    def __init__(
        self,
        coordinator_url: str,
        board_id: str,
        *,
        admin_token: str = "",
        hook_token: str = "",
        token_ttl_s: int = 3600,
        timeout_s: float = 15.0,
        allow_insecure_http: bool = False,
    ) -> None:
        cleaned = str(coordinator_url or "").strip().rstrip("/")
        parsed = urllib.parse.urlsplit(cleaned)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"invalid coordinator_url: {coordinator_url!r}")
        if parsed.scheme == "http" and parsed.hostname not in _WIRE_LOOPBACK_HOSTS and not allow_insecure_http:
            raise ValueError(
                f"Refusing non-loopback plain HTTP coordinator_url ({cleaned}); use https:// or allow_insecure_http=True"
            )
        self.coordinator_url = cleaned
        self.board_id = str(board_id or "").strip() or f"build-{secrets.token_hex(4)}"
        self._root_admin_token = str(admin_token or "").strip()
        self._fallback_hook_token = str(hook_token or "").strip()
        self.token_ttl_s = max(30, int(token_ttl_s or 3600))
        self.timeout_s = max(1.0, float(timeout_s))
        self.allow_insecure_http = allow_insecure_http

        self.board_admin_token: str = ""
        self.default_hook_token: str = ""
        self.worker_tokens: dict[str, str] = {}
        self._minted_jtis: list[str] = []
        self.scoped_tokens_minted: int = 0
        self.scoped_tokens_revoked_count: int = 0
        self.scoped_tokens_revoked: bool = False
        self._can_mint: bool = bool(self._root_admin_token and not self._root_admin_token.startswith("swb1."))

    def _post_admin(self, route: str, body: Mapping[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{self.coordinator_url}{route}",
            data=json.dumps(body, separators=(",", ":")).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {self._root_admin_token}",
            },
            method="POST",
        )
        opener = _build_no_redirect_opener()
        with opener.open(req, timeout=self.timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}

    def _mint(self, *, role: str, agent_id: str | None = None) -> str:
        payload: dict[str, Any] = {
            "board_id": self.board_id,
            "role": role,
            "ttl_s": self.token_ttl_s,
        }
        if agent_id:
            payload["agent_id"] = agent_id
        res = self._post_admin("/tokens/mint", payload)
        tok = str(res.get("token") or "").strip()
        if not tok:
            raise RuntimeError(f"/tokens/mint did not return a token: {res}")
        jti = str(res.get("jti") or "").strip()
        if jti:
            self._minted_jtis.append(jti)
        self.scoped_tokens_minted += 1
        return tok

    def mint_worker_token(self, agent_id: str) -> str:
        aid = str(agent_id or "").strip()
        if aid in self.worker_tokens:
            return self.worker_tokens[aid]
        if self._can_mint:
            tok = self._mint(role="hook", agent_id=aid)
            self.worker_tokens[aid] = tok
            return tok
        tok = self.default_hook_token or self.board_admin_token
        if aid:
            self.worker_tokens[aid] = tok
        return tok

    def __enter__(self) -> RemoteBoardSession:
        if self._can_mint:
            self.board_admin_token = self._mint(role="admin")
            self.default_hook_token = self._mint(role="hook")
        else:
            if self._root_admin_token.startswith("swb1."):
                self.board_admin_token = self._root_admin_token
            self.default_hook_token = self._fallback_hook_token or self.board_admin_token
            if not self.default_hook_token:
                raise ValueError(
                    "Remote coordinator requires --admin-token (SWARM_COORDINATOR_ADMIN_TOKEN) "
                    "or pre-minted --hook-token (SWARM_COORDINATOR_TOKEN)"
                )
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if not self._can_mint or not self._minted_jtis:
            return
        revoked = 0
        for jti in list(self._minted_jtis):
            try:
                res = self._post_admin("/tokens/revoke", {"jti": jti, "board_id": self.board_id})
                if res.get("ok") and res.get("revoked"):
                    revoked += 1
            except Exception:
                pass
        self.scoped_tokens_revoked_count = revoked
        self.scoped_tokens_revoked = revoked == len(self._minted_jtis)


class BuildAffordanceClient:
    """Thread-safe HTTP client for Pillar 4 ``/decision``/``/write`` and Pillar 3 ``/lease/*``/``/deadend/*``."""

    def __init__(
        self,
        base_url: str,
        *,
        admin_token: str,
        hook_token: str,
        board_id: str = "default",
        max_notification_tokens: int = 2000,
        worker_tokens: Mapping[str, str] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.admin_token = admin_token
        self.hook_token = hook_token
        self.board_id = board_id
        self.max_notification_tokens = max(0, int(max_notification_tokens))
        self.worker_tokens: dict[str, str] = dict(worker_tokens or {})
        self._lock = threading.Lock()
        self.http_latencies_ms: list[float] = []
        self.degraded_policy_timeouts: int = 0
        self.notification_tokens: int = 0
        self.leases_acquired: int = 0
        self.lease_collisions_prevented: int = 0
        self.leases_released: int = 0
        self.deadends_recorded: int = 0
        self.deadends_avoided: int = 0
        self.deadends_invalidated: int = 0
        self.contracts_published: int = 0
        self.early_cutoffs: int = 0

    def _record_briefing(self, briefing: str) -> str:
        text = str(briefing or "").strip()
        if not text:
            return ""
        toks = _approx_tokens(text)
        with self._lock:
            if self.max_notification_tokens > 0 and self.notification_tokens >= self.max_notification_tokens:
                return ""
            if self.max_notification_tokens > 0 and self.notification_tokens + toks > self.max_notification_tokens:
                rem_tokens = self.max_notification_tokens - self.notification_tokens
                if rem_tokens < 4:
                    return ""
                remaining_chars = max(1, (rem_tokens - 1) * 4)
                text = text[:remaining_chars].rstrip() + "..."
                toks = _approx_tokens(text)
            self.notification_tokens += toks
        return text

    def _post(
        self,
        route: str,
        body: dict[str, Any],
        *,
        admin: bool = False,
        timeout: float = 5.0,
        agent_id: str = "",
    ) -> dict[str, Any]:
        payload = dict(body)
        payload.setdefault("board_id", self.board_id)
        data = json.dumps(payload).encode("utf-8")
        if admin:
            token = self.admin_token
        else:
            aid = str(agent_id or payload.get("agent_id") or "").strip()
            token = self.worker_tokens.get(aid) or self.hook_token
        req = urllib.request.Request(
            f"{self.base_url}{route}",
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
                "X-Swarm-Board-Id": self.board_id,
            },
            method="POST",
        )
        t0 = time.perf_counter_ns()
        try:
            opener = _build_no_redirect_opener()
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
                with self._lock:
                    self.http_latencies_ms.append(elapsed_ms)
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
            with self._lock:
                self.http_latencies_ms.append(elapsed_ms)
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
                return {"error": err_body, "status": exc.code}
            except Exception:
                return {"error": str(exc), "status": exc.code}
        except (TimeoutError, urllib.error.URLError, OSError) as exc:
            elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
            with self._lock:
                self.http_latencies_ms.append(elapsed_ms)
                self.degraded_policy_timeouts += 1
            return {"degraded_policy_timeout": True, "error": str(exc)}

    def acquire_lease(
        self,
        agent_id: str,
        path: str,
        symbol: str = "",
        *,
        ttl_s: float = 120.0,
        rcu_generation: int = 0,
        abi_hash: str = "",
    ) -> dict[str, Any]:
        res = self._post(
            "/lease/acquire",
            {
                "agent_id": agent_id,
                "path": normalize_path(path),
                "symbol": normalize_symbol(symbol),
                "ttl_s": ttl_s,
                "rcu_generation": int(rcu_generation),
                "abi_hash": str(abi_hash or ""),
            },
        )
        with self._lock:
            if res.get("acquired"):
                self.leases_acquired += 1
            elif res.get("conflicts"):
                self.lease_collisions_prevented += 1
                self.notification_tokens += _approx_tokens(str(res.get("briefing") or ""))
        return res

    def release_lease(self, agent_id: str, path: str, symbol: str, lease_token: str) -> dict[str, Any]:
        res = self._post(
            "/lease/release",
            {
                "agent_id": agent_id,
                "path": normalize_path(path),
                "symbol": normalize_symbol(symbol),
                "lease_token": lease_token,
            },
        )
        if res.get("released"):
            with self._lock:
                self.leases_released += 1
        return res

    def query_leases(self, path: str, symbol: str = "", *, exclude_agent_id: str = "") -> dict[str, Any]:
        return self._post(
            "/lease/query",
            {
                "path": normalize_path(path),
                "symbol": normalize_symbol(symbol),
                "exclude_agent_id": exclude_agent_id,
            },
        )

    def record_deadend(
        self,
        agent_id: str,
        path: str,
        symbol: str,
        test_output: str,
        *,
        command: str = "",
        rcu_generation: int = 0,
        abi_hash: str = "",
    ) -> dict[str, Any]:
        raw_digest, _fp, summary = extract_normalized_test_digest(
            command or "check", test_output or "", "failed"
        )
        res = self._post(
            "/deadend/record",
            {
                "agent_id": agent_id,
                "path": normalize_path(path),
                "symbol": normalize_symbol(symbol),
                "test_digest": raw_digest or summary or _short_hash(test_output or command),
                "rcu_generation": int(rcu_generation),
                "abi_hash": str(abi_hash or ""),
            },
        )
        if res.get("recorded") or res.get("record"):
            with self._lock:
                self.deadends_recorded += 1
        return res

    def query_deadends(
        self,
        path: str,
        symbol: str = "",
        *,
        exclude_agent_id: str = "",
        rcu_generation: int = 0,
        abi_hash: str = "",
    ) -> dict[str, Any]:
        res = self._post(
            "/deadend/query",
            {
                "path": normalize_path(path),
                "symbol": normalize_symbol(symbol),
                "exclude_agent_id": exclude_agent_id,
                "rcu_generation": int(rcu_generation),
                "abi_hash": str(abi_hash or ""),
            },
        )
        deadends = res.get("deadends") or []
        if deadends:
            with self._lock:
                self.deadends_avoided += 1
                self.notification_tokens += _approx_tokens(str(res.get("briefing") or ""))
        return res

    def invalidate_deadends(
        self,
        *,
        path: str = "",
        symbol: str = "",
        rcu_generation: int | None = None,
        abi_hash: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if path:
            body["path"] = normalize_path(path)
        if symbol:
            body["symbol"] = normalize_symbol(symbol)
        if rcu_generation is not None:
            body["rcu_generation"] = int(rcu_generation)
        if abi_hash:
            body["abi_hash"] = abi_hash
        if not self.admin_token:
            return {"ok": True, "invalidated": 0, "skipped": "no_admin_token"}
        res = self._post("/deadend/invalidate", body, admin=True)
        removed = int(res.get("invalidated") or 0)
        if removed > 0:
            with self._lock:
                self.deadends_invalidated += removed
        return res

    def publish_contract_diff(
        self,
        agent_id: str,
        diff: CrossStackContractDiff,
        *,
        rcu_generation: int = 0,
    ) -> dict[str, Any]:
        """Publish a verified cross-stack contract diff to Pillar 4 HTTP board (respecting Pillar 2 early-cutoff)."""
        if diff.early_cutoff:
            with self._lock:
                self.early_cutoffs += 1
            return {"published": False, "early_cutoff": True}

        body = {
            "agent_id": agent_id,
            "kind": "contract_update",
            "topic": f"contract:{diff.path}",
            "path": diff.path,
            "summary": "; ".join(diff.contract_claims[:4]) or f"{diff.language} ABI updated ({diff.path})",
            "symbols": list((*diff.changed_symbols, *diff.added_symbols, *diff.removed_symbols))[:16],
            "metadata": {
                "language": diff.language,
                "abi_hash": diff.abi_hash_after,
                "rcu_generation": int(rcu_generation),
                "route_changes": list(diff.route_changes),
                "field_deltas": list(diff.field_deltas),
                "contract_claims": list(diff.contract_claims),
            },
        }
        if not self.admin_token:
            return {"published": False, "early_cutoff": False, "skipped": "no_admin_token"}
        res = self._post("/write", body, admin=True)
        accepted = (
            isinstance(res, Mapping)
            and "error" not in res
            and int(res.get("status", 200)) < 400
        )
        if accepted:
            with self._lock:
                self.contracts_published += 1
        return {"published": accepted, "early_cutoff": False, "response": res}

    def check_decision(
        self,
        agent_id: str,
        path: str,
        *,
        summary: str,
        symbols: Sequence[str] = (),
        read_only_deps: Sequence[str] = (),
    ) -> dict[str, Any]:
        res = self._post(
            "/decision",
            {
                "agent_id": agent_id,
                "path": normalize_path(path),
                "summary": summary[:400],
                "symbols": list(symbols)[:16],
                "dependencies": [normalize_path(d) for d in read_only_deps if normalize_path(d)][:16],
            },
        )
        briefing = str(res.get("briefing") or res.get("message") or "")
        if briefing:
            bounded = self._record_briefing(briefing)
            if bounded != briefing:
                res = dict(res)
                res["briefing"] = bounded
        return res

    def snapshot_telemetry(self) -> dict[str, Any]:
        with self._lock:
            lat = list(self.http_latencies_ms)
            return {
                "http_calls": len(lat),
                "http_p50_ms": _percentile(lat, 50.0),
                "http_p95_ms": _percentile(lat, 95.0),
                "http_max_ms": round(max(lat), 4) if lat else 0.0,
                "degraded_policy_timeouts": self.degraded_policy_timeouts,
                "notification_tokens": self.notification_tokens,
                "leases_acquired": self.leases_acquired,
                "lease_collisions_prevented": self.lease_collisions_prevented,
                "leases_released": self.leases_released,
                "deadends_recorded": self.deadends_recorded,
                "deadends_avoided": self.deadends_avoided,
                "deadends_invalidated": self.deadends_invalidated,
                "contracts_published": self.contracts_published,
                "early_cutoffs": self.early_cutoffs,
            }


# ---------------------------------------------------------------------------
# Cross-Stack Autonomous Worker Execution (Claude Code OAuth or Pluggable)
# ---------------------------------------------------------------------------

BUILD_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "read_file",
        "description": "Read a UTF-8 file in the repository (in build-swarm mode, unowned peer dependencies automatically reflect verified Pillar 1 RCU updates).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Repo-relative POSIX file path."},
                "offset": {"type": "INTEGER", "description": "Optional 1-based starting line."},
                "limit": {"type": "INTEGER", "description": "Optional max lines (default 250)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "list_files",
        "description": "List files under a repo-relative directory.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "directory": {"type": "STRING", "description": "Directory relative to repo root (default '.')."},
                "pattern": {"type": "STRING", "description": "Optional glob pattern."},
            },
        },
    },
    {
        "name": "write_file",
        "description": "Write full UTF-8 contents to an owned file path in your worktree.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Repo-relative file path to write."},
                "content": {"type": "STRING", "description": "Complete file contents."},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace an exact substring in an owned file path in your worktree.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Repo-relative file path to edit."},
                "old_string": {"type": "STRING", "description": "Exact existing text to replace."},
                "new_string": {"type": "STRING", "description": "Replacement text."},
            },
            "required": ["path", "old_string", "new_string"],
        },
    },
    {
        "name": "run_check",
        "description": "Run a verification command (bun test, bunx tsc --noEmit, or pytest). Never use npm/npx.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "command": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "Command argv, e.g. ['bun', 'test'] or ['pytest', '-q'].",
                },
            },
            "required": ["command"],
        },
    },
]

_BUILD_SYSTEM_INSTRUCTION = (
    "You are an autonomous software engineer in a parallel multi-agent build swarm. "
    "Work strictly inside your private git worktree and ONLY edit your assigned owned files. "
    "All coordinator tools (`read_file`, `list_files`, `write_file`, `edit_file`, `run_check`) "
    "are invoked ONLY via the structured JSON `calls` array — direct/native tool calls are disabled. "
    "Never stop with a 'no such tool' refusal; emit every read, edit, and verification command inside `calls`. "
    "Use `read_file` to inspect shared contracts and dependencies before writing code. "
    "Use `write_file` or `edit_file` to implement your unit cleanly, then run `run_check` "
    "(using `bun test`, `bunx tsc --noEmit`, or `pytest` — NEVER `npm`/`npx`) to verify. "
    "If `read_file`, `write_file`, or `run_check` surfaces a peer contract update, lease conflict, "
    "or dead-end repulsion hint, adapt your owned files immediately so the composed build passes. "
    "Only return an empty `calls` array and a concise plain-text summary after editing your owned files "
    "and running verification checks."
)

_TOOL_REFUSAL_MARKERS: tuple[str, ...] = (
    "no such tool",
    "tool not available",
    "tool unavailable",
    "tools are disabled",
    "tools disabled",
    "cannot call tool",
    "couldn't save",
    "could not save",
    "couldn't write",
    "could not write",
    "unable to write",
    "unable to edit",
    "unable to run",
    "did not finish",
    "direct calls to",
)


def _looks_like_tool_refusal_prose(text: str) -> bool:
    """Return True when model prose indicates native-tool confusion under `--tools ""`."""
    low = (text or "").lower()
    if not low.strip():
        return False
    return any(marker in low for marker in _TOOL_REFUSAL_MARKERS)


_TSC_DIAG_RE = re.compile(r"^([^\s:(][^:(]*\.(?:ts|tsx|mts|cts|js|jsx|mjs|cjs))\(\d+,\d+\):\s*error\s+TS\d+:", re.MULTILINE)
_PYTEST_SUMMARY_RE = re.compile(r"^(?:FAILED|ERROR)\s+([^\s:]+\.py)(?:::|\s|$)", re.MULTILINE)
_PYTEST_COLLECT_ERR_RE = re.compile(r"^ERROR\s+collecting\s+([^\s:]+\.py)(?:\s|$)", re.MULTILINE)
_PYTEST_TB_LINE_RE = re.compile(r"^([^\s:]+\.py):(\d+):\s*(.*)$")
_PYTEST_FILE_LINE_RE = re.compile(r'File\s+"([^"]+\.py)",\s*line\s+\d+')
_PYTEST_OWNED_FATAL_EXCS: tuple[str, ...] = (
    "SyntaxError",
    "IndentationError",
    "TabError",
    "ImportError",
    "ModuleNotFoundError",
    "NameError",
    "UnboundLocalError",
    "TypeError",
    "AttributeError",
)


def _check_failure_only_in_unowned_files(
    command: Sequence[str],
    output: str,
    owned_files: set[str],
    *,
    output_truncated: bool = False,
) -> bool:
    """Return True when a repo-wide `tsc` or `pytest` check failed strictly in unowned files."""
    if output_truncated or not owned_files or not output:
        return False
    norm_owned = {normalize_path(p) for p in owned_files}

    def _is_owned(raw_path: str) -> bool:
        norm = normalize_path(raw_path)
        if norm in norm_owned:
            return True
        return any(norm.endswith("/" + ow) for ow in norm_owned)

    joined = " ".join(command).lower()
    if "tsc" in joined:
        diag_paths = [normalize_path(m.group(1)) for m in _TSC_DIAG_RE.finditer(output)]
        if not diag_paths:
            return False
        return all(not _is_owned(p) for p in diag_paths)

    if "pytest" in joined:
        failed_paths = [normalize_path(m.group(1)) for m in _PYTEST_SUMMARY_RE.finditer(output)]
        collect_paths = [normalize_path(m.group(1)) for m in _PYTEST_COLLECT_ERR_RE.finditer(output)]
        all_paths = failed_paths + collect_paths
        if not all_paths:
            # Support --tb=line output where summary lines may be absent
            for line in output.splitlines():
                m = _PYTEST_TB_LINE_RE.match(line.strip())
                if m and any(tok in m.group(3) for tok in ("Error", "Exception", "AssertionError")):
                    all_paths.append(normalize_path(m.group(1)))
        if not all_paths:
            return False
        if any(_is_owned(p) for p in all_paths):
            return False

        has_collect_err = bool(collect_paths)
        last_frame_path = ""
        for raw_line in output.splitlines():
            stripped = raw_line.strip()
            tb_m = _PYTEST_TB_LINE_RE.match(stripped)
            if tb_m:
                fp, rest = tb_m.group(1), tb_m.group(3)
                last_frame_path = fp
                if _is_owned(fp):
                    if has_collect_err or any(exc in rest for exc in _PYTEST_OWNED_FATAL_EXCS):
                        return False
                continue
            file_m = _PYTEST_FILE_LINE_RE.search(stripped)
            if file_m:
                fp = file_m.group(1)
                last_frame_path = fp
                if has_collect_err and _is_owned(fp):
                    return False
                continue
            if stripped.startswith("E ") or stripped.startswith("E\t"):
                if last_frame_path and _is_owned(last_frame_path):
                    if any(exc in stripped for exc in _PYTEST_OWNED_FATAL_EXCS):
                        return False
            elif stripped.startswith("___") or stripped.startswith("==="):
                last_frame_path = ""
        return True

    return False


def _discover_python_imports(src: str, fpath: str, repo_files: set[str]) -> list[str]:
    """Resolve Python ``import`` / ``from ... import`` statements against ``repo_files``."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    found: list[str] = []
    cur_parts = list(PurePosixPath(normalize_path(fpath)).parent.parts)
    if cur_parts == ["."]:
        cur_parts = []

    def _try_candidates(mod_parts: list[str], extra_names: Sequence[str] = ()) -> None:
        if not mod_parts and not extra_names:
            return
        candidates: list[str] = []
        if mod_parts:
            base = "/".join(mod_parts)
            candidates.append(f"{base}.py")
            candidates.append(f"{base}/__init__.py")
            if cur_parts:
                rel_base = "/".join([*cur_parts, *mod_parts])
                candidates.append(f"{rel_base}.py")
                candidates.append(f"{rel_base}/__init__.py")
        for extra in extra_names:
            if not extra or extra == "*":
                continue
            sub_parts = [*mod_parts, extra]
            sub_base = "/".join(sub_parts)
            candidates.append(f"{sub_base}.py")
            candidates.append(f"{sub_base}/__init__.py")
            if cur_parts:
                rel_sub = "/".join([*cur_parts, *sub_parts])
                candidates.append(f"{rel_sub}.py")
                candidates.append(f"{rel_sub}/__init__.py")
        for cand in candidates:
            norm_c = normalize_path(cand)
            if norm_c in repo_files and norm_c not in found:
                found.append(norm_c)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = [p for p in alias.name.split(".") if p]
                _try_candidates(parts)
        elif isinstance(node, ast.ImportFrom):
            mod_parts = [p for p in (node.module or "").split(".") if p]
            imported_names = [a.name for a in node.names if a.name and a.name != "*"]
            if node.level > 0:
                up = node.level - 1
                if up <= len(cur_parts):
                    anchor = cur_parts[: len(cur_parts) - up] if up > 0 else list(cur_parts)
                    _try_candidates([*anchor, *mod_parts], imported_names)
            else:
                _try_candidates(mod_parts, imported_names)
    return found


def _extract_py_class_valid_kwargs(source: str) -> dict[str, tuple[str, ...] | None]:
    """Return mapping ``ClassName -> tuple(valid_kwarg_names)`` (or ``None`` if ``**kwargs`` accepted)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    out: dict[str, tuple[str, ...] | None] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        init_fn: ast.FunctionDef | ast.AsyncFunctionDef | None = None
        ann_fields: list[str] = []
        for stmt in node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__init__":
                init_fn = stmt
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                fname = stmt.target.id
                if not fname.startswith("_") and fname not in ann_fields:
                    ann_fields.append(fname)
        if init_fn is not None:
            if init_fn.args.kwarg is not None:
                out[node.name] = None
                continue
            params = [
                a.arg
                for a in (*init_fn.args.posonlyargs, *init_fn.args.args, *init_fn.args.kwonlyargs)
                if a.arg not in ("self", "cls")
            ]
            out[node.name] = tuple(dict.fromkeys(params))
        elif ann_fields:
            out[node.name] = tuple(ann_fields)
    return out


def _extract_py_class_valid_attrs(source: str) -> dict[str, tuple[tuple[str, ...], frozenset[str]] | None]:
    """Return mapping ``ClassName -> (valid_fields, valid_attrs)`` (or ``None`` if dynamic attrs)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    _STD_BASES = {"object", "Protocol", "NamedTuple", "TypedDict", "BaseModel", "ABC"}
    out: dict[str, tuple[tuple[str, ...], frozenset[str]] | None] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        base_names: list[str] = []
        for b in node.bases:
            if isinstance(b, ast.Name):
                base_names.append(b.id)
            elif isinstance(b, ast.Attribute):
                base_names.append(b.attr)
            else:
                base_names.append("<complex>")
        if any(bn not in _STD_BASES for bn in base_names):
            # Inheriting from a non-trivial base class may add attributes defined elsewhere.
            out[node.name] = None
            continue
        fields: list[str] = []
        attrs: set[str] = set()
        dynamic = False
        for stmt in node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if stmt.name in ("__getattr__", "__getattribute__"):
                    dynamic = True
                    break
                attrs.add(stmt.name)
                if stmt.name == "__init__":
                    if stmt.args.kwarg is not None:
                        dynamic = True
                        break
                    for a in (*stmt.args.posonlyargs, *stmt.args.args, *stmt.args.kwonlyargs):
                        if a.arg not in ("self", "cls"):
                            attrs.add(a.arg)
                    for sub in ast.walk(stmt):
                        if isinstance(sub, ast.Assign):
                            for tgt in sub.targets:
                                if (
                                    isinstance(tgt, ast.Attribute)
                                    and isinstance(tgt.value, ast.Name)
                                    and tgt.value.id == "self"
                                ):
                                    attrs.add(tgt.attr)
                                    if not tgt.attr.startswith("_") and tgt.attr not in fields:
                                        fields.append(tgt.attr)
                        elif isinstance(sub, ast.AnnAssign):
                            tgt = sub.target
                            if (
                                isinstance(tgt, ast.Attribute)
                                and isinstance(tgt.value, ast.Name)
                                and tgt.value.id == "self"
                            ):
                                attrs.add(tgt.attr)
                                if not tgt.attr.startswith("_") and tgt.attr not in fields:
                                    fields.append(tgt.attr)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                fname = stmt.target.id
                attrs.add(fname)
                if not fname.startswith("_") and fname not in fields:
                    fields.append(fname)
            elif isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        attrs.add(tgt.id)
        if dynamic:
            out[node.name] = None
        elif fields:
            out[node.name] = (tuple(fields), frozenset(attrs))
    return out


def _annotation_class_name(ann: ast.expr | None, known_classes: Mapping[str, Any]) -> str | None:
    if ann is None:
        return None
    if isinstance(ann, ast.Name):
        return ann.id if ann.id in known_classes else None
    if isinstance(ann, ast.Attribute):
        return ann.attr if ann.attr in known_classes else None
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        tok = ann.value.strip().split(".")[-1]
        return tok if tok in known_classes else None
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return _annotation_class_name(ann.left, known_classes) or _annotation_class_name(ann.right, known_classes)
    if isinstance(ann, ast.Subscript):
        base = ann.value
        base_name = base.id if isinstance(base, ast.Name) else (base.attr if isinstance(base, ast.Attribute) else "")
        if base_name in ("Optional", "Union", "Annotated"):
            sl = ann.slice
            elts = list(sl.elts) if isinstance(sl, ast.Tuple) else [sl]
            for el in elts:
                hit = _annotation_class_name(el, known_classes)
                if hit:
                    return hit
    return None


def check_python_contract_kwargs(
    source: str,
    dep_sources: Mapping[str, str],
    *,
    extractor: CrossStackContractExtractor | None = None,
) -> list[dict[str, Any]]:
    """Fast (<2ms) AST check comparing Python constructor kwargs and typed attribute reads against overlaid dependency fields."""
    if not source or not dep_sources:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    ext = extractor or CrossStackContractExtractor()
    # Map ClassName -> (dep_path, valid_fields_tuple)
    dep_classes: dict[str, tuple[str, tuple[str, ...]]] = {}
    # Map ClassName -> (dep_path, valid_fields_tuple, valid_attrs_frozenset)
    dep_attr_classes: dict[str, tuple[str, tuple[str, ...], frozenset[str]]] = {}
    for dep_path, dep_src in dep_sources.items():
        norm_dep = normalize_path(dep_path)
        if not dep_src or PurePosixPath(norm_dep).suffix.lower() not in PY_EXTENSIONS:
            continue
        ast_classes = _extract_py_class_valid_kwargs(dep_src)
        for cls_name, valid in ast_classes.items():
            if valid is None:
                # Explicit **kwargs accepts arbitrary keywords -> do not flag
                dep_classes.pop(cls_name, None)
            elif valid:
                dep_classes[cls_name] = (norm_dep, valid)
        if not ast_classes:
            for cls_name, fields in ext._extract_py_fields(dep_src).items():
                if fields and cls_name not in dep_classes:
                    dep_classes[cls_name] = (norm_dep, fields)
        for cls_name, attr_info in _extract_py_class_valid_attrs(dep_src).items():
            if attr_info is None:
                dep_attr_classes.pop(cls_name, None)
            else:
                v_fields, v_attrs = attr_info
                dep_attr_classes[cls_name] = (norm_dep, v_fields, v_attrs)

    if not dep_classes and not dep_attr_classes:
        return []

    mismatches: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.keywords:
            continue
        callee = ""
        if isinstance(node.func, ast.Name):
            callee = node.func.id
        elif isinstance(node.func, ast.Attribute):
            callee = node.func.attr
        if not callee or callee not in dep_classes:
            continue
        dep_path, valid_fields = dep_classes[callee]
        valid_set = set(valid_fields)
        stale = sorted({kw.arg for kw in node.keywords if kw.arg is not None and kw.arg not in valid_set})
        if not stale:
            continue
        lineno = int(getattr(node, "lineno", 0) or 0)
        mismatches.append(
            {
                "kind": "CONTRACT_FIELD_MISMATCH",
                "symbol": callee,
                "dep_path": dep_path,
                "line": lineno,
                "stale_kwargs": stale,
                "valid_fields": list(valid_fields),
                "message": (
                    f"CONTRACT_FIELD_MISMATCH: `{callee}(...)` at line {lineno} passes unknown kwargs "
                    f"{stale} not in `{dep_path}` (valid fields: {list(valid_fields)})"
                ),
            }
        )

    if dep_attr_classes:
        def _scan_scope(scope_node: ast.AST, initial_types: dict[str, str]) -> None:
            var_types = dict(initial_types)
            body = getattr(scope_node, "body", ()) or ()
            # Collect type bindings within this scope (non-nested).
            for stmt in body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                for sub in ast.walk(stmt):
                    if isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
                        cname = _annotation_class_name(sub.annotation, dep_attr_classes)
                        if cname:
                            var_types[sub.target.id] = cname
                        elif isinstance(sub.value, ast.Call):
                            c = sub.value.func.id if isinstance(sub.value.func, ast.Name) else (
                                sub.value.func.attr if isinstance(sub.value.func, ast.Attribute) else ""
                            )
                            if c in dep_attr_classes:
                                var_types[sub.target.id] = c
                    elif isinstance(sub, ast.Assign) and isinstance(sub.value, ast.Call):
                        c = sub.value.func.id if isinstance(sub.value.func, ast.Name) else (
                            sub.value.func.attr if isinstance(sub.value.func, ast.Attribute) else ""
                        )
                        if c in dep_attr_classes:
                            for tgt in sub.targets:
                                if isinstance(tgt, ast.Name):
                                    var_types[tgt.id] = c
            seen_attr_errs: set[tuple[int, str, str]] = set()

            def _hasattr_guards(test_node: ast.AST) -> frozenset[tuple[str, str]]:
                guards: set[tuple[str, str]] = set()
                if (
                    isinstance(test_node, ast.Call)
                    and isinstance(test_node.func, ast.Name)
                    and test_node.func.id == "hasattr"
                    and len(test_node.args) == 2
                    and isinstance(test_node.args[0], ast.Name)
                    and isinstance(test_node.args[1], ast.Constant)
                    and isinstance(test_node.args[1].value, str)
                ):
                    guards.add((test_node.args[0].id, test_node.args[1].value))
                elif isinstance(test_node, ast.BoolOp) and isinstance(test_node.op, ast.And):
                    for val in test_node.values:
                        guards.update(_hasattr_guards(val))
                return frozenset(guards)

            def _walk_checked(node: ast.AST, guarded: frozenset[tuple[str, str]]) -> None:
                if isinstance(node, ast.If):
                    _walk_checked(node.test, guarded)
                    body_guarded = guarded | _hasattr_guards(node.test)
                    for s in node.body:
                        _walk_checked(s, body_guarded)
                    for s in node.orelse:
                        _walk_checked(s, guarded)
                    return
                if isinstance(node, ast.IfExp):
                    _walk_checked(node.test, guarded)
                    _walk_checked(node.body, guarded | _hasattr_guards(node.test))
                    _walk_checked(node.orelse, guarded)
                    return
                if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
                    cur_guarded = guarded
                    for val in node.values:
                        _walk_checked(val, cur_guarded)
                        cur_guarded = cur_guarded | _hasattr_guards(val)
                    return
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    if (node.value.id, node.attr) not in guarded:
                        cname = var_types.get(node.value.id)
                        if cname and not node.attr.startswith("__"):
                            dep_path, valid_fields, valid_attrs = dep_attr_classes[cname]
                            if node.attr not in valid_attrs:
                                lineno = int(getattr(node, "lineno", 0) or 0)
                                key = (lineno, cname, node.attr)
                                if key not in seen_attr_errs:
                                    seen_attr_errs.add(key)
                                    mismatches.append(
                                        {
                                            "kind": "CONTRACT_FIELD_MISMATCH",
                                            "symbol": cname,
                                            "dep_path": dep_path,
                                            "line": lineno,
                                            "stale_attrs": [node.attr],
                                            "valid_fields": list(valid_fields),
                                            "message": (
                                                f"CONTRACT_FIELD_MISMATCH: `{node.value.id}.{node.attr}` ({cname}) at line {lineno} "
                                                f"accesses unknown attribute not in `{dep_path}` (valid fields: {list(valid_fields)})"
                                            ),
                                        }
                                    )
                    _walk_checked(node.value, guarded)
                    return
                for child in ast.iter_child_nodes(node):
                    _walk_checked(child, guarded)

            for stmt in body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fn_types: dict[str, str] = {}
                    for a in (*stmt.args.posonlyargs, *stmt.args.args, *stmt.args.kwonlyargs):
                        cname = _annotation_class_name(a.annotation, dep_attr_classes)
                        if cname:
                            fn_types[a.arg] = cname
                    _scan_scope(stmt, fn_types)
                    continue
                if isinstance(stmt, ast.ClassDef):
                    for cstmt in stmt.body:
                        if isinstance(cstmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            fn_types = {}
                            for a in (*cstmt.args.posonlyargs, *cstmt.args.args, *cstmt.args.kwonlyargs):
                                cname = _annotation_class_name(a.annotation, dep_attr_classes)
                                if cname:
                                    fn_types[a.arg] = cname
                            _scan_scope(cstmt, fn_types)
                    continue
                if not var_types:
                    continue
                _walk_checked(stmt, frozenset())

        _scan_scope(tree, {})

    return mismatches


def _later_wave_python_test_files(unit: BuildWorkerUnit, plan: BuildPlan) -> tuple[str, ...]:
    """Return Python test files owned by strictly later waves than ``unit.wave``."""
    if not plan.units:
        return ()
    max_wave = max((u.wave for u in plan.units), default=unit.wave)
    if unit.wave >= max_wave:
        return ()
    later_tests: set[str] = set()
    for other in plan.units:
        if other.wave <= unit.wave:
            continue
        for raw_p in other.owned_files:
            norm = normalize_path(raw_p)
            pp = PurePosixPath(norm)
            if pp.suffix.lower() not in PY_EXTENSIONS:
                continue
            name = pp.name
            if (
                name.startswith("test_")
                or name.endswith("_test.py")
                or "tests" in pp.parts
                or "test" in pp.parts
                or other.layer in ("tests", "integration")
            ):
                later_tests.add(norm)
    return tuple(sorted(later_tests))


def _is_pytest_command(cmd: Sequence[str]) -> bool:
    if not cmd:
        return False
    exe = Path(cmd[0]).name.lower()
    if exe == "pytest":
        return True
    if exe in ("python", "python3") and len(cmd) >= 3 and cmd[1] == "-m" and cmd[2] == "pytest":
        return True
    return False


def _apply_wave_scoped_pytest_ignores(
    cmd: Sequence[str],
    later_wave_tests: Sequence[str],
) -> tuple[str, ...]:
    """Append ``--ignore=<path>`` for later-wave Python test files on intermediate-wave pytest commands."""
    out = list(cmd)
    if not later_wave_tests or not _is_pytest_command(out):
        return tuple(out)
    existing_norm = {normalize_path(tok) for tok in out}
    for tpath in later_wave_tests:
        if tpath in existing_norm:
            continue
        flag = f"--ignore={tpath}"
        if flag not in out:
            out.append(flag)
    return tuple(out)


def _derive_effective_check_commands(
    unit: BuildWorkerUnit,
    plan: BuildPlan,
) -> tuple[tuple[str, ...], ...]:
    """Derive mandatory language-scoped, wave-aware check commands."""
    later_tests = _later_wave_python_test_files(unit, plan)
    if unit.check_commands:
        return tuple(_apply_wave_scoped_pytest_ignores(cmd, later_tests) for cmd in unit.check_commands)
    if not plan.integration_commands:
        return ()
    exts = {PurePosixPath(p).suffix.lower() for p in unit.owned_files}
    wants_py = bool(exts & PY_EXTENSIONS)
    wants_ts = bool(exts & TS_EXTENSIONS)
    selected: list[tuple[str, ...]] = []
    for cmd in plan.integration_commands:
        if not cmd:
            continue
        exe = Path(cmd[0]).name.lower()
        is_py_cmd = exe in ("pytest", "python", "python3")
        is_ts_cmd = exe in ("bun", "bunx")
        if (wants_py and is_py_cmd) or (wants_ts and is_ts_cmd):
            selected.append(_apply_wave_scoped_pytest_ignores(cmd, later_tests))
    return tuple(selected)


def _build_structured_action_reprompt(
    final_text: str,
    *,
    owned_files: Sequence[str],
    edited_paths: set[str],
    check_commands: Sequence[Sequence[str]],
    last_check_passed: bool | None,
    truncated_max_tokens: bool = False,
    last_check_owned_clean: bool | None = None,
    dirty_since_last_check: bool = False,
    contract_field_mismatches: Sequence[Mapping[str, Any]] = (),
) -> str | None:
    """Return a concise JSON-action reprompt if a worker exited early with prose instead of `calls`."""
    owned_list = ", ".join(owned_files)
    if truncated_max_tokens:
        return (
            "Your previous response hit the output token limit before emitting valid JSON `calls`. "
            f"Emit a concise JSON object with `calls` (using `edit_file` or `write_file` on {owned_list or 'your owned files'}) "
            "and an empty `message`."
        )
    if _looks_like_tool_refusal_prose(final_text):
        return (
            "Direct/native tools are intentionally disabled (`--tools \"\"`). "
            "Do NOT attempt native tool invocations. Instead, return a JSON object whose `calls` array contains "
            "coordinator tool requests (`read_file`, `write_file`, `edit_file`, `run_check`), e.g. "
            '{"calls": [{"name": "write_file", "arguments": {"path": "<owned_file>", "content": "..."}}], "message": ""}. '
            f"Proceed now on your owned files ({owned_list or 'assigned files'})."
        )
    if owned_files and not edited_paths:
        return (
            f"You have not edited any of your assigned owned files yet ({owned_list}). "
            "Emit `write_file` or `edit_file` inside the structured JSON `calls` array now "
            "(do not use native tools), then verify with `run_check`."
        )
    if contract_field_mismatches:
        msgs = "; ".join(str(m.get("message") or m) for m in contract_field_mismatches[:4])
        return (
            f"Pre-commit contract field check failed: {msgs}. "
            "Update your owned file to match the current dependency fields via `write_file`/`edit_file` "
            "and re-verify with `run_check` before finishing."
        )
    if edited_paths and check_commands and (last_check_passed is None or dirty_since_last_check):
        cmds = ", ".join(" ".join(c) for c in check_commands)
        return (
            f"You edited {', '.join(sorted(edited_paths))} but have not run verification on your latest edits yet ({cmds}). "
            "Emit a `run_check` entry inside the structured JSON `calls` array now before finishing."
        )
    if edited_paths and check_commands and last_check_passed is False and not last_check_owned_clean:
        cmds = ", ".join(" ".join(c) for c in check_commands)
        return (
            f"Your last verification check failed on {', '.join(sorted(edited_paths))}. "
            f"Fix the failing code and re-run `run_check` ({cmds}) until it passes before finishing."
        )
    return None


def _render_build_worker_prompt(unit: BuildWorkerUnit, plan: BuildPlan, *, arm: str) -> str:
    lines = [
        f"Build Plan: {plan.title}",
        f"Worker Unit: {unit.unit_id} — {unit.title} (layer={unit.layer}, role={unit.role})",
        f"Owned files (ONLY edit these): {', '.join(unit.owned_files) or '(none)'}",
    ]
    if unit.read_only_deps:
        lines.append(f"Read-only dependencies (do NOT edit): {', '.join(unit.read_only_deps)}")
    effective_check_commands = _derive_effective_check_commands(unit, plan)
    if effective_check_commands:
        cmds = "; ".join(" ".join(c) for c in effective_check_commands)
        lines.append(f"Verification commands: {cmds}")
    lines.append("")
    lines.append("Instructions:")
    lines.append(unit.instructions)
    if arm == "build-swarm":
        lines.append("")
        lines.append(
            "Shared-State Mode (Pillars 1-4 active): reading unowned dependencies via `read_file` "
            "and running `run_check` automatically overlays verified peer contract updates (read-only) "
            "from the Pillar 1 RCU store without mutating your worktree."
        )
    return "\n".join(lines)


def _run_shell_check(
    cmd: Sequence[str],
    *,
    cwd: Path,
    python_bin: str | None = None,
    extra_env: Mapping[str, str] | None = None,
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    validated = list(_validate_command_toolchain(cmd))
    if validated[0] == "pytest" and python_bin:
        validated = [python_bin, "-m", "pytest", *validated[1:]]
    elif validated[0] in ("python", "python3") and python_bin:
        validated = [python_bin, *validated[1:]]

    # Never leave .pytest_cache inside the git worktree (breaks .gitignore-free merges).
    is_pytest_inv = _is_pytest_command(validated)
    if is_pytest_inv and not any("cache_dir=" in tok for tok in validated):
        cache_dir = Path(tempfile.gettempdir()) / f"swarm-pytest-cache-{os.getpid()}-{threading.get_ident()}"
        insert_at = 3 if (len(validated) >= 3 and validated[1] == "-m" and validated[2] == "pytest") else 1
        validated = [*validated[:insert_at], "-o", f"cache_dir={cache_dir}", *validated[insert_at:]]

    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra_env:
        env.update(extra_env)
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    for secret_key in _SENSITIVE_SUBPROCESS_ENV_KEYS:
        env.pop(secret_key, None)
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            validated,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        stripped = out.strip()
        return {
            "command": validated,
            "returncode": int(proc.returncode),
            "passed": proc.returncode == 0,
            "output": stripped[:6000],
            "output_truncated": len(stripped) > 6000,
            "elapsed_s": round(time.monotonic() - t0, 3),
        }
    except subprocess.TimeoutExpired:
        return {
            "command": validated,
            "returncode": 124,
            "passed": False,
            "output": f"Timed out after {timeout_s}s",
            "elapsed_s": round(time.monotonic() - t0, 3),
        }
    except OSError as exc:
        return {
            "command": validated,
            "returncode": 127,
            "passed": False,
            "output": f"Failed to execute {validated[0]}: {exc}",
            "elapsed_s": round(time.monotonic() - t0, 3),
        }


def run_build_worker(
    worktree: Path | str,
    unit: BuildWorkerUnit,
    plan: BuildPlan,
    *,
    arm: str = "build-swarm",
    agent_id: str,
    request_transport: Callable[..., dict[str, Any]],
    model: str = "claude-code/sonnet",
    rcu_store: RCUOverlayStore | None = None,
    remote_rcu: RemoteRCUOverlayClient | None = None,
    witness_store: WitnessABIStore | None = None,
    affordance: BuildAffordanceClient | None = None,
    extractor: CrossStackContractExtractor | None = None,
    python_bin: str | None = None,
    base_sha: str | None = None,
    max_turns: int = 12,
    max_action_retries: int = 2,
    request_timeout_s: float = 120.0,
) -> dict[str, Any]:
    """Execute one autonomous build worker in its isolated git worktree."""
    root = Path(worktree).resolve()
    use_pillars = arm == "build-swarm"
    ext = extractor or CrossStackContractExtractor()
    owned_set = set(unit.owned_files)

    def _current_rcu_gen() -> int:
        if rcu_store is None:
            return 0
        if remote_rcu is not None:
            return int(rcu_store.remote_generation())
        pinned = rcu_store.pin_generation()
        return int(pinned.generation) if pinned is not None else 0

    def _sync_remote_cache() -> None:
        if use_pillars and remote_rcu is not None and rcu_store is not None:
            remote_rcu.sync_to_local(rcu_store)
    active_leases: dict[tuple[str, str], str] = {}
    edited_paths: set[str] = set()
    read_versions: dict[str, int] = {}
    rcu_read_hits = 0
    rcu_check_overlays = 0
    rcu_publishes = 0
    witness_deliveries = 0
    worker_tokens = 0
    turns = 0
    structured_action_retries = 0
    final_text = ""
    effective_check_commands = _derive_effective_check_commands(unit, plan)
    later_wave_py_tests = _later_wave_python_test_files(unit, plan)
    last_check_passed: bool | None = None
    last_check_owned_clean: bool | None = None
    dirty_since_last_publish = False
    dirty_since_last_check = False
    pending_contract_mismatches_by_file: dict[str, list[dict[str, Any]]] = {}

    # Pre-acquire Pillar 3 (file, symbol) leases declared by the plan decomposer.
    if use_pillars and affordance is not None:
        _sync_remote_cache()
        cur_gen = _current_rcu_gen()
        for ld in unit.lease_declarations:
            res = affordance.acquire_lease(
                agent_id,
                ld.path,
                ld.symbol,
                ttl_s=ld.ttl_s,
                rcu_generation=cur_gen,
            )
            lease_obj = res.get("lease") if isinstance(res, Mapping) else None
            if res.get("acquired") and isinstance(lease_obj, Mapping) and lease_obj.get("lease_token"):
                active_leases[(ld.path, ld.symbol)] = str(lease_obj["lease_token"])

    prompt = _render_build_worker_prompt(unit, plan, arm=arm)
    contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": prompt}]}]

    try:
        for turn in range(1, max_turns + 1):
            turns = turn
            payload = {
                "systemInstruction": {"parts": [{"text": _BUILD_SYSTEM_INSTRUCTION}]},
                "contents": contents,
                "tools": [{"functionDeclarations": BUILD_TOOL_DECLARATIONS}],
                "generationConfig": {"maxOutputTokens": 4096},
            }
            response = request_transport(
                "",
                {},
                json.dumps(payload).encode("utf-8"),
                request_timeout_s,
            )
            usage = response.get("usage") or response.get("usageMetadata") or {}
            if isinstance(usage, Mapping):
                if any(k in usage for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")):
                    worker_tokens += (
                        int(usage.get("input_tokens") or 0)
                        + int(usage.get("cache_creation_input_tokens") or 0)
                        + int(usage.get("cache_read_input_tokens") or 0)
                        + int(usage.get("output_tokens") or 0)
                    )
                else:
                    worker_tokens += int(usage.get("promptTokenCount") or 0) + int(usage.get("candidatesTokenCount") or 0)

            candidates = response.get("candidates") or []
            if not candidates:
                break
            first_cand = candidates[0] if isinstance(candidates[0], Mapping) else {}
            finish_reason = str(first_cand.get("finishReason") or "")
            model_content = first_cand.get("content") or {}
            parts = list(model_content.get("parts") or ())
            if parts:
                contents.append({"role": "model", "parts": parts})

            fn_calls = [p["functionCall"] for p in parts if isinstance(p, Mapping) and "functionCall" in p]
            if not fn_calls:
                final_text = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, Mapping) and "text" in p).strip()
                if structured_action_retries < max_action_retries and turn < max_turns:
                    pending_all = [m for ms in pending_contract_mismatches_by_file.values() for m in ms]
                    reprompt = _build_structured_action_reprompt(
                        final_text,
                        owned_files=unit.owned_files,
                        edited_paths=edited_paths,
                        check_commands=effective_check_commands,
                        last_check_passed=last_check_passed,
                        truncated_max_tokens=(finish_reason == "MAX_TOKENS"),
                        last_check_owned_clean=last_check_owned_clean,
                        dirty_since_last_check=dirty_since_last_check,
                        contract_field_mismatches=pending_all,
                    )
                    if reprompt:
                        structured_action_retries += 1
                        contents.append({"role": "user", "parts": [{"text": reprompt}]})
                        continue
                break

            tool_response_parts: list[dict[str, Any]] = []
            for call in fn_calls:
                name = str(call.get("name") or "")
                args = call.get("args") if isinstance(call.get("args"), Mapping) else {}
                out: dict[str, Any]

                if name == "read_file":
                    try:
                        local_target, rel = _resolve_worktree_path(root, str(args.get("path") or ""))
                    except ValueError as exc:
                        out = {"error": str(exc)}
                    else:
                        unedited_barrels = tuple(
                            p for p in unit.owned_files if _is_shared_barrel_path(p) and p not in edited_paths
                        )
                        eff_read_deps = (*unit.read_only_deps, *unedited_barrels)
                        eff_extra_owned = {p for p in owned_set if p not in unedited_barrels}
                        if use_pillars and (rel not in eff_extra_owned):
                            _sync_remote_cache()
                        resolved, gen, is_rcu = (
                            read_file_with_cross_stack_rcu(
                                root,
                                rel,
                                rcu_store=rcu_store,
                                agent_id=agent_id,
                                read_only_deps=eff_read_deps,
                                extra_owned=eff_extra_owned,
                                base_sha=base_sha,
                            )
                            if use_pillars
                            else (local_target, 0, False)
                        )
                        if is_rcu:
                            rcu_read_hits += 1
                            read_versions[rel] = gen
                        if not resolved.is_file():
                            out = {"error": f"File not found: {rel}"}
                        else:
                            full_text = resolved.read_text(encoding="utf-8", errors="replace")
                            lines = full_text.splitlines()
                            offset = max(1, int(args.get("offset") or 1))
                            limit = max(1, min(400, int(args.get("limit") or 250)))
                            window = lines[offset - 1 : offset - 1 + limit]
                            out = {
                                "path": rel,
                                "rcu_overlay": is_rcu,
                                "rcu_generation": gen,
                                "total_lines": len(lines),
                                "content": "\n".join(window),
                            }
                            if use_pillars and is_rcu:
                                try:
                                    base_proc = _run_git(root, "show", f"{base_sha or 'HEAD'}:{rel}")
                                    if base_proc.returncode == 0:
                                        base_text = base_proc.stdout
                                    elif local_target.is_file():
                                        base_text = local_target.read_text(encoding="utf-8", errors="replace")
                                    else:
                                        base_text = ""
                                    rcu_diff = ext.diff_contract(rel, base_text, full_text)
                                    if rcu_diff.field_deltas:
                                        out["field_deltas"] = list(rcu_diff.field_deltas[:16])
                                    if rcu_diff.route_changes:
                                        out["route_changes"] = list(rcu_diff.route_changes[:8])
                                except Exception:
                                    pass
                            if use_pillars and witness_store is not None and is_rcu:
                                try:
                                    w_entries = witness_store.query_for_caller(
                                        agent_id, [rel], check_read_set=True
                                    )
                                    if w_entries:
                                        briefing = format_witness_briefing(w_entries)
                                        if briefing:
                                            out["witness_briefing"] = briefing
                                            witness_deliveries += 1
                                        for we in w_entries:
                                            witness_store.record_worker_read(
                                                agent_id,
                                                we.path,
                                                file_abi_hash=we.file_abi_hash,
                                                effective_epoch=we.effective_epoch,
                                            )
                                except Exception:
                                    pass

                elif name == "list_files":
                    raw_sub = str(args.get("directory") or ".").strip()
                    pattern = str(args.get("pattern") or "")
                    if raw_sub in ("", "."):
                        base_dir = root
                    else:
                        try:
                            base_dir, _ = _resolve_worktree_path(root, raw_sub)
                        except ValueError as exc:
                            out = {"error": str(exc)}
                            tool_response_parts.append({"functionResponse": {"name": name, "response": out}})
                            continue
                    found: list[str] = []
                    if base_dir.is_dir():
                        for dp, dns, fns in os.walk(base_dir):
                            dns[:] = sorted(d for d in dns if d not in _EXCLUDED_WALK_DIRS)
                            for fn in sorted(fns):
                                rel_f = normalize_path(os.path.relpath(Path(dp) / fn, root))
                                if pattern and not fnmatch.fnmatch(rel_f, pattern) and not fnmatch.fnmatch(fn, pattern):
                                    continue
                                found.append(rel_f)
                                if len(found) >= 200:
                                    break
                            if len(found) >= 200:
                                break
                    out = {"files": found}

                elif name in ("write_file", "edit_file"):
                    try:
                        target, rel = _resolve_worktree_path(root, str(args.get("path") or ""))
                    except ValueError as exc:
                        out = {"error": str(exc)}
                        tool_response_parts.append({"functionResponse": {"name": name, "response": out}})
                        continue
                    if not owned_set or rel not in owned_set:
                        out = {
                            "error": f"Refusing write to unowned file '{rel}'. Only edit owned files: {sorted(owned_set)}"
                        }
                    else:
                        before_text = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
                        if name == "write_file":
                            after_text = str(args.get("content") or "")
                        else:
                            old_s = str(args.get("old_string") or "")
                            new_s = str(args.get("new_string") or "")
                            rcu_peer_lines: list[str] = []
                            if (
                                old_s
                                and use_pillars
                                and rcu_store is not None
                                and _is_shared_barrel_path(rel)
                                and rel not in edited_paths
                            ):
                                rcu_resolved, _, rcu_hit = read_file_with_cross_stack_rcu(
                                    root,
                                    rel,
                                    rcu_store=rcu_store,
                                    agent_id=agent_id,
                                    read_only_deps=(*unit.read_only_deps, rel),
                                    extra_owned={p for p in owned_set if p != rel},
                                    base_sha=base_sha,
                                )
                                if rcu_hit and rcu_resolved.is_file():
                                    rcu_text = rcu_resolved.read_text(encoding="utf-8", errors="replace")
                                    if old_s in rcu_text:
                                        local_lines = set(before_text.splitlines())
                                        rcu_peer_lines = [
                                            ln for ln in rcu_text.splitlines() if ln.strip() and ln not in local_lines
                                        ]
                                        before_text = rcu_text
                            if not old_s or old_s not in before_text:
                                out = {"error": f"old_string not found in {rel}"}
                                tool_response_parts.append({"functionResponse": {"name": name, "response": out}})
                                continue
                            after_text = before_text.replace(old_s, new_s, 1)
                            if rcu_peer_lines:
                                after_lines = set(after_text.splitlines())
                                dropped_peer = [ln for ln in rcu_peer_lines if ln not in after_lines]
                                if dropped_peer:
                                    out = {
                                        "error": (
                                            f"Shared barrel {rel} edits must be additive; "
                                            f"do not modify or remove peer exports: {dropped_peer[0]}"
                                        )
                                    }
                                    tool_response_parts.append({"functionResponse": {"name": name, "response": out}})
                                    continue

                        # Pillar 2 early-cutoff ABI + Pillar 3 lease & dead-end check + Pillar 4 /decision
                        diff = ext.diff_contract(rel, before_text, after_text)
                        primary_sym = (
                            diff.changed_symbols[0]
                            if diff.changed_symbols
                            else (diff.added_symbols[0] if diff.added_symbols else "")
                        )
                        advisories: list[str] = []
                        blocked = False

                        if use_pillars and affordance is not None:
                            cur_gen = _current_rcu_gen()
                            lease_key = (rel, normalize_symbol(primary_sym))
                            skip_barrel_wildcard = _is_shared_barrel_path(rel) and not lease_key[1]
                            if not skip_barrel_wildcard and lease_key not in active_leases:
                                lease_res = affordance.acquire_lease(
                                    agent_id,
                                    rel,
                                    primary_sym,
                                    rcu_generation=cur_gen,
                                    abi_hash=diff.abi_hash_after,
                                )
                                if lease_res.get("acquired"):
                                    lobj = lease_res.get("lease") or {}
                                    if lobj.get("lease_token"):
                                        active_leases[lease_key] = str(lobj["lease_token"])
                                elif lease_res.get("conflicts"):
                                    blocked = True
                                    advisories.append(
                                        f"LEASE_CONFLICT on ({rel}, {primary_sym or '*'}): "
                                        f"{lease_res.get('briefing') or lease_res.get('conflicts')}"
                                    )

                            if not blocked:
                                de_res = affordance.query_deadends(
                                    rel,
                                    primary_sym,
                                    exclude_agent_id=agent_id,
                                    rcu_generation=cur_gen,
                                    abi_hash=diff.abi_hash_after,
                                )
                                if de_res.get("deadends"):
                                    advisories.append(
                                        f"DEADEND_REPULSION: {de_res.get('briefing') or de_res.get('deadends')}"
                                    )

                                dec = affordance.check_decision(
                                    agent_id,
                                    rel,
                                    summary=f"Edit {rel} ({', '.join(diff.changed_symbols or diff.added_symbols) or 'module'})",
                                    symbols=(*diff.changed_symbols, *diff.added_symbols),
                                    read_only_deps=unit.read_only_deps,
                                )
                                if str(dec.get("action") or "").upper() == "BLOCK_EDIT":
                                    blocked = True
                                    advisories.append(f"BLOCK_EDIT: {dec.get('briefing') or dec.get('reason')}")
                                elif dec.get("briefing"):
                                    advisories.append(str(dec["briefing"]))

                        if blocked:
                            out = {"blocked": True, "path": rel, "advisories": advisories}
                        else:
                            kw_mismatches: list[dict[str, Any]] = []
                            if PurePosixPath(rel).suffix.lower() in PY_EXTENSIONS and unit.read_only_deps:
                                dep_sources: dict[str, str] = {}
                                for dep_rel in unit.read_only_deps:
                                    if PurePosixPath(dep_rel).suffix.lower() not in PY_EXTENSIONS:
                                        continue
                                    dep_resolved, _, _ = (
                                        read_file_with_cross_stack_rcu(
                                            root,
                                            dep_rel,
                                            rcu_store=rcu_store,
                                            agent_id=agent_id,
                                            read_only_deps=unit.read_only_deps,
                                            extra_owned=owned_set,
                                            base_sha=base_sha,
                                        )
                                        if use_pillars
                                        else (root / dep_rel, 0, False)
                                    )
                                    if dep_resolved.is_file():
                                        try:
                                            dep_sources[dep_rel] = dep_resolved.read_text(
                                                encoding="utf-8", errors="replace"
                                            )
                                        except OSError:
                                            pass
                                if dep_sources:
                                    kw_mismatches = check_python_contract_kwargs(
                                        after_text, dep_sources, extractor=ext
                                    )
                                    for mm in kw_mismatches:
                                        advisories.append(mm["message"])
                            if kw_mismatches:
                                pending_contract_mismatches_by_file[rel] = kw_mismatches
                                out = {
                                    "blocked": True,
                                    "ok": False,
                                    "path": rel,
                                    "contract_field_mismatches": kw_mismatches,
                                    "advisories": advisories,
                                }
                            else:
                                pending_contract_mismatches_by_file.pop(rel, None)
                                target.parent.mkdir(parents=True, exist_ok=True)
                                target.write_text(after_text, encoding="utf-8")
                                edited_paths.add(rel)
                                dirty_since_last_publish = True
                                dirty_since_last_check = True
                                last_check_owned_clean = False
                                out = {
                                    "ok": True,
                                    "path": rel,
                                    "abi_changed": diff.abi_changed,
                                    "early_cutoff": diff.early_cutoff,
                                    "changed_symbols": list(diff.changed_symbols),
                                }
                                if diff.field_deltas:
                                    out["field_deltas"] = list(diff.field_deltas)
                                if advisories:
                                    out["advisories"] = advisories

                elif name == "run_check":
                    raw_cmd = args.get("command") or []
                    if isinstance(raw_cmd, str):
                        raw_cmd = raw_cmd.split()
                    try:
                        validated = _validate_command_toolchain(raw_cmd, worker_tool=True)
                    except ValueError as exc:
                        out = {"error": str(exc), "passed": False}
                    else:
                        wave_scoped_applied = False
                        if later_wave_py_tests and _is_pytest_command(validated):
                            scoped = _apply_wave_scoped_pytest_ignores(validated, later_wave_py_tests)
                            if tuple(scoped) != tuple(validated):
                                wave_scoped_applied = True
                                validated = scoped
                        overlaid: dict[str, Path] = {}
                        rcu_gen = 0
                        if use_pillars and rcu_store is not None:
                            _sync_remote_cache()
                            unedited_barrels = tuple(
                                p for p in unit.owned_files if _is_shared_barrel_path(p) and p not in edited_paths
                            )
                            rcu_gen, overlaid = resolve_cross_stack_rcu_overlay(
                                root,
                                rcu_store,
                                agent_id=agent_id,
                                seed_paths=(*sorted(edited_paths), *unit.owned_files),
                                read_only_deps=(*unit.read_only_deps, *unedited_barrels),
                                extra_owned={p for p in owned_set if p not in unedited_barrels},
                                base_sha=base_sha,
                            )
                            if overlaid:
                                rcu_check_overlays += 1

                        if validated[0] in ("pytest", "python", "python3") and use_pillars and rcu_store is not None and overlaid:
                            rcu_plan = RCUOverlayPlan(
                                generation=rcu_gen,
                                overlaid_files=overlaid,
                                owned_paths=frozenset(owned_set),
                                seed_paths=frozenset((*sorted(edited_paths), *unit.owned_files)),
                                resolve_ms=0.0,
                            )
                            py_env, manifest_path = build_rcu_pytest_env(os.environ, rcu_plan, root)
                            try:
                                out = _run_shell_check(validated, cwd=root, python_bin=python_bin, extra_env=py_env)
                            finally:
                                if manifest_path is not None:
                                    try:
                                        manifest_path.unlink(missing_ok=True)
                                    except OSError:
                                        pass
                        elif use_pillars and overlaid:
                            with _shadow_rcu_run_dir(root, overlaid) as run_dir:
                                out = _run_shell_check(validated, cwd=run_dir, python_bin=python_bin)
                        else:
                            out = _run_shell_check(validated, cwd=root, python_bin=python_bin)

                        # When wave-scoped filtering skipped all later-wave tests (pytest exit 5),
                        # verify owned Python files both compile AND import cleanly (with active RCU overlay).
                        if (
                            (wave_scoped_applied or (later_wave_py_tests and _is_pytest_command(validated)))
                            and int(out.get("returncode") or 0) == 5
                        ):
                            owned_py = [
                                p for p in unit.owned_files
                                if PurePosixPath(p).suffix.lower() in PY_EXTENSIONS and (root / p).is_file()
                            ]
                            if owned_py:
                                import_script = (
                                    "import importlib.util, py_compile, sys; "
                                    "sys.path.insert(0, '.'); "
                                    "paths = sys.argv[1:];\n"
                                    "for p in paths:\n"
                                    "    py_compile.compile(p, doraise=True)\n"
                                    "    mod = p[:-3].replace('/', '.')\n"
                                    "    spec = importlib.util.spec_from_file_location(mod, p)\n"
                                    "    if spec is None or spec.loader is None:\n"
                                    "        raise ImportError(f'Cannot load spec for {p}')\n"
                                    "    m = importlib.util.module_from_spec(spec)\n"
                                    "    spec.loader.exec_module(m)\n"
                                )
                                import_cmd = [python_bin or sys.executable, "-c", import_script, *owned_py]
                                if use_pillars and rcu_store is not None and overlaid:
                                    rcu_imp_plan = RCUOverlayPlan(
                                        generation=rcu_gen,
                                        overlaid_files=overlaid,
                                        owned_paths=frozenset(owned_set),
                                        seed_paths=frozenset((*sorted(edited_paths), *unit.owned_files)),
                                        resolve_ms=0.0,
                                    )
                                    imp_env, imp_manifest = build_rcu_pytest_env(os.environ, rcu_imp_plan, root)
                                    try:
                                        compile_res = _run_shell_check(import_cmd, cwd=root, python_bin=python_bin, extra_env=imp_env)
                                    finally:
                                        if imp_manifest is not None:
                                            try:
                                                imp_manifest.unlink(missing_ok=True)
                                            except OSError:
                                                pass
                                else:
                                    compile_res = _run_shell_check(import_cmd, cwd=root, python_bin=python_bin)
                                if compile_res.get("passed"):
                                    out["passed"] = True
                                    out["wave_scoped_no_tests_collected"] = True
                                    out["output"] = (
                                        str(out.get("output") or "").strip()
                                        + f"\nWave-scoped pytest skipped later-wave tests ({', '.join(later_wave_py_tests)}); "
                                        f"owned Python files compiled and imported cleanly ({', '.join(owned_py)})."
                                    ).strip()
                                else:
                                    out["passed"] = False
                                    out["output"] = str(compile_res.get("output") or out.get("output") or "")

                        out["rcu_generation"] = rcu_gen
                        out["rcu_overlaid_files"] = sorted(overlaid.keys())
                        dirty_since_last_check = False
                        last_check_passed = bool(out.get("passed"))
                        if last_check_passed:
                            last_check_owned_clean = True
                        else:
                            last_check_owned_clean = _check_failure_only_in_unowned_files(
                                validated,
                                str(out.get("output") or ""),
                                owned_set,
                                output_truncated=bool(out.get("output_truncated")),
                            )

                        if use_pillars:
                            if (
                                out.get("passed")
                                and edited_paths
                                and rcu_store is not None
                                and not pending_contract_mismatches_by_file
                            ):
                                # Pillar 1 test-green publish + Pillar 4 cross-stack contract sync + Pillar 3 deadend invalidation
                                if remote_rcu is not None:
                                    push_res = remote_rcu.push_worktree(
                                        root,
                                        agent_id=agent_id,
                                        trigger="test_green",
                                        paths=sorted(edited_paths),
                                        base_sha=base_sha,
                                    )
                                    remote_rcu.sync_to_local(rcu_store)
                                    pub_ok = bool(push_res.get("published"))
                                    pub_gen = int(push_res.get("generation") or _current_rcu_gen())
                                else:
                                    pub = rcu_store.publish(
                                        root,
                                        agent_id=agent_id,
                                        trigger="test_green",
                                        paths=sorted(edited_paths),
                                    )
                                    pub_ok = bool(pub.published)
                                    pub_gen = int(pub.generation) if pub.published else rcu_gen
                                if pub_ok:
                                    rcu_publishes += 1
                                    dirty_since_last_publish = False
                                    out["rcu_published_generation"] = pub_gen
                                if affordance is not None:
                                    eff_pub_gen = pub_gen if pub_ok else _current_rcu_gen()
                                    for ep in sorted(edited_paths):
                                        before_git = _run_git(root, "show", f"{base_sha or 'HEAD'}:{ep}")
                                        before_src = before_git.stdout if before_git.returncode == 0 else ""
                                        after_src = (root / ep).read_text(encoding="utf-8", errors="replace") if (root / ep).is_file() else ""
                                        cdiff = ext.diff_contract(ep, before_src, after_src)
                                        affordance.publish_contract_diff(
                                            agent_id,
                                            cdiff,
                                            rcu_generation=eff_pub_gen,
                                        )
                                        affordance.invalidate_deadends(
                                            path=ep,
                                            rcu_generation=eff_pub_gen,
                                            abi_hash=cdiff.abi_hash_after,
                                        )
                            elif not out.get("passed") and not last_check_owned_clean and affordance is not None:
                                # Pillar 3 dead-end repulsion on failing bun test / tsc / pytest
                                target_path = next(iter(sorted(edited_paths)), unit.owned_files[0] if unit.owned_files else "")
                                if target_path:
                                    affordance.record_deadend(
                                        agent_id,
                                        target_path,
                                        "",
                                        str(out.get("output") or ""),
                                        command=" ".join(validated),
                                        rcu_generation=_current_rcu_gen(),
                                    )
                else:
                    out = {"error": f"Unknown tool: {name}"}

                tool_response_parts.append({"functionResponse": {"name": name, "response": out}})

            contents.append({"role": "user", "parts": tool_response_parts})

        return {
            "unit_id": unit.unit_id,
            "agent_id": agent_id,
            "layer": unit.layer,
            "role": unit.role,
            "turns": turns,
            "edited_paths": sorted(edited_paths),
            "worker_tokens": worker_tokens,
            "rcu_read_hits": rcu_read_hits,
            "rcu_check_overlays": rcu_check_overlays,
            "rcu_publishes": rcu_publishes,
            "witness_deliveries": witness_deliveries,
            "last_check_passed": (
                False if dirty_since_last_check else last_check_passed
            ),
            "last_check_owned_clean": (
                False if dirty_since_last_check else last_check_owned_clean
            ),
            "dirty_since_last_check": dirty_since_last_check,
            "dirty_since_last_publish": dirty_since_last_publish,
            "pending_contract_mismatches": [
                m for ms in pending_contract_mismatches_by_file.values() for m in ms
            ],
            "structured_action_retries": structured_action_retries,
            "final_text": final_text[:500],
        }
    finally:
        # Release all Pillar 3 leases held by this worker.
        if use_pillars and affordance is not None:
            for (lp, lsym), ltok in list(active_leases.items()):
                try:
                    affordance.release_lease(agent_id, lp, lsym, ltok)
                except Exception:
                    pass


def _workspace_symlink_target(entry: Path, repo_resolved: Path, worktree_resolved: Path) -> Path | None:
    """If ``entry`` is a workspace package symlink into ``repo_resolved``, return its ``worktree_resolved`` counterpart."""
    if not entry.is_symlink():
        return None
    try:
        target = entry.resolve()
        rel = target.relative_to(repo_resolved)
    except (OSError, ValueError):
        return None
    if not rel.parts or "node_modules" in rel.parts:
        return None
    candidate = worktree_resolved / rel
    return candidate if candidate.exists() else None


def _link_single_node_modules(src: Path, dst: Path, repo_resolved: Path, worktree_resolved: Path) -> bool:
    """Link one ``node_modules`` directory into ``worktree_resolved``, rewriting workspace symlinks."""
    try:
        entries = list(src.iterdir())
    except OSError:
        return False

    scoped_with_ws: set[str] = set()
    has_workspace_links = False
    for entry in entries:
        if entry.name.startswith("@") and entry.is_dir() and not entry.is_symlink():
            try:
                for child in entry.iterdir():
                    if _workspace_symlink_target(child, repo_resolved, worktree_resolved) is not None:
                        scoped_with_ws.add(entry.name)
                        has_workspace_links = True
                        break
            except OSError:
                pass
        elif _workspace_symlink_target(entry, repo_resolved, worktree_resolved) is not None:
            has_workspace_links = True

    if not has_workspace_links:
        try:
            os.symlink(src, dst)
            return True
        except OSError:
            return False

    try:
        dst.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False

    for entry in entries:
        target_dst = dst / entry.name
        if entry.name in scoped_with_ws:
            try:
                target_dst.mkdir(exist_ok=True)
                for child in entry.iterdir():
                    ws_target = _workspace_symlink_target(child, repo_resolved, worktree_resolved)
                    os.symlink(ws_target if ws_target is not None else child, target_dst / child.name)
            except OSError:
                pass
        else:
            ws_target = _workspace_symlink_target(entry, repo_resolved, worktree_resolved)
            try:
                os.symlink(ws_target if ws_target is not None else entry, target_dst)
            except OSError:
                pass
    return True


def _link_worktree_node_modules(repo: Path, worktree: Path, *, max_depth: int = 2) -> int:
    """Symlink untracked ``node_modules`` directories from ``repo`` into ``worktree``.

    ``git worktree add`` omits untracked ``node_modules/`` trees, which breaks
    ``bun test`` and ``bunx tsc`` inside worker and integration worktrees on
    real TypeScript/Bun repositories. Only links when the destination does not
    already exist and its parent directory exists in ``worktree``. Workspace
    package symlinks inside ``node_modules`` are rewritten to point into
    ``worktree`` so workspace imports test the worktree's own code rather than
    the original checkout.
    """
    linked = 0
    skip_dirs = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "dist", "build"}
    repo_resolved = repo.resolve()
    worktree_resolved = worktree.resolve()
    if repo_resolved == worktree_resolved:
        return 0
    for dirpath, dirnames, _filenames in os.walk(repo_resolved):
        rel_dir = Path(dirpath).relative_to(repo_resolved)
        depth = 0 if rel_dir == Path(".") else len(rel_dir.parts)
        kept: list[str] = []
        for d in dirnames:
            if d == "node_modules":
                src = (Path(dirpath) / d).resolve()
                dst = worktree_resolved / rel_dir / d
                if src.is_dir() and dst.parent.is_dir() and not dst.exists() and not dst.is_symlink():
                    if _link_single_node_modules(src, dst, repo_resolved, worktree_resolved):
                        linked += 1
                continue
            if d in skip_dirs or depth >= max_depth:
                continue
            kept.append(d)
        dirnames[:] = kept
    return linked


_BYTECODE_EXCLUDE_PATTERNS: tuple[str, ...] = (
    "__pycache__/",
    "*.pyc",
    "*.pyo",
    ".pytest_cache/",
)


def _is_bytecode_artifact_path(rel_path: str) -> bool:
    norm = normalize_path(rel_path)
    if not norm:
        return False
    parts = PurePosixPath(norm).parts
    if "__pycache__" in parts or ".pytest_cache" in parts:
        return True
    lower = norm.lower()
    return lower.endswith(".pyc") or lower.endswith(".pyo")


def _ensure_worktree_bytecode_excludes(git_common_dir: Path, repo_root: Path | None = None) -> None:
    """Exclude Python bytecode/pytest cache locally in `.git/info/exclude` ONLY for `.gitignore`-free repos.

    When a repository already ships a `.gitignore`, leave `.git/info/exclude` untouched so local
    Git ignore exceptions (e.g. `!fixtures/sample.pyc`) are never overridden.
    """
    if repo_root is not None and (repo_root / ".gitignore").is_file():
        return
    exclude_file = git_common_dir / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
    lines = set(existing.splitlines())
    additions = [p for p in _BYTECODE_EXCLUDE_PATTERNS if p not in lines]
    if additions:
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        exclude_file.write_text(existing + prefix + "\n".join(additions) + "\n", encoding="utf-8")


def _paths_tracked_in_head(worktree: Path, rel_paths: Sequence[str]) -> set[str]:
    if not rel_paths:
        return set()
    proc = _run_git(worktree, "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", *rel_paths)
    if proc.returncode != 0:
        return set()
    return {p for p in proc.stdout.split("\0") if p}


def _has_head_tracked_path(rel: str, tracked_in_head: set[str]) -> bool:
    if rel in tracked_in_head:
        return True
    prefix = f"{rel}/"
    return any(p.startswith(prefix) for p in tracked_in_head)


def _commit_worktree(
    worktree: Path,
    message: str,
    *,
    owned_paths: Sequence[str] | None = None,
) -> str:
    if owned_paths is not None:
        normalized_owned = [rel for raw_p in owned_paths if (rel := normalize_path(raw_p))]
        bytecode_owned = [rel for rel in normalized_owned if _is_bytecode_artifact_path(rel)]
        tracked_bytecode_owned = _paths_tracked_in_head(worktree, bytecode_owned)
        stage_paths: list[str] = []
        for rel in normalized_owned:
            if _is_bytecode_artifact_path(rel) and not _has_head_tracked_path(rel, tracked_bytecode_owned):
                continue
            if (worktree / rel).exists():
                stage_paths.append(rel)
            else:
                tracked = _run_git(worktree, "ls-files", "--error-unmatch", "--", rel)
                if tracked.returncode == 0:
                    stage_paths.append(rel)
        if stage_paths:
            add_proc = _run_git(worktree, "add", "--", *stage_paths)
            if add_proc.returncode != 0:
                raise RuntimeError(
                    f"git add failed in {worktree}: {(add_proc.stderr or add_proc.stdout).strip()}"
                )
    else:
        add_tracked = _run_git(
            worktree,
            "add",
            "-u",
            "--",
            ".",
            ":(exclude)node_modules",
            ":(exclude)**/node_modules/**",
        )
        if add_tracked.returncode != 0:
            raise RuntimeError(
                f"git add failed in {worktree}: {(add_tracked.stderr or add_tracked.stdout).strip()}"
            )
        add_proc = _run_git(
            worktree,
            "add",
            "--",
            ".",
            ":(exclude)__pycache__",
            ":(exclude)**/__pycache__/**",
            ":(exclude)*.pyc",
            ":(exclude)*.pyo",
            ":(exclude).pytest_cache",
            ":(exclude)**/.pytest_cache/**",
            ":(exclude)node_modules",
            ":(exclude)**/node_modules/**",
        )
        if add_proc.returncode != 0:
            raise RuntimeError(f"git add failed in {worktree}: {(add_proc.stderr or add_proc.stdout).strip()}")
    # Defensively unstage any untracked bytecode/cache artifacts that may have been staged via directory ownership or prior commands,
    # while preserving edits/deletions to intentionally tracked fixtures in HEAD.
    staged = _run_git(worktree, "diff", "--cached", "--name-only", "-z")
    staged_paths = [p for p in staged.stdout.split("\0") if p]
    staged_bytecode = [p for p in staged_paths if _is_bytecode_artifact_path(p)]
    if staged_bytecode:
        tracked_staged_bytecode = _paths_tracked_in_head(worktree, staged_bytecode)
        untracked_staged_bytecode = [p for p in staged_bytecode if p not in tracked_staged_bytecode]
        if untracked_staged_bytecode:
            _run_git(worktree, "reset", "-q", "HEAD", "--", *untracked_staged_bytecode)
            staged = _run_git(worktree, "diff", "--cached", "--name-only", "-z")
            staged_paths = [p for p in staged.stdout.split("\0") if p]
    if staged_paths:
        commit_proc = _run_git(
            worktree,
            "-c",
            "user.name=Swarm Build Worker",
            "-c",
            "user.email=paprika-swarm@local",
            "commit",
            "-m",
            message,
        )
        if commit_proc.returncode != 0:
            raise RuntimeError(
                f"git commit failed in {worktree}: {(commit_proc.stderr or commit_proc.stdout).strip()}"
            )
    head = _run_git(worktree, "rev-parse", "HEAD")
    return head.stdout.strip()


def _check_worktree_cleanliness(
    worktree: Path,
    *,
    owned_paths: set[str],
    rcu_store: RCUOverlayStore | None,
    agent_id: str,
) -> list[str]:
    """Verify no unowned peer-published RCU files were mutated in ``worktree``."""
    if rcu_store is None:
        return []
    pinned = rcu_store.pin_generation()
    if pinned is None:
        return []
    peer_paths = {
        p
        for p, entry in pinned.files.items()
        if not entry.deleted and entry.agent_id != agent_id and p not in owned_paths
    }
    if not peer_paths:
        return []
    proc = _run_git(worktree, "status", "--porcelain")
    dirty: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) >= 4:
            p = normalize_path(line[3:].strip())
            if p in peer_paths:
                dirty.append(p)
    return dirty


def run_build_swarm(
    repo_path: Path | str,
    plan: BuildPlan | str | Mapping[str, Any],
    *,
    arm: str = "build-swarm",
    request_transport: Callable[..., dict[str, Any]] | None = None,
    worker_fn: Callable[..., dict[str, Any]] | None = None,
    model: str = "claude-code/sonnet",
    python_bin: str | None = None,
    max_concurrency: int = 8,
    max_turns: int = 12,
    request_timeout_s: float = 120.0,
    wave_staged: bool = True,
    keep_integration_worktree: bool = False,
    keep_integration_branch: bool = False,
    coordinator_url: str = "",
    board_id: str = "",
    admin_token: str = "",
    hook_token: str = "",
    token_ttl_s: int = 3600,
    allow_insecure_http: bool = False,
) -> BuildSwarmResult:
    """Run Mode 1 Build Swarm end-to-end on ``repo_path``.

    - ``arm="build-swarm"`` enables Pillars 1-4 (RCU overlay, early-cutoff ABI +
      witnesses, O(1) symbol leases + dead-end repulsion, CoW lock-free HTTP board).
    - ``arm="v0"`` runs the exact same workers in isolated parallel git worktrees
      without Pillar 1-4 shared state (honest A/B baseline).
    """
    t_start = time.monotonic()
    repo = Path(repo_path).resolve()
    build_plan = plan if isinstance(plan, BuildPlan) else decompose_build_plan(plan, repo_root=repo)
    base_sha = _run_git(repo, "rev-parse", "HEAD").stdout.strip()
    if not base_sha:
        raise RuntimeError(f"Repository {repo} has no HEAD commit")

    if worker_fn is None and request_transport is None:
        raise ValueError("Provide either request_transport or worker_fn")

    use_pillars = arm == "build-swarm"
    run_nonce = secrets.token_hex(4)
    n_workers = len(build_plan.units)
    eff_conc = max(1, min(int(max_concurrency), n_workers))
    extractor = CrossStackContractExtractor()

    backend = LocalWorktreeSandbox(
        repo,
        policy=SandboxPolicy(
            max_sandboxes=max(n_workers + 2, 4),
            max_agent_usd=100.0,
            max_swarm_usd=100.0,
            max_turns_per_agent=max_turns,
        ),
    )

    handles: dict[str, Any] = {}

    # Fresh per-run RCU & integration directories under git-common-dir (works in linked worktrees too).
    # In remote mode (coordinator_url set), do NOT allocate a shared local RCU store; each worker gets
    # an isolated temp RCU cache directory synced exclusively through RemoteRCUOverlayClient.
    remote_url = str(coordinator_url or "").strip().rstrip("/")
    remote_mode = bool(use_pillars and remote_url)
    resolved_board_id = str(board_id or "").strip() or f"build-{run_nonce}"
    git_common = _git_common_dir(repo)
    _ensure_worktree_bytecode_excludes(git_common, repo_root=repo)
    rcu_dir = git_common / f"swarm-mode1-rcu-{run_nonce}"
    rcu_store = RCUOverlayStore(rcu_dir) if (use_pillars and not remote_mode) else None
    per_unit_rcu: dict[str, tuple[RCUOverlayStore, InstrumentedRemoteRCUClient, Path]] = {}
    remote_rcu_tel_lock = threading.Lock()
    remote_rcu_tel_sink: dict[str, Any] = {
        "pushes": 0,
        "pulls": 0,
        "retracts": 0,
        "conflicts": 0,
        "remote_generation": 0,
        "store_epoch": "",
        "latencies_ms": [],
    }
    remote_session_meta: dict[str, Any] = {
        "coordinator_url": remote_url,
        "board_id": resolved_board_id if remote_mode else "",
        "scoped_tokens_minted": 0,
        "scoped_tokens_revoked": False,
        "scoped_tokens_revoked_count": 0,
    }
    witness_store = WitnessABIStore.for_worktree(repo) if use_pillars else None

    worker_results: list[dict[str, Any]] = []
    cleanliness_violations: list[dict[str, Any]] = []
    merge_results: list[dict[str, Any]] = []
    integration_checks: list[dict[str, Any]] = []
    integration_commit = ""
    composed_passed = False
    lock_stats: dict[str, Any] = {"acquisitions": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
    aff_stats: dict[str, Any] = {
        "http_calls": 0,
        "http_p50_ms": 0.0,
        "http_p95_ms": 0.0,
        "http_max_ms": 0.0,
        "degraded_policy_timeouts": 0,
        "notification_tokens": 0,
        "leases_acquired": 0,
        "lease_collisions_prevented": 0,
        "leases_released": 0,
        "deadends_recorded": 0,
        "deadends_avoided": 0,
        "deadends_invalidated": 0,
        "contracts_published": 0,
        "early_cutoffs": 0,
    }

    integration_dir = git_common / f"mode1-int-{arm}-{run_nonce}"
    integration_branch = f"swarm/mode1-int-{arm}-{run_nonce}"

    def _unit_rcu_pair(unit_id: str) -> tuple[RCUOverlayStore | None, InstrumentedRemoteRCUClient | None]:
        if remote_mode:
            entry = per_unit_rcu.get(unit_id)
            return (entry[0], entry[1]) if entry is not None else (None, None)
        return rcu_store, None

    def _worker_fn_accepts_remote_rcu() -> bool:
        if worker_fn is None:
            return False
        try:
            sig = inspect.signature(worker_fn)
            return "remote_rcu" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
        except (TypeError, ValueError):
            return False

    def _execute_units(affordance: BuildAffordanceClient | None) -> None:
        # Arm-symmetric wave scheduling: both `build-swarm` and `v0` execute the exact
        # same wave batches when `wave_staged=True` (each `v0` worker still runs in an
        # isolated `base_sha` worktree with zero peer visibility).
        if wave_staged:
            waves_grouped: dict[int, list[BuildWorkerUnit]] = defaultdict(list)
            for u in build_plan.units:
                waves_grouped[u.wave].append(u)
            batches = [waves_grouped[w] for w in sorted(waves_grouped)]
        else:
            batches = [list(build_plan.units)]

        pass_remote_to_fn = _worker_fn_accepts_remote_rcu()

        for batch in batches:
            with ThreadPoolExecutor(max_workers=min(eff_conc, len(batch))) as pool:
                futs = {}
                for unit in batch:
                    handle = handles[unit.unit_id]
                    agent_id = f"{arm}-{run_nonce}-{unit.unit_id}"
                    unit_store, unit_remote = _unit_rcu_pair(unit.unit_id)
                    if worker_fn is not None:
                        wf_kwargs: dict[str, Any] = {
                            "arm": arm,
                            "agent_id": agent_id,
                            "rcu_store": unit_store,
                            "witness_store": witness_store,
                            "affordance": affordance,
                            "extractor": extractor,
                            "python_bin": python_bin,
                            "base_sha": base_sha,
                        }
                        if pass_remote_to_fn:
                            wf_kwargs["remote_rcu"] = unit_remote
                        fut = pool.submit(
                            worker_fn,
                            Path(handle.workdir),
                            unit,
                            build_plan,
                            **wf_kwargs,
                        )
                    else:
                        assert request_transport is not None
                        fut = pool.submit(
                            run_build_worker,
                            Path(handle.workdir),
                            unit,
                            build_plan,
                            arm=arm,
                            agent_id=agent_id,
                            request_transport=request_transport,
                            model=model,
                            rcu_store=unit_store,
                            remote_rcu=unit_remote,
                            witness_store=witness_store,
                            affordance=affordance,
                            extractor=extractor,
                            python_bin=python_bin,
                            base_sha=base_sha,
                            max_turns=max_turns,
                            request_timeout_s=request_timeout_s,
                        )
                    futs[fut] = (unit, handle, agent_id)

                for fut in as_completed(futs):
                    unit, handle, agent_id = futs[fut]
                    unit_store, unit_remote = _unit_rcu_pair(unit.unit_id)
                    try:
                        res = fut.result()
                    except Exception as exc:
                        res = {
                            "unit_id": unit.unit_id,
                            "agent_id": agent_id,
                            "layer": unit.layer,
                            "role": unit.role,
                            "error": str(exc),
                            "edited_paths": [],
                            "worker_tokens": 0,
                        }
                    if use_pillars and unit_remote is not None and unit_store is not None:
                        unit_remote.sync_to_local(unit_store)
                    violations = _check_worktree_cleanliness(
                        Path(handle.workdir),
                        owned_paths=set(unit.owned_files),
                        rcu_store=unit_store,
                        agent_id=agent_id,
                    )
                    if violations:
                        cleanliness_violations.append({"unit_id": unit.unit_id, "paths": violations})
                    # Fail-closed commit-time Python contract check (symmetric: RCU deps in build-swarm, base_sha deps in v0).
                    commit_mismatches: list[dict[str, Any]] = list(res.get("pending_contract_mismatches") or ())
                    if not commit_mismatches and unit.read_only_deps:
                        py_dep_sources: dict[str, str] = {}
                        for dep_rel in unit.read_only_deps:
                            if PurePosixPath(dep_rel).suffix.lower() not in PY_EXTENSIONS:
                                continue
                            dep_resolved, _, _ = (
                                read_file_with_cross_stack_rcu(
                                    Path(handle.workdir),
                                    dep_rel,
                                    rcu_store=unit_store,
                                    agent_id=agent_id,
                                    read_only_deps=unit.read_only_deps,
                                    extra_owned=set(unit.owned_files),
                                    base_sha=base_sha,
                                )
                                if use_pillars
                                else (Path(handle.workdir) / dep_rel, 0, False)
                            )
                            if dep_resolved.is_file():
                                try:
                                    py_dep_sources[dep_rel] = dep_resolved.read_text(
                                        encoding="utf-8", errors="replace"
                                    )
                                except OSError:
                                    pass
                        if py_dep_sources:
                            for owned_rel in unit.owned_files:
                                if PurePosixPath(owned_rel).suffix.lower() not in PY_EXTENSIONS:
                                    continue
                                owned_disk = Path(handle.workdir) / owned_rel
                                if owned_disk.is_file():
                                    commit_mismatches.extend(
                                        check_python_contract_kwargs(
                                            owned_disk.read_text(encoding="utf-8", errors="replace"),
                                            py_dep_sources,
                                            extractor=extractor,
                                        )
                                    )
                    if commit_mismatches:
                        commit_sha = base_sha
                        msgs = "; ".join(str(m.get("message") or m) for m in commit_mismatches[:4])
                        res["pending_contract_mismatches"] = commit_mismatches
                        res["error"] = f"Commit blocked by fail-closed contract check: {msgs}"
                        if use_pillars and unit_store is not None and int(res.get("rcu_publishes") or 0) > 0:
                            # Roll back any earlier test_green RCU publication for this rejected worker
                            # so later waves cannot observe edits from a branch that will not integrate.
                            if unit_remote is not None:
                                unit_remote.retract(
                                    agent_id=agent_id,
                                    paths=sorted(unit.owned_files),
                                    trigger="test_green",
                                )
                                unit_remote.sync_to_local(unit_store)
                            else:
                                revert_paths = [
                                    p for p in unit.owned_files
                                    if _run_git(Path(handle.workdir), "checkout", base_sha, "--", p).returncode == 0
                                ]
                                if revert_paths:
                                    unit_store.publish(
                                        Path(handle.workdir),
                                        agent_id=agent_id,
                                        trigger="commit_rejected_revert",
                                        paths=revert_paths,
                                    )
                    else:
                        try:
                            commit_sha = _commit_worktree(
                                Path(handle.workdir),
                                f"mode1({arm}): {unit.unit_id}",
                                owned_paths=unit.owned_files,
                            )
                        except RuntimeError as exc:
                            commit_sha = base_sha
                            res["error"] = str(exc)
                    res["commit_sha"] = commit_sha
                    res["branch"] = handle.branch

                    # Post-commit Pillar 1 commit_verified publish (only when commit succeeded,
                    # last check did not fail, and either never published or edited after last publish).
                    edited_list = list(res.get("edited_paths") or ())
                    if (
                        use_pillars
                        and unit_store is not None
                        and not res.get("error")
                        and commit_sha != base_sha
                        and (res.get("last_check_passed") is not False or res.get("last_check_owned_clean") is True)
                        and edited_list
                        and (int(res.get("rcu_publishes") or 0) == 0 or bool(res.get("dirty_since_last_publish")))
                    ):
                        if unit_remote is not None:
                            push_res = unit_remote.push_worktree(
                                Path(handle.workdir),
                                agent_id=agent_id,
                                trigger="commit_verified",
                                paths=sorted(edited_list),
                                base_sha=base_sha,
                            )
                            unit_remote.sync_to_local(unit_store)
                            pub_ok = bool(push_res.get("published"))
                            pub_gen = int(push_res.get("generation") or unit_store.remote_generation())
                        else:
                            pub = unit_store.publish(
                                Path(handle.workdir),
                                agent_id=agent_id,
                                trigger="commit_verified",
                                paths=sorted(edited_list),
                            )
                            pub_ok = bool(pub.published)
                            pub_gen = int(pub.generation)
                        if pub_ok:
                            res["rcu_publishes"] = int(res.get("rcu_publishes") or 0) + 1
                            if affordance is not None:
                                for ep in sorted(edited_list):
                                    before_git = _run_git(Path(handle.workdir), "show", f"{base_sha}:{ep}")
                                    before_src = before_git.stdout if before_git.returncode == 0 else ""
                                    ep_path = Path(handle.workdir) / ep
                                    after_src = ep_path.read_text(encoding="utf-8", errors="replace") if ep_path.is_file() else ""
                                    cdiff = extractor.diff_contract(ep, before_src, after_src)
                                    affordance.publish_contract_diff(
                                        agent_id,
                                        cdiff,
                                        rcu_generation=pub_gen,
                                    )
                    worker_results.append(res)

            # Between wave batches: in local mode, fold co-owned barrel files into the local RCU store;
            # in remote mode, skip local temp-repo folding (the remote server already 3-way merges each
            # worker's push against the real base_sha) and instead fail closed if any edge barrel reports
            # merge_conflict or dropped_peers.
            if use_pillars and remote_mode and per_unit_rcu:
                batch_ids = {u.unit_id for u in batch}
                batch_touched_barrels: set[str] = set()
                for wres in worker_results:
                    if wres.get("unit_id") not in batch_ids or wres.get("error"):
                        continue
                    for ep in wres.get("edited_paths") or ():
                        norm_ep = normalize_path(ep)
                        if norm_ep and _is_shared_barrel_path(norm_ep):
                            batch_touched_barrels.add(norm_ep)
                if batch_touched_barrels:
                    probe_client = next(iter(per_unit_rcu.values()))[1]
                    bdelta = probe_client.pull_delta(
                        since_generation=0,
                        include_content=False,
                        paths=sorted(batch_touched_barrels),
                    )
                    for entry in bdelta.get("files") or ():
                        if bool(entry.get("merge_conflict")) or bool(entry.get("dropped_peers")):
                            bad_path = str(entry.get("path") or "")
                            dropped = list(entry.get("dropped_peers") or ())
                            for wres in worker_results:
                                if wres.get("unit_id") in batch_ids and bad_path in (wres.get("edited_paths") or ()):
                                    wres["error"] = (
                                        f"Remote RCU barrel 3-way merge conflict on {bad_path} "
                                        f"(dropped_peers={dropped})"
                                    )
            elif use_pillars and rcu_store is not None:
                barrel_commits: dict[str, list[str]] = defaultdict(list)
                barrel_agents: dict[str, set[str]] = defaultdict(set)
                batch_ids = {u.unit_id for u in batch}
                batch_touched_barrels: set[str] = set()
                for wres in worker_results:
                    csha = str(wres.get("commit_sha") or base_sha)
                    if csha == base_sha or wres.get("error"):
                        continue
                    w_aid = str(wres.get("agent_id") or "")
                    for ep in wres.get("edited_paths") or ():
                        norm_ep = normalize_path(ep)
                        if norm_ep and _is_shared_barrel_path(norm_ep):
                            barrel_commits[norm_ep].append(csha)
                            if w_aid:
                                barrel_agents[norm_ep].add(w_aid)
                            if wres.get("unit_id") in batch_ids:
                                batch_touched_barrels.add(norm_ep)
                pinned_local = rcu_store.pin_generation()
                for barrel_rel in sorted(batch_touched_barrels):
                    cshas = barrel_commits.get(barrel_rel) or []
                    if len(cshas) < 2:
                        continue
                    existing_entry = pinned_local.files.get(barrel_rel) if pinned_local is not None else None
                    if (
                        existing_entry is not None
                        and not existing_entry.deleted
                        and not existing_entry.merge_conflict
                        and not existing_entry.dropped_peers
                        and barrel_agents[barrel_rel]
                        and barrel_agents[barrel_rel].issubset(set(existing_entry.contributors))
                    ):
                        # Already cleanly 3-way merged in RCUOverlayStore.publish() against real base_sha;
                        # skip the redundant synthetic tmp_dir git fold.
                        continue
                    tmp_dir = Path(tempfile.mkdtemp(prefix="swarm-rcu-barrel-"))
                    try:
                        _run_git(tmp_dir, "init", "-q")
                        base_show = _run_git(repo, "show", f"{base_sha}:{barrel_rel}")
                        base_txt = base_show.stdout if base_show.returncode == 0 else ""
                        bpath = tmp_dir / barrel_rel
                        bpath.parent.mkdir(parents=True, exist_ok=True)
                        bpath.write_text(base_txt, encoding="utf-8")
                        _run_git(tmp_dir, "add", "--", barrel_rel)
                        _run_git(
                            tmp_dir,
                            "-c", "user.name=Swarm RCU",
                            "-c", "user.email=paprika-swarm@local",
                            "commit", "-q", "-m", "base",
                        )
                        tmp_base_sha = _run_git(tmp_dir, "rev-parse", "HEAD").stdout.strip()
                        merged_ok = True
                        for idx, csha in enumerate(cshas):
                            show_c = _run_git(repo, "show", f"{csha}:{barrel_rel}")
                            if show_c.returncode != 0:
                                continue
                            if idx == 0:
                                bpath.write_text(show_c.stdout, encoding="utf-8")
                                _run_git(tmp_dir, "add", "--", barrel_rel)
                                _run_git(
                                    tmp_dir,
                                    "-c", "user.name=Swarm RCU",
                                    "-c", "user.email=paprika-swarm@local",
                                    "commit", "-q", "-m", f"w{idx}",
                                )
                                continue
                            br = f"b{idx}"
                            _run_git(tmp_dir, "checkout", "-q", "-b", br, tmp_base_sha)
                            bpath.write_text(show_c.stdout, encoding="utf-8")
                            _run_git(tmp_dir, "add", "--", barrel_rel)
                            _run_git(
                                tmp_dir,
                                "-c", "user.name=Swarm RCU",
                                "-c", "user.email=paprika-swarm@local",
                                "commit", "-q", "-m", f"w{idx}",
                            )
                            _run_git(tmp_dir, "checkout", "-q", "-")
                            mp = _run_git(
                                tmp_dir,
                                "-c", "merge.conflictStyle=diff3",
                                "-c", "user.name=Swarm RCU",
                                "-c", "user.email=paprika-swarm@local",
                                "merge", "--no-ff", "--no-edit", br,
                            )
                            if mp.returncode != 0:
                                cpaths = list_conflict_marker_paths(tmp_dir)
                                ast_res = try_ast_disjoint_merge(tmp_dir, cpaths) if cpaths else {"remaining_paths": [barrel_rel]}
                                unmerged = _run_git(tmp_dir, "diff", "--name-only", "--diff-filter=U")
                                dup_exports = (
                                    _duplicate_js_ts_barrel_exports(barrel_rel, bpath.read_text(encoding="utf-8", errors="replace"))
                                    if bpath.is_file()
                                    else []
                                )
                                if not ast_res.get("remaining_paths") and not unmerged.stdout.strip() and not dup_exports:
                                    _run_git(
                                        tmp_dir,
                                        "-c", "user.name=Swarm RCU",
                                        "-c", "user.email=paprika-swarm@local",
                                        "commit", "-q", "--no-edit",
                                    )
                                else:
                                    merged_ok = False
                                    break
                        if merged_ok and bpath.is_file():
                            rcu_store.publish(
                                tmp_dir,
                                agent_id=f"{arm}-{run_nonce}-barrel-fold",
                                trigger="commit_verified",
                                paths=[barrel_rel],
                            )
                    finally:
                        shutil.rmtree(tmp_dir, ignore_errors=True)

    try:
        for unit in build_plan.units:
            agent_id = f"{arm}-{run_nonce}-{unit.unit_id}"
            branch = f"swarm/mode1-{arm}-{run_nonce}-{unit.unit_id}"
            handle = backend.spawn(agent_id, branch=branch)
            _link_worktree_node_modules(repo, Path(handle.workdir))
            handles[unit.unit_id] = handle

        if remote_mode:
            eff_admin_tok = str(admin_token or os.environ.get("SWARM_COORDINATOR_ADMIN_TOKEN") or "").strip()
            eff_hook_tok = str(
                hook_token
                or os.environ.get("SWARM_COORDINATOR_HOOK_TOKEN")
                or os.environ.get("SWARM_COORDINATOR_TOKEN")
                or ""
            ).strip()
            with RemoteBoardSession(
                remote_url,
                resolved_board_id,
                admin_token=eff_admin_tok,
                hook_token=eff_hook_tok,
                token_ttl_s=token_ttl_s,
                allow_insecure_http=allow_insecure_http,
            ) as remote_sess:
                worker_tok_map: dict[str, str] = {}
                for unit in build_plan.units:
                    agent_id = f"{arm}-{run_nonce}-{unit.unit_id}"
                    wtok = remote_sess.mint_worker_token(agent_id)
                    worker_tok_map[agent_id] = wtok
                    cache_dir = Path(tempfile.mkdtemp(prefix=f"swarm-rcu-unit-{unit.unit_id}-"))
                    per_unit_rcu[unit.unit_id] = (
                        RCUOverlayStore(cache_dir),
                        InstrumentedRemoteRCUClient(
                            remote_url,
                            board_id=resolved_board_id,
                            token=wtok,
                            allow_insecure_http=allow_insecure_http,
                            telemetry_sink=remote_rcu_tel_sink,
                            telemetry_lock=remote_rcu_tel_lock,
                        ),
                        cache_dir,
                    )
                affordance = BuildAffordanceClient(
                    remote_url,
                    admin_token=remote_sess.board_admin_token,
                    hook_token=remote_sess.default_hook_token,
                    board_id=resolved_board_id,
                    worker_tokens=worker_tok_map,
                )
                _execute_units(affordance)
                aff_stats = affordance.snapshot_telemetry()
            remote_session_meta["scoped_tokens_minted"] = remote_sess.scoped_tokens_minted
            remote_session_meta["scoped_tokens_revoked"] = remote_sess.scoped_tokens_revoked
            remote_session_meta["scoped_tokens_revoked_count"] = remote_sess.scoped_tokens_revoked_count
        elif use_pillars:
            with BuildSwarmBoardServer(repo, rcu_store=rcu_store) as srv:
                affordance = BuildAffordanceClient(
                    srv.base_url,
                    admin_token=srv.admin_token,
                    hook_token=srv.hook_token,
                )
                _execute_units(affordance)
                lock_stats = srv.lock_wait_stats()
                aff_stats = affordance.snapshot_telemetry()
        else:
            _execute_units(None)

        # Merge all worker branches cleanly into a dedicated integration worktree.
        _run_git(repo, "worktree", "add", "-b", integration_branch, str(integration_dir), base_sha)
        _link_worktree_node_modules(repo, integration_dir)
        by_unit = {r["unit_id"]: r for r in worker_results}
        for unit in build_plan.units:
            wres = by_unit.get(unit.unit_id) or {}
            branch = str(wres.get("branch") or "")
            commit_sha = str(wres.get("commit_sha") or base_sha)
            if not branch or commit_sha == base_sha:
                merge_results.append({"unit_id": unit.unit_id, "merged": True, "skipped": True})
                continue
            mproc = _run_git(
                integration_dir,
                "-c",
                "merge.conflictStyle=diff3",
                "-c",
                "user.name=Swarm Integrator",
                "-c",
                "user.email=paprika-swarm@local",
                "merge",
                "--no-ff",
                "--no-edit",
                branch,
            )
            if mproc.returncode != 0:
                # Automatically drop binary add/add conflicts restricted to Python bytecode/cache artifacts
                # (e.g. if an external branch committed __pycache__/*.pyc in a .gitignore-free repo).
                unmerged_pre = _run_git(integration_dir, "diff", "--name-only", "--diff-filter=U", "-z")
                unmerged_paths = [p for p in unmerged_pre.stdout.split("\0") if p]
                bytecode_conflicts = [p for p in unmerged_paths if _is_bytecode_artifact_path(p)]
                if bytecode_conflicts:
                    _run_git(integration_dir, "rm", "-rf", "--ignore-unmatch", "--", *bytecode_conflicts)
                    unmerged_after_bc = _run_git(integration_dir, "diff", "--name-only", "--diff-filter=U", "-z")
                    if not any(p for p in unmerged_after_bc.stdout.split("\0") if p):
                        cproc = _run_git(
                            integration_dir,
                            "-c",
                            "user.name=Swarm Integrator",
                            "-c",
                            "user.email=paprika-swarm@local",
                            "commit",
                            "--no-edit",
                        )
                        if cproc.returncode == 0:
                            merge_results.append({
                                "unit_id": unit.unit_id,
                                "merged": True,
                                "skipped": False,
                                "bytecode_conflicts_dropped": bytecode_conflicts,
                            })
                            continue
                conflict_paths = list_conflict_marker_paths(integration_dir)
                ast_res = (
                    try_ast_disjoint_merge(integration_dir, conflict_paths)
                    if conflict_paths
                    else {"resolved_paths": [], "remaining_paths": ["<unknown>"], "hunks_folded": 0}
                )
                unmerged = _run_git(integration_dir, "diff", "--name-only", "--diff-filter=U")
                dup_barrel_exports = {
                    rp: _duplicate_js_ts_barrel_exports(
                        rp, (integration_dir / rp).read_text(encoding="utf-8", errors="replace")
                    )
                    for rp in (ast_res.get("resolved_paths") or ())
                    if (integration_dir / rp).is_file()
                }
                dup_barrel_exports = {k: v for k, v in dup_barrel_exports.items() if v}
                if not ast_res.get("remaining_paths") and not unmerged.stdout.strip() and not dup_barrel_exports:
                    cproc = _run_git(
                        integration_dir,
                        "-c",
                        "user.name=Swarm Integrator",
                        "-c",
                        "user.email=paprika-swarm@local",
                        "commit",
                        "--no-edit",
                    )
                    if cproc.returncode == 0:
                        merge_results.append({
                            "unit_id": unit.unit_id,
                            "merged": True,
                            "skipped": False,
                            "barrel_merge_resolved": True,
                            "resolved_paths": list(ast_res.get("resolved_paths") or ()),
                            "hunks_folded": int(ast_res.get("hunks_folded") or 0),
                        })
                        continue
                _run_git(integration_dir, "merge", "--abort")
                merge_results.append({
                    "unit_id": unit.unit_id,
                    "merged": False,
                    "error": (mproc.stderr or mproc.stdout).strip()[:400],
                })
            else:
                merge_results.append({"unit_id": unit.unit_id, "merged": True, "skipped": False})

        # Run composed integration suite on the merged integration worktree.
        integration_commit = _run_git(integration_dir, "rev-parse", "HEAD").stdout.strip()
        all_merged = all(m.get("merged") for m in merge_results)
        no_worker_errors = not any(r.get("error") for r in worker_results)
        unfinished_units = [
            u.unit_id
            for u in build_plan.units
            if u.owned_files and str((by_unit.get(u.unit_id) or {}).get("commit_sha") or base_sha) == base_sha
        ]
        if build_plan.integration_commands:
            for cmd in build_plan.integration_commands:
                integration_checks.append(
                    _run_shell_check(cmd, cwd=integration_dir, python_bin=python_bin)
                )
        visual_smoke = run_visual_smoke_check(build_plan.visual_check, workdir=integration_dir)

        worker_checks_ok = bool(build_plan.integration_commands) or all(
            r.get("last_check_passed") is not False for r in worker_results
        )
        composed_passed = (
            all_merged
            and no_worker_errors
            and not unfinished_units
            and worker_checks_ok
            and all(c.get("passed") for c in integration_checks)
            and visual_smoke.passed
        )

        total_worker_tokens = sum(int(r.get("worker_tokens") or 0) for r in worker_results)
        total_rcu_reads = sum(int(r.get("rcu_read_hits") or 0) for r in worker_results)
        total_rcu_overlays = sum(int(r.get("rcu_check_overlays") or 0) for r in worker_results)
        total_rcu_publishes = sum(int(r.get("rcu_publishes") or 0) for r in worker_results)
        total_witnesses = sum(int(r.get("witness_deliveries") or 0) for r in worker_results)

        barrel_merges_resolved = sum(1 for m in merge_results if m.get("barrel_merge_resolved"))
        notif_per_worker = round(float(aff_stats.get("notification_tokens") or 0) / max(1, n_workers), 2)
        telemetry = {
            **aff_stats,
            "notification_tokens_per_worker": notif_per_worker,
            "barrel_merges_resolved": barrel_merges_resolved,
            "lock_wait_acquisitions": lock_stats["acquisitions"],
            "lock_wait_p50_ms": lock_stats["p50_ms"],
            "lock_wait_p95_ms": lock_stats["p95_ms"],
            "lock_wait_max_ms": lock_stats["max_ms"],
            "worker_tokens": total_worker_tokens,
            "rcu_read_hits": total_rcu_reads,
            "rcu_check_overlays": total_rcu_overlays,
            "rcu_publishes": total_rcu_publishes,
            "witness_deliveries": total_witnesses,
            "cleanliness_violations": len(cleanliness_violations),
        }
        if remote_mode:
            any_remote = next(iter(per_unit_rcu.values()))[1] if per_unit_rcu else None
            telemetry["coordinator_url"] = remote_session_meta["coordinator_url"]
            telemetry["board_id"] = remote_session_meta["board_id"]
            telemetry["scoped_tokens_minted"] = remote_session_meta["scoped_tokens_minted"]
            telemetry["scoped_tokens_revoked"] = remote_session_meta["scoped_tokens_revoked"]
            telemetry["scoped_tokens_revoked_count"] = remote_session_meta["scoped_tokens_revoked_count"]
            telemetry["remote_rcu_telemetry"] = (
                any_remote.snapshot_telemetry() if any_remote is not None else {}
            )

        return BuildSwarmResult(
            arm=arm,
            plan_id=build_plan.plan_id,
            n_workers=n_workers,
            composed_passed=composed_passed,
            integration_checks=tuple(integration_checks),
            visual_smoke=visual_smoke,
            worker_results=tuple(sorted(worker_results, key=lambda r: str(r.get("unit_id")))),
            merge_results=tuple(merge_results),
            cleanliness_violations=tuple(cleanliness_violations),
            telemetry=telemetry,
            wall_time_s=time.monotonic() - t_start,
            external_api_spend_usd=0.0,
            integration_branch=integration_branch if (keep_integration_worktree or (keep_integration_branch and composed_passed)) else "",
            integration_commit=integration_commit if (keep_integration_worktree or (keep_integration_branch and composed_passed)) else "",
        )
    finally:
        for handle in handles.values():
            try:
                backend.destroy(handle)
            except Exception:
                pass
            if getattr(handle, "branch", ""):
                try:
                    _run_git(repo, "branch", "-D", str(handle.branch))
                except Exception:
                    pass
        if not keep_integration_worktree and integration_dir.exists():
            _run_git(repo, "worktree", "remove", "--force", str(integration_dir))
            shutil.rmtree(integration_dir, ignore_errors=True)
            if not (keep_integration_branch and composed_passed):
                _run_git(repo, "branch", "-D", integration_branch)
        if rcu_dir.exists():
            shutil.rmtree(rcu_dir, ignore_errors=True)
        for _ustore, _uclient, cdir in per_unit_rcu.values():
            if cdir.exists():
                shutil.rmtree(cdir, ignore_errors=True)
