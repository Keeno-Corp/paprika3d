"""Execution-backed observations from repeated runs of the same test node."""

from collections.abc import Sequence
import json
from pathlib import PurePosixPath
import re

from swarm_coordinator.paired_parent import CallEdge, Replay


TOPIC = "test_observation"
PREFIX = TOPIC + ": "
_FIELDS = (
    "test_path", "test_node", "test_digest", "baseline_head", "edited_head",
    "environment_digest", "provider_path", "provider_symbol", "caller_path", "caller_symbol",
    "failure_assertion",
)
MAX_RECEIPT_BYTES = 8192


def observation_path(path):
    if not isinstance(path, str) or not path or len(path) > 512 or "\x00" in path:
        return False
    parsed = PurePosixPath(path)
    return (not parsed.is_absolute() and ".." not in parsed.parts
            and parsed.as_posix() == path and parsed.suffix == ".py")


def _receipt_fields(data):
    if not isinstance(data, dict) or not all(isinstance(data.get(key), str) and data[key] for key in _FIELDS):
        return None
    receipt = {key: data[key] for key in _FIELDS}
    if (not all(observation_path(receipt[key]) for key in ("test_path", "provider_path", "caller_path"))
            or not receipt["test_node"].startswith(receipt["test_path"] + "::")
            or not all(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", receipt[key])
                       for key in ("baseline_head", "edited_head"))
            or receipt["baseline_head"] == receipt["edited_head"]
            or not all(re.fullmatch(r"[a-f0-9]{64}", receipt[key])
                       for key in ("test_digest", "environment_digest"))
            or len(json.dumps(receipt)) > MAX_RECEIPT_BYTES):
        return None
    return receipt


def receipt_summary(data):
    receipt = _receipt_fields(data)
    return PREFIX + json.dumps(receipt, sort_keys=True) if receipt else PREFIX


def receipt_from_summary(summary):
    if not summary.startswith(PREFIX) or len(summary) > len(PREFIX) + MAX_RECEIPT_BYTES:
        return None
    try:
        return _receipt_fields(json.loads(summary[len(PREFIX):]))
    except (ValueError, RecursionError):
        return None


def validate_test_observation(
    baseline: Sequence[Replay], edited: Sequence[Replay], *, edge: CallEdge, unchanged_signature: bool,
) -> tuple[dict[str, str] | None, str]:
    if len(baseline) < 2 or len(edited) < 2:
        return None, "insufficient-repeats"
    receipts = (*baseline, *edited)
    for field, reason in (
        ("node", "test-node-mismatch"), ("test_digest", "test-bytes-mismatch"),
        ("environment_digest", "environment-mismatch"),
    ):
        if len({getattr(item, field) for item in receipts}) != 1:
            return None, reason
    if any(len(set(group)) != 1 for group in (baseline, edited)):
        return None, "nondeterministic-observation"
    before, after = baseline[0], edited[0]
    if before.outcome != "passed" or after.outcome not in ("passed", "failed"):
        return None, "not-comparable"
    if after.outcome == "passed":
        return None, "observation-unchanged"
    if not unchanged_signature or edge not in before.edges or edge not in after.edges:
        return None, "no-matched-provider-edit"
    assertion = after.failure_assertion
    if (not assertion.startswith(">") or not any(
        line.startswith("AssertionError:") for line in assertion.splitlines()
    )):
        return None, "no-test-assertion"
    receipt = _receipt_fields({
        "test_path": before.node.partition("::")[0],
        "test_node": before.node,
        "test_digest": before.test_digest,
        "baseline_head": before.head,
        "edited_head": after.head,
        "environment_digest": before.environment_digest,
        "provider_path": edge.provider.path,
        "provider_symbol": edge.provider.name,
        "caller_path": edge.caller.path,
        "caller_symbol": edge.caller.name,
        "failure_assertion": assertion,
    })
    return (receipt, "validated") if receipt else (None, "invalid-replay-provenance")


class TestObservationPublisher:
    def publish(self, board, agent, baseline, edited, *, edge, unchanged_signature):
        receipt, reason = validate_test_observation(
            baseline, edited, edge=edge, unchanged_signature=unchanged_signature,
        )
        if receipt is None:
            return None, reason
        claim, _ = board.record_claim(
            agent, TOPIC, f"{receipt['test_node']} passed before the provider edit and failed after",
            paths=[receipt["provider_path"]],
            metadata={"symbols": [receipt["provider_symbol"]], "head_sha": receipt["baseline_head"],
                      TOPIC: receipt},
        )
        return claim, reason
