"""Zero-dependency Python AST contract-surface extractor for peer hub-spoke coordination.

Runs in O(file size) on a single edited `.py` file inside `PostToolUse(Edit)` hooks
(100-agent scalable: no per-agent state growth, no sequential writer chains).
Captures function/method signatures and returned dictionary/dataclass/TypedDict keys
so disjoint caller workers receive exact peer contract schemas through the board and
inbox delivery without guessing key names.
"""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from swarm_coordinator.symbols import _extract_python_surface

_DEF_OR_CLASS_RE = re.compile(r"^\s*(?:async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.MULTILINE)
_CONTRACT_SYMBOL_RE = re.compile(
    r"""^(?:PY|JS)_CONTRACT (?:class )?("(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'|[^\s("'\x60]+)(?=[( ])"""
)
_CLAIM_LIMIT = 400


def _dict_keys_from_node(node: ast.AST | None, local_dicts: dict[str, list[str]]) -> list[str]:
    if node is None:
        return []
    if isinstance(node, ast.Dict):
        keys: list[str] = []
        for k in node.keys:
            if isinstance(k, ast.Constant) and isinstance(k.value, str):
                keys.append(k.value)
        return keys
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "dict":
            return [kw.arg for kw in node.keywords if kw.arg]
    if isinstance(node, ast.Name) and node.id in local_dicts:
        return list(local_dicts[node.id])
    return []


def _format_args(args: ast.arguments) -> str:
    parts: list[str] = []
    for a in args.posonlyargs:
        parts.append(a.arg)
    if args.posonlyargs:
        parts.append("/")
    for a in args.args:
        parts.append(a.arg)
    if args.vararg:
        parts.append(f"*{args.vararg.arg}")
    elif args.kwonlyargs:
        parts.append("*")
    for a in args.kwonlyargs:
        parts.append(a.arg)
    if args.kwarg:
        parts.append(f"**{args.kwarg.arg}")
    return ", ".join(parts)


def extract_py_contract_surfaces(
    source: str, *, focus_symbol: str = "", focus_symbols: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Extract function/method/TypedDict/dataclass contract surfaces from Python source.

    Returns a deterministic list of dicts:
      `{"symbol": str, "signature": str, "return_keys": list[str], "kind": "function"|"class"}`
    Only surfaces that expose explicit dict keys / schema fields (or match `focus_symbol`)
    are returned so routine helper edits don't flood the board.
    """
    return _visible_surfaces(_extract_surfaces(source, focus_symbol), focus_symbol, focus_symbols)


def _visible_surfaces(surfaces, focus_symbol, focus_symbols):
    focus_short = focus_symbol.split(".")[-1]
    exact_symbols = set(focus_symbols)
    return [s for s in surfaces if s["return_keys"] or s["symbol"] in exact_symbols
            or (focus_short and s["symbol"].rsplit(".", 1)[-1] == focus_short)]


def _extract_surfaces(source: str, focus_symbol: str) -> list[dict[str, Any]]:
    if not source or not source.strip():
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    focus_short = focus_symbol.split(".")[-1] if focus_symbol else ""
    surfaces: list[dict[str, Any]] = []

    def _inspect_fn(fn: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str = "") -> None:
        qual = f"{prefix}.{fn.name}" if prefix else fn.name
        local_dicts: dict[str, list[str]] = {}
        return_keys: list[str] = []
        for stmt in ast.walk(fn):
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                k = _dict_keys_from_node(stmt.value, local_dicts)
                if k:
                    local_dicts[stmt.targets[0].id] = k
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
                k = _dict_keys_from_node(stmt.value, local_dicts)
                if k:
                    local_dicts[stmt.target.id] = k
        for stmt in ast.walk(fn):
            if isinstance(stmt, ast.Return):
                for k in _dict_keys_from_node(stmt.value, local_dicts):
                    if k not in return_keys:
                        return_keys.append(k)
        surfaces.append({
            "symbol": qual,
            "signature": f"{qual}({_format_args(fn.args)})",
            "return_keys": return_keys,
            "kind": "function",
        })

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _inspect_fn(node)
        elif isinstance(node, ast.ClassDef):
            base_names = {
                b.id if isinstance(b, ast.Name) else (b.attr if isinstance(b, ast.Attribute) else "")
                for b in node.bases
            }
            dec_names = {
                d.id if isinstance(d, ast.Name) else (
                    d.func.id if isinstance(d, ast.Call) and isinstance(d.func, ast.Name) else ""
                )
                for d in node.decorator_list
            }
            if "TypedDict" in base_names or "dataclass" in dec_names or node.name == focus_short:
                fields: list[str] = []
                for item in node.body:
                    if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                        fields.append(item.target.id)
                if fields:
                    surfaces.append({
                        "symbol": node.name,
                        "signature": f"class {node.name}",
                        "return_keys": fields,
                        "kind": "class",
                    })
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _inspect_fn(item, prefix=node.name)

    return surfaces


def format_py_contract_claim(path: str, surface: dict[str, Any]) -> str:
    """Format a compact, unambiguous contract line suitable for board claims and inbox pops."""
    keys = surface.get("return_keys") or []
    keys_str = ", ".join(repr(k) for k in keys[:20])
    sig = str(surface.get("signature") or surface.get("symbol") or "")
    if keys:
        return f"PY_CONTRACT {sig} ({path}) keys=[{keys_str}]"
    return f"PY_CONTRACT {sig} ({path})"


def _contract_claims_for_dedupe(
    board: Any, agent_id: str, topic: str, path: str,
) -> dict[str, tuple[str, str | None]]:
    store = getattr(board, "deterministic", board).store
    paths = json.dumps([path.strip().lstrip("./")])
    existing: dict[str, tuple[str, str | None]] = {}
    with store.tx() as conn:
        for text, group in conn.execute(
            "SELECT claim_text, json_extract(events.metadata_json, '$.py_contract_group') "
            "FROM claims LEFT JOIN events USING (seq) WHERE claims.topic = ? AND claims.agent_id = ? "
            "AND claims.retracted_by = '' AND claims.authority = 'peer' AND claims.paths_json = ? ORDER BY seq DESC",
            (topic, agent_id, paths),
        ):
            if match := _CONTRACT_SYMBOL_RE.match(text):
                existing.setdefault(match[1], (text, group))
    return existing


def retract_stale_snooped_contracts(board: Any, agent_id: str, root: Path) -> None:
    with board.deterministic.store.tx() as conn:
        claims = conn.execute(
            "SELECT claim_id, paths_json, evidence FROM claims "
            "WHERE topic = 'py_contract' AND agent_id = ? AND retracted_by = '' "
            "AND evidence GLOB 'git_snoop:*'",
            (agent_id,),
        ).fetchall()
    current: dict[str, dict[str, str] | None] = {}
    for claim_id, paths_json, evidence in claims:
        _, _, signature = evidence.partition(":")
        expected_hash, sep, symbol = signature.partition(":")
        paths = json.loads(paths_json)
        if not sep or len(paths) != 1:
            continue
        path = paths[0]
        if path not in current:
            file = (root / path).resolve()
            if not file.is_relative_to(root):
                continue
            try:
                content = file.read_text(encoding="utf-8", errors="replace")
            except FileNotFoundError:
                current[path] = {}
            except OSError:
                current[path] = None
            else:
                surface = _extract_python_surface(path, content)
                current[path] = ({s.name: s.sig_hash for s in surface.symbols if s.kind == "func"}
                                 if surface is not None else None)
        signatures = current[path]
        if signatures is not None and signatures.get(symbol) != expected_hash:
            board.retract_claim(agent_id, claim_id, reason="Git-snooped signature no longer current")


def sync_py_contract_claims(
    board: Any,
    agent_id: str,
    path: str,
    content: str | None,
    *,
    focus_symbol: str = "",
    added_text: str = "",
    snooped_signatures: dict[str, str] | None = None,
) -> list[str]:
    """Extract Python contract surfaces from an edited file and publish deduped board claims.

    Prioritizes symbols defined/modified in `added_text` (e.g., a newly appended hub function)
    plus `focus_symbol`, deduplicated against each symbol's latest published group.
    """
    if not content or not path.endswith(".py"):
        return []
    focus_symbols = tuple(snooped_signatures or ())
    added_syms = set(_DEF_OR_CLASS_RE.findall(added_text or ""))
    all_surfaces = _extract_surfaces(content, focus_symbol)
    surfaces = _visible_surfaces(all_surfaces, focus_symbol, focus_symbols)
    if not surfaces:
        return []
    target_names = set(added_syms)
    if focus_symbol:
        target_names.add(focus_symbol)
        target_names.add(focus_symbol.split(".")[-1])

    if focus_symbols:
        exact_symbols = set(focus_symbols)
        surfaces = [s for s in surfaces if s["symbol"] in exact_symbols]
    elif target_names:
        matched = [
            s for s in surfaces
            if s["symbol"] in target_names or s["symbol"].split(".")[-1] in target_names
        ]
        # Prefer surfaces with explicit return_keys, or any symbol explicitly defined in added_text
        if matched:
            surfaces = [s for s in matched if s.get("return_keys") or s["symbol"].split(".")[-1] in added_syms]
            if not surfaces:
                surfaces = matched[:2]
        else:
            surfaces = [s for s in surfaces if s.get("return_keys")][-4:]
    else:
        surfaces = [s for s in surfaces if s.get("return_keys")][-4:]

    existing = _contract_claims_for_dedupe(board, agent_id, "py_contract", path)

    groups: dict[str, list[tuple[dict[str, Any], str]]] = {s["symbol"]: [] for s in surfaces}
    for surface in all_surfaces:
        if surface["symbol"] in groups:
            groups[surface["symbol"]].append((surface, format_py_contract_claim(path, surface)))

    published: list[str] = []
    for symbol, entries in groups.items():
        # Keep the last occurrence so an identical overload never displaces the implementation.
        unique = {line[:_CLAIM_LIMIT]: (index, surface, line)
                  for index, (surface, line) in enumerate(entries)}
        entries = [(surface, line) for _, surface, line in sorted(unique.values())]
        implementation = entries[-1][1][:_CLAIM_LIMIT]
        siblings = sorted(line[:_CLAIM_LIMIT] for _, line in entries[:-1])
        members = [*siblings, implementation]
        group = json.dumps(members) if siblings else None
        previous_line, previous_group = existing.get(symbol, (None, None))
        if group and previous_group == group:
            continue
        if not group and (implementation, None) == (previous_line, previous_group):
            continue
        if previous_group and previous_group.startswith("["):
            previous_members = json.loads(previous_group)
            # Serving supersedes by symbol, so edited declarations must follow unchanged siblings.
            if implementation == previous_members[-1]:
                entries.sort(key=lambda entry: entry[1][:_CLAIM_LIMIT] not in previous_members)
        elif siblings and (implementation, hashlib.sha256(json.dumps(siblings).encode()).hexdigest()) == (
            previous_line, previous_group,
        ):
            continue
        for index, (surface, line) in enumerate(entries):
            metadata = {"py_contract_group": group} if group and index == len(entries) - 1 else {}
            if surface.get("return_keys") and len(line) <= _CLAIM_LIMIT:
                metadata["py_contract_claim"] = line
            evidence = f"git_snoop:{snooped_signatures[symbol]}:{symbol}" if snooped_signatures else ""
            board.record_claim(agent_id, "py_contract", line, paths=[path], evidence=evidence, metadata=metadata)
            published.append(line)
    return published
