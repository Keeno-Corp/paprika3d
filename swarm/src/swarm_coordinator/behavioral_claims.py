"""Bounded Python behavior evidence from source the workers actually edited."""

import ast
from collections import Counter
from copy import copy
from difflib import unified_diff
from hashlib import sha256
from textwrap import shorten

from swarm_coordinator.behavioral_advisory import (
    ADVISORY_LIMIT,
    BehavioralAdvisory,
    extract_behavioral_advisories,
    extract_code_behavior_deltas,
)
from swarm_coordinator.import_graph import _python_tree, python_calls_in_ranges

TOPIC = "behavioral_delta"
PREFIX = TOPIC + ": "
FINGERPRINT = "behavioral_fingerprint"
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
    diff = _diff(old, new)
    if len(diff) > DELTA_LIMIT:
        code_old, code_new = _without_docstring(before, old), _without_docstring(after, new)
        code_diff = _diff(code_old, code_new)
        if code_diff and len(code_diff) < len(diff):
            diff = code_diff
    return diff if len(diff) <= DELTA_LIMIT else diff[:DELTA_LIMIT - 4] + "\n..."


def _diff(old, new):
    return "\n".join(list(unified_diff(old.splitlines(), new.splitlines(), n=1, lineterm=""))[2:])


def _without_docstring(node, source):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and ast.get_docstring(node, clean=False) is not None:
        code = copy(node)
        code.body = node.body[1:] or [ast.Pass()]
        return ast.unparse(code)
    return source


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
        old_key = ast.dump(a, include_attributes=False) if a is not None else ""
        new_key = ast.dump(b, include_attributes=False) if b is not None else ""
        if old_key == new_key:
            continue
        if change := _delta(a, b):
            yield name, change, b, sha256(f"{old_key}\0{new_key}".encode()).hexdigest()


def python_behavior_fingerprints(before, after):
    return {name: fingerprint for name, _, _, fingerprint in _python_behavior_deltas(before, after)}


def python_proposal_evidence(path, before, after, *, repo_root):
    old_tree, new_tree = _tree(before), _tree(after)
    if old_tree is None or new_tree is None:
        return []
    changes = []
    for index, (name, delta, node, _) in enumerate(_python_behavior_deltas(before, after)):
        if index >= SYMBOL_LIMIT:
            break
        if node is not None:
            changes.append((name, delta, node.lineno, node.end_lineno))
    declarations = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    old_statements = Counter(ast.dump(node, include_attributes=False) for node in old_tree.body
                             if not isinstance(node, declarations))
    module_changes = []
    for node in new_tree.body:
        if len(changes) >= SYMBOL_LIMIT:
            break
        if isinstance(node, declarations):
            continue
        key = ast.dump(node, include_attributes=False)
        if old_statements[key]:
            old_statements[key] -= 1
        else:
            module_changes.append(node)
    if module_changes:
        delta = _delta(None, ast.Module(body=module_changes, type_ignores=[]))
        changes.extend(("<module>", delta, node.lineno, node.end_lineno) for node in module_changes)
    calls = python_calls_in_ranges(
        path, after, [(start, end) for _, _, start, end in changes], repo_root=repo_root,
    )
    evidence = []
    for target, symbol, call, line in calls:
        for name, delta, start, end in changes:
            if start <= line <= end:
                evidence.append([target, symbol, shorten(call, width=160, placeholder=" ..."), name, delta])
                if len(evidence) == SYMBOL_LIMIT:
                    return evidence
    return evidence


class BehavioralClaimPublisher:
    def __init__(self):
        self._bases = {}
        self._active = {}

    def publish(self, board, agent, path, before, after, *, head_sha=""):
        if not path.endswith(".py"):
            return
        base = self._bases.setdefault(path, before)
        active = self._active.setdefault(path, {})
        changes = {}
        for name, delta, _, fingerprint in _python_behavior_deltas(base, after):
            changes[name] = (delta, fingerprint)
            if len(changes) == SYMBOL_LIMIT:
                break
        for name, (claim_id, fingerprint) in list(active.items()):
            if name not in changes or changes[name][1] != fingerprint:
                board.retract_claim(agent, claim_id, reason="Applied source changed")
                del active[name]
        for name, (delta, fingerprint) in changes.items():
            if name not in active:
                claim, _ = board.record_claim(
                    agent, TOPIC, f"{name}\n{delta}", paths=[path],
                    metadata={"symbols": [name], TOPIC: delta, "head_sha": head_sha, FINGERPRINT: fingerprint},
                )
                active[name] = (claim["claim_id"], fingerprint)

    def publish_verified(
        self,
        board,
        agent,
        file_changes,
        *,
        head_sha="",
        provider_revision="",
        passed_test_nodeids=None,
    ) -> list[BehavioralAdvisory]:
        """Publish exact-revision behavioral diffs + provider test assertions after tests pass."""
        advisories = extract_behavioral_advisories(
            file_changes,
            provider_revision=provider_revision,
            verified_by_tests=True,
            passed_test_nodeids=passed_test_nodeids,
        )
        by_path: dict[str, dict[str, BehavioralAdvisory]] = {}
        for adv in advisories:
            by_path.setdefault(adv.path, {})[adv.symbol] = adv

        touched_prod_paths = {
            path for path in file_changes
            if path.endswith(".py") and (path in by_path or path in self._active)
        }
        for path in sorted(touched_prod_paths):
            active = self._active.setdefault(path, {})
            desired = by_path.get(path, {})
            before, after = file_changes.get(path, (None, None))
            source_fps = python_behavior_fingerprints(before, after) if desired else {}
            code_fps = (
                {sym: cfp for sym, _, cfp in extract_code_behavior_deltas(before, after)}
                if desired
                else {}
            )
            for name, (claim_id, fingerprint) in list(active.items()):
                adv = desired.get(name)
                if adv is None or adv.fingerprint != fingerprint:
                    board.retract_claim(agent, claim_id, reason="Verified provider revision updated")
                    del active[name]
            for name, adv in desired.items():
                if name not in active:
                    rendered = adv.format()
                    source_fp = source_fps.get(name) or code_fps.get(name) or adv.fingerprint
                    claim, _ = board.record_claim(
                        agent,
                        TOPIC,
                        rendered,
                        paths=[path],
                        metadata={
                            "symbols": [name],
                            TOPIC: rendered,
                            "head_sha": head_sha,
                            "provider_revision": adv.provider_revision,
                            "verified_by_tests": True,
                            "test_assertions": list(adv.test_assertions),
                            "test_paths": list(adv.test_paths),
                            "advisory_fingerprint": adv.fingerprint,
                            FINGERPRINT: source_fp,
                        },
                    )
                    active[name] = (claim["claim_id"], adv.fingerprint)
        return advisories
