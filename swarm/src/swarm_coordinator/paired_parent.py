"""Read-only attribution for a single identical test replayed at three Git heads."""

import ast
from dataclasses import dataclass
from difflib import unified_diff
from pathlib import Path
import re
import subprocess
from typing import Literal


@dataclass(frozen=True, order=True)
class Symbol:
    path: str
    name: str


@dataclass(frozen=True)
class CallEdge:
    provider: Symbol
    caller: Symbol


@dataclass(frozen=True)
class Replay:
    head: str
    node: str
    test_digest: str
    environment_digest: str
    outcome: Literal["passed", "failed", "inconclusive"]
    edges: frozenset[CallEdge] = frozenset()
    failure_assertion: str = ""


@dataclass(frozen=True)
class Candidate:
    edge: CallEdge
    node: str
    provider_head: str
    caller_head: str
    merged_head: str


@dataclass(frozen=True)
class PairedParentEvidence:
    provider: Replay
    caller: Replay
    merged: Replay


@dataclass(frozen=True)
class BehavioralConflictTicket(Candidate):
    failure_assertion: str
    provider_diff_summary: str


def attribute(
    provider: Replay,
    caller: Replay,
    merged: Replay,
    *,
    provider_changes: frozenset[Symbol],
    caller_changes: frozenset[Symbol],
) -> tuple[Candidate | None, str]:
    """Require clean parents, a merged test-body failure and one edited runtime edge."""
    if any((parent.node, parent.test_digest, parent.environment_digest) !=
           (merged.node, merged.test_digest, merged.environment_digest)
           for parent in (provider, caller)):
        return None, "replay-provenance-mismatch"
    if provider.outcome != "passed" or caller.outcome != "passed":
        return None, "parent-not-green"
    if merged.outcome == "passed":
        return None, "merged-green"
    if merged.outcome != "failed":
        return None, "merged-not-comparable"
    edges = {edge for edge in merged.edges
             if edge.provider in provider_changes and edge.caller in caller_changes}
    if len(edges) != 1:
        return None, "ambiguous-edited-edge" if edges else "missing-edited-edge"
    return Candidate(edges.pop(), merged.node, provider.head, caller.head, merged.head), "attributed"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, encoding="utf-8",
        check=True, timeout=5,
    ).stdout


def _functions(module, prefix=""):
    for node in module.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + node.name, node
        elif isinstance(node, ast.ClassDef):
            yield from _functions(node, prefix + node.name + ".")


def _edits(repo, base, head, symbols, *, same_signature):
    edits = {}
    paths = _git(repo, "diff", "--no-renames", "--name-only", "--diff-filter=M", "-z", base, head)
    for path in sorted({symbol.path for symbol in symbols} & set(paths.split("\0"))):
        before = _git(repo, "show", f"{base}:{path}")
        after = _git(repo, "show", f"{head}:{path}")
        old_functions = dict(_functions(ast.parse(before)))
        for name, node in _functions(ast.parse(after)):
            symbol = Symbol(path, name)
            if symbol not in symbols:
                continue
            old = old_functions.get(name)
            if same_signature and (old is None or type(old) is not type(node)
                                   or ast.dump(old.args) != ast.dump(node.args)
                                   or (old.returns and ast.dump(old.returns))
                                   != (node.returns and ast.dump(node.returns))):
                continue
            if old is None or ast.dump(old) != ast.dump(node):
                edits[symbol] = (
                    ast.get_source_segment(before, old) if old is not None else None,
                    ast.get_source_segment(after, node),
                )
    return edits


def behavioral_ticket(
    repo: Path, base: str, head: str, evidence: PairedParentEvidence,
) -> tuple[BehavioralConflictTicket | None, str]:
    """Build a ticket from operator-supplied replay evidence for one exact Git merge."""
    provider, caller, merged = evidence.provider, evidence.caller, evidence.merged
    if (merged.head != head or provider.head == caller.head
            or not all(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha)
                       for sha in (base, head, provider.head, caller.head))):
        return None, "replay-head-mismatch"
    # Let the observer reject ineligible replays without reading their source.
    _, reason = attribute(provider, caller, merged, provider_changes=frozenset(),
                          caller_changes=frozenset())
    if reason != "missing-edited-edge":
        return None, reason
    if not merged.failure_assertion.strip() or len(merged.failure_assertion) > 2048:
        return None, "missing-or-oversize-failure-assertion"
    edges = {edge for edge in merged.edges
             if edge.provider.path.endswith(".py") and edge.caller.path.endswith(".py")}
    if len({symbol.path for edge in edges for symbol in (edge.provider, edge.caller)}) > 8:
        return None, "too-many-replay-paths"
    try:
        parents = _git(repo, "show", "-s", "--format=%P", head).split()
        if len(parents) != 2 or set(parents) != {provider.head, caller.head}:
            return None, "replay-head-mismatch"
        if _git(repo, "merge-base", "--all", provider.head, caller.head).split() != [base]:
            return None, "replay-head-mismatch"
        providers = _edits(repo, base, provider.head, {edge.provider for edge in edges},
                           same_signature=True)
        callers = _edits(repo, base, caller.head, {edge.caller for edge in edges},
                         same_signature=False)
    except (OSError, UnicodeError, SyntaxError, subprocess.SubprocessError):
        return None, "replay-source-unavailable"
    candidate, reason = attribute(provider, caller, merged, provider_changes=frozenset(providers),
                                  caller_changes=frozenset(callers))
    if candidate is None:
        return None, reason
    path = candidate.edge.provider.path
    before, after = providers[candidate.edge.provider]
    try:
        for symbol, edit in ((candidate.edge.provider, providers[candidate.edge.provider]),
                             (candidate.edge.caller, callers[candidate.edge.caller])):
            merged_source = _git(repo, "show", f"{head}:{symbol.path}")
            node = dict(_functions(ast.parse(merged_source))).get(symbol.name)
            if node is None or ast.get_source_segment(merged_source, node) != edit[1]:
                return None, "replay-source-mismatch"
    except (OSError, UnicodeError, SyntaxError, subprocess.SubprocessError):
        return None, "replay-source-unavailable"
    summary = "\n".join(unified_diff(before.splitlines(), after.splitlines(),
                                     fromfile=f"base:{path}", tofile=f"provider:{path}", lineterm=""))
    if not summary or len(summary) > 4096:
        return None, "missing-or-oversize-provider-diff"
    return BehavioralConflictTicket(
        candidate.edge, candidate.node, candidate.provider_head, candidate.caller_head,
        candidate.merged_head, merged.failure_assertion, summary,
    ), reason
