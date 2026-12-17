"""Bounded Python behavior evidence from source the workers actually edited."""

import ast
from difflib import unified_diff
from textwrap import shorten

from swarm_coordinator.import_graph import _python_tree, python_calls_in_ranges

TOPIC = "behavioral_delta"
PREFIX = TOPIC + ": "
SOURCE_LIMIT = 512_000
DELTA_LIMIT = 720
SYMBOL_LIMIT = 8


def _functions(tree):
    def collect(body, prefix=""):
        for node in body:
            if isinstance(node, ast.ClassDef):
                yield from collect(node.body, prefix + node.name + ".")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield prefix + node.name, node

    return dict(collect(tree.body))


def _delta(before, after):
    old = ast.unparse(before) if before is not None else ""
    new = ast.unparse(after) if after is not None else ""
    if old == new:
        return ""
    if len(old) + len(new) <= DELTA_LIMIT - 20:
        return f"Before:\n{old or '(absent)'}\nAfter:\n{new or '(absent)'}"
    diff = "\n".join(list(unified_diff(old.splitlines(), new.splitlines(), n=1, lineterm=""))[2:])
    return diff if len(diff) <= DELTA_LIMIT else diff[:DELTA_LIMIT - 4] + "\n..."


def _tree(source):
    return _python_tree(source or "") if source is None or len(source) <= SOURCE_LIMIT else None


def _python_behavior_deltas(before, after):
    old_tree, new_tree = _tree(before), _tree(after)
    if old_tree is None or new_tree is None:
        return
    old, new = _functions(old_tree), _functions(new_tree)
    for name in dict.fromkeys((*new, *old)):
        if len(name) > 128:
            continue
        a, b = old.get(name), new.get(name)
        if (a is not None and b is not None
                and ast.dump(a, include_attributes=False) == ast.dump(b, include_attributes=False)):
            continue
        if change := _delta(a, b):
            yield name, change, b


def python_proposal_evidence(path, before, after, *, repo_root):
    changes = {}
    for index, (name, delta, node) in enumerate(_python_behavior_deltas(before, after)):
        if index >= SYMBOL_LIMIT:
            break
        if node is not None:
            changes[name] = (delta, node.lineno, node.end_lineno)
    calls = python_calls_in_ranges(
        path, after, [(start, end) for _, start, end in changes.values()], repo_root=repo_root,
    )
    evidence = []
    for target, symbol, call, line in calls:
        for name, (delta, start, end) in changes.items():
            if start <= line <= end:
                evidence.append([target, symbol, shorten(call, width=160, placeholder=" ..."), name, delta])
                if len(evidence) == SYMBOL_LIMIT:
                    return evidence
    return evidence


class BehavioralClaimPublisher:
    def __init__(self):
        self._bases = {}
        self._active = {}

    def publish(self, board, agent, path, before, after):
        if not path.endswith(".py"):
            return
        base = self._bases.setdefault(path, before)
        active = self._active.setdefault(path, {})
        changes = {}
        for name, delta, _ in _python_behavior_deltas(base, after):
            changes[name] = delta
            if len(changes) == SYMBOL_LIMIT:
                break
        for name, (claim_id, delta) in list(active.items()):
            if changes.get(name) != delta:
                board.retract_claim(agent, claim_id, reason="Applied source changed")
                del active[name]
        for name, delta in changes.items():
            if name not in active:
                claim, _ = board.record_claim(
                    agent, TOPIC, f"{name}\n{delta}", paths=[path],
                    metadata={"symbols": [name], TOPIC: delta},
                )
                active[name] = (claim["claim_id"], delta)
