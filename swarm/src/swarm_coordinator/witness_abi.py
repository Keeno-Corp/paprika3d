"""Pillar 2: Executable Counterfactual Witnesses + Early-Cutoff ABI Epochs.

Replaces synthetic sentinel perturbation and prose behavioral guessing with:
1. Deterministic ABI surface hashing via ``symbols.py:extract_file_surface``
   (``compute_abi_surface`` / ``diff_abi_surfaces``) so private body-only
   refactors that preserve ABI and observed behavior mark ``early_cutoff=True``
   and emit zero downstream notifications (0 FP).
2. Real-input tracing during the provider's own passing test run, replayed
   against ``base_sha`` in an isolated subprocess, publishing ONLY diverging
   ``(symbol, x*, base_out, peer_out)`` witnesses with bounded deterministic
   serialization completely outside ``DecisionBoardSlot.lock``.
3. Lock-free per-worker read-set tracking ``(path, abi_hash, effective_epoch)``
   for write-after-read skew detection.
"""

from __future__ import annotations

import ast
import base64
from dataclasses import dataclass, field, replace
import difflib
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterable, Mapping, Sequence

from swarm_coordinator.subprocess_priority import deprioritize_command

from swarm_coordinator.git_snoop import resolve_repo_context
from swarm_coordinator.rcu_overlay import RCU_MANIFEST_ENV, RCU_SITE_DIR, _normalize_rel_path, _run_git
from swarm_coordinator.symbols import (
    ABIDiff,
    ABISurface,
    compute_abi_surface,
    diff_abi_surfaces,
)
from swarm_coordinator.ts_extractor import extract_ts_surface, is_ts_source_path

WITNESS_ENV_ENABLED = "SWARM_WITNESS_ABI"
WITNESS_TRACE_SPEC_ENV = "SWARM_WITNESS_TRACE_SPEC"

MAX_TRACED_CALLS_PER_SYMBOL = 16
MAX_WITNESSES_PER_SYMBOL = 4
MAX_WITNESSES_PER_FILE = 12
MAX_VALUE_DEPTH = 4
MAX_SEQ_ITEMS = 32
MAX_REPLAY_STR_CHARS = 4096
MAX_REPLAY_BYTES_LEN = 4096
MAX_DISPLAY_CHARS = 120
MAX_WITNESS_JSON_BYTES = 1024
MAX_CONTRACT_DELTA_DIFF_LINES = 60
MAX_CONTRACT_DELTA_DIFF_CHARS = 1800
DEFAULT_REPLAY_TIMEOUT_S = 8.0

_TEST_PATH_PREFIXES = ("test/", "tests/")


def witness_abi_enabled_from_env() -> bool:
    raw = os.environ.get(WITNESS_ENV_ENABLED, "").strip().lower()
    if raw:
        return raw in ("1", "true", "yes", "on")
    # Default-on whenever Pillar 1 RCU overlay is enabled.
    return os.environ.get("SWARM_RCU_OVERLAY", "").strip().lower() in ("1", "true", "yes", "on")


def _is_test_rel_path(rel_posix: str) -> bool:
    norm = _normalize_rel_path(rel_posix)
    if norm.startswith(_TEST_PATH_PREFIXES):
        return True
    parts = norm.split("/")
    if any(p in ("test", "tests", "__tests__") for p in parts[:-1]):
        return True
    fname = parts[-1] if parts else ""
    return (
        fname.startswith("test_")
        or fname.endswith(
            (
                "_test.py",
                ".test.ts",
                ".test.tsx",
                ".spec.ts",
                ".spec.tsx",
                ".test.mts",
                ".spec.mts",
                ".test.js",
                ".test.jsx",
                ".spec.js",
                ".spec.jsx",
            )
        )
        or fname == "conftest.py"
    )


def _git_show_text(repo_root: Path, rev: str, rel_posix: str) -> str | None:
    if not rev:
        return None
    proc = _run_git(repo_root, "show", f"{rev}:{rel_posix}")
    if proc.returncode != 0:
        return None
    return proc.stdout


def _resolve_base_sha(worktree: Path, base_sha: str | None = None) -> str:
    if base_sha and base_sha.strip():
        return base_sha.strip()
    proc = _run_git(worktree, "rev-parse", "HEAD")
    return proc.stdout.strip() if proc.returncode == 0 else ""


# ---------------------------------------------------------------------------
# Deterministic, bounded canonical value serialization
# ---------------------------------------------------------------------------


def encode_value(value: Any, *, depth: int = 0) -> tuple[Any, bool]:
    """Deterministically encode ``value`` into bounded JSON-safe form.

    Returns ``(encoded, replayable)`` where ``replayable`` is True when
    ``decode_value(encoded)`` reconstructs an equivalent Python value.
    """
    if value is None or isinstance(value, (bool, int)):
        return value, True
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return {"__t__": "float", "v": str(value)}, True
        return value, True
    if isinstance(value, str):
        if len(value) > MAX_REPLAY_STR_CHARS:
            return {
                "__t__": "str_trunc",
                "head": value[:256],
                "len": len(value),
                "sha256": hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:16],
            }, False
        return value, True
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
        tag = "bytes" if isinstance(value, bytes) else "bytearray"
        if len(raw) > MAX_REPLAY_BYTES_LEN:
            return {
                "__t__": f"{tag}_trunc",
                "head_b64": base64.b64encode(raw[:256]).decode("ascii"),
                "len": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest()[:16],
            }, False
        return {"__t__": tag, "b64": base64.b64encode(raw).decode("ascii")}, True
    if depth >= MAX_VALUE_DEPTH:
        return {"__t__": "depth_limit", "cls": type(value).__qualname__}, False
    if isinstance(value, list):
        truncated = len(value) > MAX_SEQ_ITEMS
        items = []
        replayable = not truncated
        for item in value[:MAX_SEQ_ITEMS]:
            enc, ok = encode_value(item, depth=depth + 1)
            items.append(enc)
            replayable = replayable and ok
        if truncated:
            return {"__t__": "list_trunc", "items": items, "len": len(value)}, False
        return items, replayable
    if isinstance(value, tuple):
        truncated = len(value) > MAX_SEQ_ITEMS
        items = []
        replayable = not truncated
        for item in value[:MAX_SEQ_ITEMS]:
            enc, ok = encode_value(item, depth=depth + 1)
            items.append(enc)
            replayable = replayable and ok
        if truncated:
            return {"__t__": "tuple_trunc", "items": items, "len": len(value)}, False
        return {"__t__": "tuple", "items": items}, replayable
    if isinstance(value, (set, frozenset)):
        tag = "frozenset" if isinstance(value, frozenset) else "set"
        truncated = len(value) > MAX_SEQ_ITEMS
        encoded_items = []
        replayable = not truncated
        for item in value:
            enc, ok = encode_value(item, depth=depth + 1)
            encoded_items.append((json.dumps(enc, sort_keys=True, separators=(",", ":")), enc))
            replayable = replayable and ok
        encoded_items.sort(key=lambda pair: pair[0])
        items = [enc for _, enc in encoded_items[:MAX_SEQ_ITEMS]]
        if truncated:
            return {"__t__": f"{tag}_trunc", "items": items, "len": len(value)}, False
        return {"__t__": tag, "items": items}, replayable
    if isinstance(value, dict):
        truncated = len(value) > MAX_SEQ_ITEMS
        encoded_pairs = []
        replayable = not truncated
        for k, v in value.items():
            ek, ok_k = encode_value(k, depth=depth + 1)
            ev, ok_v = encode_value(v, depth=depth + 1)
            key_s = json.dumps(ek, sort_keys=True, separators=(",", ":"))
            encoded_pairs.append((key_s, [ek, ev]))
            replayable = replayable and ok_k and ok_v
        encoded_pairs.sort(key=lambda pair: pair[0])
        items = [pair for _, pair in encoded_pairs[:MAX_SEQ_ITEMS]]
        if truncated:
            return {"__t__": "dict_trunc", "items": items, "len": len(value)}, False
        return {"__t__": "dict", "items": items}, replayable

    # Custom objects (e.g. Color returned by Color.theme): deterministic attribute snapshot.
    cls = type(value)
    cls_name = f"{cls.__module__}.{cls.__qualname__}"
    attrs: dict[str, Any] = {}
    raw_dict = getattr(value, "__dict__", None)
    if isinstance(raw_dict, dict):
        for k in sorted(raw_dict.keys(), key=str)[:MAX_SEQ_ITEMS]:
            if not isinstance(k, str):
                continue
            enc, _ = encode_value(raw_dict[k], depth=depth + 1)
            attrs[k] = enc
    else:
        slots = getattr(cls, "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for slot_name in sorted(str(s) for s in slots)[:MAX_SEQ_ITEMS]:
            if hasattr(value, slot_name):
                try:
                    enc, _ = encode_value(getattr(value, slot_name), depth=depth + 1)
                    attrs[slot_name] = enc
                except Exception:
                    pass
    if attrs:
        return {"__t__": "obj", "cls": cls_name, "attrs": attrs}, False
    return {"__t__": "unserializable", "cls": cls_name}, False


def decode_value(encoded: Any) -> Any:
    """Reconstruct a Python value from ``encode_value`` output (when replayable)."""
    if encoded is None or isinstance(encoded, (bool, int, float, str)):
        return encoded
    if isinstance(encoded, list):
        return [decode_value(item) for item in encoded]
    if isinstance(encoded, dict):
        tag = encoded.get("__t__")
        if tag == "float":
            return float(encoded["v"])
        if tag == "bytes":
            return base64.b64decode(encoded["b64"].encode("ascii"))
        if tag == "bytearray":
            return bytearray(base64.b64decode(encoded["b64"].encode("ascii")))
        if tag == "tuple":
            return tuple(decode_value(item) for item in encoded.get("items", []))
        if tag == "set":
            return {decode_value(item) for item in encoded.get("items", [])}
        if tag == "frozenset":
            return frozenset(decode_value(item) for item in encoded.get("items", []))
        if tag == "dict":
            return {decode_value(k): decode_value(v) for k, v in encoded.get("items", [])}
    return encoded


def format_compact_value(encoded: Any, *, max_chars: int = MAX_DISPLAY_CHARS) -> str:
    """Format an encoded value as a deterministic, compact human-readable literal."""
    if encoded is None or isinstance(encoded, (bool, int, float)):
        text = repr(encoded)
    elif isinstance(encoded, str):
        text = repr(encoded)
    elif isinstance(encoded, list):
        inner = ", ".join(format_compact_value(x, max_chars=48) for x in encoded[:6])
        if len(encoded) > 6:
            inner += f", ...({len(encoded)})"
        text = f"[{inner}]"
    elif isinstance(encoded, dict):
        tag = encoded.get("__t__")
        if tag == "float":
            text = str(encoded.get("v"))
        elif tag in ("bytes", "bytearray"):
            raw = base64.b64decode(encoded["b64"].encode("ascii"))
            if len(raw) > 24:
                text = f"{repr(raw[:16])}...({len(raw)}B)"
            else:
                text = repr(raw)
        elif tag == "tuple":
            items = encoded.get("items", [])
            inner = ", ".join(format_compact_value(x, max_chars=48) for x in items[:6])
            if len(items) == 1:
                inner += ","
            text = f"({inner})"
        elif tag == "dict":
            pairs = encoded.get("items", [])
            inner = ", ".join(
                f"{format_compact_value(k, max_chars=24)}: {format_compact_value(v, max_chars=32)}"
                for k, v in pairs[:4]
            )
            if len(pairs) > 4:
                inner += f", ...({len(pairs)})"
            text = "{" + inner + "}"
        elif tag in ("set", "frozenset"):
            items = encoded.get("items", [])
            inner = ", ".join(format_compact_value(x, max_chars=32) for x in items[:4])
            text = "{" + inner + "}"
        elif tag == "obj":
            short_cls = str(encoded.get("cls") or "obj").rsplit(".", 1)[-1]
            attrs = encoded.get("attrs") or {}
            shown = ", ".join(
                f"{k}={format_compact_value(v, max_chars=32)}"
                for k, v in list(attrs.items())[:3]
            )
            text = f"{short_cls}({shown})"
        elif "__exc__" in encoded:
            msg = str(encoded.get("msg") or "")
            text = f"raises {encoded['__exc__']}({msg[:48]!r})" if msg else f"raises {encoded['__exc__']}"
        else:
            text = json.dumps(encoded, sort_keys=True, separators=(",", ":"))
    else:
        text = repr(encoded)
    if len(text) > max_chars:
        return text[: max_chars - 3] + "..."
    return text


def _extract_sequence_payload(encoded: Any) -> tuple[str, str | bytes, int, bool] | None:
    """Return ``(kind, seq, total_len, is_truncated_encoding)`` for str/bytes encoded values."""
    if isinstance(encoded, str):
        return ("str", encoded, len(encoded), False)
    if isinstance(encoded, (bytes, bytearray)):
        raw = bytes(encoded)
        return ("bytes", raw, len(raw), False)
    if isinstance(encoded, Mapping):
        tag = encoded.get("__t__")
        if tag in ("bytes", "bytearray") and isinstance(encoded.get("b64"), str):
            try:
                raw = base64.b64decode(encoded["b64"].encode("ascii"))
                return ("bytes", raw, len(raw), False)
            except Exception:
                return None
        if tag == "str_trunc" and isinstance(encoded.get("head"), str):
            head = encoded["head"]
            return ("str", head, int(encoded.get("len") or len(head)), True)
        if tag in ("bytes_trunc", "bytearray_trunc") and isinstance(encoded.get("head_b64"), str):
            try:
                raw = base64.b64decode(encoded["head_b64"].encode("ascii"))
                return ("bytes", raw, int(encoded.get("len") or len(raw)), True)
            except Exception:
                return None
    return None


def _format_windowed_slice(
    seq: str | bytes,
    *,
    total_len: int,
    diff_idx: int,
    kind: str,
    max_chars: int,
) -> str:
    """Format a compact window of ``seq`` around ``diff_idx`` within ``max_chars``."""
    unit = "B" if kind == "bytes" else "c"
    lead = 8 if kind == "bytes" else 12
    tail = 24 if kind == "bytes" else 48
    start = max(0, diff_idx - lead)
    end = min(len(seq), diff_idx + tail)
    min_end = min(len(seq), diff_idx + 1)

    def _render(s: int, e: int) -> str:
        prefix = f"...@{diff_idx}:" if s > 0 else ""
        trailing = "..." if e < total_len else ""
        return f"{prefix}{repr(seq[s:e])}{trailing}({total_len}{unit})"

    rendered = _render(start, end)
    while len(rendered) > max_chars and end > min_end:
        end = max(min_end, end - max(1, (end - min_end) // 2))
        rendered = _render(start, end)
    while len(rendered) > max_chars and start < diff_idx:
        start = min(diff_idx, start + max(1, (diff_idx - start) // 2))
        rendered = _render(start, end)
    if len(rendered) > max_chars:
        return rendered[: max_chars - 3] + "..."
    return rendered


def format_compact_output_pair(
    base_out: Any,
    peer_out: Any,
    *,
    max_chars: int = MAX_DISPLAY_CHARS,
) -> tuple[str, str]:
    """Format ``(base_out, peer_out)``, windowing long str/bytes around their first diff."""
    base_payload = _extract_sequence_payload(base_out)
    peer_payload = _extract_sequence_payload(peer_out)
    if base_payload is not None and peer_payload is not None and base_payload[0] == peer_payload[0]:
        kind, base_seq, base_total, base_trunc = base_payload
        _, peer_seq, peer_total, peer_trunc = peer_payload
        min_len = min(len(base_seq), len(peer_seq))
        diff_idx = 0
        while diff_idx < min_len and base_seq[diff_idx] == peer_seq[diff_idx]:
            diff_idx += 1
        would_truncate = (
            (kind == "bytes" and max(base_total, peer_total) > 24)
            or (
                kind == "str"
                and (
                    base_trunc
                    or peer_trunc
                    or len(repr(base_seq)) > max_chars
                    or len(repr(peer_seq)) > max_chars
                )
            )
        )
        if would_truncate and diff_idx >= 16 and (diff_idx < len(base_seq) or diff_idx < len(peer_seq)):
            return (
                _format_windowed_slice(
                    base_seq,
                    total_len=base_total,
                    diff_idx=diff_idx,
                    kind=kind,
                    max_chars=max_chars,
                ),
                _format_windowed_slice(
                    peer_seq,
                    total_len=peer_total,
                    diff_idx=diff_idx,
                    kind=kind,
                    max_chars=max_chars,
                ),
            )
    return (
        format_compact_value(base_out, max_chars=max_chars),
        format_compact_value(peer_out, max_chars=max_chars),
    )


def format_compact_witness(
    symbol: str,
    args: Sequence[Any],
    kwargs: Mapping[str, Any],
    base_out: Any,
    peer_out: Any,
    *,
    max_value_chars: int = MAX_DISPLAY_CHARS,
) -> str:
    """Format a compact ``call: base=... -> peer=...`` witness with first-diff windowing."""
    call_str = format_call_expr(symbol, args, kwargs)
    base_fmt, peer_fmt = format_compact_output_pair(base_out, peer_out, max_chars=max_value_chars)
    return f"{call_str}: base={base_fmt} -> peer={peer_fmt}"


def format_call_expr(symbol: str, args: Sequence[Any], kwargs: Mapping[str, Any]) -> str:
    parts = [format_compact_value(a, max_chars=48) for a in args]
    for k in sorted(kwargs.keys()):
        parts.append(f"{k}={format_compact_value(kwargs[k], max_chars=48)}")
    call = f"{symbol}({', '.join(parts)})"
    if len(call) > 140:
        return call[:137] + "..."
    return call


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CounterfactualWitness:
    """Single diverging executable counterfactual witness `(symbol, x*, base_out, peer_out)`."""

    path: str
    symbol: str
    args: tuple[Any, ...]
    kwargs: Mapping[str, Any]
    base_outcome: str  # "return" | "exception"
    base_out: Any
    peer_outcome: str  # "return" | "exception"
    peer_out: Any
    witness_hash: str
    compact: str

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "path": self.path,
            "symbol": self.symbol,
            "args": list(self.args),
            "kwargs": dict(self.kwargs),
            "base_outcome": self.base_outcome,
            "base_out": self.base_out,
            "peer_outcome": self.peer_outcome,
            "peer_out": self.peer_out,
            "witness_hash": self.witness_hash,
            "compact": self.compact,
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        if len(raw.encode("utf-8")) > MAX_WITNESS_JSON_BYTES:
            # Enforce bounded witness size while preserving deterministic summary.
            payload["args"] = [format_compact_value(a, max_chars=64) for a in self.args[:4]]
            payload["kwargs"] = {
                k: format_compact_value(v, max_chars=64) for k, v in list(sorted(self.kwargs.items()))[:4]
            }
            base_fmt, peer_fmt = format_compact_output_pair(self.base_out, self.peer_out, max_chars=96)
            payload["base_out"] = base_fmt
            payload["peer_out"] = peer_fmt
        return payload

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CounterfactualWitness:
        return cls(
            path=str(data.get("path") or ""),
            symbol=str(data.get("symbol") or ""),
            args=tuple(data.get("args") or ()),
            kwargs=dict(data.get("kwargs") or {}),
            base_outcome=str(data.get("base_outcome") or "return"),
            base_out=data.get("base_out"),
            peer_outcome=str(data.get("peer_outcome") or "return"),
            peer_out=data.get("peer_out"),
            witness_hash=str(data.get("witness_hash") or ""),
            compact=str(data.get("compact") or ""),
        )


@dataclass(frozen=True)
class FileWitnessABIEntry:
    """Published per-file ABI epoch and diverging counterfactual witnesses."""

    path: str
    agent_id: str
    generation: int
    base_sha: str
    file_abi_hash: str
    base_abi_hash: str
    symbol_abi_hashes: Mapping[str, str]
    abi_changed: bool
    abi_changed_symbols: tuple[str, ...]
    added_symbols: tuple[str, ...]
    removed_symbols: tuple[str, ...]
    early_cutoff: bool
    effective_epoch: int
    traced_calls: int
    replayed_calls: int
    diverging_witnesses: tuple[CounterfactualWitness, ...] = ()
    body_hash: str = ""
    contract_delta_diff: str = ""
    symbol_agents: Mapping[str, str] = field(default_factory=dict)
    agent_content_hashes: Mapping[str, str] = field(default_factory=dict)
    modified_body_symbols: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "agent_id": self.agent_id,
            "generation": self.generation,
            "base_sha": self.base_sha,
            "file_abi_hash": self.file_abi_hash,
            "base_abi_hash": self.base_abi_hash,
            "body_hash": self.body_hash,
            "contract_delta_diff": self.contract_delta_diff,
            "symbol_abi_hashes": dict(sorted(self.symbol_abi_hashes.items())),
            "symbol_agents": dict(sorted(self.symbol_agents.items())),
            "agent_content_hashes": dict(sorted(self.agent_content_hashes.items())),
            "abi_changed": self.abi_changed,
            "abi_changed_symbols": list(self.abi_changed_symbols),
            "added_symbols": list(self.added_symbols),
            "removed_symbols": list(self.removed_symbols),
            "modified_body_symbols": list(self.modified_body_symbols),
            "early_cutoff": self.early_cutoff,
            "effective_epoch": self.effective_epoch,
            "traced_calls": self.traced_calls,
            "replayed_calls": self.replayed_calls,
            "diverging_witnesses": [w.to_dict() for w in self.diverging_witnesses],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FileWitnessABIEntry:
        raw_w = data.get("diverging_witnesses")
        witnesses = tuple(
            CounterfactualWitness.from_dict(item)
            for item in (raw_w if isinstance(raw_w, list) else [])
            if isinstance(item, Mapping)
        )
        return cls(
            path=str(data.get("path") or ""),
            agent_id=str(data.get("agent_id") or ""),
            generation=int(data.get("generation") or 0),
            base_sha=str(data.get("base_sha") or ""),
            file_abi_hash=str(data.get("file_abi_hash") or ""),
            base_abi_hash=str(data.get("base_abi_hash") or ""),
            symbol_abi_hashes=dict(data.get("symbol_abi_hashes") or {}),
            abi_changed=bool(data.get("abi_changed", False)),
            abi_changed_symbols=tuple(data.get("abi_changed_symbols") or ()),
            added_symbols=tuple(data.get("added_symbols") or ()),
            removed_symbols=tuple(data.get("removed_symbols") or ()),
            early_cutoff=bool(data.get("early_cutoff", False)),
            effective_epoch=int(data.get("effective_epoch") or 0),
            traced_calls=int(data.get("traced_calls") or 0),
            replayed_calls=int(data.get("replayed_calls") or 0),
            diverging_witnesses=witnesses,
            body_hash=str(data.get("body_hash") or ""),
            contract_delta_diff=str(data.get("contract_delta_diff") or ""),
            symbol_agents=dict(data.get("symbol_agents") or {}),
            agent_content_hashes=dict(data.get("agent_content_hashes") or {}),
            modified_body_symbols=tuple(data.get("modified_body_symbols") or ()),
        )


@dataclass(frozen=True)
class WitnessABIPublishResult:
    published: bool
    generation: int
    entries: Mapping[str, FileWitnessABIEntry]
    early_cutoff_paths: tuple[str, ...]
    notifying_paths: tuple[str, ...]
    total_traced_calls: int
    total_replayed_calls: int
    total_diverging_witnesses: int
    latency_ms: float


# ---------------------------------------------------------------------------
# Trace spec preparation + isolated base_sha replay subprocess
# ---------------------------------------------------------------------------


def _python_symbol_line_spans(source: str) -> dict[str, tuple[int, int]]:
    """Map top-level Python symbols and ``Class.method`` names to 1-based ``(start, end)`` lines."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    spans: dict[str, tuple[int, int]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            end = int(getattr(node, "end_lineno", None) or node.lineno)
            spans[node.name] = (start, end)
            if isinstance(node, ast.ClassDef):
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        c_start = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                        c_end = int(getattr(child, "end_lineno", None) or child.lineno)
                        spans[f"{node.name}.{child.name}"] = (c_start, c_end)
    return spans


def _ts_symbol_line_spans(rel_path: str, source: str) -> dict[str, tuple[int, int]]:
    """Map TS/TSX top-level symbols and ``Class.method`` names to 1-based ``(start, end)`` lines."""
    ts_surf = extract_ts_surface(rel_path, source)
    return {s.name: (s.start_line, s.end_line) for s in ts_surf.symbols}


def compute_ast_scoped_contract_diff(
    rel_path: str,
    base_text: str | None,
    peer_text: str | None,
    target_symbols: Sequence[str] = (),
    *,
    max_lines: int = MAX_CONTRACT_DELTA_DIFF_LINES,
    max_chars: int = MAX_CONTRACT_DELTA_DIFF_CHARS,
) -> str:
    """Compute a compact, deterministic AST-scoped unified diff for changed/witnessed symbols.

    Capped strictly at ``<= max_lines`` lines and ``<= max_chars`` characters so callers
    receive the provider's changed contract logic without blowing notification token budgets.
    """
    if base_text is None or peer_text is None or base_text == peer_text:
        return ""
    if max_lines <= 0 or max_chars <= 0:
        return ""

    base_lines = base_text.splitlines()
    peer_lines = peer_text.splitlines()
    raw_diff_lines: list[str] = []

    if (rel_path.endswith(".py") or is_ts_source_path(rel_path)) and target_symbols:
        if rel_path.endswith(".py"):
            base_spans = _python_symbol_line_spans(base_text)
            peer_spans = _python_symbol_line_spans(peer_text)
        else:
            base_spans = _ts_symbol_line_spans(rel_path, base_text)
            peer_spans = _ts_symbol_line_spans(rel_path, peer_text)
        sym_set = {str(s) for s in target_symbols if s}
        # Prefer method-level diffs over dumping an entire enclosing class when specific methods changed.
        classes_with_method_targets = {s.split(".", 1)[0] for s in sym_set if "." in s}
        selected: list[str] = []
        for sym in sorted(sym_set):
            if sym in classes_with_method_targets and "." not in sym:
                b_span = base_spans.get(sym)
                p_span = peer_spans.get(sym)
                if b_span is not None and p_span is not None:
                    def _decl_header_slice(lines_src: list[str], span: tuple[int, int]) -> list[str]:
                        start = max(0, span[0] - 1)
                        end = min(len(lines_src), span[1])
                        hdr: list[str] = []
                        found_decl = False
                        decl_terminator = "{" if is_ts_source_path(rel_path) else ":"
                        for ln in lines_src[start:end]:
                            hdr.append(ln)
                            if not found_decl:
                                if re.match(
                                    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:const\s+)?(?:class|interface|enum)\s+",
                                    ln,
                                ):
                                    found_decl = True
                            if found_decl and (decl_terminator in ln or len(hdr) >= 8):
                                return hdr
                        return hdr if found_decl else []

                    b_hdr = _decl_header_slice(base_lines, b_span)
                    p_hdr = _decl_header_slice(peer_lines, p_span)
                    if b_hdr != p_hdr:
                        raw_diff_lines.extend(
                            difflib.unified_diff(
                                b_hdr,
                                p_hdr,
                                fromfile=f"a/{rel_path}:{sym}",
                                tofile=f"b/{rel_path}:{sym}",
                                n=1,
                                lineterm="",
                            )
                        )
                continue
            if sym in base_spans or sym in peer_spans:
                selected.append(sym)
        for sym in selected:
            b_span = base_spans.get(sym)
            p_span = peer_spans.get(sym)
            b_slice = base_lines[b_span[0] - 1 : b_span[1]] if b_span is not None else []
            p_slice = peer_lines[p_span[0] - 1 : p_span[1]] if p_span is not None else []
            if b_slice == p_slice:
                continue
            hunk = list(
                difflib.unified_diff(
                    b_slice,
                    p_slice,
                    fromfile=f"a/{rel_path}:{sym}",
                    tofile=f"b/{rel_path}:{sym}",
                    n=2,
                    lineterm="",
                )
            )
            raw_diff_lines.extend(hunk)

    if not raw_diff_lines:
        raw_diff_lines = list(
            difflib.unified_diff(
                base_lines,
                peer_lines,
                fromfile=f"a/{rel_path}",
                tofile=f"b/{rel_path}",
                n=2,
                lineterm="",
            )
        )

    if not raw_diff_lines:
        return ""

    out_lines: list[str] = []
    total_chars = 0
    truncated = False
    for idx, line in enumerate(raw_diff_lines):
        # Reserve room for a truncation marker line if more lines follow.
        next_len = len(line) + (1 if out_lines else 0)
        if len(out_lines) >= max_lines or (total_chars + next_len) > max_chars:
            truncated = True
            break
        out_lines.append(line)
        total_chars += next_len

    if truncated:
        remaining = max(1, len(raw_diff_lines) - len(out_lines))
        marker = f"# ... truncated ({remaining} more line(s)); read `{rel_path}` via read_file"
        while out_lines and (len(out_lines) >= max_lines or (total_chars + len(marker) + 1) > max_chars):
            popped = out_lines.pop()
            total_chars = sum(len(x) for x in out_lines) + max(0, len(out_lines) - 1)
        if len(marker) <= max_chars and max_lines >= 1:
            out_lines.append(marker)
        elif not out_lines:
            out_lines.append(marker[:max_chars])

    return "\n".join(out_lines)


def compute_trace_targets(
    worktree: Path | str,
    modified_paths: Sequence[str],
    *,
    base_sha: str | None = None,
) -> tuple[dict[str, list[str]], dict[str, ABIDiff], dict[str, ABISurface], str]:
    """Identify modified Python symbols to trace and compute ABI diffs against ``base_sha``."""
    root = Path(worktree).resolve()
    eff_base = _resolve_base_sha(root, base_sha)
    targets: dict[str, list[str]] = {}
    abi_diffs: dict[str, ABIDiff] = {}
    peer_surfaces: dict[str, ABISurface] = {}

    for raw_path in sorted({_normalize_rel_path(p) for p in modified_paths if p}):
        if not raw_path or _is_test_rel_path(raw_path):
            continue
        full = root / raw_path
        peer_text = full.read_text(encoding="utf-8", errors="replace") if full.is_file() else None
        base_text = _git_show_text(root, eff_base, raw_path) if eff_base else None
        base_surf = compute_abi_surface(raw_path, base_text)
        peer_surf = compute_abi_surface(raw_path, peer_text)
        diff = diff_abi_surfaces(base_surf, peer_surf, base_text=base_text, peer_text=peer_text)
        abi_diffs[raw_path] = diff
        peer_surfaces[raw_path] = peer_surf

        if raw_path.endswith(".py") and base_text is not None and peer_text is not None:
            # Trace any symbol whose body OR signature changed (and exists in base_sha).
            base_syms = set(base_surf.symbol_abi_hashes.keys())
            candidates = sorted(
                (set(diff.modified_body_symbols) | (set(diff.changed_abi_symbols) & base_syms))
            )
            if candidates:
                targets[raw_path] = candidates

    return targets, abi_diffs, peer_surfaces, eff_base


def build_witness_trace_env(
    base_env: Mapping[str, str],
    worktree: Path | str,
    targets: Mapping[str, Sequence[str]],
    *,
    max_calls_per_symbol: int = MAX_TRACED_CALLS_PER_SYMBOL,
) -> tuple[dict[str, str], Path | None, Path | None]:
    """Prepare ``(env, spec_path, trace_out_path)`` to trace ``targets`` during a provider test run."""
    env = dict(base_env)
    if not targets:
        return env, None, None
    root = Path(worktree).resolve()
    fd_out, out_name = tempfile.mkstemp(prefix=".swarm-witness-trace-out-", suffix=".json")
    os.close(fd_out)
    out_path = Path(out_name)

    spec_payload = {
        "worktree_root": str(root),
        "targets": {rel: list(syms) for rel, syms in sorted(targets.items())},
        "out_path": str(out_path),
        "max_calls_per_symbol": int(max_calls_per_symbol),
    }
    fd_spec, spec_name = tempfile.mkstemp(prefix=".swarm-witness-trace-spec-", suffix=".json")
    os.close(fd_spec)
    spec_path = Path(spec_name)
    spec_path.write_text(json.dumps(spec_payload, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    os.chmod(spec_path, stat.S_IRUSR | stat.S_IWUSR)

    site_dir = str(RCU_SITE_DIR)
    existing_pp = env.get("PYTHONPATH", "").strip()
    parts = [p for p in existing_pp.split(os.pathsep) if p]
    if site_dir not in parts:
        env["PYTHONPATH"] = f"{site_dir}{os.pathsep}{existing_pp}" if existing_pp else site_dir
    env[WITNESS_TRACE_SPEC_ENV] = str(spec_path)
    return env, spec_path, out_path


_REPLAY_RUNNER_CODE = r"""
import asyncio
import base64
import importlib
import inspect
import json
import math
import os
import sys

MAX_VALUE_DEPTH = 4
MAX_SEQ_ITEMS = 32
MAX_REPLAY_STR_CHARS = 4096
MAX_REPLAY_BYTES_LEN = 4096


def decode_value(encoded):
    if encoded is None or isinstance(encoded, (bool, int, float, str)):
        return encoded
    if isinstance(encoded, list):
        return [decode_value(item) for item in encoded]
    if isinstance(encoded, dict):
        tag = encoded.get("__t__")
        if tag == "float":
            return float(encoded["v"])
        if tag == "bytes":
            return base64.b64decode(encoded["b64"].encode("ascii"))
        if tag == "bytearray":
            return bytearray(base64.b64decode(encoded["b64"].encode("ascii")))
        if tag == "tuple":
            return tuple(decode_value(item) for item in encoded.get("items", []))
        if tag == "set":
            return {decode_value(item) for item in encoded.get("items", [])}
        if tag == "frozenset":
            return frozenset(decode_value(item) for item in encoded.get("items", []))
        if tag == "dict":
            return {decode_value(k): decode_value(v) for k, v in encoded.get("items", [])}
    return encoded


def encode_value(value, depth=0):
    import hashlib
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return {"__t__": "float", "v": str(value)}
        return value
    if isinstance(value, str):
        if len(value) > MAX_REPLAY_STR_CHARS:
            return {
                "__t__": "str_trunc",
                "head": value[:256],
                "len": len(value),
                "sha256": hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:16],
            }
        return value
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
        tag = "bytes" if isinstance(value, bytes) else "bytearray"
        if len(raw) > MAX_REPLAY_BYTES_LEN:
            return {
                "__t__": f"{tag}_trunc",
                "head_b64": base64.b64encode(raw[:256]).decode("ascii"),
                "len": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest()[:16],
            }
        return {"__t__": tag, "b64": base64.b64encode(raw).decode("ascii")}
    if depth >= MAX_VALUE_DEPTH:
        return {"__t__": "depth_limit", "cls": type(value).__qualname__}
    if isinstance(value, list):
        items = [encode_value(x, depth + 1) for x in value[:MAX_SEQ_ITEMS]]
        if len(value) > MAX_SEQ_ITEMS:
            return {"__t__": "list_trunc", "items": items, "len": len(value)}
        return items
    if isinstance(value, tuple):
        items = [encode_value(x, depth + 1) for x in value[:MAX_SEQ_ITEMS]]
        if len(value) > MAX_SEQ_ITEMS:
            return {"__t__": "tuple_trunc", "items": items, "len": len(value)}
        return {"__t__": "tuple", "items": items}
    if isinstance(value, (set, frozenset)):
        tag = "frozenset" if isinstance(value, frozenset) else "set"
        encoded_items = []
        for x in value:
            enc = encode_value(x, depth + 1)
            encoded_items.append((json.dumps(enc, sort_keys=True, separators=(",", ":")), enc))
        encoded_items.sort(key=lambda pair: pair[0])
        items = [enc for _, enc in encoded_items[:MAX_SEQ_ITEMS]]
        if len(value) > MAX_SEQ_ITEMS:
            return {"__t__": f"{tag}_trunc", "items": items, "len": len(value)}
        return {"__t__": tag, "items": items}
    if isinstance(value, dict):
        encoded_pairs = []
        for k, v in value.items():
            ek = encode_value(k, depth + 1)
            ev = encode_value(v, depth + 1)
            encoded_pairs.append((json.dumps(ek, sort_keys=True, separators=(",", ":")), [ek, ev]))
        encoded_pairs.sort(key=lambda pair: pair[0])
        items = [pair for _, pair in encoded_pairs[:MAX_SEQ_ITEMS]]
        if len(value) > MAX_SEQ_ITEMS:
            return {"__t__": "dict_trunc", "items": items, "len": len(value)}
        return {"__t__": "dict", "items": items}
    cls = type(value)
    cls_name = f"{cls.__module__}.{cls.__qualname__}"
    attrs = {}
    raw_dict = getattr(value, "__dict__", None)
    if isinstance(raw_dict, dict):
        for k in sorted(raw_dict.keys(), key=str)[:MAX_SEQ_ITEMS]:
            if isinstance(k, str):
                attrs[k] = encode_value(raw_dict[k], depth + 1)
    else:
        slots = getattr(cls, "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for s in sorted(str(x) for x in slots)[:MAX_SEQ_ITEMS]:
            if hasattr(value, s):
                try:
                    attrs[s] = encode_value(getattr(value, s), depth + 1)
                except Exception:
                    pass
    if attrs:
        return {"__t__": "obj", "cls": cls_name, "attrs": attrs}
    return {"__t__": "unserializable", "cls": cls_name}


def rel_to_module(worktree_root, rel_posix):
    norm = rel_posix.lstrip("/")
    if os.path.isdir(os.path.join(worktree_root, "src")) and norm.startswith("src/"):
        norm = norm[4:]
    if norm.endswith("/__init__.py"):
        return norm[:-len("/__init__.py")].replace("/", ".")
    if norm.endswith(".py"):
        return norm[:-3].replace("/", ".")
    return ""


def instantiate_receiver(cls, receiver_state):
    try:
        inst = cls()
    except Exception:
        inst = cls.__new__(cls)
    if isinstance(receiver_state, dict):
        for k, enc_v in receiver_state.items():
            try:
                setattr(inst, k, decode_value(enc_v))
            except Exception:
                pass
    return inst


def main():
    in_path, out_path = sys.argv[1], sys.argv[2]
    with open(in_path, encoding="utf-8") as fh:
        payload = json.load(fh)
    worktree_root = payload["worktree_root"]
    if worktree_root not in sys.path:
        sys.path.insert(0, worktree_root)
    src_dir = os.path.join(worktree_root, "src")
    if os.path.isdir(src_dir) and src_dir not in sys.path:
        sys.path.insert(0, src_dir)

    results = []
    mod_cache = {}
    for entry in payload.get("calls", []):
        rel_path = entry["path"]
        symbol = entry["symbol"]
        kind = entry.get("kind", "func")
        mod_name = rel_to_module(worktree_root, rel_path)
        if not mod_name:
            results.append({"replayed": False, "error": "invalid_module"})
            continue
        try:
            if mod_name not in mod_cache:
                mod_cache[mod_name] = importlib.import_module(mod_name)
            mod = mod_cache[mod_name]
        except Exception as exc:
            results.append({"replayed": False, "error": f"import:{type(exc).__name__}"})
            continue

        try:
            if "." in symbol:
                cls_name, meth_name = symbol.split(".", 1)
                cls = getattr(mod, cls_name)
                if kind == "method":
                    inst = instantiate_receiver(cls, entry.get("receiver_state"))
                    target_fn = getattr(inst, meth_name)
                else:
                    target_fn = getattr(cls, meth_name)
            else:
                target_fn = getattr(mod, symbol)
            args = [decode_value(a) for a in entry.get("args", [])]
            kwargs = {k: decode_value(v) for k, v in (entry.get("kwargs") or {}).items()}
        except Exception as exc:
            results.append({"replayed": False, "error": f"setup:{type(exc).__name__}"})
            continue

        try:
            out = target_fn(*args, **kwargs)
            if inspect.iscoroutine(out):
                out = asyncio.run(out)
            results.append({
                "replayed": True,
                "base_outcome": "return",
                "base_out": encode_value(out),
            })
        except Exception as exc:
            results.append({
                "replayed": True,
                "base_outcome": "exception",
                "base_out": {"__exc__": type(exc).__name__, "msg": str(exc)[:160]},
            })

    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump({"results": results}, fh, sort_keys=True, separators=(",", ":"))


if __name__ == "__main__":
    main()
"""


_SAFE_REPLAY_ENV_KEYS = frozenset({
    "PATH",
    "HOME",
    "USER",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TMPDIR",
    "TEMP",
    "TMP",
    "VIRTUAL_ENV",
    "PYTHONUTF8",
    "PYTHONHASHSEED",
})


def _sanitized_replay_env(site_dir: str, root: Path, rcu_manifest: Path) -> dict[str, str]:
    """Build a credential-free subprocess environment for base_sha replay."""
    env = {k: v for k, v in os.environ.items() if k in _SAFE_REPLAY_ENV_KEYS}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env[RCU_MANIFEST_ENV] = str(rcu_manifest)
    env["PYTHONPATH"] = f"{site_dir}{os.pathsep}{root}"
    return env


def replay_traced_calls_against_base(
    worktree: Path | str,
    *,
    base_sha: str,
    modified_paths: Sequence[str],
    traced_calls: Sequence[Mapping[str, Any]],
    rcu_overlay_files: Mapping[str, str] | None = None,
    python_bin: str | None = None,
    timeout_s: float = DEFAULT_REPLAY_TIMEOUT_S,
) -> tuple[list[CounterfactualWitness], int]:
    """Replay traced calls against ``base_sha`` in an isolated subprocess; return ONLY diverging witnesses."""
    replayable_calls = [c for c in traced_calls if c.get("replayable", True)]
    if not replayable_calls or not base_sha:
        return [], 0

    root = Path(worktree).resolve()
    eff_py = python_bin or sys.executable

    with tempfile.TemporaryDirectory(prefix="swarm-witness-replay-") as td:
        td_path = Path(td)
        base_dir = td_path / "base_files"
        overlay_files: dict[str, str] = {}
        # Preserve any unowned peer RCU dependency overlay that was active during
        # the provider's test run so replay isolates ONLY the provider's own diff.
        if rcu_overlay_files:
            for dep_rel, dep_src in rcu_overlay_files.items():
                norm_dep = _normalize_rel_path(dep_rel)
                if norm_dep and dep_src:
                    overlay_files[norm_dep] = str(dep_src)
        base_overlaid_count = 0
        for rel_posix in sorted({_normalize_rel_path(p) for p in modified_paths if p}):
            if not rel_posix.endswith(".py") or _is_test_rel_path(rel_posix):
                continue
            base_text = _git_show_text(root, base_sha, rel_posix)
            if base_text is None:
                continue
            dst = base_dir / rel_posix
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(base_text, encoding="utf-8")
            overlay_files[rel_posix] = str(dst)
            base_overlaid_count += 1

        if base_overlaid_count == 0:
            return [], 0

        rcu_manifest = td_path / "base_manifest.json"
        rcu_manifest.write_text(
            json.dumps(
                {
                    "generation": 0,
                    "worktree_root": str(root),
                    "files": overlay_files,
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        in_path = td_path / "trace_in.json"
        out_path = td_path / "trace_out.json"
        runner_path = td_path / "replay_runner.py"
        in_path.write_text(
            json.dumps(
                {"worktree_root": str(root), "calls": replayable_calls},
                sort_keys=True,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        runner_path.write_text(_REPLAY_RUNNER_CODE, encoding="utf-8")

        env = _sanitized_replay_env(str(RCU_SITE_DIR), root, rcu_manifest)

        try:
            proc = subprocess.run(
                deprioritize_command([eff_py, str(runner_path), str(in_path), str(out_path)]),
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                timeout=max(1.0, float(timeout_s)),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return [], 0

        if proc.returncode != 0 or not out_path.is_file():
            return [], 0

        try:
            raw_results = json.loads(out_path.read_text(encoding="utf-8")).get("results") or []
        except (OSError, ValueError):
            return [], 0

    diverging: list[CounterfactualWitness] = []
    replayed_count = 0
    per_symbol_counts: dict[tuple[str, str], int] = {}
    per_file_counts: dict[str, int] = {}
    seen_hashes: set[str] = set()

    for call, res in zip(replayable_calls, raw_results):
        if not isinstance(res, Mapping) or not res.get("replayed"):
            continue
        replayed_count += 1
        base_outcome = str(res.get("base_outcome") or "return")
        base_out = res.get("base_out")
        peer_outcome = str(call.get("peer_outcome") or "return")
        peer_out = call.get("peer_out")

        base_canon = json.dumps([base_outcome, base_out], sort_keys=True, separators=(",", ":"))
        peer_canon = json.dumps([peer_outcome, peer_out], sort_keys=True, separators=(",", ":"))
        if base_canon == peer_canon:
            continue

        rel_path = str(call.get("path") or "")
        symbol = str(call.get("symbol") or "")
        args = tuple(call.get("args") or ())
        kwargs = dict(call.get("kwargs") or {})
        if per_symbol_counts.get((rel_path, symbol), 0) >= MAX_WITNESSES_PER_SYMBOL:
            continue
        if per_file_counts.get(rel_path, 0) >= MAX_WITNESSES_PER_FILE:
            continue

        w_hash = hashlib.sha256(
            json.dumps(
                [rel_path, symbol, list(args), kwargs, base_canon, peer_canon],
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()[:16]
        if w_hash in seen_hashes:
            continue
        seen_hashes.add(w_hash)

        compact = format_compact_witness(symbol, args, kwargs, base_out, peer_out)
        diverging.append(
            CounterfactualWitness(
                path=rel_path,
                symbol=symbol,
                args=args,
                kwargs=kwargs,
                base_outcome=base_outcome,
                base_out=base_out,
                peer_outcome=peer_outcome,
                peer_out=peer_out,
                witness_hash=w_hash,
                compact=compact,
            )
        )
        per_symbol_counts[(rel_path, symbol)] = per_symbol_counts.get((rel_path, symbol), 0) + 1
        per_file_counts[rel_path] = per_file_counts.get(rel_path, 0) + 1

    diverging.sort(key=lambda w: (w.path, w.symbol, w.witness_hash))
    return diverging, replayed_count


def load_traced_calls(trace_out_path: Path | str | None) -> list[dict[str, Any]]:
    if trace_out_path is None:
        return []
    p = Path(trace_out_path)
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        calls = data.get("calls") if isinstance(data, dict) else None
        return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []
    except (OSError, ValueError):
        return []


# ---------------------------------------------------------------------------
# Lock-free WitnessABIStore (outside DecisionBoardSlot.lock)
# ---------------------------------------------------------------------------


def _atomic_write_json(path: Path, payload: Mapping[str, Any], *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(4)}.tmp"
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    try:
        with tmp_path.open("wb") as fh:
            fh.write(raw)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


@dataclass(frozen=True)
class WitnessABISnapshot:
    generation: int
    published_at: float
    files: Mapping[str, FileWitnessABIEntry]


class WitnessABIStore:
    """Lock-free reader, atomically-published counterfactual witness + early-cutoff ABI store.

    Stored under ``<git-common-dir>/swarm-coordinator/witnesses/`` and operates
    completely outside ``DecisionBoardSlot.lock``.
    """

    def __init__(self, store_dir: Path | str) -> None:
        self.store_dir = Path(store_dir).resolve()
        self._cache_sig: tuple[int, int, int] | None = None
        self._cache_snapshot: WitnessABISnapshot | None = None

    @classmethod
    def for_worktree(cls, worktree: Path | str) -> WitnessABIStore | None:
        ctx = resolve_repo_context(worktree)
        if ctx is None:
            return None
        return cls(ctx.common_dir / "swarm-coordinator" / "witnesses")

    @property
    def latest_path(self) -> Path:
        return self.store_dir / "latest.json"

    @property
    def _lock_path(self) -> Path:
        return self.store_dir / ".publish.lock"

    @property
    def _read_sets_dir(self) -> Path:
        return self.store_dir / "read_sets"

    def snapshot(self) -> WitnessABISnapshot | None:
        """Return the latest immutable ``WitnessABISnapshot`` (100% lock-free, stat-cached)."""
        try:
            st = self.latest_path.stat()
        except OSError:
            self._cache_sig = None
            self._cache_snapshot = None
            return None
        sig = (st.st_mtime_ns, st.st_ino, st.st_size)
        if sig == self._cache_sig and self._cache_snapshot is not None:
            return self._cache_snapshot
        raw = _read_json_safe(self.latest_path)
        if raw is None:
            return None
        raw_files = raw.get("files")
        files: dict[str, FileWitnessABIEntry] = {}
        if isinstance(raw_files, Mapping):
            for rel, meta in raw_files.items():
                if isinstance(rel, str) and isinstance(meta, Mapping):
                    files[rel] = FileWitnessABIEntry.from_dict(meta)
        snap = WitnessABISnapshot(
            generation=int(raw.get("generation") or 0),
            published_at=float(raw.get("published_at") or 0.0),
            files=files,
        )
        self._cache_sig = sig
        self._cache_snapshot = snap
        return snap

    def publish_from_trace(
        self,
        worktree: Path | str,
        *,
        agent_id: str,
        modified_paths: Sequence[str],
        traced_calls: Sequence[Mapping[str, Any]] = (),
        base_sha: str | None = None,
        rcu_generation: int = 0,
        rcu_overlay_files: Mapping[str, str] | None = None,
        trace_collected: bool = True,
        python_bin: str | None = None,
        replay_timeout_s: float = DEFAULT_REPLAY_TIMEOUT_S,
    ) -> WitnessABIPublishResult:
        """Compute ABI diffs, replay traced inputs against ``base_sha``, and atomically publish.

        Runs completely outside ``DecisionBoardSlot.lock``. Files whose ABI hash
        did not change and whose traced calls produced zero diverging witnesses
        are marked ``early_cutoff=True`` without advancing ``effective_epoch``.
        """
        t0 = time.monotonic()
        root = Path(worktree).resolve()
        _targets, abi_diffs, peer_surfaces, eff_base = compute_trace_targets(
            root, modified_paths, base_sha=base_sha
        )
        if not abi_diffs:
            return WitnessABIPublishResult(
                published=False,
                generation=rcu_generation,
                entries={},
                early_cutoff_paths=(),
                notifying_paths=(),
                total_traced_calls=0,
                total_replayed_calls=0,
                total_diverging_witnesses=0,
                latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
            )

        # Replay outside any lock.
        diverging, replayed_count = replay_traced_calls_against_base(
            root,
            base_sha=eff_base,
            modified_paths=sorted(abi_diffs.keys()),
            traced_calls=traced_calls,
            rcu_overlay_files=rcu_overlay_files,
            python_bin=python_bin,
            timeout_s=replay_timeout_s,
        )
        witnesses_by_path: dict[str, list[CounterfactualWitness]] = {}
        for w in diverging:
            witnesses_by_path.setdefault(w.path, []).append(w)
        traced_by_path: dict[str, int] = {}
        for c in traced_calls:
            p = _normalize_rel_path(str(c.get("path") or ""))
            if p:
                traced_by_path[p] = traced_by_path.get(p, 0) + 1

        self.store_dir.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                prev_raw = _read_json_safe(self.latest_path) or {}
                prev_gen = int(prev_raw.get("generation") or 0)
                prev_files: dict[str, dict[str, Any]] = (
                    dict(prev_raw.get("files") or {}) if isinstance(prev_raw.get("files"), dict) else {}
                )
                next_gen = max(prev_gen + 1, int(rcu_generation or 0))
                new_entries: dict[str, FileWitnessABIEntry] = {}
                early_cutoff_paths: list[str] = []
                notifying_paths: list[str] = []

                for rel_posix, diff in sorted(abi_diffs.items()):
                    prev_meta = prev_files.get(rel_posix) if isinstance(prev_files.get(rel_posix), dict) else {}
                    prev_epoch = int(prev_meta.get("effective_epoch") or 0)
                    prev_agent_id = str(prev_meta.get("agent_id") or "")
                    raw_prev_sym_agents = prev_meta.get("symbol_agents")
                    prev_symbol_agents: dict[str, str] = (
                        {str(k): str(v) for k, v in raw_prev_sym_agents.items() if k and v}
                        if isinstance(raw_prev_sym_agents, Mapping)
                        else {}
                    )
                    raw_prev_agent_hashes = prev_meta.get("agent_content_hashes")
                    prev_agent_hashes: dict[str, str] = (
                        {str(k): str(v) for k, v in raw_prev_agent_hashes.items() if k and v}
                        if isinstance(raw_prev_agent_hashes, Mapping)
                        else {}
                    )
                    surf = peer_surfaces[rel_posix]
                    current_content_hash = f"{surf.file_abi_hash}:{surf.body_hash}"
                    new_witnesses = list(witnesses_by_path.get(rel_posix, ()))
                    same_base = bool(prev_meta) and prev_meta.get("base_sha") == eff_base
                    # Preserve this worker's previously verified witnesses when republishing
                    # its own unchanged file content (even after a peer published a sibling edit).
                    same_content = same_base and (
                        prev_agent_hashes.get(agent_id) == current_content_hash
                        or (
                            prev_agent_id == agent_id
                            and prev_meta.get("file_abi_hash") == surf.file_abi_hash
                            and prev_meta.get("body_hash") == surf.body_hash
                        )
                    )
                    merged_agent_hashes: dict[str, str] = dict(prev_agent_hashes) if same_base else {}
                    if same_base and prev_agent_id and prev_agent_id not in merged_agent_hashes:
                        merged_agent_hashes[prev_agent_id] = (
                            f"{prev_meta.get('file_abi_hash') or ''}:{prev_meta.get('body_hash') or ''}"
                        )
                    if agent_id:
                        merged_agent_hashes[agent_id] = current_content_hash
                    touched_symbols = (
                        set(diff.changed_abi_symbols)
                        | set(diff.modified_body_symbols)
                        | set(diff.added_symbols)
                        | set(diff.removed_symbols)
                        | {w.symbol for w in new_witnesses if w.symbol}
                    )
                    new_witness_symbols = {w.symbol for w in new_witnesses if w.symbol}
                    removed_symbols_set = set(diff.removed_symbols)

                    merged_by_hash: dict[str, CounterfactualWitness] = {}
                    merged_symbol_agents: dict[str, str] = {}
                    preserved_peer_witnesses = False
                    if same_base and prev_meta.get("diverging_witnesses"):
                        for raw_w in prev_meta.get("diverging_witnesses") or []:
                            if not isinstance(raw_w, Mapping):
                                continue
                            pw = CounterfactualWitness.from_dict(raw_w)
                            if pw.symbol in removed_symbols_set:
                                continue
                            pw_owner = prev_symbol_agents.get(pw.symbol) or prev_agent_id
                            if same_content and pw_owner == agent_id:
                                merged_by_hash[pw.witness_hash] = pw
                                if pw.symbol and pw_owner:
                                    merged_symbol_agents[pw.symbol] = pw_owner
                            elif pw_owner and pw_owner != agent_id:
                                if pw.symbol not in touched_symbols or pw.symbol not in new_witness_symbols:
                                    merged_by_hash[pw.witness_hash] = pw
                                    if pw.symbol:
                                        merged_symbol_agents[pw.symbol] = pw_owner
                                    preserved_peer_witnesses = True
                    for nw in new_witnesses:
                        merged_by_hash[nw.witness_hash] = nw
                        if nw.symbol and agent_id:
                            merged_symbol_agents[nw.symbol] = agent_id

                    if merged_by_hash:
                        ordered = sorted(
                            merged_by_hash.values(),
                            key=lambda item: (item.symbol, item.witness_hash),
                        )
                        per_sym: dict[str, int] = {}
                        bounded_w: list[CounterfactualWitness] = []
                        for item in ordered:
                            if per_sym.get(item.symbol, 0) >= MAX_WITNESSES_PER_SYMBOL:
                                continue
                            if len(bounded_w) >= MAX_WITNESSES_PER_FILE:
                                break
                            per_sym[item.symbol] = per_sym.get(item.symbol, 0) + 1
                            bounded_w.append(item)
                        file_witnesses = tuple(bounded_w)
                    else:
                        file_witnesses = ()

                    def _merge_peer_symbols(prev_key: str, current_syms: tuple[str, ...]) -> tuple[str, ...]:
                        merged_syms: set[str] = set(current_syms)
                        if same_base:
                            for sym in prev_meta.get(prev_key) or ():
                                sym_s = str(sym or "").strip()
                                if not sym_s:
                                    continue
                                sym_owner = prev_symbol_agents.get(sym_s) or prev_agent_id
                                if sym_owner and sym_owner != agent_id and sym_s not in touched_symbols:
                                    merged_syms.add(sym_s)
                                    merged_symbol_agents.setdefault(sym_s, sym_owner)
                        for sym_s in current_syms:
                            if sym_s and agent_id:
                                merged_symbol_agents[sym_s] = agent_id
                        return tuple(sorted(merged_syms))

                    merged_abi_changed_symbols = _merge_peer_symbols(
                        "abi_changed_symbols", diff.changed_abi_symbols
                    )
                    merged_added_symbols = _merge_peer_symbols("added_symbols", diff.added_symbols)
                    merged_removed_symbols = _merge_peer_symbols("removed_symbols", diff.removed_symbols)
                    merged_modified_body_symbols = _merge_peer_symbols(
                        "modified_body_symbols", diff.modified_body_symbols
                    )
                    preserved_peer_abi = bool(
                        same_base
                        and prev_agent_id
                        and prev_agent_id != agent_id
                        and (
                            any(s not in diff.changed_abi_symbols for s in merged_abi_changed_symbols)
                            or any(s not in diff.added_symbols for s in merged_added_symbols)
                            or any(s not in diff.removed_symbols for s in merged_removed_symbols)
                            or any(s not in diff.modified_body_symbols for s in merged_modified_body_symbols)
                        )
                    )
                    merged_abi_changed = bool(
                        diff.abi_changed
                        or merged_abi_changed_symbols
                        or merged_added_symbols
                        or merged_removed_symbols
                    )

                    # Only mark a body-changed file as early_cutoff when a trace was actually
                    # collected (or no executable body change occurred); hook-only publishes
                    # without trace collection, or TS/TSX body edits where Python's tracer
                    # does not execute, never suppress unverified behavioral edits.
                    unverified_body_change = (
                        (not trace_collected)
                        or (is_ts_source_path(rel_posix) and traced_by_path.get(rel_posix, 0) == 0)
                    ) and bool(merged_modified_body_symbols)
                    early_cutoff = (
                        (not merged_abi_changed)
                        and (len(file_witnesses) == 0)
                        and (not unverified_body_change)
                    )
                    this_publish_contributed = bool(
                        new_witnesses or diff.abi_changed or unverified_body_change
                    )
                    if (
                        (
                            same_content
                            or (not this_publish_contributed and (preserved_peer_witnesses or preserved_peer_abi))
                        )
                        and not early_cutoff
                        and not prev_meta.get("early_cutoff", True)
                        and prev_epoch > 0
                    ):
                        effective_epoch = prev_epoch
                    else:
                        effective_epoch = prev_epoch if early_cutoff else (prev_epoch + 1)

                    contract_delta_diff = ""
                    if not early_cutoff:
                        full_peer = root / rel_posix
                        peer_text = (
                            full_peer.read_text(encoding="utf-8", errors="replace")
                            if full_peer.is_file()
                            else None
                        )
                        base_text = _git_show_text(root, eff_base, rel_posix) if eff_base else None
                        delta_syms = sorted(
                            set(diff.changed_abi_symbols)
                            | set(diff.modified_body_symbols)
                            | set(diff.added_symbols)
                            | set(diff.removed_symbols)
                            | {w.symbol for w in new_witnesses if w.symbol}
                        )
                        contract_delta_diff = compute_ast_scoped_contract_diff(
                            rel_posix,
                            base_text,
                            peer_text,
                            delta_syms,
                        )
                        prev_delta = str(prev_meta.get("contract_delta_diff") or "")
                        if (preserved_peer_witnesses or preserved_peer_abi) and prev_delta:
                            if not contract_delta_diff or not this_publish_contributed:
                                contract_delta_diff = prev_delta
                            elif prev_delta not in contract_delta_diff:
                                # Put the current publish's diff first so _extract_symbol_signature_delta
                                # matches the latest signature for symbols re-edited by this worker.
                                combined = f"{contract_delta_diff}\n{prev_delta}"
                                if len(combined) > MAX_CONTRACT_DELTA_DIFF_CHARS:
                                    combined = combined[:MAX_CONTRACT_DELTA_DIFF_CHARS]
                                contract_delta_diff = combined

                    entry_agent_id = (
                        prev_agent_id
                        if (
                            not this_publish_contributed
                            and (preserved_peer_witnesses or preserved_peer_abi)
                            and prev_agent_id
                        )
                        else agent_id
                    )
                    traced_for_file = traced_by_path.get(rel_posix, 0)
                    replayed_for_file = replayed_count if rel_posix in traced_by_path else 0
                    if preserved_peer_witnesses and traced_for_file == 0:
                        traced_for_file = int(prev_meta.get("traced_calls") or 0)
                        replayed_for_file = int(prev_meta.get("replayed_calls") or 0)

                    entry = FileWitnessABIEntry(
                        path=rel_posix,
                        agent_id=entry_agent_id,
                        generation=next_gen,
                        base_sha=eff_base,
                        file_abi_hash=surf.file_abi_hash,
                        base_abi_hash=diff.base_abi_hash,
                        symbol_abi_hashes=surf.symbol_abi_hashes,
                        abi_changed=merged_abi_changed,
                        abi_changed_symbols=merged_abi_changed_symbols,
                        added_symbols=merged_added_symbols,
                        removed_symbols=merged_removed_symbols,
                        early_cutoff=early_cutoff,
                        effective_epoch=effective_epoch,
                        traced_calls=traced_for_file,
                        replayed_calls=replayed_for_file,
                        diverging_witnesses=file_witnesses,
                        body_hash=surf.body_hash,
                        contract_delta_diff=contract_delta_diff,
                        symbol_agents=merged_symbol_agents,
                        agent_content_hashes=merged_agent_hashes,
                        modified_body_symbols=merged_modified_body_symbols,
                    )
                    prev_files[rel_posix] = entry.to_dict()
                    new_entries[rel_posix] = entry
                    if early_cutoff:
                        early_cutoff_paths.append(rel_posix)
                    else:
                        notifying_paths.append(rel_posix)

                _atomic_write_json(
                    self.latest_path,
                    {
                        "version": 1,
                        "generation": next_gen,
                        "published_at": time.time(),
                        "files": prev_files,
                    },
                )
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

        return WitnessABIPublishResult(
            published=True,
            generation=next_gen,
            entries=new_entries,
            early_cutoff_paths=tuple(sorted(early_cutoff_paths)),
            notifying_paths=tuple(sorted(notifying_paths)),
            total_traced_calls=len(traced_calls),
            total_replayed_calls=replayed_count,
            total_diverging_witnesses=len(diverging),
            latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
        )

    def retract(
        self,
        *,
        agent_id: str,
        paths: Sequence[str],
    ) -> tuple[str, ...]:
        """Atomically remove ``agent_id``'s witness/ABI contributions for reverted or deleted paths.

        Sole-agent entries are removed completely; multi-agent entries strip only
        ``agent_id``'s witnesses, symbols, hashes, and diff sections while preserving
        all remaining peers' evidence.
        """
        rel_paths = sorted(
            {
                p
                for raw in paths
                if (p := str(raw or "").replace("\\", "/").lstrip("./"))
            }
        )
        if not rel_paths or not self.latest_path.is_file():
            return ()
        self.store_dir.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                prev_raw = _read_json_safe(self.latest_path) or {}
                prev_gen = int(prev_raw.get("generation") or 0)
                prev_files: dict[str, dict[str, Any]] = (
                    dict(prev_raw.get("files") or {})
                    if isinstance(prev_raw.get("files"), Mapping)
                    else {}
                )
                retracted: list[str] = []
                next_gen = prev_gen + 1
                for rel_posix in rel_paths:
                    prev_meta = prev_files.get(rel_posix)
                    if not isinstance(prev_meta, Mapping):
                        continue
                    prev_agent = str(prev_meta.get("agent_id") or "")
                    raw_sym_agents = prev_meta.get("symbol_agents")
                    sym_agents: dict[str, str] = (
                        {str(k): str(v) for k, v in raw_sym_agents.items() if k and v}
                        if isinstance(raw_sym_agents, Mapping)
                        else {}
                    )
                    raw_agent_hashes = prev_meta.get("agent_content_hashes")
                    agent_hashes: dict[str, str] = (
                        {str(k): str(v) for k, v in raw_agent_hashes.items() if k}
                        if isinstance(raw_agent_hashes, Mapping)
                        else {}
                    )
                    raw_div_w = prev_meta.get("diverging_witnesses")
                    div_w: list[Mapping[str, Any]] = (
                        [w for w in raw_div_w if isinstance(w, Mapping)]
                        if isinstance(raw_div_w, Sequence) and not isinstance(raw_div_w, (str, bytes))
                        else []
                    )
                    agent_present = (
                        prev_agent == agent_id
                        or agent_id in sym_agents.values()
                        or agent_id in agent_hashes
                        or any(str(w.get("agent_id") or "") == agent_id for w in div_w)
                    )
                    if not agent_present:
                        continue
                    other_agents = {
                        a
                        for a in (
                            [prev_agent]
                            + list(sym_agents.values())
                            + list(agent_hashes.keys())
                            + [str(w.get("agent_id") or "") for w in div_w]
                        )
                        if a and a != agent_id
                    }
                    if not other_agents:
                        prev_files.pop(rel_posix, None)
                        retracted.append(rel_posix)
                        continue
                    new_sym_agents = {s: owner for s, owner in sym_agents.items() if owner != agent_id}
                    new_agent_hashes = {k: v for k, v in agent_hashes.items() if k != agent_id}
                    new_div_w = [dict(w) for w in div_w if str(w.get("agent_id") or "") != agent_id]
                    remaining_syms = set(new_sym_agents.keys()) | {
                        str(w.get("symbol") or "") for w in new_div_w if w.get("symbol")
                    }
                    removed_syms = (
                        {s for s, owner in sym_agents.items() if owner == agent_id}
                        | {
                            str(w.get("symbol") or "")
                            for w in div_w
                            if str(w.get("agent_id") or "") == agent_id and w.get("symbol")
                        }
                    ) - remaining_syms
                    new_abi_changed_syms = [
                        str(s) for s in (prev_meta.get("abi_changed_symbols") or ()) if str(s) not in removed_syms
                    ]
                    new_added_syms = [
                        str(s) for s in (prev_meta.get("added_symbols") or ()) if str(s) not in removed_syms
                    ]
                    new_removed_syms = [
                        str(s) for s in (prev_meta.get("removed_symbols") or ()) if str(s) not in removed_syms
                    ]
                    new_mod_body_syms = [
                        str(s) for s in (prev_meta.get("modified_body_symbols") or ()) if str(s) not in removed_syms
                    ]
                    base_abi_hash = str(prev_meta.get("base_abi_hash") or "")
                    remaining_file_abi_changed = bool(
                        base_abi_hash
                        and any(
                            h.split(":", 1)[0] != base_abi_hash
                            for h in new_agent_hashes.values()
                            if ":" in h
                        )
                    )
                    new_abi_changed = bool(
                        remaining_file_abi_changed or new_abi_changed_syms or new_added_syms or new_removed_syms
                    )
                    new_early_cutoff = bool(prev_meta.get("early_cutoff", False)) or (
                        (not new_abi_changed) and (len(new_div_w) == 0) and (not new_mod_body_syms)
                    )
                    new_agent_id = prev_agent if (prev_agent and prev_agent != agent_id) else sorted(other_agents)[0]
                    new_delta_diff = _strip_symbols_from_contract_delta_diff(
                        str(prev_meta.get("contract_delta_diff") or ""),
                        rel_posix,
                        removed_syms,
                        remaining_syms,
                    )
                    updated_meta = dict(prev_meta)
                    updated_meta.update(
                        {
                            "agent_id": new_agent_id,
                            "generation": next_gen,
                            "abi_changed": new_abi_changed,
                            "abi_changed_symbols": new_abi_changed_syms,
                            "added_symbols": new_added_syms,
                            "removed_symbols": new_removed_syms,
                            "modified_body_symbols": new_mod_body_syms,
                            "diverging_witnesses": new_div_w,
                            "symbol_agents": new_sym_agents,
                            "agent_content_hashes": new_agent_hashes,
                            "early_cutoff": new_early_cutoff,
                            "contract_delta_diff": new_delta_diff,
                        }
                    )
                    prev_files[rel_posix] = updated_meta
                    retracted.append(rel_posix)
                if not retracted:
                    return ()
                _atomic_write_json(
                    self.latest_path,
                    {
                        "version": 1,
                        "generation": next_gen,
                        "published_at": time.time(),
                        "files": prev_files,
                    },
                )
                self._cache_sig = None
                self._cache_snapshot = None
                return tuple(retracted)
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    # -----------------------------------------------------------------------
    # Per-worker read-set tracking (lock-free, per-agent atomic JSON)
    # -----------------------------------------------------------------------

    def _agent_read_set_path(self, agent_id: str) -> Path:
        safe_id = hashlib.sha256(agent_id.encode("utf-8", errors="replace")).hexdigest()[:24]
        return self._read_sets_dir / f"{safe_id}.json"

    def record_worker_read(
        self,
        agent_id: str,
        rel_path: str,
        *,
        file_abi_hash: str,
        symbol_abi_hashes: Mapping[str, str] | None = None,
        effective_epoch: int | None = None,
        read_rcu_gen: int | None = None,
    ) -> None:
        """Record ``(path, abi_hash, effective_epoch, read_rcu_gen)`` observed by ``agent_id``.

        ``read_rcu_gen`` is the exact RCU generation actually read (``0`` for a base-file
        read without an RCU shadow). Never stamps a peer's ``effective_epoch`` onto a
        base-file read so behavioral edits with unchanged ABI are not silently suppressed.
        """
        norm = _normalize_rel_path(rel_path)
        if not agent_id or not norm:
            return
        eff_read_gen = int(read_rcu_gen) if read_rcu_gen is not None else 0
        if effective_epoch is None:
            if eff_read_gen > 0:
                snap = self.snapshot()
                entry = snap.files.get(norm) if snap is not None else None
                if entry is not None and entry.generation <= eff_read_gen:
                    effective_epoch = entry.effective_epoch
                else:
                    effective_epoch = 0
            else:
                effective_epoch = 0
        rs_path = self._agent_read_set_path(agent_id)
        existing = _read_json_safe(rs_path) or {}
        reads = dict(existing.get("reads") or {}) if isinstance(existing.get("reads"), dict) else {}
        reads[norm] = {
            "file_abi_hash": file_abi_hash,
            "symbol_abi_hashes": dict(sorted((symbol_abi_hashes or {}).items())),
            "effective_epoch": int(effective_epoch),
            "read_rcu_gen": eff_read_gen,
            "read_at": time.time(),
        }
        _atomic_write_json(rs_path, {"agent_id": agent_id, "reads": reads})

    def load_worker_read_set(self, agent_id: str) -> dict[str, dict[str, Any]]:
        if not agent_id:
            return {}
        raw = _read_json_safe(self._agent_read_set_path(agent_id))
        if raw is None or not isinstance(raw.get("reads"), dict):
            return {}
        return dict(raw["reads"])

    def query_for_caller(
        self,
        agent_id: str,
        dependency_paths: Iterable[str],
        *,
        check_read_set: bool = False,
    ) -> list[FileWitnessABIEntry]:
        """Return non-early-cutoff peer witness/ABI entries for ``dependency_paths``.

        Strictly excludes:
        - Entries authored by ``agent_id`` itself.
        - Entries marked ``early_cutoff=True`` (unchanged ABI and 0 diverging witnesses).
        - When ``check_read_set=True`` and ``agent_id`` already observed the current
          ``(file_abi_hash, effective_epoch)``, skips redundant re-notification.
        """
        snap = self.snapshot()
        if snap is None:
            return []
        read_set = self.load_worker_read_set(agent_id) if check_read_set else {}
        matches: list[FileWitnessABIEntry] = []
        for raw_p in sorted({_normalize_rel_path(p) for p in dependency_paths if p}):
            entry = snap.files.get(raw_p)
            if entry is None:
                continue
            if entry.early_cutoff:
                continue
            if entry.symbol_agents:
                peer_witnesses = tuple(
                    w
                    for w in entry.diverging_witnesses
                    if (entry.symbol_agents.get(w.symbol) or entry.agent_id) != agent_id
                )
                peer_abi_syms = tuple(
                    s
                    for s in entry.abi_changed_symbols
                    if (entry.symbol_agents.get(s) or entry.agent_id) != agent_id
                )
                peer_added_syms = tuple(
                    s
                    for s in entry.added_symbols
                    if (entry.symbol_agents.get(s) or entry.agent_id) != agent_id
                )
                peer_removed_syms = tuple(
                    s
                    for s in entry.removed_symbols
                    if (entry.symbol_agents.get(s) or entry.agent_id) != agent_id
                )
                peer_mod_body_syms = tuple(
                    s
                    for s in entry.modified_body_symbols
                    if (entry.symbol_agents.get(s) or entry.agent_id) != agent_id
                )
                peer_ts_behavior = bool(is_ts_source_path(entry.path) and peer_mod_body_syms)
                peer_abi_changed = bool(
                    peer_abi_syms
                    or peer_added_syms
                    or peer_removed_syms
                    or (
                        entry.abi_changed
                        and entry.agent_id != agent_id
                        and not entry.abi_changed_symbols
                        and not entry.added_symbols
                        and not entry.removed_symbols
                    )
                )
                if not peer_abi_changed and not peer_witnesses and not peer_ts_behavior:
                    continue
                if (
                    len(peer_witnesses) != len(entry.diverging_witnesses)
                    or len(peer_abi_syms) != len(entry.abi_changed_symbols)
                    or len(peer_added_syms) != len(entry.added_symbols)
                    or len(peer_removed_syms) != len(entry.removed_symbols)
                    or len(peer_mod_body_syms) != len(entry.modified_body_symbols)
                ):
                    entry = replace(
                        entry,
                        abi_changed=peer_abi_changed,
                        abi_changed_symbols=peer_abi_syms,
                        added_symbols=peer_added_syms,
                        removed_symbols=peer_removed_syms,
                        diverging_witnesses=peer_witnesses,
                        modified_body_symbols=peer_mod_body_syms,
                    )
            else:
                if entry.agent_id == agent_id:
                    continue
                peer_ts_behavior = bool(is_ts_source_path(entry.path) and entry.modified_body_symbols)
                if not entry.abi_changed and not entry.diverging_witnesses and not peer_ts_behavior:
                    continue
            if check_read_set and raw_p in read_set:
                prev = read_set[raw_p]
                if "read_rcu_gen" in prev and prev.get("read_rcu_gen") is not None:
                    if (
                        prev.get("file_abi_hash") == entry.file_abi_hash
                        and int(prev.get("read_rcu_gen") or 0) >= entry.generation
                        and int(prev.get("effective_epoch") or 0) >= entry.effective_epoch
                    ):
                        continue
                elif (
                    prev.get("file_abi_hash") == entry.file_abi_hash
                    and int(prev.get("effective_epoch") or 0) >= entry.effective_epoch
                ):
                    continue
            matches.append(entry)
        return matches


def _line_matches_symbol_decl(body: str, short: str, *, is_ts: bool) -> bool:
    if body.startswith((f"def {short}(", f"async def {short}(", f"class {short}(", f"class {short}:")):
        return True
    if not is_ts:
        return False
    esc = re.escape(short)
    return bool(
        re.match(
            rf"^(?:export\s+(?:default\s+)?)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
            rf"(?:function\s+{esc}\s*[(<]|class\s+{esc}\b|interface\s+{esc}\b|type\s+{esc}\b"
            rf"|(?:const\s+)?enum\s+{esc}\b|const\s+{esc}\s*(?::|=))",
            body,
        )
        or re.match(
            rf"^(?:(?:public|private|protected|static|readonly|async|abstract|override|get|set)\s+)*"
            rf"{esc}\s*[(<]",
            body,
        )
    )


def _strip_symbols_from_contract_delta_diff(
    contract_delta_diff: str,
    rel_path: str,
    removed_symbols: set[str],
    remaining_symbols: set[str] | None = None,
) -> str:
    """Remove unified-diff sections belonging to ``removed_symbols`` while keeping other symbols' sections."""
    if not contract_delta_diff or not removed_symbols:
        return contract_delta_diff
    removed_markers = {f"--- a/{rel_path}:{sym}" for sym in removed_symbols}
    unscoped_marker = f"--- a/{rel_path}"
    rem_syms = remaining_symbols or set()
    removed_patterns = [re.compile(rf"\b{re.escape(sym)}\b") for sym in removed_symbols if sym]
    remaining_patterns = [re.compile(rf"\b{re.escape(sym)}\b") for sym in rem_syms if sym]
    sections: list[list[str]] = []
    for ln in contract_delta_diff.splitlines():
        if ln.startswith("--- a/"):
            sections.append([ln])
        elif sections:
            sections[-1].append(ln)
        else:
            sections.append([ln])
    out_sections: list[list[str]] = []
    for sec in sections:
        header = sec[0].strip() if sec else ""
        if header in removed_markers:
            continue
        if header == unscoped_marker and removed_patterns:
            changed_text = "\n".join(
                ln[1:]
                for ln in sec[1:]
                if (ln.startswith("+") and not ln.startswith("+++"))
                or (ln.startswith("-") and not ln.startswith("---"))
            )
            hits_removed = any(p.search(changed_text) for p in removed_patterns)
            hits_remaining = any(p.search(changed_text) for p in remaining_patterns)
            if hits_removed and not hits_remaining:
                continue
        out_sections.append(sec)
    return "\n".join(ln for sec in out_sections for ln in sec).strip()


def _symbol_scoped_diff_lines(
    contract_delta_diff: str,
    rel_path: str,
    symbol: str,
    *,
    allow_fallback: bool = True,
) -> list[str]:
    """Return the unified-diff lines belonging to ``symbol`` (or the full diff if unscoped)."""
    if not contract_delta_diff:
        return []
    lines = contract_delta_diff.splitlines()
    marker = f"--- a/{rel_path}:{symbol}"
    has_scoped_headers = any(ln.startswith(f"--- a/{rel_path}:") for ln in lines)
    if marker not in contract_delta_diff:
        if not allow_fallback and has_scoped_headers:
            return []
        return lines
    out: list[str] = []
    in_section = False
    for ln in lines:
        if ln.startswith("--- a/"):
            in_section = ln.strip() == marker
            continue
        if in_section:
            out.append(ln)
    if out:
        return out
    return lines if allow_fallback else []


_CONTRACT_LINE_MARKERS = ("return ", "return\t", "raise ", 'f"', "f'", ".format(", "__repr__", "__str__")


def _select_prioritized_diff_lines(lines: list[str], limit: int) -> list[str]:
    if len(lines) <= limit:
        return lines
    priority_idx: set[int] = set()
    for idx, line in enumerate(lines):
        if any(marker in line for marker in _CONTRACT_LINE_MARKERS):
            priority_idx.add(idx)
            if len(priority_idx) >= limit:
                break
    for idx in range(len(lines)):
        if len(priority_idx) >= limit:
            break
        priority_idx.add(idx)
    return [lines[i] for i in sorted(priority_idx)]


def _witness_output_shape(w: CounterfactualWitness) -> tuple[str, str]:
    outcome = str(getattr(w, "peer_outcome", "") or "return")
    peer_out = getattr(w, "peer_out", None)
    if outcome == "exception":
        if isinstance(peer_out, Mapping):
            return (outcome, str(peer_out.get("type") or "exc"))
        return (outcome, "exc")
    if peer_out is None:
        return (outcome, "none")
    if isinstance(peer_out, bool):
        return (outcome, f"bool:{peer_out}")
    if isinstance(peer_out, str):
        if not peer_out:
            return (outcome, "str:empty")
        prefix = peer_out[0] if peer_out[0] in "[({<" else "plain"
        return (outcome, f"str:{prefix}:{len(peer_out) <= 8}")
    if isinstance(peer_out, (list, tuple, dict, set)):
        return (outcome, f"{type(peer_out).__name__}:{'empty' if not peer_out else 'nonempty'}")
    if isinstance(peer_out, Mapping) and "__bytes_b64__" in peer_out:
        raw = str(peer_out.get("__bytes_b64__") or "")
        return (outcome, f"bytes:{'empty' if not raw else 'nonempty'}")
    return (outcome, type(peer_out).__name__)


def _select_diverse_witnesses(
    witnesses: Sequence[CounterfactualWitness],
    limit: int,
) -> list[CounterfactualWitness]:
    """Select up to ``limit`` witnesses preferring distinct output shapes/outcomes while keeping order."""
    if limit <= 0 or not witnesses:
        return []
    if len(witnesses) <= limit:
        return list(witnesses)
    chosen_idx: list[int] = []
    seen_shapes: set[tuple[str, str]] = set()
    for idx, w in enumerate(witnesses):
        shape = _witness_output_shape(w)
        if shape not in seen_shapes:
            seen_shapes.add(shape)
            chosen_idx.append(idx)
            if len(chosen_idx) >= limit:
                break
    if len(chosen_idx) < limit:
        chosen_set = set(chosen_idx)
        for idx in range(len(witnesses)):
            if idx not in chosen_set:
                chosen_idx.append(idx)
                if len(chosen_idx) >= limit:
                    break
    chosen_idx.sort()
    return [witnesses[i] for i in chosen_idx]


def _extract_compact_body_delta(
    entry: FileWitnessABIEntry,
    symbol: str,
    *,
    max_part_chars: int = 240,
    max_lines: int = 6,
    exclude_signature: bool = False,
    allow_fallback: bool = True,
) -> str:
    """Return a concise behavioral body delta from ``entry.contract_delta_diff`` for ``symbol``."""
    if not entry.contract_delta_diff:
        return ""
    short = symbol.split(".")[-1]
    is_ts = is_ts_source_path(entry.path)
    scoped = _symbol_scoped_diff_lines(
        entry.contract_delta_diff,
        entry.path,
        symbol,
        allow_fallback=allow_fallback,
    )
    removed: list[str] = []
    added: list[str] = []
    for raw_line in scoped:
        if raw_line.startswith(("---", "+++", "@@", "# ... truncated")):
            continue
        if raw_line.startswith("-"):
            body = raw_line[1:].strip()
            if body and not body.startswith(("//", "/*", "*", "#")):
                if exclude_signature and _line_matches_symbol_decl(body, short, is_ts=is_ts):
                    continue
                removed.append(body)
        elif raw_line.startswith("+"):
            body = raw_line[1:].strip()
            if body and not body.startswith(("//", "/*", "*", "#")):
                if exclude_signature and _line_matches_symbol_decl(body, short, is_ts=is_ts):
                    continue
                added.append(body)
    rem_s = "; ".join(_select_prioritized_diff_lines(removed, max_lines))[:max_part_chars]
    add_s = "; ".join(_select_prioritized_diff_lines(added, max_lines))[:max_part_chars]
    if rem_s and add_s:
        return f"- {rem_s} -> + {add_s}"
    if add_s:
        return f"+ {add_s}"
    if rem_s:
        return f"- {rem_s}"
    return ""


def _extract_symbol_signature_delta(entry: FileWitnessABIEntry, symbol: str) -> str:
    """Condense a single symbol's signature change into one compact line without raw unified diffs."""
    short = symbol.split(".")[-1]
    is_ts = is_ts_source_path(entry.path)
    if entry.contract_delta_diff:
        removed_sig = ""
        added_sig = ""
        scoped = _symbol_scoped_diff_lines(entry.contract_delta_diff, entry.path, symbol)
        for raw_line in scoped:
            if raw_line.startswith(("---", "+++", "@@")):
                continue
            if raw_line.startswith("-"):
                body = raw_line[1:].strip()
                if _line_matches_symbol_decl(body, short, is_ts=is_ts) and not removed_sig:
                    removed_sig = body
            elif raw_line.startswith("+"):
                body = raw_line[1:].strip()
                if _line_matches_symbol_decl(body, short, is_ts=is_ts) and not added_sig:
                    added_sig = body
        if removed_sig and added_sig:
            return f"{removed_sig} -> {added_sig}"
        if added_sig:
            return f"added: {added_sig}"
        if removed_sig:
            return f"removed: {removed_sig}"
        # Multi-line TS interface / type / enum member delta (declaration header unchanged)
        if is_ts and (symbol in entry.abi_changed_symbols or short in entry.abi_changed_symbols):
            member_delta = _extract_compact_body_delta(entry, symbol, max_part_chars=100)
            if member_delta:
                return member_delta
    if symbol in entry.removed_symbols or short in entry.removed_symbols:
        return "removed"
    if symbol in entry.added_symbols or short in entry.added_symbols:
        return "added"
    if symbol in entry.abi_changed_symbols or short in entry.abi_changed_symbols:
        return f"abi_changed ({entry.base_abi_hash[:8]}->{entry.file_abi_hash[:8]})"
    if symbol in entry.modified_body_symbols or short in entry.modified_body_symbols:
        return "behavior_changed (same signature)"
    if entry.abi_changed and not entry.abi_changed_symbols:
        return f"abi_changed ({entry.base_abi_hash[:8]}->{entry.file_abi_hash[:8]})"
    return "behavior_changed (same signature)"


_ABI_HASH_DELTA_RE = re.compile(r"^abi_changed\s+\([0-9a-f]+->[0-9a-f]+\)$")
_CLASS_HEADER_DIFF_RE = re.compile(
    r"^[+-]\s*(?:export\s+)?(?:abstract\s+)?(?:class|interface|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b",
    re.MULTILINE,
)


def symbol_card_content_signature(
    entry: FileWitnessABIEntry,
    symbol: str,
    *,
    max_witnesses_per_symbol: int = 4,
    single_symbol_fallback: bool = False,
) -> str:
    """Return a file-epoch-independent content signature for a single symbol's delta card."""
    short = symbol.split(".")[-1]
    sig_delta = _extract_symbol_signature_delta(entry, symbol)
    norm_sig_delta = _ABI_HASH_DELTA_RE.sub("abi_changed", sig_delta)
    beh_delta = ""
    if entry.contract_delta_diff:
        beh_delta = _extract_compact_body_delta(
            entry,
            symbol,
            exclude_signature=(sig_delta != "behavior_changed (same signature)"),
        )
        if beh_delta == sig_delta:
            beh_delta = ""
    sym_witness_objs = [
        w
        for w in entry.diverging_witnesses
        if w.symbol == symbol or w.symbol.split(".")[-1] == short
    ]
    if not sym_witness_objs and entry.diverging_witnesses and single_symbol_fallback:
        sym_witness_objs = list(entry.diverging_witnesses)
    selected_w = _select_diverse_witnesses(sym_witness_objs, max(1, int(max_witnesses_per_symbol)))
    w_parts = [str(w.witness_hash or w.compact or "").strip() for w in selected_w if (w.witness_hash or w.compact)]
    sym_abi_hash = str(entry.symbol_abi_hashes.get(symbol) or "")
    raw = "\0".join((norm_sig_delta, sym_abi_hash, beh_delta, *w_parts))
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def extract_affected_symbols(
    entry: FileWitnessABIEntry,
    *,
    caller_refs: Iterable[str] | None = None,
) -> list[str]:
    """Return ordered affected symbol names for ``entry``, optionally filtered to ``caller_refs``."""
    ordered: list[str] = []
    seen: set[str] = set()
    for sym in (
        *entry.abi_changed_symbols,
        *entry.added_symbols,
        *entry.removed_symbols,
        *(w.symbol for w in entry.diverging_witnesses if w.symbol),
        *entry.modified_body_symbols,
    ):
        norm = str(sym or "").strip()
        if norm and norm not in seen:
            seen.add(norm)
            ordered.append(norm)
    dotted_parents = {s.split(".", 1)[0] for s in ordered if "." in s}
    if dotted_parents:
        keep_parents = set(entry.added_symbols) | set(entry.removed_symbols)
        keep_parents.update(w.symbol for w in entry.diverging_witnesses if w.symbol and "." not in w.symbol)
        if entry.contract_delta_diff:
            keep_parents.update(_CLASS_HEADER_DIFF_RE.findall(entry.contract_delta_diff))
            prefix = f"--- a/{entry.path}:"
            for ln in entry.contract_delta_diff.splitlines():
                if ln.startswith(prefix):
                    sec_sym = ln[len(prefix):].strip()
                    if sec_sym and "." not in sec_sym:
                        keep_parents.add(sec_sym)
        pruned = [s for s in ordered if "." in s or s not in dotted_parents or s in keep_parents]
        if pruned:
            ordered = pruned
    if caller_refs is not None:
        ref_set = {str(r).strip() for r in caller_refs if r}
        ref_shorts = {r.split(".")[-1] for r in ref_set}
        matched = [
            s
            for s in ordered
            if (
                s in ref_set
                or s.split(".")[-1] in ref_shorts
                or (
                    "." in s
                    and s.split(".", 1)[0] in ref_shorts
                    and s.split(".")[-1].startswith("__")
                    and s.split(".")[-1].endswith("__")
                )
            )
        ]
        if matched:
            return matched
    return ordered


def format_witness_briefing(
    entries: Sequence[FileWitnessABIEntry],
    *,
    max_witnesses: int = 6,
    symbol_scoped: bool = False,
    include_contract_delta_diff: bool = True,
    max_tokens: int = 250,
    max_witnesses_per_symbol: int = 2,
    affected_symbols: Iterable[str] | None = None,
    emitted_out: list[tuple[str, int]] | None = None,
) -> str:
    """Format diverging witnesses and ABI changes as a compact, deterministic briefing block.

    When ``symbol_scoped=True`` (B0 single-channel delta card), emits structured lines
    per affected imported symbol (``symbol``, ``signature_delta``, concise AST-scoped
    ``delta`` when body lines changed, and up to ``max_witnesses_per_symbol`` diverse
    compact ``witnesses`` lines), never dumps raw unified diffs, and caps total output to
    ``<= max_tokens`` tokens (default 250).
    """
    if not entries:
        return ""
    if symbol_scoped:
        max_chars = max(64, int(max_tokens) * 4)
        ref_filter = tuple(affected_symbols) if affected_symbols is not None else None
        blocks: list[str] = []
        used_chars = 0
        for entry in entries:
            if entry.early_cutoff:
                continue
            syms = extract_affected_symbols(entry, caller_refs=ref_filter)
            if not syms:
                syms = [Path(entry.path).stem]
            for sym in syms:
                short = sym.split(".")[-1]
                sig_delta = _extract_symbol_signature_delta(entry, sym)
                sym_witness_objs = [
                    w
                    for w in entry.diverging_witnesses
                    if w.symbol == sym or w.symbol.split(".")[-1] == short
                ]
                if not sym_witness_objs and entry.diverging_witnesses and len(syms) == 1:
                    sym_witness_objs = list(entry.diverging_witnesses)
                selected_w = _select_diverse_witnesses(sym_witness_objs, max(1, int(max_witnesses_per_symbol)))
                sym_witnesses = [w.compact for w in selected_w if (w.compact or "").strip()]
                card_lines = [
                    f"symbol: {entry.path}::{sym} (gen={entry.generation})",
                    f"signature_delta: {sig_delta}",
                ]
                if entry.contract_delta_diff:
                    beh_delta = _extract_compact_body_delta(
                        entry,
                        sym,
                        exclude_signature=(sig_delta != "behavior_changed (same signature)"),
                    )
                    if beh_delta and beh_delta != sig_delta:
                        card_lines.append(f"delta: {beh_delta}")
                if sym_witnesses:
                    compact_w = "; ".join(w.strip() for w in sym_witnesses if w.strip())
                    if compact_w:
                        card_lines.append(f"witnesses: {compact_w}")
                block = "\n".join(card_lines)
                sep_len = 1 if blocks else 0
                if used_chars + sep_len + len(block) > max_chars:
                    if not blocks:
                        blocks.append(block[:max_chars].rstrip())
                        if emitted_out is not None:
                            emitted_out.append((f"{entry.path}::{sym}", int(entry.effective_epoch or entry.generation)))
                    return "\n".join(blocks)
                blocks.append(block)
                if emitted_out is not None:
                    emitted_out.append((f"{entry.path}::{sym}", int(entry.effective_epoch or entry.generation)))
                used_chars += sep_len + len(block)
        return "\n".join(blocks)

    lines: list[str] = []
    shown = 0
    for entry in entries:
        if entry.early_cutoff:
            continue
        tags: list[str] = []
        if entry.abi_changed:
            changed = ", ".join(entry.abi_changed_symbols[:4])
            if changed:
                tags.append(f"ABI changed: {changed}")
            else:
                tags.append(f"ABI hash {entry.base_abi_hash}->{entry.file_abi_hash}")
        if entry.diverging_witnesses:
            tags.append(f"{len(entry.diverging_witnesses)} diverging witness(es)")
        header = f"[Swarm witness gen {entry.generation}] `{entry.path}` ({'; '.join(tags)})"
        lines.append(header)
        if include_contract_delta_diff and entry.contract_delta_diff:
            lines.append("```diff")
            lines.extend(entry.contract_delta_diff.splitlines())
            lines.append("```")
        for w in entry.diverging_witnesses:
            if shown >= max_witnesses:
                break
            lines.append(f"  - {w.compact}")
            shown += 1
    return "\n".join(lines)


_READ_SLICE_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
_LEADING_BRACKET_TAG_RE = re.compile(r"^(?:\[[^\]]*\]\s*)+")


def format_compact_read_witness_deltas(
    entries: Sequence[FileWitnessABIEntry],
    *,
    read_content: str = "",
    max_lines: int = 3,
    max_tokens: int = 120,
    include_body_delta: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    """Format up to ``max_lines`` plain-prose ``base -> peer`` witness lines for symbols in ``read_content``.

    Emits strictly plain prose (no bracketed tags like ``[WITNESS]``) capped under
    ``max_tokens`` tokens (default 120) so callers reading a peer-modified file see
    concrete behavioral deltas without notification bloat.
    """
    if not entries or max_lines <= 0 or max_tokens <= 0:
        return "", []

    slice_idents: set[str] = (
        set(_READ_SLICE_IDENT_RE.findall(read_content)) if read_content else set()
    )
    max_chars = max(48, (int(max_tokens) - 1) * 4)
    lines: list[str] = []
    selected: list[dict[str, Any]] = []
    seen_hashes: set[str] = set()
    used_chars = 0

    for entry in entries:
        if entry.early_cutoff:
            continue
        matching_witnesses = []
        for w in entry.diverging_witnesses:
            if w.witness_hash and w.witness_hash in seen_hashes:
                continue
            short_sym = w.symbol.split(".")[-1] if w.symbol else ""
            if slice_idents and w.symbol and w.symbol not in slice_idents and short_sym not in slice_idents:
                continue
            matching_witnesses.append(w)
        remaining_slots = max_lines - len(lines)
        for w in _select_diverse_witnesses(matching_witnesses, remaining_slots):
            if len(lines) >= max_lines:
                break
            raw_line = (w.compact or "").strip()
            if not raw_line:
                raw_line = format_compact_witness(
                    w.symbol, w.args, w.kwargs, w.base_out, w.peer_out, max_value_chars=MAX_DISPLAY_CHARS
                ).strip()
            plain = _LEADING_BRACKET_TAG_RE.sub("", raw_line).strip()
            if not plain:
                continue
            if "->" not in plain:
                b_txt = format_compact_value(w.base_out, max_chars=MAX_DISPLAY_CHARS)
                p_txt = format_compact_value(w.peer_out, max_chars=MAX_DISPLAY_CHARS)
                plain = f"{w.symbol}: base={b_txt} -> peer={p_txt}"
            sep = 1 if lines else 0
            if used_chars + sep + len(plain) > max_chars:
                if not lines:
                    clipped = plain[: max(16, max_chars - 3)].rstrip() + "..."
                    lines.append(clipped)
                    selected.append(w.to_dict())
                break
            lines.append(plain)
            selected.append(w.to_dict())
            if w.witness_hash:
                seen_hashes.add(w.witness_hash)
            used_chars += sep + len(plain)
        if include_body_delta and entry.contract_delta_diff and len(lines) < max_lines:
            for sym in extract_affected_symbols(entry):
                if len(lines) >= max_lines:
                    break
                short_sym = sym.split(".")[-1] if sym else ""
                if slice_idents and sym and sym not in slice_idents and short_sym not in slice_idents:
                    continue
                beh_delta = _extract_compact_body_delta(
                    entry,
                    sym,
                    max_part_chars=180,
                    max_lines=4,
                    allow_fallback=False,
                )
                if not beh_delta:
                    continue
                delta_line = f"{sym} diff: {beh_delta}"
                sep = 1 if lines else 0
                if used_chars + sep + len(delta_line) <= max_chars:
                    lines.append(delta_line)
                    used_chars += sep + len(delta_line)
        if len(lines) >= max_lines:
            break

    return "\n".join(lines), selected


def _is_py_test_rel_path(rel_posix: str) -> bool:
    norm = _normalize_rel_path(rel_posix)
    if not norm.endswith(".py"):
        return False
    p = Path(norm)
    if p.name in ("__init__.py", "conftest.py"):
        return False
    return (
        p.name.startswith("test_")
        or p.name.endswith("_test.py")
        or "tests" in p.parts
        or "test" in p.parts
    )


def extract_and_publish_witnesses_for_worktree(
    worktree: Path | str,
    *,
    witness_store: WitnessABIStore,
    agent_id: str,
    modified_paths: Sequence[str],
    test_paths: Sequence[str] = (),
    base_sha: str | None = None,
    rcu_generation: int = 0,
    rcu_overlay_files: Mapping[str, str] | None = None,
    python_bin: str | None = None,
    trace_timeout_s: float = 15.0,
    replay_timeout_s: float = DEFAULT_REPLAY_TIMEOUT_S,
    guard_fn: Any = None,
) -> WitnessABIPublishResult | None:
    """Out-of-band witness extraction and publication (runs off the interactive test critical path)."""
    if guard_fn is not None and not guard_fn():
        return None
    root = Path(worktree).resolve()
    norm_mod = sorted({_normalize_rel_path(p) for p in modified_paths if p})
    if not norm_mod:
        return None
    w_targets, abi_diffs, _, eff_base = compute_trace_targets(root, norm_mod, base_sha=base_sha)
    if not abi_diffs:
        return None

    py_exe = python_bin or sys.executable
    traced_calls: list[dict[str, Any]] = []
    if w_targets:
        candidate_tests: list[str] = []
        seen_t: set[str] = set()
        raw_sources: Sequence[str] = tuple(test_paths) if test_paths else tuple(norm_mod)
        for raw_t in raw_sources:
            raw_str = str(raw_t or "").strip()
            if not raw_str:
                continue
            file_part, sep, selector = raw_str.partition("::")
            nt = _normalize_rel_path(file_part)
            if not nt or not _is_py_test_rel_path(nt):
                continue
            target_spec = f"{nt}::{selector}" if sep and selector else nt
            if target_spec in seen_t:
                continue
            resolved_t = (root / nt).resolve()
            try:
                resolved_t.relative_to(root)
            except ValueError:
                continue
            if resolved_t.is_file():
                seen_t.add(target_spec)
                candidate_tests.append(target_spec)
        if not candidate_tests and test_paths:
            for raw_t in norm_mod:
                nt = _normalize_rel_path(raw_t)
                if not nt or nt in seen_t or not _is_py_test_rel_path(nt):
                    continue
                resolved_t = (root / nt).resolve()
                try:
                    resolved_t.relative_to(root)
                except ValueError:
                    continue
                if resolved_t.is_file():
                    seen_t.add(nt)
                    candidate_tests.append(nt)
        if candidate_tests:
            if guard_fn is not None and not guard_fn():
                return None
            base_env = {k: v for k, v in os.environ.items() if k in _SAFE_REPLAY_ENV_KEYS}
            base_env["PYTHONDONTWRITEBYTECODE"] = "1"
            src_dir = root / "src"
            py_parts = [str(src_dir) if src_dir.is_dir() else str(root)]
            rcu_manifest_tmp: Path | None = None
            if rcu_overlay_files:
                fd_rcu, raw_rcu = tempfile.mkstemp(prefix=".rcu-witness-trace-", suffix=".json")
                try:
                    os.close(fd_rcu)
                    rcu_manifest_tmp = Path(raw_rcu)
                    rcu_manifest_tmp.write_text(
                        json.dumps({"root": str(root), "files": dict(rcu_overlay_files)}, sort_keys=True),
                        encoding="utf-8",
                    )
                    base_env[RCU_MANIFEST_ENV] = str(rcu_manifest_tmp)
                    py_parts.insert(0, str(RCU_SITE_DIR))
                except OSError:
                    if rcu_manifest_tmp is not None:
                        rcu_manifest_tmp.unlink(missing_ok=True)
                    rcu_manifest_tmp = None
            base_env["PYTHONPATH"] = os.pathsep.join(py_parts)
            trace_env, spec_tmp, out_tmp = build_witness_trace_env(base_env, root, w_targets)
            try:
                proc = subprocess.run(
                    deprioritize_command([py_exe, "-m", "pytest", "-q", "--no-header", *candidate_tests]),
                    cwd=str(root),
                    env=trace_env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=max(2.0, float(trace_timeout_s)),
                    check=False,
                    start_new_session=True,
                )
                traced_calls = load_traced_calls(out_tmp) if proc.returncode == 0 else []
            except (OSError, subprocess.SubprocessError):
                traced_calls = []
            finally:
                for tmp_p in (spec_tmp, out_tmp, rcu_manifest_tmp):
                    if tmp_p is not None:
                        try:
                            tmp_p.unlink(missing_ok=True)
                        except OSError:
                            pass

    if guard_fn is not None and not guard_fn():
        return None
    return witness_store.publish_from_trace(
        root,
        agent_id=agent_id,
        modified_paths=norm_mod,
        traced_calls=traced_calls,
        base_sha=eff_base,
        rcu_generation=rcu_generation,
        rcu_overlay_files=rcu_overlay_files,
        python_bin=py_exe,
        replay_timeout_s=replay_timeout_s,
    )
