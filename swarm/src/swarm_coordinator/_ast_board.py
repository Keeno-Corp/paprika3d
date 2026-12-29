"""Pure-Python AST-only fallback board & event types for `b0-minimal` without `memory_filter`.

Used by `DecisionBoardSlot` / `make_decision_slot_factory(shortlister="ast_only")` when
`embedding-line` (`memory_filter`) or `torch` is not installed on `sys.path`.
Neural/API profiles (`shortlister != "ast_only"` or `scorer is None`) still require
`memory_filter` and raise an actionable `ModuleNotFoundError` when it is absent.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass, replace
from enum import StrEnum
import math
import re
from typing import Any

VECTOR_SIZE = 768
ARCHIVE_LIMIT = 64
BANK_LIMITS: dict[str, int] = {"contract": 128, "deadend": 48, "taint": 16, "general": 16}
FAILURES = frozenset({"test_fail", "attempt_failed"})
SUCCESSES = frozenset({"test_pass", "attempt_worked"})
WRITES = FAILURES | SUCCESSES | {"claim", "edit", "retract"}
LIVE_EDIT_KINDS = frozenset({"edit", "claim"})
HANDOFF_KINDS = frozenset({"release", "publish_ok", "stop", "turn"})
BRIEFING_TOKEN_LIMIT = 80

_PATH = r"(?:[\w.-]+/)+[\w.-]*\w|[\w-]+\.(?:py|js|jsx|ts|tsx|glsl|wgsl|rs|go|java|cpp|json)"
_MARKED_SYMBOL = re.compile(r"`([A-Za-z_]\w*)`|\b([A-Za-z_]\w*)\(")
_NOTE = re.compile(
    r"^\s*(?:note\b|docs?\s*:|(?:editing|adding|updating|changing|removing)\s+(?:(?:a|an|the)\s+)?"
    r"(?:docstrings?|comments?|readme)\b|comment(?:ing)?\s+(?:that|explaining|warning)\b)",
    re.IGNORECASE,
)
_PREFIX = re.compile(
    r"^(?:attempt (?:failed|worked)|invariant|contract|claim|editing|edit|updating|update|fix|note)"
    r"(?:\s+(?:(?:on|in)\s+)?[\w./-]+){0,3}\s*:\s*",
    re.IGNORECASE,
)


_OPTIONAL_ML_ROOTS = ("memory_filter", "torch", "numpy", "scipy", "transformers")


def is_missing_memory_filter_error(exc: ModuleNotFoundError) -> bool:
    name = exc.name or ""
    return any(name == root or name.startswith(f"{root}.") for root in _OPTIONAL_ML_ROOTS)


class WriteOp(StrEnum):
    ADD_NEW = "ADD_NEW"
    DEDUP_MERGE = "DEDUP_MERGE"
    SUPERSEDE_ARCHIVE = "SUPERSEDE_ARCHIVE"
    RESOLVE_CANCEL = "RESOLVE_CANCEL"
    PROTECT_PEER_CONFLICT = "PROTECT_PEER_CONFLICT"


@dataclass(frozen=True)
class SwarmEvent:
    seq: int
    epoch: int
    agent_id: str
    kind: str
    paths: tuple[str, ...] = ()
    symbols: tuple[str, ...] = ()
    summary: str = ""
    read_edges: tuple[int, ...] = ()
    attempt_status: str = "none"
    git_stale_steps: int = 0


@dataclass(frozen=True)
class SwarmQuery:
    agent_id: str
    kind: str
    paths: tuple[str, ...]
    symbols: tuple[str, ...]
    summary: str
    query_mode: str = "live"
    label: int = 0
    target_seqs: tuple[int, ...] = ()
    category: str = "clean"
    v0_visible: bool = False


@dataclass(frozen=True)
class Briefing:
    fired: bool
    seq: int
    p_fire: float
    action: str
    text: str
    gate_logits: tuple[float, ...] = ()


_SILENT = Briefing(False, -1, 0.0, "ALLOW_SILENT", "")


@dataclass(frozen=True)
class Calibration:
    tau_abstain: float = 0.60
    tau_block: float = 0.80

    def __post_init__(self) -> None:
        for value in (self.tau_abstain, self.tau_block):
            if not math.isfinite(value) or not 0.0 <= value <= 1.0:
                raise ValueError("thresholds must be finite probabilities")


@dataclass(frozen=True)
class BankCalibration:
    contract: Calibration = Calibration()
    deadend: Calibration = Calibration()
    taint: Calibration = Calibration()


@dataclass(frozen=True)
class Slot:
    event: SwarmEvent
    bank: str
    vector: Any = None
    corroboration_count: int = 1
    conflicts: tuple[int, ...] = ()
    retracted: bool = False
    resolved_by: int | None = None


@dataclass(frozen=True)
class WriteResult:
    op: WriteOp
    affected: tuple[int, ...] = ()
    admitted: bool = False


@dataclass(frozen=True)
class RollbackResult:
    branch: str
    retracted: tuple[int, ...] = ()
    restored: tuple[int, ...] = ()
    unrestored: tuple[int, ...] = ()
    tainted: tuple[int, ...] = ()


@dataclass(frozen=True)
class ReadResult:
    briefing: Briefing
    shortlist: tuple[int, ...] = ()
    fire_score: float = 0.0
    block_score: float = 0.0
    pairwise_fire_score: float = 0.0
    listwise_fire_score: float | None = None


def render_briefing(action: str, slot: Mapping[str, Any]) -> str:
    head = f"[{action}] seq {slot['seq']}"
    if action in ("WARN_PROVENANCE", "BLOCK_EDIT", "HANDOFF_MERGE"):
        head += f" by {slot['agent_id']} ({slot['kind']}) on {' '.join(slot.get('paths_raw', ()))}"
        if slot.get("tau_eff", 0.0) > 0.5:
            head += " | built on a retracted claim"
    words = (head + ": " + slot.get("summary", "")).split()
    return " ".join(words[:BRIEFING_TOKEN_LIMIT])


def file_stems(paths: Sequence[str]) -> set[str]:
    stems: set[str] = set()
    for path in paths:
        leaf = path.replace("\\", "/").rsplit("/", 1)[-1]
        stem = leaf.rsplit(".", 1)[0].casefold()
        if len(stem) >= 2 and stem.replace("_", "").isalnum():
            stems.add(stem)
    return stems


def alpha_canonicalize(
    texts: Sequence[str], *, paths: Iterable[str] = (), symbols: Iterable[str] = (),
) -> tuple[str, ...]:
    file_ids = {p for p in paths if p}
    sym_ids = {s for s in symbols if s}
    sym_ids.update(m[1] or m[2] for text in texts for m in _MARKED_SYMBOL.finditer(text))
    explicit = "|".join(re.escape(s) for s in sorted(file_ids | sym_ids, key=lambda s: (-len(s), s)))
    alternatives = f"|(?:{explicit})" if explicit else ""
    token = re.compile(rf"(?<![\w./-])(?:(?P<file>{_PATH}){alternatives})(?![\w/-])")
    files: dict[str, str] = {}
    syms: dict[str, str] = {}

    def rename(match: re.Match[str]) -> str:
        value = match[0]
        is_file = match.lastgroup == "file" or value in file_ids
        table, prefix = (files, "file") if is_file else (syms, "sym")
        return table.setdefault(value, f"{prefix}_{len(table)}")

    return tuple(token.sub(rename, text) for text in texts)


def canonical_items(items: Sequence[SwarmEvent | SwarmQuery]) -> tuple[str, ...]:
    return alpha_canonicalize(
        [_PREFIX.sub("", item.summary.strip()) for item in items],
        paths=(path for item in items for path in item.paths),
        symbols=(sym for item in items for sym in item.symbols),
    )


def _locus(a: SwarmEvent | SwarmQuery, b: SwarmEvent | SwarmQuery, import_edges: Mapping[str, set[str]] | None = None) -> bool:
    if set(a.paths).intersection(b.paths) or set(a.symbols).intersection(b.symbols):
        return True
    if import_edges and a.paths and b.paths:
        a_paths = set(a.paths)
        b_paths = set(b.paths)
        for src, dsts in import_edges.items():
            if src in a_paths and dsts.intersection(b_paths):
                return True
            if src in b_paths and dsts.intersection(a_paths):
                return True
    return False


class AstOnlyDecisionBoard:
    """Zero-ML pure-Python board backing `DecisionBoardSlot` under `shortlister='ast_only'`."""

    cross_file_cosine_floor = None
    disjoint_symbol_cosine_floor = None

    def __init__(
        self,
        bi_encoder: Any,
        scorer: Any,
        *,
        read_limit: int = 8,
        calibration: BankCalibration | Calibration | None = None,
        hybrid_encoder: Any = None,
        structural_write_pair: Any = None,
        require_import_symbol: bool = False,
        tau_warn: float | None = None,
    ) -> None:
        self.bi_encoder = bi_encoder
        self.scorer = scorer
        self.read_limit = int(read_limit)
        if isinstance(calibration, Calibration):
            self.calibration: BankCalibration = BankCalibration(
                contract=calibration, deadend=calibration, taint=calibration,
            )
        elif calibration is None:
            self.calibration = BankCalibration()
        else:
            self.calibration = calibration
        self._hybrid_encoder = hybrid_encoder
        self._structural_write_pair = structural_write_pair
        self.require_import_symbol = bool(require_import_symbol)
        self.tau_warn = tau_warn
        self._banks: dict[str, dict[int, Slot]] = {name: {} for name in BANK_LIMITS}
        self._bank_limits: dict[str, int] = dict(BANK_LIMITS)
        self._archive: dict[int, Slot] = {}
        self._branch_of: dict[int, str] = {}
        self._undo: dict[str, list[tuple[Slot, Slot]]] = {}
        self._roles: dict[str, str] = {}
        self._import_edges: dict[str, set[str]] = {}
        self._fresh: Any = None
        self._score_snapshot: Any = None

    def role_of(self, agent_id: str) -> str | None:
        return self._roles.get(agent_id)

    def authorize(self, agent_id: str, role: str | None) -> None:
        if role is None:
            self._roles.pop(agent_id, None)
        else:
            self._roles[agent_id] = role

    @property
    def live_slots(self) -> tuple[Slot, ...]:
        return tuple(slot for bank in self._banks.values() for slot in bank.values())

    @property
    def archive_slots(self) -> tuple[Slot, ...]:
        return tuple(self._archive.values())

    def _locate(self, seq: int) -> tuple[dict[int, Slot], Slot] | None:
        for bank in (*self._banks.values(), self._archive):
            if seq in bank:
                return bank, bank[seq]
        return None

    def _squashed(self) -> set[int]:
        return {
            seq for seq, slot in self._archive.items()
            if slot.retracted or slot.resolved_by is not None
        }

    def _archive_slot(
        self,
        slot: Slot,
        *,
        retracted: bool = False,
        resolved_by: int | None = None,
        branch: str | None = None,
    ) -> None:
        self._banks[slot.bank].pop(slot.event.seq, None)
        archived = (
            replace(slot, retracted=retracted, resolved_by=resolved_by)
            if (slot.retracted != retracted or slot.resolved_by != resolved_by)
            else slot
        )
        self._archive[slot.event.seq] = archived
        if branch is not None:
            self._undo.setdefault(branch, []).append((slot, archived))
        if len(self._archive) > ARCHIVE_LIMIT:
            del self._archive[next(iter(self._archive))]

    def _admit(self, slot: Slot, *, branch: str | None = None) -> bool:
        bank = self._banks[slot.bank]
        if len(bank) >= self._bank_limits[slot.bank]:
            if slot.bank == "contract":
                return False
            oldest = min(bank.values(), key=lambda s: (s.corroboration_count, s.event.epoch, s.event.seq))
            self._archive_slot(oldest, branch=branch)
        bank[slot.event.seq] = slot
        return True

    def write(
        self,
        event: SwarmEvent,
        *,
        branch: str | None = None,
        structural_supersedes: Sequence[int] = (),
    ) -> WriteResult:
        if branch is not None:
            self._branch_of[event.seq] = branch
            self._undo.setdefault(branch, [])

        if event.kind == "retract":
            affected: list[int] = []
            for target_seq in event.read_edges:
                found = self._locate(target_seq)
                if found is not None and found[0] is not self._archive and found[1].event.agent_id == event.agent_id:
                    self._archive_slot(found[1], retracted=True, resolved_by=event.seq, branch=branch)
                    affected.append(target_seq)
            return WriteResult(WriteOp.RESOLVE_CANCEL, tuple(sorted(affected)), False)

        if event.kind in SUCCESSES:
            affected = []
            deadends = self._banks["deadend"]
            for target_seq in list(event.read_edges):
                slot = deadends.get(target_seq)
                if slot is not None and (
                    slot.event.agent_id == event.agent_id or self.role_of(event.agent_id) is not None
                ):
                    self._archive_slot(slot, resolved_by=event.seq, branch=branch)
                    affected.append(target_seq)
            return WriteResult(WriteOp.RESOLVE_CANCEL, tuple(sorted(affected)), False)

        if event.kind not in WRITES or _NOTE.match(event.summary):
            return WriteResult(WriteOp.ADD_NEW, (), False)

        superseded: list[int] = []
        if structural_supersedes:
            contracts = self._banks["contract"]
            for seq in structural_supersedes:
                slot = contracts.get(seq)
                if slot is not None:
                    self._archive_slot(slot, resolved_by=event.seq, branch=branch)
                    superseded.append(seq)

        bank_name = (
            "contract" if event.kind == "claim"
            else "deadend" if event.kind in FAILURES
            else "general"
        )
        admitted = self._admit(Slot(event=event, bank=bank_name, vector=None), branch=branch)
        if admitted and superseded:
            return WriteResult(WriteOp.SUPERSEDE_ARCHIVE, tuple(sorted(superseded)), True)
        return WriteResult(WriteOp.ADD_NEW, (), admitted)

    def merge_train(
        self,
        event: SwarmEvent,
        *,
        branch: str | None = None,
        supersedes: Sequence[int] = (),
    ) -> WriteResult:
        if event.kind == "checkpoint_failed":
            return self.write(
                replace(event, kind="test_fail", attempt_status="failed", read_edges=()),
                branch=branch,
            )
        if event.kind != "checkpoint_merged":
            raise ValueError("merge_train requires a checkpoint result")
        affected: list[int] = []
        contracts = self._banks["contract"]
        for seq in supersedes:
            slot = contracts.get(seq)
            if slot is not None:
                self._archive_slot(slot, resolved_by=event.seq, branch=branch)
                affected.append(seq)
        deadends = self._banks["deadend"]
        for seq in event.read_edges:
            slot = deadends.get(seq)
            if slot is not None:
                self._archive_slot(slot, resolved_by=event.seq, branch=branch)
                affected.append(seq)
        op = WriteOp.SUPERSEDE_ARCHIVE if affected else WriteOp.ADD_NEW
        return WriteResult(op, tuple(sorted(affected)), False)

    def merged_contract_targets(self, event: SwarmEvent, predicates: Mapping[int, Any]):
        contracts = self._banks["contract"]
        for claim in contracts.values():
            new = claim.event
            key = predicates.get(new.seq)
            if not key or new.agent_id != event.agent_id or new.seq >= event.seq or not _locus(new, event):
                continue
            for seq in set(claim.conflicts).intersection(new.read_edges):
                peer = contracts.get(seq)
                if peer is not None and peer.event.agent_id != new.agent_id and predicates.get(seq) == key:
                    yield seq, new.seq

    def rollback(self, branch: str) -> RollbackResult:
        log = self._undo.pop(branch, [])
        seqs = [seq for seq, tag in list(self._branch_of.items()) if tag == branch]
        squashed = set(seqs)
        retracted: list[int] = []
        for seq in seqs:
            self._branch_of.pop(seq, None)
            found = self._locate(seq)
            if found is not None and found[0] is not self._archive:
                self._archive_slot(found[1], retracted=True)
                retracted.append(seq)
        restored: set[int] = set()
        unrestored: set[int] = set()
        for original, left in reversed(log):
            seq = original.event.seq
            if seq in squashed or seq in restored:
                continue
            current = self._archive.get(seq)
            target_bank = self._banks[original.bank]
            if current == left and len(target_bank) < self._bank_limits[original.bank]:
                del self._archive[seq]
                target_bank[seq] = original
                restored.add(seq)
            else:
                unrestored.add(seq)
        unrestored.difference_update(restored)
        return RollbackResult(
            branch=branch,
            retracted=tuple(sorted(retracted)),
            restored=tuple(sorted(restored)),
            unrestored=tuple(sorted(unrestored)),
        )

    def read_snapshot(self) -> AstOnlyDecisionBoard:
        reader = copy(self)
        reader._banks = {bank: slots.copy() for bank, slots in self._banks.items()}
        reader._archive = self._archive.copy()
        return reader

    def _eligible(self, query: SwarmQuery, slot: Slot, *, history: bool, import_edges: Mapping[str, set[str]] | None) -> bool:
        ev = slot.event
        if ev.agent_id == query.agent_id:
            return False
        if not history:
            if slot.retracted or slot.resolved_by is not None or ev.git_stale_steps > 1:
                return False
            if self._fresh is not None and not self._fresh(ev):
                return False
        return _locus(query, ev, import_edges)

    def _score_prepared(self, seqs, _query, _peers, _operation_query, *, context_peers=()) -> tuple[float, ...]:
        return (0.0,) * len(seqs)

    def inspect_fresh(
        self,
        query: SwarmQuery,
        *,
        fresh: Any = None,
        import_edges: Mapping[str, set[str]] | None = None,
        score_snapshot: Any = None,
        prior_block: Any = None,
    ) -> ReadResult:
        reader = copy(self)
        reader._fresh = fresh
        reader._score_snapshot = score_snapshot
        history = query.query_mode == "history"
        pool: list[Slot] = []
        if history:
            pool.extend(reader._archive.values())
        else:
            for bank_name in ("contract", "deadend", "taint"):
                pool.extend(reader._banks.get(bank_name, {}).values())
        candidates = [
            slot for slot in pool
            if reader._eligible(query, slot, history=history, import_edges=import_edges)
        ]
        candidates.sort(key=lambda s: s.event.seq, reverse=True)
        shortlist = tuple(slot.event.seq for slot in candidates[: max(0, reader.read_limit)])
        result = ReadResult(
            briefing=_SILENT,
            shortlist=shortlist,
            fire_score=0.0,
            block_score=0.0,
            pairwise_fire_score=0.0,
        )
        if prior_block is not None and result.briefing.action != "BLOCK_EDIT":
            blocked_event, blocked_result = prior_block
            slot = reader._banks["contract"].get(blocked_event.seq)
            if slot is not None and slot.event == blocked_event and reader._eligible(
                query, slot, history=False, import_edges=import_edges
            ):
                seqs = (blocked_event.seq, *(seq for seq in result.shortlist if seq != blocked_event.seq))
                return replace(
                    result,
                    briefing=blocked_result.briefing,
                    shortlist=seqs[: max(0, reader.read_limit)],
                    block_score=max(result.block_score, blocked_result.block_score),
                    fire_score=max(result.fire_score, blocked_result.fire_score),
                    pairwise_fire_score=max(result.pairwise_fire_score, blocked_result.pairwise_fire_score),
                )
        return result
