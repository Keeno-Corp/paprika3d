"""Post-Milestone 5 Swarm Mode 2: Fitted Parallel Research Swarm Shared-State Board.

Provides a lock-free, 64-way sharded copy-on-write (CoW) shared-state store
(``ResearchBoard``) for parallel research agents, completely decoupled from
``DecisionBoardSlot.lock`` (0 acquisitions on any ``/research/*`` route):

1. **Claims (``POST /research/claim``, ``GET /research/claims``)**:
   Structured findings with deterministic deduplication and automatic
   contradiction flagging on conflicting claims for the same ``(topic, subject)``.
2. **Source/Query Leases (``POST /research/lease/acquire``, ``/release``, ``GET /research/leases``)**:
   O(1) TTL-backed leases on normalized ``(source_uri | file_path | query_key)``
   preventing redundant parallel file reads and corpus queries.
3. **Ruled-Out Hypotheses (``POST /research/ruled_out``, ``GET /research/ruled_out``)**:
   Decaying dead-end hypothesis repulsion keyed by normalized hypothesis digest
   plus falsifying evidence so peers skip already-falsified hypotheses.
4. **Open Questions (``POST /research/question``, ``POST /research/question/claim``, ``GET /research/questions``)**:
   Live cross-agent handoff queue with TTL-backed claims and answer linkage.
5. **Briefing (``GET /research/briefing``)**:
   Compact, bounded-token live delta briefing per researcher with per-agent
   cursor/epoch tracking.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, replace
from hashlib import sha256
import hmac
import json
from pathlib import Path
import posixpath
import re
import secrets
import threading
import time
from typing import Any, Callable, Sequence
from urllib.parse import urlencode, urlsplit, urlunsplit
import urllib.request

_NUM_SHARDS = 64
_SHARD_MASK = _NUM_SHARDS - 1

DEFAULT_SOURCE_LEASE_TTL_S = 180.0
MIN_SOURCE_LEASE_TTL_S = 1.0
MAX_SOURCE_LEASE_TTL_S = 3600.0

DEFAULT_RULED_OUT_TTL_S = 600.0
DEFAULT_RULED_OUT_HALF_LIFE_S = 180.0
DEFAULT_RULED_OUT_HALF_LIFE_STEPS = 12.0
DEFAULT_RULED_OUT_MIN_WEIGHT = 0.25
DEFAULT_RULED_OUT_MAX_WEIGHT = 2.5

DEFAULT_QUESTION_CLAIM_TTL_S = 180.0
DEFAULT_BRIEFING_MAX_TOKENS = 320
MAX_BRIEFING_MAX_TOKENS = 2000
DEFAULT_WITNESS_CARD_MAX_TOKENS = 250
MAX_WITNESS_CARD_MAX_TOKENS = 250
DEFAULT_DECISION_QUORUM = 2
DEFAULT_DECISION_CONSENSUS_THRESHOLD = 0.67

_VALID_CLAIM_STATUSES = frozenset({"proposed", "verified", "contradicted", "superseded", "refuted"})
_VALID_POLARITIES = frozenset({"affirm", "deny", "neutral"})
_VALID_TASK_TIERS = frozenset({"high", "mid", "low"})
_TASK_TIER_RANK: dict[str, int] = {"high": 0, "mid": 1, "low": 2}
DEFAULT_TASK_IDLE_TIMEOUT_S = 1200.0
MIN_TASK_IDLE_TIMEOUT_S = 1.0
MAX_TASK_IDLE_TIMEOUT_S = 86400.0
DEFAULT_PLANNER_SEAT_GAP_S = 300.0
DEFAULT_PLANNER_SEAT_TIMEOUT_S = 180.0
DEFAULT_PLANNER_SEAT_STALL_S = 300.0
_MAX_INBOX_SEEN_KEYS = 500

_NON_ALNUM_RE = re.compile(r"[^a-z0-9_./:-]+")
_WORD_RE = re.compile(r"[a-z0-9_]+")
_PATH_TOKEN_RE = re.compile(r"(?:[a-z0-9_.-]+/)+[a-z0-9_.-]+(?::\d+)?|\b[a-z0-9_-]+\.(?:py|ts|tsx|js|jsx|json|md|yaml|yml|toml|txt|rs|go|sql|cfg|ini|log)(?::\d+)?\b")
_TASK_ID_TOKEN_RE = re.compile(
    r"^(?:t|q|h|r|w|task|topic|question|claim|agent|worker|researcher|id|run|case|item|doc|shard|arm)[_-]?\d+$"
)
_META_FILLER_TOKENS = frozenset({
    "evidence", "finding", "findings", "claim", "claims", "question", "questions",
    "hypothesis", "hypotheses", "source", "sources", "report", "summary", "context",
    "investigate", "investigating", "investigation", "verify", "verified", "verifying",
    "check", "checking", "confirm", "confirmed", "research", "analysis", "audit",
    "note", "notes", "record", "data", "value", "values", "setting", "config",
    "default", "current", "active", "observed", "measured", "stated", "shows",
    "show", "indicates", "indicate", "according", "based", "after", "before",
    "under", "over", "between", "across", "using", "used", "only", "must", "should",
})
_NEGATION_RE = re.compile(
    r"\b(?:not|never|no|none|zero|cannot|can't|doesn't|don't|didn't|won't|isn't|aren't|"
    r"false|disabled|refuses?|rejects?|forbids?|denied|absent|without|lacks?|missing)\b"
)
_QUANT_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(ms|s|sec|secs|seconds|min|mins|minutes|hr|hrs|hours|days?|"
    r"mb|kb|gb|bytes|shards?|locks?|threads?|workers?|agents?|routes?|acquisitions?|"
    r"tokens?|retries?|hops?|turns?|steps?|files?|rps|requests?|connections?|replicas?|percent)\b"
)
_STOPWORDS = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "in", "on", "at", "by", "for", "with", "from", "as", "that",
    "this", "it", "its", "and", "or", "but", "if", "when", "while", "into",
    "uses", "use", "has", "have", "had", "does", "do", "did", "can", "will",
})
_ANTONYM_PAIRS: tuple[tuple[str, str], ...] = (
    ("lock-free", "mutex"),
    ("lock-free", "blocking"),
    ("lock-free", "serialized"),
    ("lock_free", "mutex"),
    ("allowed", "rejected"),
    ("allowed", "forbidden"),
    ("allowed", "denied"),
    ("allowed", "blocked"),
    ("allows", "rejects"),
    ("allows", "forbids"),
    ("allows", "blocks"),
    ("allows", "refuses"),
    ("enabled", "disabled"),
    ("true", "false"),
    ("yes", "no"),
    ("mutable", "immutable"),
    ("mutates", "read-only"),
    ("private", "shared"),
    ("sync", "async"),
    ("admin-only", "hook_token"),
    ("admin_only", "hook_token"),
    ("passes", "fails"),
    ("acquires", "skips"),
    ("acquires", "bypasses"),
)


_NEGATION_WORDS = frozenset({
    "not", "never", "none", "zero", "cannot", "false", "disabled",
    "refuse", "refuses", "reject", "rejects", "forbid", "forbids",
    "denied", "absent", "without", "lack", "lacks", "missing",
})
_ANTONYM_PATTERNS: tuple[tuple[str, str, re.Pattern[str], re.Pattern[str]], ...] = tuple(
    (
        left,
        right,
        re.compile(rf"(?<![a-z0-9_]){re.escape(left)}(?![a-z0-9_])"),
        re.compile(rf"(?<![a-z0-9_]){re.escape(right)}(?![a-z0-9_])"),
    )
    for left, right in _ANTONYM_PAIRS
)


def _claims_share_assertion(
    a_lower: str,
    b_lower: str,
    *,
    min_shared: int = 2,
    min_containment: float = 0.5,
    min_jaccard: float = 0.0,
    ignore_tokens: frozenset[str] = frozenset(),
) -> bool:
    """Return True when two unlabeled-topic claims share enough non-negation content tokens to target the same assertion."""
    tok_a = _content_tokens(a_lower) - _NEGATION_WORDS - ignore_tokens
    tok_b = _content_tokens(b_lower) - _NEGATION_WORDS - ignore_tokens
    if not tok_a or not tok_b:
        return False
    min_len = min(len(tok_a), len(tok_b))
    if min_len == 1:
        return tok_a == tok_b
    shared = len(tok_a & tok_b)
    if shared < min_shared:
        return False
    if (shared / float(min_len)) < min_containment:
        return False
    if min_jaccard > 0.0:
        union_len = len(tok_a | tok_b)
        if union_len <= 0 or (shared / float(union_len)) < min_jaccard:
            return False
    return True


def _negation_targets_shared_assertion(affirm_lower: str, deny_lower: str) -> bool:
    """Return True when a negation marker in ``deny_lower`` sits next to tokens shared with ``affirm_lower``."""
    affirm_toks = _content_tokens(affirm_lower) - _NEGATION_WORDS
    if not affirm_toks:
        return False
    deny_toks = _content_tokens(deny_lower) - _NEGATION_WORDS
    min_len = min(len(affirm_toks), len(deny_toks))
    req_shared = 1 if min_len <= 1 else 2
    for m in _NEGATION_RE.finditer(deny_lower):
        start = max(0, m.start() - 48)
        end = min(len(deny_lower), m.end() + 48)
        win_toks = _content_tokens(deny_lower[start:end]) - _NEGATION_WORDS
        if len(win_toks & affirm_toks) >= req_shared:
            return True
    return False


def _shard_index(key: str) -> int:
    return hash(key) & _SHARD_MASK


def _clamp_float(val: Any, *, default: float, minimum: float, maximum: float) -> float:
    if val is None:
        return default
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return default
    if parsed != parsed:  # NaN
        return default
    return max(minimum, min(maximum, parsed))


def _bounded(text: str, limit: int) -> str:
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(0, limit - 3)].rstrip() + "..."


def _norm_token(raw: Any) -> str:
    cleaned = " ".join(str(raw or "").strip().lower().split())
    return cleaned


def _norm_text(raw: Any) -> str:
    collapsed = " ".join(str(raw or "").strip().lower().split())
    cleaned = _NON_ALNUM_RE.sub(" ", collapsed).strip()
    return " ".join(tok.strip(".,;:!?") for tok in cleaned.split() if tok.strip(".,;:!?"))


def _norm_decision_key(raw: Any) -> str:
    """Normalize a decision string while preserving comparison/polarity operators."""
    text = str(raw or "").strip().lower()
    for sym, word in (
        ("<=", " le "),
        ("≤", " le "),
        (">=", " ge "),
        ("≥", " ge "),
        ("!=", " ne "),
        ("≠", " ne "),
        ("==", " eq "),
        ("<>", " ne "),
        ("<", " lt "),
        (">", " gt "),
        ("=", " eq "),
    ):
        text = text.replace(sym, word)
    return _norm_text(text)


def _clean_refs(refs: Any) -> tuple[str, ...]:
    if isinstance(refs, str):
        items = [refs]
    elif isinstance(refs, (list, tuple, set)):
        items = list(refs)
    else:
        items = []
    seen: list[str] = []
    for item in items:
        s = str(item or "").strip()
        if s and s not in seen:
            seen.append(s)
    return tuple(seen)


def _normalize_file_path(raw: str) -> str:
    cleaned = str(raw or "").strip().replace("\\", "/")
    if not cleaned:
        return ""
    cleaned = cleaned.lstrip("/")
    if not cleaned:
        return ""
    normalized = posixpath.normpath(cleaned).lstrip("/")
    return "" if normalized in ("", ".") else normalized


def _normalize_uri(raw: str) -> str:
    cleaned = str(raw or "").strip()
    if not cleaned:
        return ""
    parts = urlsplit(cleaned)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def _normalize_query(raw: str) -> str:
    return " ".join(str(raw or "").strip().lower().split())


def normalize_source_key(
    source_key: str = "",
    *,
    source_uri: str = "",
    file_path: str = "",
    query_key: str = "",
) -> tuple[str, str, str]:
    """Normalize ``(source_uri | file_path | query_key | source_key)`` into ``(canonical_key, kind, raw)``."""
    raw_file = str(file_path or "").strip()
    raw_uri = str(source_uri or "").strip()
    raw_query = str(query_key or "").strip()
    raw_key = str(source_key or "").strip()

    if raw_file:
        norm = _normalize_file_path(raw_file)
        return (f"file:{norm}", "file", raw_file) if norm else ("", "file", "")
    if raw_uri:
        norm = _normalize_uri(raw_uri)
        return (f"uri:{norm}", "uri", raw_uri) if norm else ("", "uri", "")
    if raw_query:
        norm = _normalize_query(raw_query)
        return (f"query:{norm}", "query", raw_query) if norm else ("", "query", "")
    if not raw_key:
        return "", "", ""

    lower = raw_key.lower()
    if lower.startswith("file:"):
        val = raw_key[5:].strip()
        norm = _normalize_file_path(val)
        return (f"file:{norm}", "file", val) if norm else ("", "file", "")
    if lower.startswith("uri:"):
        val = raw_key[4:].strip()
        norm = _normalize_uri(val)
        return (f"uri:{norm}", "uri", val) if norm else ("", "uri", "")
    if lower.startswith("query:"):
        val = raw_key[6:].strip()
        norm = _normalize_query(val)
        return (f"query:{norm}", "query", val) if norm else ("", "query", "")
    if "://" in raw_key:
        norm = _normalize_uri(raw_key)
        return (f"uri:{norm}", "uri", raw_key) if norm else ("", "uri", "")
    if "/" in raw_key or "\\" in raw_key or "." in raw_key:
        norm = _normalize_file_path(raw_key)
        return (f"file:{norm}", "file", raw_key) if norm else ("", "file", "")
    norm = _normalize_query(raw_key)
    return (f"query:{norm}", "query", raw_key) if norm else ("", "query", "")


def normalize_hypothesis(hypothesis: str) -> tuple[str, str]:
    """Return ``(hypothesis_digest, compact_summary)`` for a hypothesis string."""
    raw = " ".join(str(hypothesis or "").strip().split())
    if not raw:
        return "", ""
    norm = _norm_text(raw)
    if not norm:
        return "", ""
    digest = f"hyp:{sha256(norm.encode('utf-8', errors='replace')).hexdigest()[:24]}"
    return digest, _bounded(raw, 180)


def _infer_polarity(statement: str, explicit: str | None = None) -> str:
    if explicit:
        norm = str(explicit).strip().lower()
        if norm in _VALID_POLARITIES:
            return norm
    lower = str(statement or "").lower()
    if _NEGATION_RE.search(lower):
        return "deny"
    return "affirm"


def _content_tokens(statement: str) -> set[str]:
    return {t for t in _WORD_RE.findall(str(statement or "").lower()) if len(t) >= 3 and t not in _STOPWORDS}


def extract_context_tokens(text: str) -> tuple[str, ...]:
    """Extract unlabeled content tokens from agent context (G7 compliant: strips paths and task IDs)."""
    cleaned = _PATH_TOKEN_RE.sub(" ", str(text or "").lower())
    tokens: set[str] = set()
    for tok in _WORD_RE.findall(cleaned):
        if len(tok) < 3 or tok.isdigit():
            continue
        if tok in _STOPWORDS or tok in _META_FILLER_TOKENS:
            continue
        if _TASK_ID_TOKEN_RE.match(tok):
            continue
        tokens.add(tok)
    return tuple(sorted(tokens))


def derive_topic_key(text: str, *, context: str = "", subject: str = "") -> str:
    """Derive a deterministic ``topic_key`` purely from unlabeled agent context (never preset tags or filenames)."""
    ctx_tokens = extract_context_tokens(context) if str(context or "").strip() else ()
    if ctx_tokens:
        ranked = sorted(ctx_tokens, key=lambda t: (-len(t), t))
        canonical = sorted(ranked[:2])
        return f"ctx:{'+'.join(canonical)}"
    combined = " ".join(part for part in (text, subject) if str(part or "").strip()).strip()
    if not combined:
        return ""
    tokens = extract_context_tokens(combined)
    if tokens:
        ranked = sorted(tokens, key=lambda t: (-len(t), t))
        canonical = sorted(ranked[:2])
        return f"ctx:{'+'.join(canonical)}"
    norm = _norm_text(combined)
    if not norm:
        return ""
    return f"ctx:{sha256(norm.encode('utf-8', errors='replace')).hexdigest()[:12]}"


def _tokens_match_topic(query_tokens: Sequence[str], topic_tokens: frozenset[str]) -> tuple[int, float]:
    if not query_tokens or not topic_tokens:
        return 0, 0.0
    q_set = set(query_tokens)
    overlap = len(q_set & topic_tokens)
    min_len = min(len(q_set), len(topic_tokens))
    union_len = len(q_set | topic_tokens)
    if min_len <= 0 or union_len <= 0:
        return 0, 0.0
    req_overlap = 2 if min_len >= 2 else 1
    if overlap < req_overlap:
        return 0, 0.0
    containment = overlap / float(min_len)
    jaccard = overlap / float(union_len)
    if containment >= 0.80 and jaccard >= 0.67:
        return overlap, jaccard
    if overlap >= 3 and len(q_set) < len(topic_tokens) and containment == 1.0:
        return overlap, jaccard
    return 0, 0.0


def _extract_quantities(statement: str) -> dict[str, set[str]]:
    lower = str(statement or "").lower()
    out: dict[str, set[str]] = {}
    for num, unit in _QUANT_RE.findall(lower):
        canonical_unit = unit.rstrip("s") if len(unit) > 2 else unit
        val = str(float(num)) if "." in num else str(int(num))
        out.setdefault(canonical_unit, set()).add(val)
    return out


def _quantities_share_context(a_lower: str, b_lower: str, unit: str) -> bool:
    """Return True if quantities of ``unit`` in two claims share local assertion tokens."""
    def _windows(text: str) -> list[set[str]]:
        out: list[set[str]] = []
        for m in _QUANT_RE.finditer(text):
            u = m.group(2)
            canon = u.rstrip("s") if len(u) > 2 else u
            if canon != unit:
                continue
            start = max(0, m.start() - 64)
            end = min(len(text), m.end() + 64)
            toks = {t for t in _content_tokens(text[start:end]) if not t.isdigit()} - _NEGATION_WORDS
            out.append(toks)
        return out

    wins_a = _windows(a_lower)
    wins_b = _windows(b_lower)
    for ta in wins_a:
        for tb in wins_b:
            if not ta or not tb:
                continue
            min_len = min(len(ta), len(tb))
            if min_len == 1:
                if ta == tb:
                    return True
                continue
            shared = len(ta & tb)
            if shared >= 2 and (shared / float(min_len)) >= 0.4:
                return True
    return False


def _detect_conflict_reason(
    existing: "ResearchClaim",
    incoming_statement: str,
    incoming_polarity: str,
    *,
    explicit_polarity: bool = False,
    contradicts_claim_id: str = "",
) -> str | None:
    if contradicts_claim_id and existing.claim_id == contradicts_claim_id:
        return "explicit_contradiction"

    if explicit_polarity and existing.polarity in ("affirm", "deny") and incoming_polarity in ("affirm", "deny"):
        if existing.polarity != incoming_polarity:
            return "polarity_conflict"

    a_lower = existing.statement.lower()
    b_lower = incoming_statement.lower()
    has_explicit_subject = bool(existing.subject and existing.subject != existing.topic)

    for left, right, left_re, right_re in _ANTONYM_PATTERNS:
        a_has_left = bool(left_re.search(a_lower))
        a_has_right = bool(right_re.search(a_lower))
        b_has_left = bool(left_re.search(b_lower))
        b_has_right = bool(right_re.search(b_lower))
        a_only_left = a_has_left and not a_has_right
        a_only_right = a_has_right and not a_has_left
        b_only_left = b_has_left and not b_has_right
        b_only_right = b_has_right and not b_has_left
        if (a_only_left and b_only_right) or (a_only_right and b_only_left):
            if has_explicit_subject or _claims_share_assertion(
                a_lower,
                b_lower,
                min_shared=1,
                min_containment=0.4,
                min_jaccard=0.30,
                ignore_tokens=frozenset({left, right}),
            ):
                return f"antonym_conflict:{left}/{right}"

    q_a = _extract_quantities(a_lower)
    q_b = _extract_quantities(b_lower)
    for unit in q_a.keys() & q_b.keys():
        if q_a[unit] != q_b[unit]:
            if has_explicit_subject or _quantities_share_context(a_lower, b_lower, unit):
                return f"value_conflict:{unit}"

    if existing.polarity in ("affirm", "deny") and incoming_polarity in ("affirm", "deny"):
        if existing.polarity != incoming_polarity:
            if has_explicit_subject:
                return "negation_conflict"
            affirm_text = a_lower if existing.polarity == "affirm" else b_lower
            deny_text = b_lower if existing.polarity == "affirm" else a_lower
            if (
                _claims_share_assertion(
                    a_lower,
                    b_lower,
                    min_shared=2,
                    min_containment=0.60,
                    min_jaccard=0.35,
                )
                and _negation_targets_shared_assertion(affirm_text, deny_text)
            ):
                return "negation_conflict"

    return None


@dataclass(frozen=True)
class ResearchClaim:
    """Immutable structured finding stored in ``ResearchBoard``."""

    claim_id: str
    topic: str
    subject: str
    statement: str
    evidence_refs: tuple[str, ...]
    confidence: float
    agent_id: str
    corroborating_agents: tuple[str, ...]
    status: str
    polarity: str
    contradiction_ids: tuple[str, ...]
    created_at: float
    updated_at: float
    epoch: int
    dedup_key: str
    uses_claim_ids: tuple[str, ...] = ()
    refutes_claim_ids: tuple[str, ...] = ()
    refuted_by: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "topic": self.topic,
            "subject": self.subject,
            "statement": self.statement,
            "evidence_refs": list(self.evidence_refs),
            "confidence": round(self.confidence, 4),
            "agent_id": self.agent_id,
            "corroborating_agents": list(self.corroborating_agents),
            "status": self.status,
            "polarity": self.polarity,
            "contradiction_ids": list(self.contradiction_ids),
            "uses_claim_ids": list(self.uses_claim_ids),
            "refutes_claim_ids": list(self.refutes_claim_ids),
            "refuted_by": list(self.refuted_by),
            "created_at": round(self.created_at, 6),
            "updated_at": round(self.updated_at, 6),
            "epoch": self.epoch,
        }


@dataclass(frozen=True)
class ClaimCitation:
    """Immutable record tracking an agent's reliance on (citation/read of) a claim."""

    claim_id: str
    agent_id: str
    kind: str  # "explicit" | "implicit"
    citing_claim_id: str | None
    cited_at: float
    epoch: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "agent_id": self.agent_id,
            "kind": self.kind,
            "citing_claim_id": self.citing_claim_id,
            "cited_at": round(self.cited_at, 6),
            "epoch": self.epoch,
        }


@dataclass(frozen=True)
class AgentInboxItem:
    """Immutable targeted per-agent notification (refutation correction, claim expiry, planner seat)."""

    item_id: str
    agent_id: str
    kind: str  # "correction" | "claim_expired" | "planner_seat" | "task_resolved"
    dedup_key: str
    text: str
    metadata: tuple[tuple[str, Any], ...]
    created_at: float
    epoch: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "agent_id": self.agent_id,
            "kind": self.kind,
            "dedup_key": self.dedup_key,
            "text": self.text,
            "metadata": dict(self.metadata),
            "created_at": round(self.created_at, 6),
            "epoch": self.epoch,
        }


@dataclass(frozen=True)
class ResearchTaskItem:
    """Immutable self-claiming research task/subtask item with activity-based idle-claim expiry."""

    task_id: str
    topic: str
    title: str
    description: str
    done_criteria: str
    tier: str  # "high" | "mid" | "low"
    depends_on: tuple[str, ...]
    posted_by: str
    status: str  # "open" | "claimed" | "resolved" | "dropped"
    claimed_by: str | None
    claimed_at: float | None
    last_activity_at: float | None
    idle_timeout_s: float
    lease_token: str | None
    claim_history: tuple[tuple[str, float], ...]
    expired_count: int
    resolved_by: str | None
    resolved_at: float | None
    result_summary: str | None
    result_claim_id: str | None
    evidence_refs: tuple[str, ...]
    created_at: float
    updated_at: float
    epoch: int
    dedup_key: str

    def last_active_timestamp(self, holder_last_activity: float | None = None) -> float | None:
        candidates = [
            ts for ts in (self.claimed_at, self.last_activity_at, holder_last_activity)
            if ts is not None
        ]
        return max(candidates) if candidates else None

    def effective_status(
        self,
        now: float,
        *,
        holder_last_activity: float | None = None,
        paused: bool = False,
    ) -> str:
        if self.status != "claimed":
            return self.status
        if paused:
            return "claimed"
        last_act = self.last_active_timestamp(holder_last_activity)
        if last_act is not None and (now - last_act) >= self.idle_timeout_s:
            return "open"
        return "claimed"

    def to_dict(
        self,
        *,
        now: float,
        holder_last_activity: float | None = None,
        paused: bool = False,
        include_token: bool = False,
    ) -> dict[str, Any]:
        eff = self.effective_status(now, holder_last_activity=holder_last_activity, paused=paused)
        last_act = self.last_active_timestamp(holder_last_activity)
        idle_s = max(0.0, now - last_act) if (eff == "claimed" and last_act is not None) else 0.0
        remaining_s = (
            max(0.0, self.idle_timeout_s - idle_s)
            if (eff == "claimed" and last_act is not None)
            else 0.0
        )
        out: dict[str, Any] = {
            "task_id": self.task_id,
            "topic": self.topic,
            "title": self.title,
            "description": self.description,
            "done_criteria": self.done_criteria,
            "tier": self.tier,
            "depends_on": list(self.depends_on),
            "posted_by": self.posted_by,
            "status": eff,
            "claimed_by": self.claimed_by if eff == "claimed" else None,
            "claimed_at": round(self.claimed_at, 6) if (eff == "claimed" and self.claimed_at is not None) else None,
            "last_activity_at": round(last_act, 6) if (eff == "claimed" and last_act is not None) else None,
            "idle_s": round(idle_s, 3) if eff == "claimed" else 0.0,
            "idle_timeout_s": round(self.idle_timeout_s, 3),
            "remaining_idle_s": round(remaining_s, 3) if eff == "claimed" else 0.0,
            "paused_for_planner_seat": bool(paused and eff == "claimed"),
            "claim_history": [{"agent_id": a, "claimed_at": round(t, 6)} for a, t in self.claim_history],
            "expired_count": self.expired_count,
            "resolved_by": self.resolved_by,
            "resolved_at": round(self.resolved_at, 6) if self.resolved_at is not None else None,
            "result_summary": self.result_summary,
            "result_claim_id": self.result_claim_id,
            "evidence_refs": list(self.evidence_refs),
            "created_at": round(self.created_at, 6),
            "updated_at": round(self.updated_at, 6),
            "epoch": self.epoch,
        }
        if include_token and eff == "claimed":
            out["lease_token"] = self.lease_token
        return out


@dataclass(frozen=True)
class PlannerSeatState:
    """Immutable state for the optional rotating planner-seat check-in hook."""

    seat_holder: str | None = None
    assigned_at: float | None = None
    expires_at: float | None = None
    trigger: str = ""
    round_number: int = 0
    last_holder: str | None = None
    last_completed_at: float | None = None
    recent_holders: tuple[str, ...] = ()
    last_summary: str = ""

    def is_active(self, now: float) -> bool:
        return (
            self.seat_holder is not None
            and self.expires_at is not None
            and now < self.expires_at
        )

    def to_dict(self, *, now: float) -> dict[str, Any]:
        active = self.is_active(now)
        return {
            "active": active,
            "seat_holder": self.seat_holder if active else None,
            "assigned_at": round(self.assigned_at, 6) if (active and self.assigned_at is not None) else None,
            "expires_at": round(self.expires_at, 6) if (active and self.expires_at is not None) else None,
            "remaining_s": round(max(0.0, (self.expires_at or 0.0) - now), 3) if active else 0.0,
            "trigger": self.trigger if active else "",
            "round_number": self.round_number,
            "last_holder": self.last_holder,
            "last_completed_at": round(self.last_completed_at, 6) if self.last_completed_at is not None else None,
            "recent_holders": list(self.recent_holders),
            "last_summary": self.last_summary,
        }


@dataclass(frozen=True)
class ContradictionRecord:
    """Immutable record flagging two conflicting claims on the same ``(topic, subject)``."""

    contradiction_id: str
    topic: str
    subject: str
    claim_ids: tuple[str, str]
    agents: tuple[str, ...]
    reason: str
    detected_at: float
    epoch: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "contradiction_id": self.contradiction_id,
            "topic": self.topic,
            "subject": self.subject,
            "claim_ids": list(self.claim_ids),
            "agents": list(self.agents),
            "reason": self.reason,
            "detected_at": round(self.detected_at, 6),
            "epoch": self.epoch,
        }


@dataclass(frozen=True)
class SourceLease:
    """Immutable TTL-backed lease on a normalized source URI, file path, or query key."""

    source_key: str
    kind: str
    raw_target: str
    agent_id: str
    acquired_at: float
    expires_at: float
    ttl_s: float
    lease_token: str
    revision: int
    epoch: int

    def remaining_s(self, now: float) -> float:
        return max(0.0, self.expires_at - now)

    def to_dict(self, *, now: float | None = None, include_token: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "source_key": self.source_key,
            "kind": self.kind,
            "raw_target": self.raw_target,
            "agent_id": self.agent_id,
            "acquired_at": round(self.acquired_at, 6),
            "expires_at": round(self.expires_at, 6),
            "ttl_s": round(self.ttl_s, 3),
            "revision": self.revision,
            "epoch": self.epoch,
        }
        if include_token:
            out["lease_token"] = self.lease_token
        if now is not None:
            out["remaining_s"] = round(self.remaining_s(now), 3)
        return out


@dataclass(frozen=True)
class RuledOutHypothesis:
    """Immutable decaying dead-end hypothesis record."""

    topic: str
    hypothesis: str
    hypothesis_digest: str
    falsifying_evidence: str
    evidence_refs: tuple[str, ...]
    agent_id: str
    reporters: tuple[str, ...]
    hit_count: int
    base_weight: float
    recorded_at: float
    recorded_step: int
    ttl_s: float
    half_life_s: float
    half_life_steps: float
    epoch: int

    def effective_weight(self, *, now: float, current_step: int) -> float:
        age_s = max(0.0, now - self.recorded_at)
        if age_s >= self.ttl_s:
            return 0.0
        step_delta = max(0, current_step - self.recorded_step)
        w_time = 0.5 ** (age_s / self.half_life_s) if self.half_life_s > 0 else 1.0
        w_step = 0.5 ** (step_delta / self.half_life_steps) if self.half_life_steps > 0 else 1.0
        return self.base_weight * w_time * w_step

    def to_dict(
        self,
        *,
        now: float | None = None,
        current_step: int | None = None,
        weight: float | None = None,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "topic": self.topic,
            "hypothesis": self.hypothesis,
            "hypothesis_digest": self.hypothesis_digest,
            "falsifying_evidence": self.falsifying_evidence,
            "evidence_refs": list(self.evidence_refs),
            "agent_id": self.agent_id,
            "reporters": list(self.reporters),
            "hit_count": self.hit_count,
            "base_weight": round(self.base_weight, 4),
            "recorded_at": round(self.recorded_at, 6),
            "recorded_step": self.recorded_step,
            "ttl_s": round(self.ttl_s, 3),
            "half_life_s": round(self.half_life_s, 3),
            "half_life_steps": round(self.half_life_steps, 3),
            "epoch": self.epoch,
        }
        if weight is not None:
            out["weight"] = round(weight, 4)
        if now is not None:
            out["remaining_s"] = round(max(0.0, self.ttl_s - max(0.0, now - self.recorded_at)), 3)
        if current_step is not None:
            out["step_age"] = max(0, current_step - self.recorded_step)
        return out


@dataclass(frozen=True)
class OpenQuestion:
    """Immutable cross-agent handoff question in ``ResearchBoard``."""

    question_id: str
    topic: str
    question: str
    context: str
    target_sources: tuple[str, ...]
    posted_by: str
    status: str
    claimed_by: str | None
    claimed_at: float | None
    claim_expires_at: float | None
    answer: str | None
    answer_claim_id: str | None
    answered_by: str | None
    answered_at: float | None
    created_at: float
    updated_at: float
    epoch: int
    dedup_key: str

    def effective_status(self, now: float) -> str:
        if self.status == "claimed" and self.claim_expires_at is not None and self.claim_expires_at <= now:
            return "open"
        return self.status

    def to_dict(self, *, now: float | None = None) -> dict[str, Any]:
        eff_status = self.effective_status(now) if now is not None else self.status
        out: dict[str, Any] = {
            "question_id": self.question_id,
            "topic": self.topic,
            "question": self.question,
            "context": self.context,
            "target_sources": list(self.target_sources),
            "posted_by": self.posted_by,
            "status": eff_status,
            "claimed_by": self.claimed_by if eff_status != "open" else None,
            "claimed_at": round(self.claimed_at, 6) if self.claimed_at is not None and eff_status != "open" else None,
            "claim_expires_at": (
                round(self.claim_expires_at, 6)
                if self.claim_expires_at is not None and eff_status == "claimed"
                else None
            ),
            "answer": self.answer,
            "answer_claim_id": self.answer_claim_id,
            "answered_by": self.answered_by,
            "answered_at": round(self.answered_at, 6) if self.answered_at is not None else None,
            "created_at": round(self.created_at, 6),
            "updated_at": round(self.updated_at, 6),
            "epoch": self.epoch,
        }
        return out


@dataclass(frozen=True)
class SourceFact:
    """Line-anchored fact extracted from a corpus source."""

    line: int
    symbol: str
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "line": self.line,
            "symbol": self.symbol,
            "summary": self.summary,
        }


@dataclass(frozen=True)
class SourceFactEntry:
    """Cached extracted facts and claims indexed by canonical ``source_key``."""

    source_key: str
    owner_agent: str
    status: str  # "extracted"
    line_facts: tuple[SourceFact, ...]
    claims: tuple[dict[str, Any], ...]
    updated_at: float
    epoch: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_key": self.source_key,
            "owner_agent": self.owner_agent,
            "status": self.status,
            "line_facts": [f.to_dict() for f in self.line_facts],
            "claims": list(self.claims),
            "updated_at": round(self.updated_at, 6),
            "epoch": self.epoch,
        }


@dataclass(frozen=True)
class HypothesisItem:
    """One shared hypothesis in the partitioned hypothesis coverage queue."""

    hypothesis_id: str
    topic: str
    hypothesis: str
    status: str  # open | claimed | confirmed | ruled_out
    claimed_by: str | None
    claimed_at: float | None
    claim_expires_at: float | None
    resolution_evidence: str
    evidence_refs: tuple[str, ...]
    resolved_by: str | None
    epoch: int

    def effective_status(self, now: float) -> str:
        if self.status == "claimed" and self.claim_expires_at is not None and self.claim_expires_at <= now:
            return "open"
        return self.status

    def to_dict(self, *, now: float | None = None) -> dict[str, Any]:
        eff_status = self.effective_status(now) if now is not None else self.status
        return {
            "hypothesis_id": self.hypothesis_id,
            "topic": self.topic,
            "hypothesis": self.hypothesis,
            "status": eff_status,
            "claimed_by": self.claimed_by if eff_status != "open" else None,
            "claimed_at": round(self.claimed_at, 6) if self.claimed_at is not None and eff_status != "open" else None,
            "claim_expires_at": (
                round(self.claim_expires_at, 6)
                if self.claim_expires_at is not None and eff_status == "claimed"
                else None
            ),
            "resolution_evidence": self.resolution_evidence,
            "evidence_refs": list(self.evidence_refs),
            "resolved_by": self.resolved_by,
            "epoch": self.epoch,
        }


@dataclass(frozen=True)
class DecisionVote:
    """One agent's position toward joint decision convergence on a ``topic_key``."""

    agent_id: str
    decision: str
    decision_key: str
    rationale: str
    evidence_refs: tuple[str, ...]
    claim_ids: tuple[str, ...]
    confidence: float
    updated_at: float
    epoch: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "decision": self.decision,
            "decision_key": self.decision_key,
            "rationale": self.rationale,
            "evidence_refs": list(self.evidence_refs),
            "claim_ids": list(self.claim_ids),
            "confidence": round(self.confidence, 4),
            "updated_at": round(self.updated_at, 6),
            "epoch": self.epoch,
        }


@dataclass(frozen=True)
class TopicDecisionState:
    """Joint decision convergence summary for a ``topic_key``."""

    topic_key: str
    status: str  # open | contested | converged
    quorum: int
    consensus_threshold: float
    leading_decision: str
    leading_decision_key: str
    leading_agents: tuple[str, ...]
    agreement_ratio: float
    participants: int
    unresolved_contradictions: int
    votes: tuple[DecisionVote, ...]
    rcu_gen: int
    epoch: int
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic_key": self.topic_key,
            "status": self.status,
            "quorum": self.quorum,
            "consensus_threshold": round(self.consensus_threshold, 4),
            "leading_decision": self.leading_decision,
            "leading_decision_key": self.leading_decision_key,
            "leading_agents": list(self.leading_agents),
            "agreement_ratio": round(self.agreement_ratio, 4),
            "participants": self.participants,
            "unresolved_contradictions": self.unresolved_contradictions,
            "votes": [v.to_dict() for v in self.votes],
            "rcu_gen": self.rcu_gen,
            "epoch": self.epoch,
            "updated_at": round(self.updated_at, 6),
        }


@dataclass(frozen=True)
class ResearchWitnessCard:
    """Compact structured claim/contradiction witness card (<= 250 tokens, once per (topic_key, rcu_gen))."""

    topic_key: str
    rcu_gen: int
    epoch: int
    claim_count: int
    contradiction_count: int
    decision_status: str
    leading_decision: str
    text: str
    tokens_est: int
    claim_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic_key": self.topic_key,
            "rcu_gen": self.rcu_gen,
            "epoch": self.epoch,
            "claim_count": self.claim_count,
            "contradiction_count": self.contradiction_count,
            "decision_status": self.decision_status,
            "leading_decision": self.leading_decision,
            "claim_ids": list(self.claim_ids),
            "text": self.text,
            "tokens_est": self.tokens_est,
        }


_EVIDENCE_FILE_LINE_RE = re.compile(r"^([A-Za-z0-9_./-]+\.[A-Za-z0-9_]+):(\d+)$")


class ResearchBoard:
    """64-way sharded, lock-free CoW shared-state board for parallel research swarms.

    Completely independent of ``DecisionBoardSlot.lock``: every read path reads
    immutable per-shard snapshot references with zero lock acquisitions.
    """

    def __init__(
        self,
        board_id: str = "default",
        *,
        clock: Callable[[], float] = time.monotonic,
        default_lease_ttl_s: float = DEFAULT_SOURCE_LEASE_TTL_S,
        default_ruled_out_ttl_s: float = DEFAULT_RULED_OUT_TTL_S,
        default_ruled_out_half_life_s: float = DEFAULT_RULED_OUT_HALF_LIFE_S,
        default_ruled_out_half_life_steps: float = DEFAULT_RULED_OUT_HALF_LIFE_STEPS,
        min_ruled_out_weight: float = DEFAULT_RULED_OUT_MIN_WEIGHT,
        max_ruled_out_weight: float = DEFAULT_RULED_OUT_MAX_WEIGHT,
        default_question_claim_ttl_s: float = DEFAULT_QUESTION_CLAIM_TTL_S,
        default_task_idle_timeout_s: float = DEFAULT_TASK_IDLE_TIMEOUT_S,
        max_task_claims_per_agent: int = 1,
        planner_seat_gap_s: float = DEFAULT_PLANNER_SEAT_GAP_S,
        planner_seat_timeout_s: float = DEFAULT_PLANNER_SEAT_TIMEOUT_S,
        planner_seat_stall_s: float = DEFAULT_PLANNER_SEAT_STALL_S,
    ) -> None:
        self.board_id = board_id
        self._clock = clock
        self._default_lease_ttl_s = _clamp_float(
            default_lease_ttl_s,
            default=DEFAULT_SOURCE_LEASE_TTL_S,
            minimum=MIN_SOURCE_LEASE_TTL_S,
            maximum=MAX_SOURCE_LEASE_TTL_S,
        )
        self._default_ruled_out_ttl_s = max(1.0, float(default_ruled_out_ttl_s))
        self._default_ruled_out_half_life_s = max(1.0, float(default_ruled_out_half_life_s))
        self._default_ruled_out_half_life_steps = max(0.5, float(default_ruled_out_half_life_steps))
        self._min_ruled_out_weight = max(0.01, float(min_ruled_out_weight))
        self._max_ruled_out_weight = max(1.0, float(max_ruled_out_weight))
        self._default_question_claim_ttl_s = _clamp_float(
            default_question_claim_ttl_s,
            default=DEFAULT_QUESTION_CLAIM_TTL_S,
            minimum=1.0,
            maximum=3600.0,
        )
        self._default_task_idle_timeout_s = _clamp_float(
            default_task_idle_timeout_s,
            default=DEFAULT_TASK_IDLE_TIMEOUT_S,
            minimum=MIN_TASK_IDLE_TIMEOUT_S,
            maximum=MAX_TASK_IDLE_TIMEOUT_S,
        )
        self._max_task_claims_per_agent = max(1, int(max_task_claims_per_agent))
        self._planner_seat_gap_s = max(1.0, float(planner_seat_gap_s))
        self._planner_seat_timeout_s = max(1.0, float(planner_seat_timeout_s))
        self._planner_seat_stall_s = max(1.0, float(planner_seat_stall_s))
        self._created_at = float(self._clock())

        # Monotonic write epoch for delta briefings (readers read _epoch lock-free).
        self._epoch_lock = threading.Lock()
        self._epoch = 0

        # Logical step counter for decaying ruled-out hypotheses.
        self._step_lock = threading.Lock()
        self._step = 0

        # 1. Claims & Contradictions: sharded by (topic, subject).
        self._claim_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        # (topic, subject) -> {claim_id: ResearchClaim}
        self._claim_maps: list[dict[tuple[str, str], dict[str, ResearchClaim]]] = [
            {} for _ in range(_NUM_SHARDS)
        ]
        self._claim_snapshots: list[dict[tuple[str, str], dict[str, ResearchClaim]]] = [
            {} for _ in range(_NUM_SHARDS)
        ]
        self._claim_shard_epochs: list[int] = [0] * _NUM_SHARDS
        # (topic, subject) -> {contradiction_id: ContradictionRecord}
        self._contradiction_maps: list[dict[tuple[str, str], dict[str, ContradictionRecord]]] = [
            {} for _ in range(_NUM_SHARDS)
        ]
        self._contradiction_snapshots: list[dict[tuple[str, str], dict[str, ContradictionRecord]]] = [
            {} for _ in range(_NUM_SHARDS)
        ]
        self._contradiction_shard_epochs: list[int] = [0] * _NUM_SHARDS

        # 2. Source/Query Leases: sharded by canonical source_key.
        self._lease_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._lease_maps: list[dict[str, SourceLease]] = [{} for _ in range(_NUM_SHARDS)]
        self._lease_snapshots: list[dict[str, SourceLease]] = [{} for _ in range(_NUM_SHARDS)]
        self._lease_shard_epochs: list[int] = [0] * _NUM_SHARDS

        # 3. Ruled-Out Hypotheses: sharded by (topic, hypothesis_digest).
        self._ruled_out_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._ruled_out_maps: list[dict[tuple[str, str], RuledOutHypothesis]] = [
            {} for _ in range(_NUM_SHARDS)
        ]
        self._ruled_out_snapshots: list[dict[tuple[str, str], RuledOutHypothesis]] = [
            {} for _ in range(_NUM_SHARDS)
        ]
        self._ruled_out_shard_epochs: list[int] = [0] * _NUM_SHARDS

        # 4. Open Questions: sharded by question_id.
        self._question_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._question_maps: list[dict[str, OpenQuestion]] = [{} for _ in range(_NUM_SHARDS)]
        self._question_snapshots: list[dict[str, OpenQuestion]] = [{} for _ in range(_NUM_SHARDS)]
        self._question_shard_epochs: list[int] = [0] * _NUM_SHARDS

        # 5. Per-agent briefing cursors: sharded by agent_id so concurrent agents never contend.
        self._cursor_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._cursor_maps: list[dict[str, int]] = [{} for _ in range(_NUM_SHARDS)]
        self._cursor_snapshots: list[dict[str, int]] = [{} for _ in range(_NUM_SHARDS)]

        # 6. Source-indexed fact cache: sharded by canonical source_key (lock-free CoW reads).
        self._source_fact_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._source_fact_maps: list[dict[str, SourceFactEntry]] = [{} for _ in range(_NUM_SHARDS)]
        self._source_fact_snapshots: list[dict[str, SourceFactEntry]] = [{} for _ in range(_NUM_SHARDS)]
        self._source_fact_shard_epochs: list[int] = [0] * _NUM_SHARDS

        # 7. Shared hypothesis coverage queue: sharded by hypothesis_id (lock-free CoW reads).
        self._hypothesis_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._hypothesis_maps: list[dict[str, HypothesisItem]] = [{} for _ in range(_NUM_SHARDS)]
        self._hypothesis_snapshots: list[dict[str, HypothesisItem]] = [{} for _ in range(_NUM_SHARDS)]
        self._hypothesis_shard_epochs: list[int] = [0] * _NUM_SHARDS
        self._hypothesis_order_lock = threading.Lock()
        self._hypothesis_order: list[str] = []
        self._hypothesis_seq: int = 0

        # 8. Per-topic RCU generations & unlabeled context token signatures (64-way sharded CoW).
        self._topic_meta_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._topic_gen_maps: list[dict[str, int]] = [{} for _ in range(_NUM_SHARDS)]
        self._topic_gen_snapshots: list[dict[str, int]] = [{} for _ in range(_NUM_SHARDS)]
        self._topic_tokens_maps: list[dict[str, frozenset[str]]] = [{} for _ in range(_NUM_SHARDS)]
        self._topic_tokens_snapshots: list[dict[str, frozenset[str]]] = [{} for _ in range(_NUM_SHARDS)]

        # 9. Per-agent delivered (topic_key, rcu_gen) witness card tracker (sharded by agent_id).
        self._witness_delivery_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._witness_delivery_maps: list[dict[str, dict[str, int]]] = [{} for _ in range(_NUM_SHARDS)]
        self._witness_delivery_snapshots: list[dict[str, dict[str, int]]] = [{} for _ in range(_NUM_SHARDS)]

        # 10. Joint decision convergence table (64-way sharded CoW by topic_key).
        self._decision_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._decision_maps: list[dict[str, dict[str, DecisionVote]]] = [{} for _ in range(_NUM_SHARDS)]
        self._decision_snapshots: list[dict[str, dict[str, DecisionVote]]] = [{} for _ in range(_NUM_SHARDS)]
        self._decision_meta_maps: list[dict[str, tuple[int, float]]] = [{} for _ in range(_NUM_SHARDS)]
        self._decision_meta_snapshots: list[dict[str, tuple[int, float]]] = [{} for _ in range(_NUM_SHARDS)]
        self._decision_shard_epochs: list[int] = [0] * _NUM_SHARDS

        # 11. Claim citations (64-way sharded CoW by claim_id): claim_id -> {agent_id: ClaimCitation}.
        self._citation_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._citation_maps: list[dict[str, dict[str, ClaimCitation]]] = [{} for _ in range(_NUM_SHARDS)]
        self._citation_snapshots: list[dict[str, dict[str, ClaimCitation]]] = [{} for _ in range(_NUM_SHARDS)]

        # 12. Targeted per-agent inbox (64-way sharded CoW by agent_id).
        self._inbox_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._inbox_maps: list[dict[str, list[AgentInboxItem]]] = [{} for _ in range(_NUM_SHARDS)]
        self._inbox_snapshots: list[dict[str, tuple[AgentInboxItem, ...]]] = [{} for _ in range(_NUM_SHARDS)]
        self._inbox_seen_maps: list[dict[str, list[str]]] = [{} for _ in range(_NUM_SHARDS)]
        self._inbox_shard_epochs: list[int] = [0] * _NUM_SHARDS

        # 13. Self-claiming research tasks with idle-claim expiry (64-way sharded CoW by task_id).
        self._task_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._task_maps: list[dict[str, ResearchTaskItem]] = [{} for _ in range(_NUM_SHARDS)]
        self._task_snapshots: list[dict[str, ResearchTaskItem]] = [{} for _ in range(_NUM_SHARDS)]
        self._task_shard_epochs: list[int] = [0] * _NUM_SHARDS
        self._task_order_lock = threading.Lock()
        self._task_order: list[str] = []
        self._task_seq: int = 0

        # 14. Per-agent real-activity timestamps for idle-claim expiry & planner seat (64-way sharded CoW).
        self._activity_shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._activity_maps: list[dict[str, float]] = [{} for _ in range(_NUM_SHARDS)]
        self._activity_snapshots: list[dict[str, float]] = [{} for _ in range(_NUM_SHARDS)]

        # 15. Optional rotating planner-seat check-in state (independent lock, CoW snapshot).
        self._seat_lock = threading.Lock()
        self._seat_state: PlannerSeatState = PlannerSeatState()
        self._seat_snapshot: PlannerSeatState = self._seat_state

        # Lightweight sharded telemetry counters.
        self._telemetry_lock = threading.Lock()
        self._telemetry: dict[str, int] = {
            "claims_posted": 0,
            "claims_deduplicated": 0,
            "contradictions_flagged": 0,
            "contradictions_resolved": 0,
            "citations_recorded": 0,
            "refutations_applied": 0,
            "corrections_pushed": 0,
            "corrections_delivered": 0,
            "tasks_posted": 0,
            "tasks_claimed": 0,
            "tasks_dropped": 0,
            "tasks_resolved": 0,
            "tasks_expired_idle": 0,
            "planner_seats_assigned": 0,
            "planner_seats_completed": 0,
            "planner_seats_timed_out": 0,
            "leases_acquired": 0,
            "leases_renewed": 0,
            "leases_conflicted": 0,
            "leases_released": 0,
            "source_facts_published": 0,
            "source_cache_hits": 0,
            "contention_handoffs_opened": 0,
            "hypotheses_registered": 0,
            "hypotheses_claimed": 0,
            "hypotheses_resolved": 0,
            "ruled_out_recorded": 0,
            "ruled_out_deduplicated": 0,
            "questions_posted": 0,
            "questions_claimed": 0,
            "questions_answered": 0,
            "briefing_calls": 0,
            "briefing_delta_hits": 0,
            "notification_tokens_est": 0,
            "witness_cards_delivered": 0,
            "witness_cards_suppressed_dup": 0,
            "witness_tokens_est": 0,
            "decisions_submitted": 0,
            "decisions_converged": 0,
        }

    def _next_epoch(self) -> int:
        with self._epoch_lock:
            self._epoch += 1
            return self._epoch

    def _bump_metric(self, key: str, delta: int = 1) -> None:
        with self._telemetry_lock:
            self._telemetry[key] = self._telemetry.get(key, 0) + delta

    @property
    def current_epoch(self) -> int:
        return self._epoch

    @property
    def current_step(self) -> int:
        return self._step

    def advance_step(self, step: int | None = None) -> int:
        with self._step_lock:
            if step is None:
                self._step += 1
            else:
                self._step = max(self._step, int(step))
            return self._step

    # ------------------------------------------------------------------
    # 1. Claims (POST /research/claim, GET /research/claims)
    # ------------------------------------------------------------------

    def topic_rcu_gen(self, topic_key: str) -> int:
        norm = _norm_token(topic_key)
        if not norm:
            return 0
        shard_idx = _shard_index(norm)
        return self._topic_gen_snapshots[shard_idx].get(norm, 0)

    def _bump_topic_rcu_gen(self, topic_key: str, *, tokens: Sequence[str] = ()) -> int:
        norm = _norm_token(topic_key)
        if not norm:
            return 0
        shard_idx = _shard_index(norm)
        tok_set = frozenset(t for t in tokens if t)
        with self._topic_meta_shards[shard_idx]:
            gen_map = self._topic_gen_maps[shard_idx]
            new_gen = gen_map.get(norm, 0) + 1
            gen_map[norm] = new_gen
            self._topic_gen_snapshots[shard_idx] = dict(gen_map)
            if tok_set:
                tok_map = self._topic_tokens_maps[shard_idx]
                prev = tok_map.get(norm, frozenset())
                merged = prev | tok_set
                if merged != prev:
                    tok_map[norm] = merged
                    self._topic_tokens_snapshots[shard_idx] = dict(tok_map)
            return new_gen

    def _resolve_unlabeled_topic_key(
        self,
        text: str,
        *,
        context: str = "",
        subject: str = "",
    ) -> tuple[str, tuple[str, ...]]:
        ctx_tokens = extract_context_tokens(context) if str(context or "").strip() else ()
        if ctx_tokens:
            tokens = ctx_tokens
        else:
            combined = " ".join(part for part in (text, subject) if str(part or "").strip()).strip()
            tokens = extract_context_tokens(combined)
        derived = derive_topic_key(text, context=context, subject=subject)
        if derived and self.topic_rcu_gen(derived) > 0:
            return derived, tokens
        if tokens:
            best_key = ""
            best_rank: tuple[int, float, str] = (0, 0.0, "")
            for snap in self._topic_tokens_snapshots:
                for tk, existing_tokens in snap.items():
                    overlap, score = _tokens_match_topic(tokens, existing_tokens)
                    if overlap > 0:
                        rank = (overlap, score, tk)
                        if rank > best_rank:
                            best_rank = rank
                            best_key = tk
            if best_key:
                return best_key, tokens
        return derived, tokens

    def _matching_topics_for_context(self, context: str) -> list[str]:
        tokens = extract_context_tokens(context)
        derived = derive_topic_key(context)
        scored: list[tuple[int, float, str]] = []
        seen: set[str] = set()
        if derived and self.topic_rcu_gen(derived) > 0:
            scored.append((len(tokens) + 1, 1.0, derived))
            seen.add(derived)
        if tokens:
            for snap in self._topic_tokens_snapshots:
                for tk, existing_tokens in snap.items():
                    if tk in seen or self.topic_rcu_gen(tk) <= 0:
                        continue
                    overlap, score = _tokens_match_topic(tokens, existing_tokens)
                    if overlap > 0:
                        scored.append((overlap, score, tk))
                        seen.add(tk)
        scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
        return [tk for _, _, tk in scored]

    def _get_delivered_witness_gen(self, agent_id: str, topic_key: str) -> int:
        shard_idx = _shard_index(agent_id)
        agent_map = self._witness_delivery_snapshots[shard_idx].get(agent_id)
        if not agent_map:
            return 0
        return agent_map.get(topic_key, 0)

    def _set_delivered_witness_gen(self, agent_id: str, topic_key: str, rcu_gen: int) -> None:
        if rcu_gen <= 0:
            return
        shard_idx = _shard_index(agent_id)
        with self._witness_delivery_shards[shard_idx]:
            shard_map = self._witness_delivery_maps[shard_idx]
            agent_map = shard_map.get(agent_id)
            if agent_map is None:
                agent_map = {}
                shard_map[agent_id] = agent_map
            if agent_map.get(topic_key, 0) < rcu_gen:
                agent_map[topic_key] = rcu_gen
                self._witness_delivery_snapshots[shard_idx] = {
                    k: dict(v) for k, v in shard_map.items()
                }

    def _apply_supersedes_locked(
        self,
        *,
        shard_idx: int,
        bucket_key: tuple[str, str],
        bucket: dict[str, ResearchClaim],
        supersedes_ids: frozenset[str],
        now: float,
        epoch: int,
    ) -> tuple[int, list[ResearchClaim]]:
        """Supersede stale claims and resolve their contradictions while holding ``_claim_shards[shard_idx]``."""
        if not supersedes_ids:
            return 0, []
        touched: list[ResearchClaim] = []
        for sid in supersedes_ids:
            old_clm = bucket.get(sid)
            if old_clm is not None and old_clm.status != "superseded":
                sup = replace(old_clm, status="superseded", updated_at=now, epoch=epoch)
                bucket[sid] = sup
                touched.append(sup)
        resolved_contras_count = 0
        shard_contras = self._contradiction_maps[shard_idx]
        contra_bucket = shard_contras.get(bucket_key)
        if contra_bucket:
            for cid_pre, rec_pre in list(contra_bucket.items()):
                if any(
                    bucket.get(cid_ref) is not None and bucket[cid_ref].status == "superseded"
                    for cid_ref in rec_pre.claim_ids
                ):
                    del contra_bucket[cid_pre]
                    resolved_contras_count += 1
            if resolved_contras_count > 0:
                for cid_other, clm_other in list(bucket.items()):
                    if clm_other.status == "contradicted":
                        remaining_cids = tuple(
                            c for c in clm_other.contradiction_ids if c in contra_bucket
                        )
                        if not remaining_cids:
                            restored = replace(
                                clm_other,
                                status="verified",
                                contradiction_ids=(),
                                updated_at=now,
                                epoch=epoch,
                            )
                            bucket[cid_other] = restored
                            touched.append(restored)
                        elif remaining_cids != clm_other.contradiction_ids:
                            updated_other = replace(
                                clm_other,
                                contradiction_ids=remaining_cids,
                                updated_at=now,
                                epoch=epoch,
                            )
                            bucket[cid_other] = updated_other
                            touched.append(updated_other)
        return resolved_contras_count, touched

    def post_claim(self, payload: dict[str, Any]) -> dict[str, Any]:
        statement = " ".join(str(payload.get("statement") or "").strip().split())
        agent_id = str(payload.get("agent_id") or "").strip()
        if not statement or not agent_id:
            raise ValueError("statement and agent_id are required")

        raw_topic = _norm_token(payload.get("topic") or payload.get("topic_key"))
        context_text = str(payload.get("context") or "").strip()
        raw_subject = _norm_token(payload.get("subject"))
        if raw_topic:
            topic = raw_topic
            claim_tokens = extract_context_tokens(f"{context_text} {statement} {raw_subject}")
        else:
            topic, claim_tokens = self._resolve_unlabeled_topic_key(
                statement,
                context=context_text,
                subject=raw_subject,
            )
            if not topic:
                raise ValueError("topic or non-empty context/statement is required")

        subject = raw_subject or topic
        supersedes_raw = payload.get("supersedes_claim_ids") or ()
        if isinstance(supersedes_raw, str):
            supersedes_ids = frozenset({supersedes_raw.strip()}) if supersedes_raw.strip() else frozenset()
        elif isinstance(supersedes_raw, (list, tuple, set)):
            supersedes_ids = frozenset(str(x or "").strip() for x in supersedes_raw if str(x or "").strip())
        else:
            supersedes_ids = frozenset()
        uses_raw = payload.get("uses_claim_ids")
        if uses_raw is None:
            uses_raw = payload.get("uses") or ()
        if isinstance(uses_raw, str):
            uses_claim_ids = tuple(x.strip() for x in uses_raw.split(",") if x.strip())
        elif isinstance(uses_raw, (list, tuple, set)):
            uses_claim_ids = tuple(dict.fromkeys(str(x or "").strip() for x in uses_raw if str(x or "").strip()))
        else:
            uses_claim_ids = ()
        refutes_raw = payload.get("refutes_claim_ids")
        if refutes_raw is None:
            refutes_raw = payload.get("refutes") or ()
        if isinstance(refutes_raw, str):
            refutes_claim_ids = tuple(x.strip() for x in refutes_raw.split(",") if x.strip())
        elif isinstance(refutes_raw, (list, tuple, set)):
            refutes_claim_ids = tuple(dict.fromkeys(str(x or "").strip() for x in refutes_raw if str(x or "").strip()))
        else:
            refutes_claim_ids = ()
        evidence_refs = _clean_refs(payload.get("evidence_refs"))
        confidence = _clamp_float(payload.get("confidence"), default=0.8, minimum=0.0, maximum=1.0)
        raw_status = str(payload.get("status") or "verified").strip().lower()
        status = raw_status if raw_status in _VALID_CLAIM_STATUSES else "verified"
        explicit_pol_raw = payload.get("polarity")
        explicit_pol = isinstance(explicit_pol_raw, str) and explicit_pol_raw.strip().lower() in _VALID_POLARITIES
        polarity = _infer_polarity(statement, explicit_pol_raw if explicit_pol else None)
        contradicts_claim_id = str(payload.get("contradicts_claim_id") or "").strip()

        norm_stmt = _norm_text(statement)
        dedup_key = sha256(f"{topic}\x00{subject}\x00{norm_stmt}".encode("utf-8", errors="replace")).hexdigest()[:24]
        explicit_id = str(payload.get("claim_id") or "").strip()
        claim_id = explicit_id or f"clm:{dedup_key[:16]}"

        bucket_key = (topic, subject)
        shard_idx = _shard_index(f"{topic}:{subject}")
        now = float(self._clock())
        dedup_payload: dict[str, Any] | None = None

        with self._claim_shards[shard_idx]:
            shard_claims = self._claim_maps[shard_idx]
            bucket = shard_claims.get(bucket_key)
            if bucket is None:
                bucket = {}
                shard_claims[bucket_key] = bucket

            # Deterministic deduplication by (topic, subject, normalized statement) or matching claim_id.
            existing_match: ResearchClaim | None = None
            for existing in bucket.values():
                if existing.dedup_key == dedup_key or (explicit_id and existing.claim_id == explicit_id):
                    existing_match = existing
                    break

            corroborating_agents: tuple[str, ...] = (agent_id,)
            if existing_match is not None and existing_match.status == "superseded" and status != "superseded":
                # Reactivating a previously superseded statement must run full contradiction detection
                # against all currently active claims instead of taking the deduplication fast-path.
                claim_id = existing_match.claim_id
                evidence_refs = tuple(dict.fromkeys((*existing_match.evidence_refs, *evidence_refs)))
                corroborating_agents = tuple(dict.fromkeys((*existing_match.corroborating_agents, agent_id)))
                confidence = max(existing_match.confidence, confidence)
                supersedes_ids = supersedes_ids - {claim_id}
                existing_match = None

            if existing_match is not None:
                merged_refs = tuple(dict.fromkeys((*existing_match.evidence_refs, *evidence_refs)))
                merged_agents = tuple(dict.fromkeys((*existing_match.corroborating_agents, agent_id)))
                merged_uses = tuple(dict.fromkeys((*existing_match.uses_claim_ids, *(u for u in uses_claim_ids if u != existing_match.claim_id))))
                merged_refutes = tuple(dict.fromkeys((*existing_match.refutes_claim_ids, *(r for r in refutes_claim_ids if r != existing_match.claim_id))))
                new_conf = max(existing_match.confidence, confidence)
                new_status = existing_match.status
                if new_status == "proposed" and status == "verified":
                    new_status = "verified"
                effective_supersedes = supersedes_ids - {existing_match.claim_id}
                will_supersede = any(
                    bucket.get(sid) is not None and bucket[sid].status != "superseded"
                    for sid in effective_supersedes
                )
                changed = (
                    merged_refs != existing_match.evidence_refs
                    or merged_agents != existing_match.corroborating_agents
                    or merged_uses != existing_match.uses_claim_ids
                    or merged_refutes != existing_match.refutes_claim_ids
                    or new_conf != existing_match.confidence
                    or new_status != existing_match.status
                    or will_supersede
                )
                new_epoch = self._next_epoch() if changed else existing_match.epoch
                resolved_dup_contras, touched_claims = self._apply_supersedes_locked(
                    shard_idx=shard_idx,
                    bucket_key=bucket_key,
                    bucket=bucket,
                    supersedes_ids=effective_supersedes,
                    now=now,
                    epoch=new_epoch,
                )
                refreshed_match = bucket.get(existing_match.claim_id, existing_match)
                if refreshed_match.status == "verified" and new_status == "contradicted":
                    new_status = "verified"
                updated = replace(
                    refreshed_match,
                    evidence_refs=merged_refs,
                    corroborating_agents=merged_agents,
                    uses_claim_ids=merged_uses,
                    refutes_claim_ids=merged_refutes,
                    confidence=new_conf,
                    status=new_status,
                    updated_at=now,
                    epoch=new_epoch,
                )
                bucket[updated.claim_id] = updated
                self._claim_snapshots[shard_idx] = {k: dict(v) for k, v in shard_claims.items()}
                if changed or touched_claims:
                    self._claim_shard_epochs[shard_idx] = new_epoch
                if resolved_dup_contras > 0:
                    self._contradiction_snapshots[shard_idx] = {
                        k: dict(v) for k, v in self._contradiction_maps[shard_idx].items()
                    }
                    self._contradiction_shard_epochs[shard_idx] = new_epoch
                existing_contras = list(self._contradiction_maps[shard_idx].get(bucket_key, {}).values())
                related = [c.to_dict() for c in existing_contras if updated.claim_id in c.claim_ids]
                dedup_payload = {
                    "updated": updated,
                    "touched_claims": touched_claims,
                    "resolved_dup_contras": resolved_dup_contras,
                    "changed": changed,
                    "related": related,
                    "new_epoch": new_epoch,
                }

            if dedup_payload is None:
                epoch = self._next_epoch()
                resolved_contras_count, touched_claims = self._apply_supersedes_locked(
                    shard_idx=shard_idx,
                    bucket_key=bucket_key,
                    bucket=bucket,
                    supersedes_ids=supersedes_ids,
                    now=now,
                    epoch=epoch,
                )
                clean_uses = tuple(u for u in uses_claim_ids if u != claim_id)
                clean_refutes = tuple(r for r in refutes_claim_ids if r != claim_id)
                new_claim = ResearchClaim(
                    claim_id=claim_id,
                    topic=topic,
                    subject=subject,
                    statement=statement,
                    evidence_refs=evidence_refs,
                    confidence=confidence,
                    agent_id=agent_id,
                    corroborating_agents=corroborating_agents,
                    status=status,
                    polarity=polarity,
                    contradiction_ids=(),
                    created_at=now,
                    updated_at=now,
                    epoch=epoch,
                    dedup_key=dedup_key,
                    uses_claim_ids=clean_uses,
                    refutes_claim_ids=clean_refutes,
                    refuted_by=(),
                )

                # Automatic contradiction detection against existing claims on the same (topic, subject).
                new_contradictions: list[ContradictionRecord] = []
                shard_contras = self._contradiction_maps[shard_idx]
                contra_bucket = shard_contras.get(bucket_key)
                for other_id, other in list(bucket.items()):
                    if other.status in ("superseded", "refuted") or other.claim_id in clean_refutes:
                        continue
                    if other.agent_id == agent_id and not contradicts_claim_id:
                        continue
                    reason = _detect_conflict_reason(
                        other,
                        statement,
                        polarity,
                        explicit_polarity=explicit_pol,
                        contradicts_claim_id=contradicts_claim_id,
                    )
                    if reason is None:
                        continue
                    pair = tuple(sorted((other.claim_id, new_claim.claim_id)))
                    cid_raw = f"{topic}\x00{subject}\x00{pair[0]}\x00{pair[1]}"
                    cid = f"ctr:{sha256(cid_raw.encode('utf-8', errors='replace')).hexdigest()[:16]}"
                    if contra_bucket is None:
                        contra_bucket = {}
                        shard_contras[bucket_key] = contra_bucket
                    if cid not in contra_bucket:
                        rec = ContradictionRecord(
                            contradiction_id=cid,
                            topic=topic,
                            subject=subject,
                            claim_ids=(pair[0], pair[1]),
                            agents=tuple(sorted({other.agent_id, agent_id})),
                            reason=reason,
                            detected_at=now,
                            epoch=epoch,
                        )
                        contra_bucket[cid] = rec
                        new_contradictions.append(rec)
                    # Flag both claims as contradicted.
                    other_cids = tuple(dict.fromkeys((*other.contradiction_ids, cid)))
                    bucket[other_id] = replace(
                        other,
                        status="contradicted",
                        contradiction_ids=other_cids,
                        updated_at=now,
                        epoch=epoch,
                    )
                    touched_claims.append(bucket[other_id])
                    new_cids = tuple(dict.fromkeys((*new_claim.contradiction_ids, cid)))
                    new_claim = replace(
                        new_claim,
                        status="contradicted",
                        contradiction_ids=new_cids,
                    )

                bucket[new_claim.claim_id] = new_claim
                final_touched_claims = [
                    bucket[tid]
                    for tid in dict.fromkeys(tc.claim_id for tc in touched_claims)
                    if tid in bucket and tid != new_claim.claim_id
                ]
                self._claim_snapshots[shard_idx] = {k: dict(v) for k, v in shard_claims.items()}
                self._claim_shard_epochs[shard_idx] = epoch
                if new_contradictions or resolved_contras_count > 0:
                    self._contradiction_snapshots[shard_idx] = {
                        k: dict(v) for k, v in shard_contras.items()
                    }
                    self._contradiction_shard_epochs[shard_idx] = epoch

        if dedup_payload is not None:
            updated = dedup_payload["updated"]
            dup_touched = dedup_payload["touched_claims"]
            resolved_dup_contras = dedup_payload["resolved_dup_contras"]
            changed = dedup_payload["changed"]
            related = dedup_payload["related"]
            new_epoch = dedup_payload["new_epoch"]
            self._bump_metric("claims_deduplicated")
            if resolved_dup_contras > 0:
                self._bump_metric("contradictions_resolved", resolved_dup_contras)
            for tc in dup_touched:
                if tc.claim_id != updated.claim_id:
                    self._index_claim_into_source_cache(tc)
            self._index_claim_into_source_cache(updated)
            rcu_gen = (
                self._bump_topic_rcu_gen(topic, tokens=claim_tokens)
                if (changed or dup_touched or resolved_dup_contras > 0)
                else (self.topic_rcu_gen(topic) or self._bump_topic_rcu_gen(topic, tokens=claim_tokens))
            )
            self.touch_agent_activity(agent_id, now=now)
            dup_already_refuted: list[dict[str, Any]] = []
            if uses_claim_ids:
                dup_already_refuted = self._record_citations_internal(
                    agent_id,
                    tuple(u for u in uses_claim_ids if u != updated.claim_id),
                    kind="explicit",
                    citing_claim_id=updated.claim_id,
                    now=now,
                )
            dup_refutations: list[dict[str, Any]] = []
            if refutes_claim_ids:
                dup_refutations = self._apply_refutations(
                    refuting_claim=updated,
                    target_claim_ids=tuple(r for r in refutes_claim_ids if r != updated.claim_id),
                    now=now,
                )
            return {
                "ok": True,
                "board_id": self.board_id,
                "topic_key": topic,
                "rcu_gen": rcu_gen,
                "deduplicated": True,
                "claim": updated.to_dict(),
                "contradictions": related,
                "contradictions_resolved": resolved_dup_contras,
                "refutations": dup_refutations,
                "already_refuted_uses": dup_already_refuted,
                "epoch": new_epoch,
            }

        self._bump_metric("claims_posted")
        if new_contradictions:
            self._bump_metric("contradictions_flagged", len(new_contradictions))
        if resolved_contras_count > 0:
            self._bump_metric("contradictions_resolved", resolved_contras_count)

        rcu_gen = self._bump_topic_rcu_gen(topic, tokens=claim_tokens)

        # Auto-index line-anchored evidence refs into the source fact cache,
        # using each touched claim's final post-contradiction snapshot.
        for tc in final_touched_claims:
            self._index_claim_into_source_cache(tc)
        self._index_claim_into_source_cache(new_claim)

        # Auto-link polarity="deny" claims targeting a hypothesis into record_ruled_out().
        hyp_text = str(payload.get("hypothesis") or "").strip()
        hyp_id = str(payload.get("hypothesis_id") or "").strip()
        if polarity == "deny" and (hyp_text or hyp_id):
            if hyp_id:
                self.resolve_hypothesis(
                    {
                        "hypothesis_id": hyp_id,
                        "agent_id": agent_id,
                        "outcome": "ruled_out",
                        "evidence": statement,
                        "evidence_refs": list(evidence_refs),
                    }
                )
            elif hyp_text:
                self.record_ruled_out(
                    {
                        "topic": topic,
                        "hypothesis": hyp_text,
                        "falsifying_evidence": statement,
                        "evidence_refs": list(evidence_refs),
                        "agent_id": agent_id,
                    }
                )

        self.touch_agent_activity(agent_id, now=now)
        already_refuted_uses: list[dict[str, Any]] = []
        if clean_uses:
            already_refuted_uses = self._record_citations_internal(
                agent_id,
                clean_uses,
                kind="explicit",
                citing_claim_id=new_claim.claim_id,
                now=now,
            )
        refutation_results: list[dict[str, Any]] = []
        if clean_refutes:
            refutation_results = self._apply_refutations(
                refuting_claim=new_claim,
                target_claim_ids=clean_refutes,
                now=now,
            )

        return {
            "ok": True,
            "board_id": self.board_id,
            "topic_key": topic,
            "rcu_gen": rcu_gen,
            "deduplicated": False,
            "claim": new_claim.to_dict(),
            "contradictions": [c.to_dict() for c in new_contradictions],
            "contradictions_resolved": resolved_contras_count,
            "refutations": refutation_results,
            "already_refuted_uses": already_refuted_uses,
            "epoch": epoch,
        }

    def get_claims(
        self,
        *,
        topic: str = "",
        subject: str = "",
        status: str = "",
        agent_id: str = "",
        reader_agent_id: str = "",
        since_epoch: int = 0,
        only_contradicted: bool = False,
    ) -> dict[str, Any]:
        """Lock-free CoW read of claims and contradictions."""
        norm_topic = _norm_token(topic)
        norm_subject = _norm_token(subject)
        norm_status = _norm_token(status)
        norm_agent = str(agent_id or "").strip()

        claims: list[ResearchClaim] = []
        contradictions: list[ContradictionRecord] = []

        if norm_topic and norm_subject:
            shard_idx = _shard_index(f"{norm_topic}:{norm_subject}")
            claim_snaps = [self._claim_snapshots[shard_idx]]
            contra_snaps = [self._contradiction_snapshots[shard_idx]]
        else:
            claim_snaps = self._claim_snapshots
            contra_snaps = self._contradiction_snapshots

        for snap in claim_snaps:
            for (t, s), bucket in snap.items():
                if norm_topic and t != norm_topic:
                    continue
                if norm_subject and s != norm_subject:
                    continue
                for clm in bucket.values():
                    if since_epoch and clm.epoch <= since_epoch:
                        continue
                    if norm_status and clm.status != norm_status:
                        continue
                    if only_contradicted and clm.status != "contradicted":
                        continue
                    if norm_agent and clm.agent_id != norm_agent and norm_agent not in clm.corroborating_agents:
                        continue
                    claims.append(clm)

        for snap in contra_snaps:
            for (t, s), bucket in snap.items():
                if norm_topic and t != norm_topic:
                    continue
                if norm_subject and s != norm_subject:
                    continue
                for ctr in bucket.values():
                    if since_epoch and ctr.epoch <= since_epoch:
                        continue
                    contradictions.append(ctr)

        claims.sort(key=lambda c: (c.epoch, c.claim_id))
        contradictions.sort(key=lambda c: (c.epoch, c.contradiction_id))
        reader = str(reader_agent_id or "").strip()
        if reader and claims:
            peer_cids = tuple(c.claim_id for c in claims if c.agent_id != reader)
            if peer_cids:
                self._record_citations_internal(reader, peer_cids, kind="implicit")
        return {
            "ok": True,
            "board_id": self.board_id,
            "epoch": self._epoch,
            "count": len(claims),
            "claims": [c.to_dict() for c in claims],
            "contradiction_count": len(contradictions),
            "contradictions": [c.to_dict() for c in contradictions],
        }

    # ------------------------------------------------------------------
    # 2. Source/Query Leases (POST /research/lease/acquire, /release, GET /research/leases)
    # ------------------------------------------------------------------

    def acquire_lease(self, payload: dict[str, Any]) -> dict[str, Any]:
        agent_id = str(payload.get("agent_id") or "").strip()
        source_key, kind, raw_target = normalize_source_key(
            str(payload.get("source_key") or ""),
            source_uri=str(payload.get("source_uri") or ""),
            file_path=str(payload.get("file_path") or ""),
            query_key=str(payload.get("query_key") or ""),
        )
        if not agent_id or not source_key:
            raise ValueError("agent_id and one of source_key/source_uri/file_path/query_key are required")

        ttl = _clamp_float(
            payload.get("ttl_s"),
            default=self._default_lease_ttl_s,
            minimum=MIN_SOURCE_LEASE_TTL_S,
            maximum=MAX_SOURCE_LEASE_TTL_S,
        )
        shard_idx = _shard_index(source_key)
        now = float(self._clock())
        force_reacquire = bool(payload.get("force_reacquire", False))
        allow_self_cache_hit = bool(payload.get("allow_self_cache_hit", False))
        auto_handoff = bool(payload.get("auto_handoff", True))
        need = " ".join(str(payload.get("need") or payload.get("query") or "").strip().split())
        req_topic = _norm_token(payload.get("topic")) or "handoff"

        # Singleflight read-through cache check (lock-free CoW read).
        if not force_reacquire:
            cached = self._source_fact_snapshots[shard_idx].get(source_key)
            if cached is not None and cached.status == "extracted":
                if cached.owner_agent != agent_id or allow_self_cache_hit:
                    self._bump_metric("source_cache_hits")
                    return {
                        "ok": True,
                        "board_id": self.board_id,
                        "acquired": False,
                        "renewed": False,
                        "cache_hit": True,
                        "in_flight": False,
                        "source_key": source_key,
                        "held_by": cached.owner_agent,
                        "source_facts": [f.to_dict() for f in cached.line_facts],
                        "claims": list(cached.claims),
                        "conflicts": [],
                        "epoch": cached.epoch,
                    }

        conflict_lease: SourceLease | None = None
        with self._lease_shards[shard_idx]:
            shard_map = self._lease_maps[shard_idx]
            existing = shard_map.get(source_key)
            if existing is not None and existing.expires_at <= now:
                del shard_map[source_key]
                existing = None

            if existing is not None and existing.agent_id != agent_id:
                conflict_lease = existing
            else:
                epoch = self._next_epoch()
                supplied_token = str(payload.get("lease_token") or "").strip()
                include_token = True
                if existing is not None and existing.agent_id == agent_id:
                    include_token = bool(
                        supplied_token and hmac.compare_digest(existing.lease_token, supplied_token)
                    )
                    lease = replace(
                        existing,
                        expires_at=now + ttl,
                        ttl_s=ttl,
                        revision=existing.revision + 1,
                        epoch=epoch,
                    )
                    renewed = True
                else:
                    lease = SourceLease(
                        source_key=source_key,
                        kind=kind,
                        raw_target=raw_target,
                        agent_id=agent_id,
                        acquired_at=now,
                        expires_at=now + ttl,
                        ttl_s=ttl,
                        lease_token=secrets.token_hex(12),
                        revision=1,
                        epoch=epoch,
                    )
                    renewed = False

                shard_map[source_key] = lease
                self._publish_lease_shard_locked(shard_idx, now)
                self._lease_shard_epochs[shard_idx] = epoch

        if conflict_lease is not None:
            self._bump_metric("leases_conflicted")
            handoff_qid: str | None = None
            if auto_handoff:
                q_text = (
                    f"Contention handoff for {source_key}: {need}"
                    if need
                    else f"Share line-anchored facts from {source_key} (requested by {agent_id})"
                )
                q_res = self.post_question(
                    {
                        "agent_id": agent_id,
                        "topic": req_topic,
                        "question": q_text,
                        "context": f"held_by={conflict_lease.agent_id}; source_key={source_key}",
                        "target_sources": [source_key],
                    }
                )
                q_obj = q_res.get("question") if isinstance(q_res, dict) else None
                if isinstance(q_obj, dict) and q_obj.get("question_id"):
                    handoff_qid = str(q_obj["question_id"])
                    if not q_res.get("deduplicated"):
                        self._bump_metric("contention_handoffs_opened")
            return {
                "ok": True,
                "board_id": self.board_id,
                "acquired": False,
                "renewed": False,
                "cache_hit": False,
                "in_flight": True,
                "source_key": source_key,
                "held_by": conflict_lease.agent_id,
                "handoff_question_id": handoff_qid,
                "lease": conflict_lease.to_dict(now=now, include_token=False),
                "conflicts": [conflict_lease.to_dict(now=now, include_token=False)],
                "epoch": self._epoch,
            }

        self._bump_metric("leases_renewed" if renewed else "leases_acquired")
        return {
            "ok": True,
            "board_id": self.board_id,
            "acquired": True,
            "renewed": renewed,
            "cache_hit": False,
            "in_flight": False,
            "source_key": source_key,
            "lease": lease.to_dict(now=now, include_token=include_token),
            "conflicts": [],
            "epoch": epoch,
        }

    # ------------------------------------------------------------------
    # 2b. Source-Indexed Fact Cache (POST /research/source/publish, GET /research/source/facts)
    # ------------------------------------------------------------------

    def _index_claim_into_source_cache(self, claim: ResearchClaim) -> None:
        """Index any ``file:line`` evidence refs on ``claim`` into the source fact cache."""
        by_source: dict[str, list[SourceFact]] = {}
        for ref in claim.evidence_refs:
            m = _EVIDENCE_FILE_LINE_RE.match(ref.strip())
            if not m:
                continue
            fpath, line_str = m.group(1), m.group(2)
            skey, _, _ = normalize_source_key(file_path=fpath)
            if not skey:
                continue
            by_source.setdefault(skey, []).append(
                SourceFact(
                    line=max(1, int(line_str)),
                    symbol=claim.subject or claim.topic,
                    summary=_bounded(claim.statement, 200),
                )
            )
        if not by_source:
            return
        now = float(self._clock())
        claim_summary = claim.to_dict()
        for skey, facts in by_source.items():
            shard_idx = _shard_index(skey)
            with self._source_fact_shards[shard_idx]:
                shard_map = self._source_fact_maps[shard_idx]
                prev = shard_map.get(skey)
                epoch = self._next_epoch()
                merged_claims: list[dict[str, Any]] = list(prev.claims) if prev is not None else []
                replaced = False
                stale_snapshot = False
                for idx_c, existing_c in enumerate(merged_claims):
                    if existing_c.get("claim_id") == claim.claim_id:
                        if int(existing_c.get("epoch") or 0) > claim.epoch:
                            stale_snapshot = True
                        else:
                            merged_claims[idx_c] = claim_summary
                            replaced = True
                        break
                if stale_snapshot:
                    continue
                if not replaced:
                    merged_claims.append(claim_summary)
                merged_facts: list[SourceFact] = list(prev.line_facts) if prev is not None else []
                fact_keys = {(f.line, f.symbol, f.summary) for f in facts}
                if claim.status in ("superseded", "refuted"):
                    still_supported: set[tuple[int, str, str]] = set()
                    for active_c in merged_claims:
                        if str(active_c.get("status") or "") in ("superseded", "refuted"):
                            continue
                        act_sym = str(active_c.get("subject") or active_c.get("topic") or "")
                        act_sum = _bounded(str(active_c.get("statement") or ""), 200)
                        for act_ref in active_c.get("evidence_refs") or ():
                            m_act = _EVIDENCE_FILE_LINE_RE.match(str(act_ref).strip())
                            if not m_act:
                                continue
                            act_skey, _, _ = normalize_source_key(file_path=m_act.group(1))
                            if act_skey == skey:
                                still_supported.add((max(1, int(m_act.group(2))), act_sym, act_sum))
                    removable = fact_keys - still_supported
                    if removable:
                        merged_facts = [
                            f for f in merged_facts if (f.line, f.symbol, f.summary) not in removable
                        ]
                else:
                    seen_f = {(f.line, f.symbol, f.summary) for f in merged_facts}
                    for f in facts:
                        fk = (f.line, f.symbol, f.summary)
                        if fk not in seen_f:
                            seen_f.add(fk)
                            merged_facts.append(f)
                entry = SourceFactEntry(
                    source_key=skey,
                    owner_agent=prev.owner_agent if prev is not None else claim.agent_id,
                    status="extracted",
                    line_facts=tuple(merged_facts[:64]),
                    claims=tuple(merged_claims[:32]),
                    updated_at=now,
                    epoch=epoch,
                )
                shard_map[skey] = entry
                self._source_fact_snapshots[shard_idx] = dict(shard_map)
                self._source_fact_shard_epochs[shard_idx] = epoch

    def publish_source_facts(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Publish extracted line-anchored facts for a source into the read-through cache."""
        agent_id = str(payload.get("agent_id") or "").strip()
        source_key, _, _ = normalize_source_key(
            str(payload.get("source_key") or ""),
            source_uri=str(payload.get("source_uri") or ""),
            file_path=str(payload.get("file_path") or ""),
            query_key=str(payload.get("query_key") or ""),
        )
        if not agent_id or not source_key:
            raise ValueError("agent_id and one of source_key/source_uri/file_path/query_key are required")

        raw_facts = payload.get("line_facts") or []
        if not isinstance(raw_facts, list):
            raise ValueError("line_facts must be a list")
        parsed_facts: list[SourceFact] = []
        for item in raw_facts:
            if not isinstance(item, dict):
                continue
            line_no = max(1, int(item.get("line") or 1))
            sym = _bounded(str(item.get("symbol") or "").strip(), 80)
            summ = _bounded(" ".join(str(item.get("summary") or "").strip().split()), 240)
            if sym or summ:
                parsed_facts.append(SourceFact(line=line_no, symbol=sym, summary=summ))

        raw_claims = payload.get("claims") or []
        parsed_claims: list[dict[str, Any]] = [
            dict(c) for c in raw_claims if isinstance(c, dict)
        ] if isinstance(raw_claims, list) else []

        shard_idx = _shard_index(source_key)
        now = float(self._clock())
        force = bool(payload.get("force", False))
        require_lease = bool(payload.get("require_lease", False))
        lease_token = str(payload.get("lease_token") or "").strip()

        if not force:
            active_lease = self._lease_snapshots[shard_idx].get(source_key)
            lease_is_active = active_lease is not None and active_lease.expires_at > now
            if require_lease:
                if (
                    not lease_is_active
                    or active_lease is None
                    or active_lease.agent_id != agent_id
                    or not lease_token
                    or not hmac.compare_digest(active_lease.lease_token, lease_token)
                ):
                    raise PermissionError("valid active lease_token required to publish source facts")
            elif lease_is_active and active_lease is not None:
                if active_lease.agent_id != agent_id:
                    raise PermissionError(f"source {source_key} is actively leased by {active_lease.agent_id}")
                if lease_token and not hmac.compare_digest(active_lease.lease_token, lease_token):
                    raise PermissionError("invalid lease_token for publish_source_facts")

        with self._source_fact_shards[shard_idx]:
            shard_map = self._source_fact_maps[shard_idx]
            prev = shard_map.get(source_key)
            epoch = self._next_epoch()
            merged_facts: list[SourceFact] = list(prev.line_facts) if prev is not None else []
            seen_f = {(f.line, f.symbol, f.summary) for f in merged_facts}
            for f in parsed_facts:
                fk = (f.line, f.symbol, f.summary)
                if fk not in seen_f:
                    seen_f.add(fk)
                    merged_facts.append(f)
            merged_claims: list[dict[str, Any]] = list(prev.claims) if prev is not None else []
            for c in parsed_claims:
                if c not in merged_claims:
                    merged_claims.append(c)
            entry = SourceFactEntry(
                source_key=source_key,
                owner_agent=agent_id,
                status="extracted",
                line_facts=tuple(merged_facts[:64]),
                claims=tuple(merged_claims[:32]),
                updated_at=now,
                epoch=epoch,
            )
            shard_map[source_key] = entry
            self._source_fact_snapshots[shard_idx] = dict(shard_map)
            self._source_fact_shard_epochs[shard_idx] = epoch

        self._bump_metric("source_facts_published")

        if bool(payload.get("release_lease", False)):
            lease_token = str(payload.get("lease_token") or "").strip()
            if lease_token or bool(payload.get("force", False)):
                self.release_lease(
                    {
                        "agent_id": agent_id,
                        "source_key": source_key,
                        "lease_token": lease_token,
                        "force": bool(payload.get("force", False)),
                    }
                )

        return {
            "ok": True,
            "board_id": self.board_id,
            "source_key": source_key,
            "entry": entry.to_dict(),
            "epoch": epoch,
        }

    def get_source_facts(
        self,
        *,
        source_key: str = "",
        file_path: str = "",
        source_uri: str = "",
        query_key: str = "",
    ) -> dict[str, Any]:
        """Lock-free CoW read of cached line-anchored source facts."""
        if source_key or file_path or source_uri or query_key:
            skey, _, _ = normalize_source_key(
                source_key, source_uri=source_uri, file_path=file_path, query_key=query_key
            )
            if not skey:
                return {"ok": True, "board_id": self.board_id, "found": False, "entry": None, "epoch": self._epoch}
            entry = self._source_fact_snapshots[_shard_index(skey)].get(skey)
            return {
                "ok": True,
                "board_id": self.board_id,
                "found": entry is not None,
                "source_key": skey,
                "entry": entry.to_dict() if entry is not None else None,
                "epoch": self._epoch,
            }

        entries: list[SourceFactEntry] = []
        for snap in self._source_fact_snapshots:
            entries.extend(snap.values())
        entries.sort(key=lambda e: (e.epoch, e.source_key))
        return {
            "ok": True,
            "board_id": self.board_id,
            "count": len(entries),
            "entries": [e.to_dict() for e in entries],
            "epoch": self._epoch,
        }

    # ------------------------------------------------------------------
    # 2c. Shared Hypothesis Coverage Queue
    #     (POST /research/hypotheses/register, /hypothesis/claim, /hypothesis/resolve, GET /research/hypotheses)
    # ------------------------------------------------------------------

    def register_hypotheses(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Seed a list of hypotheses into the shared coverage queue."""
        raw_items = payload.get("hypotheses")
        if not isinstance(raw_items, list) or not raw_items:
            raise ValueError("hypotheses must be a non-empty list")
        default_topic = _norm_token(payload.get("topic")) or "general"
        registered: list[dict[str, Any]] = []
        now = float(self._clock())

        for raw in raw_items:
            if isinstance(raw, str):
                hyp_text = " ".join(raw.strip().split())
                explicit_hid = ""
                topic = default_topic
            elif isinstance(raw, dict):
                hyp_text = " ".join(str(raw.get("hypothesis") or raw.get("text") or "").strip().split())
                explicit_hid = str(raw.get("hypothesis_id") or raw.get("id") or "").strip()
                topic = _norm_token(raw.get("topic")) or default_topic
            else:
                continue
            if not hyp_text:
                continue
            if explicit_hid:
                hid = explicit_hid
            else:
                with self._hypothesis_order_lock:
                    self._hypothesis_seq += 1
                    hid = f"H{self._hypothesis_seq}"
                    while hid in self._hypothesis_order:
                        self._hypothesis_seq += 1
                        hid = f"H{self._hypothesis_seq}"
            shard_idx = _shard_index(hid)
            with self._hypothesis_shards[shard_idx]:
                shard_map = self._hypothesis_maps[shard_idx]
                existing = shard_map.get(hid)
                if existing is not None:
                    registered.append(existing.to_dict(now=now))
                    continue
                epoch = self._next_epoch()
                item = HypothesisItem(
                    hypothesis_id=hid,
                    topic=topic,
                    hypothesis=hyp_text,
                    status="open",
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    resolution_evidence="",
                    evidence_refs=(),
                    resolved_by=None,
                    epoch=epoch,
                )
                shard_map[hid] = item
                self._hypothesis_snapshots[shard_idx] = dict(shard_map)
                self._hypothesis_shard_epochs[shard_idx] = epoch
            with self._hypothesis_order_lock:
                if hid not in self._hypothesis_order:
                    self._hypothesis_order.append(hid)
            self._bump_metric("hypotheses_registered")
            registered.append(item.to_dict(now=now))

        return {
            "ok": True,
            "board_id": self.board_id,
            "count": len(registered),
            "hypotheses": registered,
            "epoch": self._epoch,
        }

    def claim_hypothesis(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Claim a specific or next unclaimed hypothesis so workers partition coverage without overlap."""
        agent_id = str(payload.get("agent_id") or "").strip()
        if not agent_id:
            raise ValueError("agent_id is required")
        target_id = str(payload.get("hypothesis_id") or "").strip()
        norm_topic = _norm_token(payload.get("topic"))
        ttl_s = _clamp_float(
            payload.get("ttl_s"),
            default=self._default_question_claim_ttl_s,
            minimum=1.0,
            maximum=3600.0,
        )
        now = float(self._clock())

        if target_id:
            candidate_ids = [target_id]
        else:
            with self._hypothesis_order_lock:
                candidate_ids = list(self._hypothesis_order)

        for hid in candidate_ids:
            shard_idx = _shard_index(hid)
            with self._hypothesis_shards[shard_idx]:
                shard_map = self._hypothesis_maps[shard_idx]
                item = shard_map.get(hid)
                if item is None:
                    continue
                if norm_topic and item.topic != norm_topic:
                    continue
                eff = item.effective_status(now)
                if eff != "open":
                    if target_id:
                        return {
                            "ok": True,
                            "board_id": self.board_id,
                            "claimed": False,
                            "reason": f"already_{eff}",
                            "hypothesis": item.to_dict(now=now),
                            "epoch": self._epoch,
                        }
                    continue
                epoch = self._next_epoch()
                updated = replace(
                    item,
                    status="claimed",
                    claimed_by=agent_id,
                    claimed_at=now,
                    claim_expires_at=now + ttl_s,
                    epoch=epoch,
                )
                shard_map[hid] = updated
                self._hypothesis_snapshots[shard_idx] = dict(shard_map)
                self._hypothesis_shard_epochs[shard_idx] = epoch
            self._bump_metric("hypotheses_claimed")
            return {
                "ok": True,
                "board_id": self.board_id,
                "claimed": True,
                "hypothesis": updated.to_dict(now=now),
                "epoch": epoch,
            }

        return {
            "ok": True,
            "board_id": self.board_id,
            "claimed": False,
            "reason": "none_available",
            "hypothesis": None,
            "epoch": self._epoch,
        }

    def resolve_hypothesis(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Resolve a hypothesis as ``confirmed`` or ``ruled_out`` (auto-recording ruled_out on board)."""
        hypothesis_id = str(payload.get("hypothesis_id") or "").strip()
        agent_id = str(payload.get("agent_id") or "").strip()
        outcome = str(payload.get("outcome") or payload.get("status") or "").strip().lower()
        if not hypothesis_id or not agent_id or outcome not in ("confirmed", "ruled_out"):
            raise ValueError("hypothesis_id, agent_id, and outcome ('confirmed' or 'ruled_out') are required")
        evidence = _bounded(" ".join(str(payload.get("evidence") or payload.get("falsifying_evidence") or "").strip().split()), 240)
        evidence_refs = _clean_refs(payload.get("evidence_refs"))
        shard_idx = _shard_index(hypothesis_id)
        now = float(self._clock())

        with self._hypothesis_shards[shard_idx]:
            shard_map = self._hypothesis_maps[shard_idx]
            existing = shard_map.get(hypothesis_id)
            if existing is None:
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "resolved": False,
                    "reason": "not_found",
                    "hypothesis": None,
                    "epoch": self._epoch,
                }
            epoch = self._next_epoch()
            updated = replace(
                existing,
                status=outcome,
                resolution_evidence=evidence,
                evidence_refs=evidence_refs,
                resolved_by=agent_id,
                epoch=epoch,
            )
            shard_map[hypothesis_id] = updated
            self._hypothesis_snapshots[shard_idx] = dict(shard_map)
            self._hypothesis_shard_epochs[shard_idx] = epoch

        self._bump_metric("hypotheses_resolved")
        ruled_out_res: dict[str, Any] | None = None
        if outcome == "ruled_out":
            ruled_out_res = self.record_ruled_out(
                {
                    "topic": updated.topic,
                    "hypothesis": updated.hypothesis,
                    "falsifying_evidence": evidence,
                    "evidence_refs": list(evidence_refs),
                    "agent_id": agent_id,
                }
            )
        return {
            "ok": True,
            "board_id": self.board_id,
            "resolved": True,
            "hypothesis": updated.to_dict(now=now),
            "ruled_out": ruled_out_res.get("ruled_out") if isinstance(ruled_out_res, dict) else None,
            "epoch": epoch,
        }

    def get_hypotheses(
        self,
        *,
        status: str = "",
        topic: str = "",
        claimed_by: str = "",
    ) -> dict[str, Any]:
        """Lock-free CoW read of the shared hypothesis coverage queue."""
        now = float(self._clock())
        norm_status = str(status or "").strip().lower()
        norm_topic = _norm_token(topic)
        items: list[HypothesisItem] = []
        for snap in self._hypothesis_snapshots:
            for item in snap.values():
                if norm_topic and item.topic != norm_topic:
                    continue
                eff = item.effective_status(now)
                if norm_status and eff != norm_status:
                    continue
                if claimed_by and (eff != "claimed" or item.claimed_by != claimed_by):
                    continue
                items.append(item)
        items.sort(key=lambda h: (h.hypothesis_id, h.epoch))
        return {
            "ok": True,
            "board_id": self.board_id,
            "count": len(items),
            "hypotheses": [h.to_dict(now=now) for h in items],
            "epoch": self._epoch,
        }

    def release_lease(self, payload: dict[str, Any]) -> dict[str, Any]:
        agent_id = str(payload.get("agent_id") or "").strip()
        source_key, _, _ = normalize_source_key(
            str(payload.get("source_key") or ""),
            source_uri=str(payload.get("source_uri") or ""),
            file_path=str(payload.get("file_path") or ""),
            query_key=str(payload.get("query_key") or ""),
        )
        if not agent_id or not source_key:
            raise ValueError("agent_id and one of source_key/source_uri/file_path/query_key are required")

        lease_token = str(payload.get("lease_token") or "").strip()
        force = bool(payload.get("force", False))
        shard_idx = _shard_index(source_key)
        now = float(self._clock())

        with self._lease_shards[shard_idx]:
            shard_map = self._lease_maps[shard_idx]
            existing = shard_map.get(source_key)
            if existing is None or existing.expires_at <= now:
                if existing is not None:
                    del shard_map[source_key]
                    self._publish_lease_shard_locked(shard_idx, now)
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "released": 0,
                    "reason": "not_found",
                    "source_key": source_key,
                    "epoch": self._epoch,
                }
            if not force:
                if existing.agent_id != agent_id:
                    return {
                        "ok": True,
                        "board_id": self.board_id,
                        "released": 0,
                        "reason": "not_owner",
                        "source_key": source_key,
                        "epoch": self._epoch,
                    }
                if lease_token and lease_token != existing.lease_token:
                    return {
                        "ok": True,
                        "board_id": self.board_id,
                        "released": 0,
                        "reason": "token_mismatch",
                        "source_key": source_key,
                        "epoch": self._epoch,
                    }
            del shard_map[source_key]
            epoch = self._next_epoch()
            self._publish_lease_shard_locked(shard_idx, now)

        self._bump_metric("leases_released")
        return {
            "ok": True,
            "board_id": self.board_id,
            "released": 1,
            "source_key": source_key,
            "epoch": epoch,
        }

    def _publish_lease_shard_locked(self, shard_idx: int, now: float) -> None:
        shard_map = self._lease_maps[shard_idx]
        expired = [k for k, v in shard_map.items() if v.expires_at <= now]
        for k in expired:
            del shard_map[k]
        self._lease_snapshots[shard_idx] = dict(shard_map)

    def get_leases(
        self,
        *,
        agent_id: str = "",
        exclude_agent: str = "",
        kind: str = "",
        since_epoch: int = 0,
    ) -> dict[str, Any]:
        """Lock-free CoW read of active source/query leases."""
        now = float(self._clock())
        norm_agent = str(agent_id or "").strip()
        norm_exclude = str(exclude_agent or "").strip()
        norm_kind = _norm_token(kind)

        active: list[SourceLease] = []
        for snap in self._lease_snapshots:
            for lease in snap.values():
                if lease.expires_at <= now:
                    continue
                if since_epoch and lease.epoch <= since_epoch:
                    continue
                if norm_agent and lease.agent_id != norm_agent:
                    continue
                if norm_exclude and lease.agent_id == norm_exclude:
                    continue
                if norm_kind and lease.kind != norm_kind:
                    continue
                active.append(lease)

        active.sort(key=lambda item: (item.epoch, item.source_key))
        return {
            "ok": True,
            "board_id": self.board_id,
            "epoch": self._epoch,
            "count": len(active),
            "leases": [item.to_dict(now=now, include_token=False) for item in active],
        }

    # ------------------------------------------------------------------
    # 3. Ruled-Out Hypotheses (POST /research/ruled_out, GET /research/ruled_out)
    # ------------------------------------------------------------------

    def record_ruled_out(self, payload: dict[str, Any]) -> dict[str, Any]:
        topic = _norm_token(payload.get("topic")) or "general"
        hypothesis = str(payload.get("hypothesis") or "").strip()
        falsifying_evidence = " ".join(str(payload.get("falsifying_evidence") or "").strip().split())
        agent_id = str(payload.get("agent_id") or "").strip()
        if not hypothesis or not agent_id:
            raise ValueError("hypothesis and agent_id are required")

        digest, summary = normalize_hypothesis(hypothesis)
        if not digest:
            raise ValueError("hypothesis must contain non-empty text")

        evidence_refs = _clean_refs(payload.get("evidence_refs"))
        ttl_s = _clamp_float(
            payload.get("ttl_s"),
            default=self._default_ruled_out_ttl_s,
            minimum=1.0,
            maximum=86400.0,
        )
        half_life_s = _clamp_float(
            payload.get("half_life_s"),
            default=self._default_ruled_out_half_life_s,
            minimum=1.0,
            maximum=86400.0,
        )
        half_life_steps = _clamp_float(
            payload.get("half_life_steps"),
            default=self._default_ruled_out_half_life_steps,
            minimum=0.5,
            maximum=1000.0,
        )
        base_weight = _clamp_float(
            payload.get("weight"),
            default=1.0,
            minimum=0.1,
            maximum=self._max_ruled_out_weight,
        )

        key = (topic, digest)
        shard_idx = _shard_index(f"{topic}:{digest}")
        now = float(self._clock())
        step = self._step

        with self._ruled_out_shards[shard_idx]:
            shard_map = self._ruled_out_maps[shard_idx]
            existing = shard_map.get(key)
            epoch = self._next_epoch()
            if existing is not None and existing.effective_weight(now=now, current_step=step) > 0.0:
                merged_reporters = tuple(dict.fromkeys((*existing.reporters, agent_id)))
                merged_refs = tuple(dict.fromkeys((*existing.evidence_refs, *evidence_refs)))
                boosted = min(self._max_ruled_out_weight, existing.base_weight + 0.35)
                merged_ev = existing.falsifying_evidence
                if falsifying_evidence and falsifying_evidence not in merged_ev:
                    merged_ev = _bounded(f"{merged_ev}; {falsifying_evidence}" if merged_ev else falsifying_evidence, 240)
                rec = replace(
                    existing,
                    falsifying_evidence=merged_ev,
                    evidence_refs=merged_refs,
                    reporters=merged_reporters,
                    hit_count=existing.hit_count + 1,
                    base_weight=boosted,
                    recorded_at=now,
                    recorded_step=step,
                    ttl_s=max(existing.ttl_s, ttl_s),
                    epoch=epoch,
                )
                deduplicated = True
            else:
                rec = RuledOutHypothesis(
                    topic=topic,
                    hypothesis=summary,
                    hypothesis_digest=digest,
                    falsifying_evidence=_bounded(falsifying_evidence, 240),
                    evidence_refs=evidence_refs,
                    agent_id=agent_id,
                    reporters=(agent_id,),
                    hit_count=1,
                    base_weight=base_weight,
                    recorded_at=now,
                    recorded_step=step,
                    ttl_s=ttl_s,
                    half_life_s=half_life_s,
                    half_life_steps=half_life_steps,
                    epoch=epoch,
                )
                deduplicated = False

            shard_map[key] = rec
            # Prune expired entries in this shard before publishing CoW snapshot.
            expired = [k for k, v in shard_map.items() if v.effective_weight(now=now, current_step=step) <= 0.0]
            for k in expired:
                del shard_map[k]
            self._ruled_out_snapshots[shard_idx] = dict(shard_map)
            self._ruled_out_shard_epochs[shard_idx] = epoch

        self._bump_metric("ruled_out_deduplicated" if deduplicated else "ruled_out_recorded")
        weight = rec.effective_weight(now=now, current_step=step)
        return {
            "ok": True,
            "board_id": self.board_id,
            "deduplicated": deduplicated,
            "ruled_out": rec.to_dict(now=now, current_step=step, weight=weight),
            "epoch": epoch,
        }

    def get_ruled_out(
        self,
        *,
        topic: str = "",
        query: str = "",
        min_weight: float | None = None,
        since_epoch: int = 0,
    ) -> dict[str, Any]:
        """Lock-free CoW read of active decaying ruled-out hypotheses."""
        now = float(self._clock())
        step = self._step
        norm_topic = _norm_token(topic)
        query_tokens = _content_tokens(query) if query else set()
        threshold = self._min_ruled_out_weight if min_weight is None else max(0.0, float(min_weight))

        matches: list[tuple[float, RuledOutHypothesis]] = []
        for snap in self._ruled_out_snapshots:
            for rec in snap.values():
                if norm_topic and rec.topic != norm_topic:
                    continue
                if since_epoch and rec.epoch <= since_epoch:
                    continue
                weight = rec.effective_weight(now=now, current_step=step)
                if weight <= 0.0 or weight < threshold:
                    continue
                if query_tokens:
                    rec_tokens = _content_tokens(rec.hypothesis) | _content_tokens(rec.falsifying_evidence)
                    if not (query_tokens & rec_tokens):
                        continue
                matches.append((weight, rec))

        matches.sort(key=lambda item: (-item[0], item[1].epoch, item[1].hypothesis_digest))
        return {
            "ok": True,
            "board_id": self.board_id,
            "epoch": self._epoch,
            "current_step": step,
            "count": len(matches),
            "ruled_out": [rec.to_dict(now=now, current_step=step, weight=w) for w, rec in matches],
        }

    # ------------------------------------------------------------------
    # 4. Open Questions (POST /research/question, /question/claim, /question/answer, GET /research/questions)
    # ------------------------------------------------------------------

    def post_question(self, payload: dict[str, Any]) -> dict[str, Any]:
        topic = _norm_token(payload.get("topic")) or "general"
        question = " ".join(str(payload.get("question") or "").strip().split())
        posted_by = str(payload.get("agent_id") or payload.get("posted_by") or "").strip()
        if not question or not posted_by:
            raise ValueError("question and agent_id/posted_by are required")

        context = _bounded(str(payload.get("context") or ""), 240)
        target_sources = _clean_refs(payload.get("target_sources"))
        norm_q = _norm_text(question)
        dedup_key = sha256(f"{topic}\x00{norm_q}".encode("utf-8", errors="replace")).hexdigest()[:24]
        explicit_id = str(payload.get("question_id") or "").strip()
        question_id = explicit_id or f"q:{dedup_key[:16]}"

        shard_idx = _shard_index(question_id)
        now = float(self._clock())

        with self._question_shards[shard_idx]:
            shard_map = self._question_maps[shard_idx]
            existing = shard_map.get(question_id)
            if existing is not None:
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "deduplicated": True,
                    "question": existing.to_dict(now=now),
                    "epoch": self._epoch,
                }
            epoch = self._next_epoch()
            rec = OpenQuestion(
                question_id=question_id,
                topic=topic,
                question=question,
                context=context,
                target_sources=target_sources,
                posted_by=posted_by,
                status="open",
                claimed_by=None,
                claimed_at=None,
                claim_expires_at=None,
                answer=None,
                answer_claim_id=None,
                answered_by=None,
                answered_at=None,
                created_at=now,
                updated_at=now,
                epoch=epoch,
                dedup_key=dedup_key,
            )
            shard_map[question_id] = rec
            self._question_snapshots[shard_idx] = dict(shard_map)
            self._question_shard_epochs[shard_idx] = epoch

        self._bump_metric("questions_posted")
        return {
            "ok": True,
            "board_id": self.board_id,
            "deduplicated": False,
            "question": rec.to_dict(now=now),
            "epoch": epoch,
        }

    def claim_question(self, payload: dict[str, Any]) -> dict[str, Any]:
        question_id = str(payload.get("question_id") or "").strip()
        agent_id = str(payload.get("agent_id") or "").strip()
        if not question_id or not agent_id:
            raise ValueError("question_id and agent_id are required")

        answer = str(payload.get("answer") or "").strip()
        answer_claim_id = str(payload.get("answer_claim_id") or "").strip() or None
        ttl_s = _clamp_float(
            payload.get("ttl_s"),
            default=self._default_question_claim_ttl_s,
            minimum=1.0,
            maximum=3600.0,
        )
        shard_idx = _shard_index(question_id)
        now = float(self._clock())

        with self._question_shards[shard_idx]:
            shard_map = self._question_maps[shard_idx]
            existing = shard_map.get(question_id)
            if existing is None:
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "claimed": False,
                    "answered": False,
                    "reason": "not_found",
                    "question": None,
                    "epoch": self._epoch,
                }
            eff_status = existing.effective_status(now)
            if eff_status == "answered":
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "claimed": False,
                    "answered": False,
                    "reason": "already_answered",
                    "question": existing.to_dict(now=now),
                    "epoch": self._epoch,
                }
            if eff_status == "claimed" and existing.claimed_by != agent_id:
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "claimed": False,
                    "answered": False,
                    "reason": "already_claimed",
                    "question": existing.to_dict(now=now),
                    "epoch": self._epoch,
                }

            epoch = self._next_epoch()
            if answer:
                updated = replace(
                    existing,
                    status="answered",
                    claimed_by=existing.claimed_by or agent_id,
                    claimed_at=existing.claimed_at or now,
                    claim_expires_at=None,
                    answer=_bounded(answer, 400),
                    answer_claim_id=answer_claim_id,
                    answered_by=agent_id,
                    answered_at=now,
                    updated_at=now,
                    epoch=epoch,
                )
                shard_map[question_id] = updated
                self._question_snapshots[shard_idx] = dict(shard_map)
                self._question_shard_epochs[shard_idx] = epoch
                self._bump_metric("questions_answered")
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "claimed": True,
                    "answered": True,
                    "question": updated.to_dict(now=now),
                    "epoch": epoch,
                }

            updated = replace(
                existing,
                status="claimed",
                claimed_by=agent_id,
                claimed_at=now,
                claim_expires_at=now + ttl_s,
                updated_at=now,
                epoch=epoch,
            )
            shard_map[question_id] = updated
            self._question_snapshots[shard_idx] = dict(shard_map)
            self._question_shard_epochs[shard_idx] = epoch

        self._bump_metric("questions_claimed")
        return {
            "ok": True,
            "board_id": self.board_id,
            "claimed": True,
            "answered": False,
            "question": updated.to_dict(now=now),
            "epoch": epoch,
        }

    def answer_question(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not str(payload.get("answer") or "").strip():
            raise ValueError("answer is required")
        return self.claim_question(payload)

    def get_questions(
        self,
        *,
        status: str = "",
        topic: str = "",
        exclude_posted_by: str = "",
        claimed_by: str = "",
        since_epoch: int = 0,
    ) -> dict[str, Any]:
        """Lock-free CoW read of open/claimed/answered handoff questions."""
        now = float(self._clock())
        norm_status = _norm_token(status)
        norm_topic = _norm_token(topic)
        norm_exclude = str(exclude_posted_by or "").strip()
        norm_claimed = str(claimed_by or "").strip()

        items: list[OpenQuestion] = []
        for snap in self._question_snapshots:
            for q in snap.values():
                if norm_topic and q.topic != norm_topic:
                    continue
                if since_epoch and q.epoch <= since_epoch:
                    continue
                eff = q.effective_status(now)
                if norm_status and norm_status != "all" and eff != norm_status:
                    continue
                if norm_exclude and q.posted_by == norm_exclude:
                    continue
                if norm_claimed and (eff == "open" or q.claimed_by != norm_claimed):
                    continue
                items.append(q)

        items.sort(key=lambda item: (item.epoch, item.question_id))
        return {
            "ok": True,
            "board_id": self.board_id,
            "epoch": self._epoch,
            "count": len(items),
            "questions": [q.to_dict(now=now) for q in items],
        }

    # ------------------------------------------------------------------
    # 5. Briefing (GET /research/briefing)
    # ------------------------------------------------------------------

    def _get_cursor(self, agent_id: str) -> int:
        if not agent_id:
            return 0
        shard_idx = _shard_index(agent_id)
        return self._cursor_snapshots[shard_idx].get(agent_id, 0)

    def _set_cursor(self, agent_id: str, epoch: int) -> None:
        if not agent_id:
            return
        shard_idx = _shard_index(agent_id)
        with self._cursor_shards[shard_idx]:
            shard_map = self._cursor_maps[shard_idx]
            if shard_map.get(agent_id, 0) < epoch:
                shard_map[agent_id] = epoch
                self._cursor_snapshots[shard_idx] = dict(shard_map)

    def get_briefing(
        self,
        *,
        agent_id: str,
        since_epoch: int | None = None,
        max_tokens: int = DEFAULT_BRIEFING_MAX_TOKENS,
        topic: str = "",
        peek: bool = False,
    ) -> dict[str, Any]:
        """Return a compact, bounded-token live delta briefing for ``agent_id``."""
        agent = str(agent_id or "").strip()
        if not agent:
            raise ValueError("agent_id is required")

        budget_tokens = int(
            _clamp_float(
                max_tokens,
                default=float(DEFAULT_BRIEFING_MAX_TOKENS),
                minimum=32.0,
                maximum=float(MAX_BRIEFING_MAX_TOKENS),
            )
        )
        char_budget = budget_tokens * 4

        norm_topic = _norm_token(topic)
        cursor_key = f"{agent}::topic:{norm_topic}" if norm_topic else agent
        effective_since = self._get_cursor(cursor_key) if since_epoch is None else max(0, int(since_epoch))
        now = float(self._clock())
        step = self._step

        self._bump_metric("briefing_calls")

        # Observe published shard epochs (writers update shard_epochs AFTER publishing snapshots)
        # so the cursor never advances past an in-flight, unpublished write.
        observed_epoch = effective_since
        has_reopened_question = False
        for idx in range(_NUM_SHARDS):
            ce = self._claim_shard_epochs[idx]
            if ce > observed_epoch:
                observed_epoch = ce
            xe = self._contradiction_shard_epochs[idx]
            if xe > observed_epoch:
                observed_epoch = xe
            le = self._lease_shard_epochs[idx]
            if le > observed_epoch:
                observed_epoch = le
            re_ep = self._ruled_out_shard_epochs[idx]
            if re_ep > observed_epoch:
                observed_epoch = re_ep
            qe = self._question_shard_epochs[idx]
            if qe > observed_epoch:
                observed_epoch = qe
            if qe > 0 and not has_reopened_question:
                for q in self._question_snapshots[idx].values():
                    if (
                        q.status == "claimed"
                        and q.effective_status(now) == "open"
                        and q.posted_by != agent
                        and (not norm_topic or q.topic == norm_topic)
                    ):
                        has_reopened_question = True
                        break

        pending_inbox = self._peek_inbox_lockfree(agent)
        if observed_epoch <= effective_since and not has_reopened_question and not pending_inbox:
            return {
                "ok": True,
                "board_id": self.board_id,
                "agent_id": agent,
                "since_epoch": effective_since,
                "epoch": observed_epoch,
                "has_delta": False,
                "tokens_est": 0,
                "text": "",
                "inbox": [],
                "corrections": [],
                "claims": [],
                "contradictions": [],
                "active_leases": [],
                "ruled_out": [],
                "open_questions": [],
            }

        # Lock-free CoW reads across all 4 tables, skipping unchanged shards in O(1).
        peer_claims: list[ResearchClaim] = []
        contradictions: list[ContradictionRecord] = []
        for idx in range(_NUM_SHARDS):
            if self._claim_shard_epochs[idx] <= effective_since:
                continue
            for (t, _), bucket in self._claim_snapshots[idx].items():
                if norm_topic and t != norm_topic:
                    continue
                for clm in bucket.values():
                    if clm.epoch <= effective_since:
                        continue
                    # Include peer claims, plus own claims only if contradicted.
                    if clm.agent_id == agent and clm.status != "contradicted":
                        continue
                    peer_claims.append(clm)

        for idx in range(_NUM_SHARDS):
            if self._contradiction_shard_epochs[idx] <= effective_since:
                continue
            for (t, _), bucket in self._contradiction_snapshots[idx].items():
                if norm_topic and t != norm_topic:
                    continue
                for ctr in bucket.values():
                    if ctr.epoch <= effective_since:
                        continue
                    contradictions.append(ctr)

        peer_leases: list[SourceLease] = []
        for idx in range(_NUM_SHARDS):
            if self._lease_shard_epochs[idx] <= effective_since:
                continue
            for lease in self._lease_snapshots[idx].values():
                if lease.expires_at <= now or lease.epoch <= effective_since:
                    continue
                if lease.agent_id == agent:
                    continue
                peer_leases.append(lease)

        ruled_out: list[tuple[float, RuledOutHypothesis]] = []
        for idx in range(_NUM_SHARDS):
            if self._ruled_out_shard_epochs[idx] <= effective_since:
                continue
            for rec in self._ruled_out_snapshots[idx].values():
                if norm_topic and rec.topic != norm_topic:
                    continue
                if rec.epoch <= effective_since:
                    continue
                if rec.agent_id == agent and len(rec.reporters) == 1:
                    continue
                weight = rec.effective_weight(now=now, current_step=step)
                if weight >= self._min_ruled_out_weight:
                    ruled_out.append((weight, rec))

        open_questions: list[OpenQuestion] = []
        for idx in range(_NUM_SHARDS):
            if self._question_shard_epochs[idx] <= effective_since and not has_reopened_question:
                continue
            for q in self._question_snapshots[idx].values():
                if norm_topic and q.topic != norm_topic:
                    continue
                eff = q.effective_status(now)
                reopened = q.status == "claimed" and eff == "open"
                if q.epoch <= effective_since and not reopened:
                    continue
                if eff == "open" and q.posted_by != agent:
                    open_questions.append(q)
                elif eff == "answered" and q.posted_by == agent and q.answered_by != agent:
                    open_questions.append(q)

        # Sort ascending by epoch so budget-truncated polls deliver older deltas first
        # and can safely advance the cursor without skipping unseen later updates.
        peer_claims.sort(key=lambda c: (c.epoch, c.claim_id))
        contradictions.sort(key=lambda c: (c.epoch, c.contradiction_id))
        peer_leases.sort(key=lambda item: (item.epoch, item.source_key))
        ruled_out.sort(key=lambda item: (item[1].epoch, -item[0]))
        open_questions.sort(key=lambda q: (q.epoch, q.question_id))

        omitted_epochs: list[int] = []
        if len(contradictions) > 16:
            omitted_epochs.extend(c.epoch for c in contradictions[16:] if c.epoch > effective_since)
            contradictions = contradictions[:16]
        if len(open_questions) > 16:
            omitted_epochs.extend(q.epoch for q in open_questions[16:] if q.epoch > effective_since)
            open_questions = open_questions[:16]
        if len(ruled_out) > 16:
            omitted_epochs.extend(rec.epoch for _, rec in ruled_out[16:] if rec.epoch > effective_since)
            ruled_out = ruled_out[:16]
        if len(peer_claims) > 24:
            omitted_epochs.extend(c.epoch for c in peer_claims[24:] if c.epoch > effective_since)
            peer_claims = peer_claims[:24]
        if len(peer_leases) > 24:
            omitted_epochs.extend(item.epoch for item in peer_leases[24:] if item.epoch > effective_since)
            peer_leases = peer_leases[:24]

        # Format bounded-token briefing text in strict priority order, tracking delivered vs omitted items.
        lines: list[str] = []
        used_chars = 0

        def _try_add(line: str) -> bool:
            nonlocal used_chars
            extra = len(line) + (1 if lines else 0)
            if used_chars + extra > char_budget:
                remaining = char_budget - used_chars - (1 if lines else 0)
                if remaining >= 32:
                    lines.append(_bounded(line, remaining))
                    used_chars = char_budget
                    return True
                return False
            lines.append(line)
            used_chars += extra
            return True

        delivered_inbox: list[AgentInboxItem] = []
        for item in pending_inbox:
            tag = item.kind.upper()
            line = f"[{tag}] {_bounded(item.text, 180)}"
            if _try_add(line):
                delivered_inbox.append(item)
            else:
                break

        delivered_contradictions: list[ContradictionRecord] = []
        for idx_c, ctr in enumerate(contradictions):
            line = (
                f"[CONTRADICTION {ctr.contradiction_id}] ({ctr.topic}/{ctr.subject}) "
                f"{ctr.reason} between {', '.join(ctr.agents)} on {', '.join(ctr.claim_ids)}"
            )
            if _try_add(line):
                delivered_contradictions.append(ctr)
            else:
                omitted_epochs.extend(c.epoch for c in contradictions[idx_c:] if c.epoch > effective_since)
                break

        delivered_questions: list[OpenQuestion] = []
        for idx_q, q in enumerate(open_questions):
            eff = q.effective_status(now)
            if eff == "answered":
                line = f"[ANSWERED {q.question_id}] ({q.topic}) by {q.answered_by}: {_bounded(q.answer or '', 120)}"
            else:
                src = f" sources={','.join(q.target_sources[:2])}" if q.target_sources else ""
                line = f"[OPEN_QUESTION {q.question_id}] ({q.topic}) from {q.posted_by}: {_bounded(q.question, 110)}{src}"
            if _try_add(line):
                delivered_questions.append(q)
            else:
                omitted_epochs.extend(item.epoch for item in open_questions[idx_q:] if item.epoch > effective_since)
                break

        delivered_ruled_out: list[tuple[float, RuledOutHypothesis]] = []
        for idx_r, (w, rec) in enumerate(ruled_out):
            line = (
                f"[RULED_OUT w={w:.2f}] ({rec.topic}) {_bounded(rec.hypothesis, 80)} "
                f"— {_bounded(rec.falsifying_evidence, 80)}"
            )
            if _try_add(line):
                delivered_ruled_out.append((w, rec))
            else:
                omitted_epochs.extend(r.epoch for _, r in ruled_out[idx_r:] if r.epoch > effective_since)
                break

        delivered_claims: list[ResearchClaim] = []
        for idx_clm, clm in enumerate(peer_claims):
            refs = f" refs={','.join(clm.evidence_refs[:2])}" if clm.evidence_refs else ""
            line = (
                f"[CLAIM {clm.claim_id}] ({clm.topic}/{clm.subject}, {clm.status}, {clm.agent_id}): "
                f"{_bounded(clm.statement, 110)}{refs}"
            )
            if _try_add(line):
                delivered_claims.append(clm)
            else:
                omitted_epochs.extend(c.epoch for c in peer_claims[idx_clm:] if c.epoch > effective_since)
                break

        delivered_leases: list[SourceLease] = []
        if peer_leases and used_chars < char_budget:
            lease_bits = [f"{item.agent_id}:{item.source_key}" for item in peer_leases[:6]]
            if _try_add(f"[ACTIVE_LEASES] {'; '.join(lease_bits)}"):
                delivered_leases = peer_leases[:6]

        text = "\n".join(lines)
        has_delta = bool(
            delivered_inbox
            or delivered_contradictions
            or delivered_questions
            or delivered_ruled_out
            or delivered_claims
            or delivered_leases
        )
        tokens_est = max(1, len(text) // 4) if text else 0

        delivered_event_epochs = [
            *(c.epoch for c in delivered_contradictions if c.epoch > effective_since),
            *(q.epoch for q in delivered_questions if q.epoch > effective_since),
            *(rec.epoch for _, rec in delivered_ruled_out if rec.epoch > effective_since),
            *(c.epoch for c in delivered_claims if c.epoch > effective_since),
        ]
        if omitted_epochs:
            floor_before_omitted = min(omitted_epochs) - 1
            if delivered_event_epochs:
                cursor_epoch = max(effective_since, floor_before_omitted, max(delivered_event_epochs))
            else:
                cursor_epoch = max(effective_since, floor_before_omitted)
        else:
            cursor_epoch = observed_epoch

        if not peek:
            self._set_cursor(cursor_key, cursor_epoch)
            if delivered_inbox:
                self._drain_inbox_items(agent, {item.item_id for item in delivered_inbox})
            peer_delivered_ids = tuple(c.claim_id for c in delivered_claims if c.agent_id != agent)
            if peer_delivered_ids:
                self._record_citations_internal(agent, peer_delivered_ids, kind="implicit", now=now)
        if has_delta:
            self._bump_metric("briefing_delta_hits")
        if tokens_est:
            self._bump_metric("notification_tokens_est", tokens_est)

        delivered_corrections = [item.to_dict() for item in delivered_inbox if item.kind == "correction"]
        return {
            "ok": True,
            "board_id": self.board_id,
            "agent_id": agent,
            "since_epoch": effective_since,
            "epoch": cursor_epoch,
            "has_delta": has_delta,
            "tokens_est": tokens_est,
            "text": text,
            "inbox": [item.to_dict() for item in delivered_inbox],
            "corrections": delivered_corrections,
            "claims": [c.to_dict() for c in delivered_claims],
            "contradictions": [c.to_dict() for c in delivered_contradictions],
            "active_leases": [item.to_dict(now=now, include_token=False) for item in delivered_leases],
            "ruled_out": [rec.to_dict(now=now, current_step=step, weight=w) for w, rec in delivered_ruled_out],
            "open_questions": [q.to_dict(now=now) for q in delivered_questions],
        }

    # ------------------------------------------------------------------
    # 7. Joint Decision Convergence (64-way sharded CoW by topic_key)
    # ------------------------------------------------------------------

    def _collect_topic_claims_and_contradictions(
        self,
        topic_key: str,
    ) -> tuple[list[ResearchClaim], list[ContradictionRecord]]:
        norm_topic = _norm_token(topic_key)
        claims: list[ResearchClaim] = []
        contradictions: list[ContradictionRecord] = []
        for snap in self._claim_snapshots:
            for (t_key, _s_key), bucket in snap.items():
                if t_key == norm_topic:
                    claims.extend(bucket.values())
        for snap in self._contradiction_snapshots:
            for (t_key, _s_key), bucket in snap.items():
                if t_key == norm_topic:
                    contradictions.extend(bucket.values())
        claims.sort(key=lambda c: (-c.epoch, c.claim_id))
        contradictions.sort(key=lambda c: (-c.epoch, c.contradiction_id))
        return claims, contradictions

    def _compute_topic_decision_state(
        self,
        topic_key: str,
        *,
        votes_map: dict[str, DecisionVote] | None = None,
        quorum: int | None = None,
        consensus_threshold: float | None = None,
        contradictions: list[ContradictionRecord] | None = None,
    ) -> TopicDecisionState:
        norm_topic = _norm_token(topic_key)
        shard_idx = _shard_index(norm_topic)
        if votes_map is None:
            votes_map = self._decision_snapshots[shard_idx].get(norm_topic, {})
        meta_q, meta_thr = self._decision_meta_snapshots[shard_idx].get(
            norm_topic,
            (DEFAULT_DECISION_QUORUM, DEFAULT_DECISION_CONSENSUS_THRESHOLD),
        )
        eff_quorum = max(1, int(quorum if quorum is not None else meta_q))
        eff_thr = _clamp_float(
            consensus_threshold if consensus_threshold is not None else meta_thr,
            default=DEFAULT_DECISION_CONSENSUS_THRESHOLD,
            minimum=0.5,
            maximum=1.0,
        )
        if contradictions is None:
            _, contradictions = self._collect_topic_claims_and_contradictions(norm_topic)
        unresolved_contradictions = len(contradictions)

        votes = sorted(votes_map.values(), key=lambda v: (v.agent_id, -v.epoch))
        participants = len(votes)
        counts: dict[str, list[DecisionVote]] = {}
        for v in votes:
            counts.setdefault(v.decision_key, []).append(v)

        leading_key = ""
        leading_decision = ""
        leading_agents: tuple[str, ...] = ()
        agreement_ratio = 0.0
        if counts:
            ranked = sorted(
                counts.items(),
                key=lambda kv: (
                    -len(kv[1]),
                    -sum(item.confidence for item in kv[1]),
                    kv[0],
                ),
            )
            leading_key, lead_votes = ranked[0]
            leading_decision = lead_votes[0].decision
            leading_agents = tuple(sorted(item.agent_id for item in lead_votes))
            agreement_ratio = len(lead_votes) / float(participants)

        if (
            participants >= eff_quorum
            and agreement_ratio >= eff_thr
            and unresolved_contradictions == 0
        ):
            status = "converged"
        elif unresolved_contradictions > 0 or (len(counts) > 1 and agreement_ratio < eff_thr):
            status = "contested"
        else:
            status = "open"

        rcu_gen = self.topic_rcu_gen(norm_topic)
        max_epoch = max((v.epoch for v in votes), default=0)
        max_ts = max((v.updated_at for v in votes), default=0.0)
        return TopicDecisionState(
            topic_key=norm_topic,
            status=status,
            quorum=eff_quorum,
            consensus_threshold=eff_thr,
            leading_decision=leading_decision,
            leading_decision_key=leading_key,
            leading_agents=leading_agents,
            agreement_ratio=agreement_ratio,
            participants=participants,
            unresolved_contradictions=unresolved_contradictions,
            votes=tuple(votes),
            rcu_gen=rcu_gen,
            epoch=max_epoch,
            updated_at=max_ts,
        )

    def submit_decision(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Submit or update an agent's position toward joint decision convergence on a topic."""
        agent_id = str(payload.get("agent_id") or "").strip()
        decision = " ".join(str(payload.get("decision") or "").strip().split())
        if not agent_id or not decision:
            raise ValueError("agent_id and decision are required")

        rationale = " ".join(str(payload.get("rationale") or "").strip().split())
        context_text = str(payload.get("context") or "").strip()
        raw_topic = _norm_token(payload.get("topic_key") or payload.get("topic"))
        if raw_topic:
            topic_key = raw_topic
            tokens = extract_context_tokens(f"{context_text} {decision} {rationale}")
        else:
            topic_key, tokens = self._resolve_unlabeled_topic_key(
                decision,
                context=context_text or rationale,
            )
            if not topic_key:
                raise ValueError("topic_key or non-empty context/decision is required")

        decision_key = _norm_decision_key(payload.get("decision_key") or decision)
        if not decision_key:
            raise ValueError("decision must contain alphanumeric content")
        evidence_refs = _clean_refs(payload.get("evidence_refs"))
        claim_ids = _clean_refs(payload.get("claim_ids"))
        confidence = _clamp_float(payload.get("confidence"), default=0.85, minimum=0.0, maximum=1.0)
        quorum = (
            max(1, int(payload["quorum"]))
            if payload.get("quorum") is not None
            else None
        )
        consensus_threshold = (
            _clamp_float(
                payload.get("consensus_threshold"),
                default=DEFAULT_DECISION_CONSENSUS_THRESHOLD,
                minimum=0.5,
                maximum=1.0,
            )
            if payload.get("consensus_threshold") is not None
            else None
        )

        now = float(self._clock())
        shard_idx = _shard_index(topic_key)
        with self._decision_shards[shard_idx]:
            shard_map = self._decision_maps[shard_idx]
            prev_votes = dict(shard_map.get(topic_key, {}))
            prev_state = self._compute_topic_decision_state(topic_key, votes_map=prev_votes)
            epoch = self._next_epoch()
            vote = DecisionVote(
                agent_id=agent_id,
                decision=_bounded(decision, 180),
                decision_key=decision_key,
                rationale=_bounded(rationale, 200),
                evidence_refs=evidence_refs,
                claim_ids=claim_ids,
                confidence=confidence,
                updated_at=now,
                epoch=epoch,
            )
            topic_votes = shard_map.get(topic_key)
            if topic_votes is None:
                topic_votes = {}
                shard_map[topic_key] = topic_votes
            topic_votes[agent_id] = vote

            meta_map = self._decision_meta_maps[shard_idx]
            cur_q, cur_thr = meta_map.get(
                topic_key,
                (DEFAULT_DECISION_QUORUM, DEFAULT_DECISION_CONSENSUS_THRESHOLD),
            )
            new_q = quorum if quorum is not None else cur_q
            new_thr = consensus_threshold if consensus_threshold is not None else cur_thr
            meta_map[topic_key] = (new_q, new_thr)

            self._decision_snapshots[shard_idx] = {k: dict(v) for k, v in shard_map.items()}
            self._decision_meta_snapshots[shard_idx] = dict(meta_map)
            self._decision_shard_epochs[shard_idx] = epoch

        rcu_gen = self._bump_topic_rcu_gen(topic_key, tokens=tokens)
        self.touch_agent_activity(agent_id, now=now)
        if claim_ids:
            self._record_citations_internal(agent_id, claim_ids, kind="explicit", now=now)
        state = self._compute_topic_decision_state(topic_key)
        self._bump_metric("decisions_submitted")
        if prev_state.status != "converged" and state.status == "converged":
            self._bump_metric("decisions_converged")
        return {
            "ok": True,
            "board_id": self.board_id,
            "topic_key": topic_key,
            "rcu_gen": rcu_gen,
            "converged": state.status == "converged",
            "state": state.to_dict(),
            "epoch": epoch,
        }

    def get_decisions(
        self,
        *,
        topic_key: str = "",
        context: str = "",
        status: str = "",
    ) -> dict[str, Any]:
        """Lock-free CoW read of joint decision convergence state across topics."""
        norm_topic = _norm_token(topic_key)
        status_filter = _norm_token(status)
        candidate_topics: list[str]
        if norm_topic:
            candidate_topics = [norm_topic]
        elif str(context or "").strip():
            candidate_topics = self._matching_topics_for_context(context)
        else:
            seen_topics: set[str] = set()
            for snap in self._decision_snapshots:
                seen_topics.update(snap.keys())
            candidate_topics = sorted(seen_topics)

        states: list[TopicDecisionState] = []
        for tk in candidate_topics:
            state = self._compute_topic_decision_state(tk)
            if state.participants == 0 and not norm_topic:
                continue
            if status_filter and state.status != status_filter:
                continue
            states.append(state)

        states.sort(key=lambda s: (-s.epoch, s.topic_key))
        converged_count = sum(1 for s in states if s.status == "converged")
        contested_count = sum(1 for s in states if s.status == "contested")
        open_count = sum(1 for s in states if s.status == "open")
        return {
            "ok": True,
            "board_id": self.board_id,
            "epoch": self._epoch,
            "decisions": [s.to_dict() for s in states],
            "converged_count": converged_count,
            "contested_count": contested_count,
            "open_count": open_count,
        }

    # ------------------------------------------------------------------
    # 8. Compact Structured Witness Cards (<= 250 tokens, once per (topic_key, rcu_gen))
    # ------------------------------------------------------------------

    def _build_witness_card(
        self,
        *,
        topic_key: str,
        rcu_gen: int,
        agent_id: str,
        max_tokens: int,
    ) -> ResearchWitnessCard:
        claims, contradictions = self._collect_topic_claims_and_contradictions(topic_key)
        active_claims = [c for c in claims if c.status not in ("superseded", "refuted")]
        decision_state = self._compute_topic_decision_state(
            topic_key,
            contradictions=contradictions,
        )

        # Hard budget: keep BOTH char/4 and whitespace token counts strictly <= max_tokens (<= 250).
        eff_max_tokens = max(32, min(MAX_WITNESS_CARD_MAX_TOKENS, int(max_tokens)))
        char_budget = eff_max_tokens * 4

        header = f"Shared research notes (rev {rcu_gen}, {decision_state.status}):"
        lines: list[str] = [header]
        used_chars = len(header)

        def _try_append(line: str) -> bool:
            nonlocal used_chars
            if not line:
                return False
            add_len = len(line) + 1
            if used_chars + add_len > char_budget:
                return False
            candidate = "\n".join(lines + [line])
            if len(candidate.split()) > eff_max_tokens:
                return False
            lines.append(line)
            used_chars += add_len
            return True

        for ctr in contradictions[:3]:
            line = (
                f"CONFLICT {ctr.contradiction_id}: {_bounded(ctr.reason, 48)} "
                f"({','.join(ctr.agents[:3])}; claims={','.join(ctr.claim_ids[:2])})"
            )
            if not _try_append(line):
                break

        # Prioritize contradicted claims, then peer claims, then highest confidence/recency.
        prioritized_claims = sorted(
            active_claims,
            key=lambda c: (
                0 if c.status == "contradicted" else 1,
                0 if c.agent_id != agent_id else 1,
                -c.confidence,
                -c.epoch,
                c.claim_id,
            ),
        )
        claims_to_render = prioritized_claims[:6]
        rendered_claim_ids: list[str] = []
        decision_reserve = min(200, char_budget // 4) if decision_state.participants > 0 else 0
        for idx, clm in enumerate(claims_to_render):
            remaining_claims = len(claims_to_render) - idx
            prefix = f"- {clm.agent_id}: "
            refs = f" [{clm.evidence_refs[0]}]" if clm.evidence_refs else ""
            overhead = len(prefix) + len(refs) + 1
            avail = max(0, char_budget - used_chars - decision_reserve)
            if avail <= overhead + 16:
                break
            per_claim_share = avail // max(1, remaining_claims)
            stmt_limit = max(88, min(400, per_claim_share - overhead))
            max_fit = avail - overhead
            if stmt_limit > max_fit:
                stmt_limit = max_fit
            line = f"{prefix}{_bounded(clm.statement, stmt_limit)}{refs}"
            if _try_append(line):
                rendered_claim_ids.append(clm.claim_id)
            else:
                # Fallback if whitespace-word budget was tighter than char budget.
                fallback_limit = min(stmt_limit, 88)
                if fallback_limit < stmt_limit:
                    line = f"{prefix}{_bounded(clm.statement, fallback_limit)}{refs}"
                    if _try_append(line):
                        rendered_claim_ids.append(clm.claim_id)
                        continue
                break

        if decision_state.participants > 0:
            dec_prefix = (
                f"DECISION {decision_state.status} "
                f"({decision_state.participants}/{decision_state.quorum}, "
                f"agree={decision_state.agreement_ratio:.0%}, "
                f"conflicts={decision_state.unresolved_contradictions}): "
            )
            remaining_dec = char_budget - used_chars - len(dec_prefix) - 1
            if remaining_dec >= 12:
                dec_avail = min(180, remaining_dec)
                dec_line = f"{dec_prefix}{_bounded(decision_state.leading_decision, dec_avail)}"
                if not _try_append(dec_line) and dec_avail > 24:
                    dec_line = f"{dec_prefix}{_bounded(decision_state.leading_decision, min(dec_avail, 48))}"
                    _try_append(dec_line)

        text = "\n".join(lines)
        if len(text) > char_budget:
            text = text[:char_budget].rstrip()
        tokens_est = max(1, (len(text) + 3) // 4, len(text.split()))
        if tokens_est > eff_max_tokens:
            # Final defensive word trim if a very short-word card exceeded whitespace token cap.
            words = text.split()[:eff_max_tokens]
            text = " ".join(words)
            if len(text) > char_budget:
                text = text[:char_budget].rstrip()
            tokens_est = max(1, (len(text) + 3) // 4, len(text.split()))

        card_epoch = max(
            [decision_state.epoch]
            + [c.epoch for c in active_claims]
            + [c.epoch for c in contradictions],
            default=self._epoch,
        )
        return ResearchWitnessCard(
            topic_key=topic_key,
            rcu_gen=rcu_gen,
            epoch=card_epoch,
            claim_count=len(active_claims),
            contradiction_count=len(contradictions),
            decision_status=decision_state.status,
            leading_decision=decision_state.leading_decision,
            text=text,
            tokens_est=tokens_est,
            claim_ids=tuple(rendered_claim_ids),
        )

    def get_witness_cards(
        self,
        *,
        agent_id: str,
        topic_key: str = "",
        context: str = "",
        max_tokens: int = DEFAULT_WITNESS_CARD_MAX_TOKENS,
        max_cards: int = 4,
        peek: bool = False,
    ) -> dict[str, Any]:
        """Deliver compact structured witness cards (<= 250 tokens), at most once per (topic_key, rcu_gen)."""
        agent = str(agent_id or "").strip()
        if not agent:
            raise ValueError("agent_id is required")

        eff_max_tokens = max(32, min(MAX_WITNESS_CARD_MAX_TOKENS, int(max_tokens or DEFAULT_WITNESS_CARD_MAX_TOKENS)))
        eff_max_cards = max(1, min(16, int(max_cards or 4)))

        norm_topic = _norm_token(topic_key)
        if norm_topic:
            candidate_topics = [norm_topic]
        elif str(context or "").strip():
            candidate_topics = self._matching_topics_for_context(context)
        else:
            all_topics: list[tuple[int, str]] = []
            for snap in self._topic_gen_snapshots:
                for tk, gen in snap.items():
                    if gen > 0:
                        all_topics.append((gen, tk))
            all_topics.sort(key=lambda item: (-item[0], item[1]))
            candidate_topics = [tk for _, tk in all_topics]

        cards: list[ResearchWitnessCard] = []
        suppressed_duplicates = 0
        for tk in candidate_topics:
            if len(cards) >= eff_max_cards:
                break
            gen = self.topic_rcu_gen(tk)
            if gen <= 0:
                continue
            delivered_gen = self._get_delivered_witness_gen(agent, tk)
            if delivered_gen >= gen:
                suppressed_duplicates += 1
                continue
            card = self._build_witness_card(
                topic_key=tk,
                rcu_gen=gen,
                agent_id=agent,
                max_tokens=eff_max_tokens,
            )
            cards.append(card)
            if not peek:
                self._set_delivered_witness_gen(agent, tk, gen)

        total_tokens_est = sum(c.tokens_est for c in cards)
        if not peek:
            if cards:
                self._bump_metric("witness_cards_delivered", len(cards))
                self._bump_metric("witness_tokens_est", total_tokens_est)
            if suppressed_duplicates:
                self._bump_metric("witness_cards_suppressed_dup", suppressed_duplicates)

        return {
            "ok": True,
            "board_id": self.board_id,
            "agent_id": agent,
            "epoch": self._epoch,
            "cards": [c.to_dict() for c in cards],
            "delivered_count": len(cards),
            "suppressed_duplicates": suppressed_duplicates,
            "total_tokens_est": total_tokens_est,
        }

    # ------------------------------------------------------------------
    # Telemetry & Summary
    # ------------------------------------------------------------------

    def telemetry(self) -> dict[str, Any]:
        """Return a snapshot of ResearchBoard counts and active state sizes."""
        now = float(self._clock())
        step = self._step
        claim_count = sum(len(b) for snap in self._claim_snapshots for b in snap.values())
        contradiction_count = sum(len(b) for snap in self._contradiction_snapshots for b in snap.values())
        active_leases = sum(
            1 for snap in self._lease_snapshots for item in snap.values() if item.expires_at > now
        )
        active_ruled_out = sum(
            1
            for snap in self._ruled_out_snapshots
            for rec in snap.values()
            if rec.effective_weight(now=now, current_step=step) >= self._min_ruled_out_weight
        )
        open_q = claimed_q = answered_q = 0
        for snap in self._question_snapshots:
            for q in snap.values():
                eff = q.effective_status(now)
                if eff == "open":
                    open_q += 1
                elif eff == "claimed":
                    claimed_q += 1
                elif eff == "answered":
                    answered_q += 1

        cached_sources = sum(len(snap) for snap in self._source_fact_snapshots)
        open_h = claimed_h = resolved_h = 0
        for snap in self._hypothesis_snapshots:
            for h in snap.values():
                eff = h.effective_status(now)
                if eff == "open":
                    open_h += 1
                elif eff == "claimed":
                    claimed_h += 1
                else:
                    resolved_h += 1

        active_topics = sum(len(snap) for snap in self._topic_gen_snapshots)
        decision_topics = sum(len(snap) for snap in self._decision_snapshots)
        open_tasks = claimed_tasks = resolved_tasks = 0
        seat_holder = self._active_planner_seat_holder_lockfree(now)
        for snap in self._task_snapshots:
            for t in snap.values():
                holder_act = self._get_agent_activity_lockfree(t.claimed_by) if t.claimed_by else None
                eff = t.effective_status(
                    now,
                    holder_last_activity=holder_act,
                    paused=bool(seat_holder and t.claimed_by == seat_holder),
                )
                if eff == "open":
                    open_tasks += 1
                elif eff == "claimed":
                    claimed_tasks += 1
                elif eff == "resolved":
                    resolved_tasks += 1

        with self._telemetry_lock:
            counters = dict(self._telemetry)
        return {
            "board_id": self.board_id,
            "epoch": self._epoch,
            "current_step": step,
            "claim_count": claim_count,
            "contradiction_count": contradiction_count,
            "active_leases": active_leases,
            "cached_sources": cached_sources,
            "active_ruled_out": active_ruled_out,
            "open_questions": open_q,
            "claimed_questions": claimed_q,
            "answered_questions": answered_q,
            "open_hypotheses": open_h,
            "claimed_hypotheses": claimed_h,
            "resolved_hypotheses": resolved_h,
            "open_tasks": open_tasks,
            "claimed_tasks": claimed_tasks,
            "resolved_tasks": resolved_tasks,
            "planner_seat_holder": seat_holder,
            "active_topics": active_topics,
            "decision_topics": decision_topics,
            **counters,
        }

    # ------------------------------------------------------------------
    # 8. Agent Activity Heartbeat (64-way sharded CoW by agent_id)
    # ------------------------------------------------------------------

    def _reap_agent_expired_tasks(self, agent_id: str, *, now: float) -> None:
        """Reap any overdue claims held by ``agent_id`` before recording new activity."""
        seat_holder = self._active_planner_seat_holder_lockfree(now)
        if seat_holder and seat_holder == agent_id:
            return
        holder_act = self._get_agent_activity_lockfree(agent_id)
        reopened = 0
        for idx in range(_NUM_SHARDS):
            snap = self._task_snapshots[idx]
            candidates = [
                t.task_id
                for t in snap.values()
                if t.status == "claimed"
                and t.claimed_by == agent_id
                and t.effective_status(now, holder_last_activity=holder_act, paused=False) == "open"
            ]
            if not candidates:
                continue
            with self._task_shards[idx]:
                shard_map = self._task_maps[idx]
                changed = False
                last_ep = self._task_shard_epochs[idx]
                for tid in candidates:
                    cur = shard_map.get(tid)
                    if cur is None or cur.status != "claimed" or cur.claimed_by != agent_id:
                        continue
                    if cur.effective_status(now, holder_last_activity=holder_act, paused=False) != "open":
                        continue
                    ep = self._next_epoch()
                    last_ep = ep
                    updated = replace(
                        cur,
                        status="open",
                        claimed_by=None,
                        claimed_at=None,
                        last_activity_at=None,
                        lease_token=None,
                        expired_count=cur.expired_count + 1,
                        updated_at=now,
                        epoch=ep,
                    )
                    shard_map[tid] = updated
                    changed = True
                    reopened += 1
                    self._push_inbox_item(
                        agent_id=agent_id,
                        kind="claim_expired",
                        dedup_key=f"task_exp:{tid}:{updated.expired_count}:{agent_id}",
                        text=(
                            f"Claim on {tid} ('{_bounded(cur.title, 70)}') expired after "
                            f"{int(cur.idle_timeout_s)}s idle and was reopened for peers."
                        ),
                        metadata={"task_id": tid, "expired_count": updated.expired_count},
                        now=now,
                    )
                if changed:
                    self._task_snapshots[idx] = dict(shard_map)
                    self._task_shard_epochs[idx] = last_ep
        if reopened:
            self._bump_metric("tasks_expired_idle", reopened)

    def _refresh_agent_task_activity_after_seat(self, agent_id: str, *, now: float) -> None:
        """Reset idle clocks on ``agent_id``'s held tasks when leaving a planner seat."""
        if not agent_id:
            return
        for idx in range(_NUM_SHARDS):
            snap = self._task_snapshots[idx]
            held_ids = [t.task_id for t in snap.values() if t.status == "claimed" and t.claimed_by == agent_id]
            if not held_ids:
                continue
            with self._task_shards[idx]:
                shard_map = self._task_maps[idx]
                changed = False
                for tid in held_ids:
                    cur = shard_map.get(tid)
                    if cur is not None and cur.status == "claimed" and cur.claimed_by == agent_id:
                        shard_map[tid] = replace(cur, last_activity_at=now, updated_at=now)
                        changed = True
                if changed:
                    self._task_snapshots[idx] = dict(shard_map)

    def touch_agent_activity(self, agent_id: str, *, now: float | None = None) -> float:
        """Record a real tool-call / substantive-work timestamp for ``agent_id``."""
        agent = str(agent_id or "").strip()
        ts = float(self._clock()) if now is None else float(now)
        if not agent:
            return ts
        # Reap any already-overdue claims for this agent BEFORE updating activity so late work cannot revive them.
        self._reap_agent_expired_tasks(agent, now=ts)
        shard_idx = _shard_index(agent)
        with self._activity_shards[shard_idx]:
            shard_map = self._activity_maps[shard_idx]
            prev = shard_map.get(agent)
            if prev is None or ts >= prev:
                shard_map[agent] = ts
                self._activity_snapshots[shard_idx] = dict(shard_map)
        return ts

    def _get_agent_activity_lockfree(self, agent_id: str | None) -> float | None:
        if not agent_id:
            return None
        return self._activity_snapshots[_shard_index(agent_id)].get(agent_id)

    def _all_known_agents_lockfree(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for snap in self._activity_snapshots:
            out.update(snap)
        return out

    # ------------------------------------------------------------------
    # 9. Citation-Tracked Refutations & Targeted Per-Agent Inbox
    # ------------------------------------------------------------------

    def _find_claim_location_lockfree(self, claim_id: str) -> tuple[int, tuple[str, str], ResearchClaim] | None:
        cid = str(claim_id or "").strip()
        if not cid:
            return None
        for idx, snap in enumerate(self._claim_snapshots):
            for bucket_key, bucket in snap.items():
                clm = bucket.get(cid)
                if clm is not None:
                    return idx, bucket_key, clm
        return None

    def _get_citations_for_claim_lockfree(self, claim_id: str) -> dict[str, ClaimCitation]:
        shard_idx = _shard_index(claim_id)
        return dict(self._citation_snapshots[shard_idx].get(claim_id) or {})

    def _record_citations_internal(
        self,
        agent_id: str,
        claim_ids: Iterable[str],
        *,
        kind: str = "explicit",
        citing_claim_id: str | None = None,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Record that ``agent_id`` cited/relied on ``claim_ids``.

        Returns warnings for any cited claims that are already refuted, and pushes
        a targeted correction to ``agent_id`` so it does not build on overturned facts.
        """
        agent = str(agent_id or "").strip()
        if not agent:
            return []
        ts = float(self._clock()) if now is None else float(now)
        norm_kind = "explicit" if str(kind or "").strip().lower() == "explicit" else "implicit"
        unique_ids = tuple(dict.fromkeys(str(c or "").strip() for c in claim_ids if str(c or "").strip()))
        if not unique_ids:
            return []

        already_refuted: list[dict[str, Any]] = []
        recorded_count = 0
        for cid in unique_ids:
            shard_idx = _shard_index(cid)
            with self._citation_shards[shard_idx]:
                shard_map = self._citation_maps[shard_idx]
                claim_cites = shard_map.get(cid)
                if claim_cites is None:
                    claim_cites = {}
                    shard_map[cid] = claim_cites
                prev = claim_cites.get(agent)
                # Preserve "explicit" if already recorded explicitly; otherwise upgrade/refresh.
                eff_kind = "explicit" if (prev is not None and prev.kind == "explicit") else norm_kind
                eff_citing = citing_claim_id or (prev.citing_claim_id if prev is not None else None)
                if prev is None or prev.kind != eff_kind or prev.citing_claim_id != eff_citing:
                    epoch = self._next_epoch()
                    claim_cites[agent] = ClaimCitation(
                        claim_id=cid,
                        agent_id=agent,
                        kind=eff_kind,
                        citing_claim_id=eff_citing,
                        cited_at=ts,
                        epoch=epoch,
                    )
                    self._citation_snapshots[shard_idx] = {k: dict(v) for k, v in shard_map.items()}
                    recorded_count += 1

            loc = self._find_claim_location_lockfree(cid)
            if loc is not None:
                _, _, target_clm = loc
                if target_clm.status == "refuted" and target_clm.refuted_by:
                    refuter_id = target_clm.refuted_by[-1]
                    ref_loc = self._find_claim_location_lockfree(refuter_id)
                    ref_stmt = ref_loc[2].statement if ref_loc is not None else "refuted by peer"
                    ref_agent = ref_loc[2].agent_id if ref_loc is not None else "peer"
                    already_refuted.append({
                        "claim_id": target_clm.claim_id,
                        "refuted_by": list(target_clm.refuted_by),
                        "refuting_agent": ref_agent,
                        "refutation_statement": _bounded(ref_stmt, 140),
                    })
                    if ref_agent != agent:
                        self._push_inbox_item(
                            agent_id=agent,
                            kind="correction",
                            dedup_key=f"refute:{refuter_id}:{target_clm.claim_id}:{agent}",
                            text=(
                                f"{refuter_id} by {ref_agent} refutes {target_clm.claim_id} "
                                f"'{_bounded(target_clm.statement, 60)}' (which you cited): "
                                f"{_bounded(ref_stmt, 110)}"
                            ),
                            metadata={
                                "refuted_claim_id": target_clm.claim_id,
                                "refuting_claim_id": refuter_id,
                                "refuting_agent": ref_agent,
                                "relation": f"cited_{eff_kind}",
                                "topic": target_clm.topic,
                            },
                            now=ts,
                        )
        if recorded_count:
            self._bump_metric("citations_recorded", recorded_count)
        return already_refuted

    def cite_claim(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Explicitly record that ``agent_id`` read, cited, or relied on one or more claims."""
        agent_id = str(payload.get("agent_id") or "").strip()
        if not agent_id:
            raise ValueError("agent_id is required")
        raw_ids = payload.get("claim_ids")
        if raw_ids is None:
            single = str(payload.get("claim_id") or "").strip()
            raw_ids = [single] if single else []
        if isinstance(raw_ids, str):
            claim_ids = tuple(x.strip() for x in raw_ids.split(",") if x.strip())
        elif isinstance(raw_ids, (list, tuple, set)):
            claim_ids = tuple(dict.fromkeys(str(x or "").strip() for x in raw_ids if str(x or "").strip()))
        else:
            claim_ids = ()
        if not claim_ids:
            raise ValueError("claim_id or claim_ids is required")

        kind = str(payload.get("kind") or "explicit").strip().lower()
        citing_claim_id = str(payload.get("citing_claim_id") or "").strip() or None
        now = float(self._clock())
        already_refuted = self._record_citations_internal(
            agent_id,
            claim_ids,
            kind=kind,
            citing_claim_id=citing_claim_id,
            now=now,
        )
        return {
            "ok": True,
            "board_id": self.board_id,
            "agent_id": agent_id,
            "cited_claim_ids": list(claim_ids),
            "kind": "explicit" if kind == "explicit" else "implicit",
            "already_refuted": already_refuted,
            "epoch": self._epoch,
        }

    def get_claim_citations(self, claim_id: str) -> dict[str, Any]:
        """Lock-free CoW read of agents that cited or relied on ``claim_id``."""
        cid = str(claim_id or "").strip()
        if not cid:
            raise ValueError("claim_id is required")
        cites = self._get_citations_for_claim_lockfree(cid)
        ordered = sorted(cites.values(), key=lambda c: (c.cited_at, c.agent_id))
        return {
            "ok": True,
            "board_id": self.board_id,
            "claim_id": cid,
            "count": len(ordered),
            "citations": [c.to_dict() for c in ordered],
        }

    def _push_inbox_item(
        self,
        *,
        agent_id: str,
        kind: str,
        dedup_key: str,
        text: str,
        metadata: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> AgentInboxItem | None:
        agent = str(agent_id or "").strip()
        if not agent:
            return None
        ts = float(self._clock()) if now is None else float(now)
        shard_idx = _shard_index(agent)
        meta_tuple = tuple(sorted((str(k), v) for k, v in (metadata or {}).items()))
        with self._inbox_shards[shard_idx]:
            seen_map = self._inbox_seen_maps[shard_idx]
            seen = seen_map.get(agent)
            if seen is None:
                seen = []
                seen_map[agent] = seen
            if dedup_key and dedup_key in seen:
                return None
            if dedup_key:
                seen.append(dedup_key)
                if len(seen) > _MAX_INBOX_SEEN_KEYS:
                    del seen[: len(seen) - _MAX_INBOX_SEEN_KEYS]
            epoch = self._next_epoch()
            raw_key = f"{agent}\x00{kind}\x00{dedup_key}\x00{epoch}"
            item_id = f"inb:{sha256(raw_key.encode('utf-8', errors='replace')).hexdigest()[:16]}"
            item = AgentInboxItem(
                item_id=item_id,
                agent_id=agent,
                kind=kind,
                dedup_key=dedup_key,
                text=_bounded(text, 280),
                metadata=meta_tuple,
                created_at=ts,
                epoch=epoch,
            )
            inbox_map = self._inbox_maps[shard_idx]
            items = inbox_map.get(agent)
            if items is None:
                items = []
                inbox_map[agent] = items
            items.append(item)
            self._inbox_snapshots[shard_idx] = {k: tuple(v) for k, v in inbox_map.items()}
            self._inbox_shard_epochs[shard_idx] = epoch
        if kind == "correction":
            self._bump_metric("corrections_pushed")
        return item

    def _peek_inbox_lockfree(self, agent_id: str) -> tuple[AgentInboxItem, ...]:
        agent = str(agent_id or "").strip()
        if not agent:
            return ()
        return self._inbox_snapshots[_shard_index(agent)].get(agent, ())

    def _drain_inbox_items(self, agent_id: str, item_ids: set[str] | None = None) -> list[AgentInboxItem]:
        agent = str(agent_id or "").strip()
        if not agent:
            return []
        shard_idx = _shard_index(agent)
        drained: list[AgentInboxItem] = []
        with self._inbox_shards[shard_idx]:
            inbox_map = self._inbox_maps[shard_idx]
            items = inbox_map.get(agent)
            if not items:
                return []
            if item_ids is None:
                drained = list(items)
                inbox_map[agent] = []
            else:
                remaining: list[AgentInboxItem] = []
                for it in items:
                    if it.item_id in item_ids:
                        drained.append(it)
                    else:
                        remaining.append(it)
                inbox_map[agent] = remaining
            self._inbox_snapshots[shard_idx] = {k: tuple(v) for k, v in inbox_map.items()}
        corr_count = sum(1 for it in drained if it.kind == "correction")
        if corr_count:
            self._bump_metric("corrections_delivered", corr_count)
        return drained

    def get_inbox(
        self,
        *,
        agent_id: str,
        drain: bool = True,
        kind: str = "",
    ) -> dict[str, Any]:
        """Fetch (and optionally drain) targeted per-agent inbox alerts."""
        agent = str(agent_id or "").strip()
        if not agent:
            raise ValueError("agent_id is required")
        norm_kind = _norm_token(kind)
        if drain:
            if norm_kind:
                pending = self._peek_inbox_lockfree(agent)
                matching_ids = {it.item_id for it in pending if it.kind == norm_kind}
                items = self._drain_inbox_items(agent, matching_ids) if matching_ids else []
            else:
                items = self._drain_inbox_items(agent, None)
        else:
            pending = self._peek_inbox_lockfree(agent)
            items = [it for it in pending if not norm_kind or it.kind == norm_kind]
        return {
            "ok": True,
            "board_id": self.board_id,
            "agent_id": agent,
            "drained": bool(drain),
            "count": len(items),
            "items": [it.to_dict() for it in items],
            "corrections": [it.to_dict() for it in items if it.kind == "correction"],
            "epoch": self._epoch,
        }

    def _collect_downstream_dependents_lockfree(self, root_claim_id: str) -> list[tuple[str, ResearchClaim]]:
        """BFS over claims whose ``uses_claim_ids`` transitively reference ``root_claim_id``."""
        visited: set[str] = {root_claim_id}
        frontier: list[str] = [root_claim_id]
        dependents: list[tuple[str, ResearchClaim]] = []
        all_claims: list[ResearchClaim] = [
            clm
            for snap in self._claim_snapshots
            for bucket in snap.values()
            for clm in bucket.values()
            if clm.uses_claim_ids
        ]
        while frontier:
            cur_set = set(frontier)
            next_frontier: list[str] = []
            for clm in all_claims:
                if clm.claim_id in visited:
                    continue
                if any(u in cur_set for u in clm.uses_claim_ids):
                    visited.add(clm.claim_id)
                    next_frontier.append(clm.claim_id)
                    dependents.append((clm.claim_id, clm))
            frontier = next_frontier
        return dependents

    def _apply_refutations(
        self,
        *,
        refuting_claim: ResearchClaim,
        target_claim_ids: tuple[str, ...],
        now: float,
    ) -> list[dict[str, Any]]:
        """Mark refuted claims and push targeted corrections only to authors, corroborators, citers, and downstream dependents."""
        results: list[dict[str, Any]] = []
        for target_id in target_claim_ids:
            loc = self._find_claim_location_lockfree(target_id)
            if loc is None:
                results.append({
                    "refuted_claim_id": target_id,
                    "found": False,
                    "notified_agents": [],
                })
                continue

            target_shard_idx, bucket_key, _ = loc
            updated_target: ResearchClaim | None = None
            resolved_contras = 0
            touched: list[ResearchClaim] = []
            with self._claim_shards[target_shard_idx]:
                bucket = self._claim_maps[target_shard_idx].get(bucket_key)
                if bucket is None or target_id not in bucket:
                    results.append({
                        "refuted_claim_id": target_id,
                        "found": False,
                        "notified_agents": [],
                    })
                    continue
                cur = bucket[target_id]
                refuted_by = tuple(dict.fromkeys((*cur.refuted_by, refuting_claim.claim_id)))
                epoch = self._next_epoch()
                updated_target = replace(
                    cur,
                    status="refuted",
                    refuted_by=refuted_by,
                    updated_at=now,
                    epoch=epoch,
                )
                bucket[target_id] = updated_target
                touched.append(updated_target)

                # Resolve any open contradictions involving the now-refuted claim.
                shard_contras = self._contradiction_maps[target_shard_idx]
                contra_bucket = shard_contras.get(bucket_key)
                if contra_bucket:
                    for cid_pre, rec_pre in list(contra_bucket.items()):
                        if target_id in rec_pre.claim_ids:
                            del contra_bucket[cid_pre]
                            resolved_contras += 1
                    if resolved_contras > 0:
                        for cid_other, clm_other in list(bucket.items()):
                            if clm_other.status == "contradicted":
                                remaining = tuple(c for c in clm_other.contradiction_ids if c in contra_bucket)
                                if not remaining:
                                    bucket[cid_other] = replace(
                                        clm_other,
                                        status="verified",
                                        contradiction_ids=(),
                                        updated_at=now,
                                        epoch=epoch,
                                    )
                                    touched.append(bucket[cid_other])
                                elif remaining != clm_other.contradiction_ids:
                                    bucket[cid_other] = replace(
                                        clm_other,
                                        contradiction_ids=remaining,
                                        updated_at=now,
                                        epoch=epoch,
                                    )
                                    touched.append(bucket[cid_other])
                        self._contradiction_snapshots[target_shard_idx] = {
                            k: dict(v) for k, v in shard_contras.items()
                        }
                        self._contradiction_shard_epochs[target_shard_idx] = epoch

                self._claim_snapshots[target_shard_idx] = {
                    k: dict(v) for k, v in self._claim_maps[target_shard_idx].items()
                }
                self._claim_shard_epochs[target_shard_idx] = epoch

            assert updated_target is not None
            for tc in touched:
                self._index_claim_into_source_cache(tc)
            self._bump_topic_rcu_gen(updated_target.topic)
            self._bump_metric("refutations_applied")
            if resolved_contras > 0:
                self._bump_metric("contradictions_resolved", resolved_contras)

            # Build targeted recipient map: recipient_agent -> relation (never broadcast to uninvolved peers).
            recipients: dict[str, str] = {}
            recipients[updated_target.agent_id] = "author"
            for corr_agent in updated_target.corroborating_agents:
                recipients.setdefault(corr_agent, "corroborator")
            for citer_agent, cite_rec in self._get_citations_for_claim_lockfree(target_id).items():
                recipients.setdefault(citer_agent, f"cited_{cite_rec.kind}")
            for dep_cid, dep_clm in self._collect_downstream_dependents_lockfree(target_id):
                recipients.setdefault(dep_clm.agent_id, "downstream_author")
                for dep_citer in self._get_citations_for_claim_lockfree(dep_cid).keys():
                    recipients.setdefault(dep_citer, "downstream_citer")
            recipients.pop(refuting_claim.agent_id, None)

            notified: list[str] = []
            for recip in sorted(recipients.keys()):
                rel = recipients[recip]
                pushed = self._push_inbox_item(
                    agent_id=recip,
                    kind="correction",
                    dedup_key=f"refute:{refuting_claim.claim_id}:{target_id}:{recip}",
                    text=(
                        f"{refuting_claim.claim_id} by {refuting_claim.agent_id} refutes {target_id} "
                        f"'{_bounded(updated_target.statement, 60)}' ({rel}): "
                        f"{_bounded(refuting_claim.statement, 110)}"
                    ),
                    metadata={
                        "refuted_claim_id": target_id,
                        "refuting_claim_id": refuting_claim.claim_id,
                        "refuting_agent": refuting_claim.agent_id,
                        "relation": rel,
                        "topic": updated_target.topic,
                        "evidence_refs": list(refuting_claim.evidence_refs),
                    },
                    now=now,
                )
                if pushed is not None:
                    notified.append(recip)

            results.append({
                "refuted_claim_id": target_id,
                "found": True,
                "status": updated_target.status,
                "notified_agents": notified,
                "relations": {a: recipients[a] for a in notified},
                "contradictions_resolved": resolved_contras,
            })
        return results

    def refute_claim(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Post a refuting claim targeting an existing claim and push targeted corrections to affected agents."""
        agent_id = str(payload.get("agent_id") or "").strip()
        target_id = str(payload.get("target_claim_id") or payload.get("claim_id") or "").strip()
        statement = " ".join(str(payload.get("statement") or payload.get("reason") or "").strip().split())
        if not agent_id or not target_id or not statement:
            raise ValueError("agent_id, target_claim_id, and statement/reason are required")

        loc = self._find_claim_location_lockfree(target_id)
        if loc is None:
            return {
                "ok": False,
                "board_id": self.board_id,
                "error": f"claim not found: {target_id}",
                "target_claim_id": target_id,
            }
        _, _, target_clm = loc
        post_body = {
            "agent_id": agent_id,
            "topic": str(payload.get("topic") or target_clm.topic),
            "subject": str(payload.get("subject") or target_clm.subject),
            "statement": statement,
            "evidence_refs": payload.get("evidence_refs") or [],
            "confidence": payload.get("confidence", 0.9),
            "polarity": str(payload.get("polarity") or "deny"),
            "status": str(payload.get("status") or "verified"),
            "uses_claim_ids": payload.get("uses_claim_ids") or payload.get("uses") or [],
            "refutes_claim_ids": [target_id],
        }
        return self.post_claim(post_body)

    # ------------------------------------------------------------------
    # 10. Self-Claiming Research Tasks with Idle-Claim Expiry (64-way CoW)
    # ------------------------------------------------------------------

    def _active_planner_seat_holder_lockfree(self, now: float) -> str | None:
        seat = self._seat_snapshot
        return seat.seat_holder if seat.is_active(now) else None

    def _agent_held_tasks_lockfree(self, agent_id: str, now: float) -> list[ResearchTaskItem]:
        seat_holder = self._active_planner_seat_holder_lockfree(now)
        holder_act = self._get_agent_activity_lockfree(agent_id)
        paused = bool(seat_holder and seat_holder == agent_id)
        held: list[ResearchTaskItem] = []
        for snap in self._task_snapshots:
            for item in snap.values():
                if item.claimed_by == agent_id and item.effective_status(
                    now,
                    holder_last_activity=holder_act,
                    paused=paused,
                ) == "claimed":
                    held.append(item)
        return held

    def _unmet_task_dependencies_lockfree(self, depends_on: tuple[str, ...]) -> list[str]:
        if not depends_on:
            return []
        unmet: list[str] = []
        for dep_id in depends_on:
            dep = self._task_snapshots[_shard_index(dep_id)].get(dep_id)
            if dep is None or dep.status != "resolved":
                unmet.append(dep_id)
        return unmet

    def post_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a self-claimable research task/subtask item on the shared board."""
        title = " ".join(str(payload.get("title") or payload.get("task") or "").strip().split())
        posted_by = str(payload.get("agent_id") or payload.get("posted_by") or "").strip()
        if not title or not posted_by:
            raise ValueError("title and agent_id/posted_by are required")

        topic = _norm_token(payload.get("topic") or payload.get("topic_key")) or "general"
        description = _bounded(str(payload.get("description") or ""), 320)
        done_criteria = _bounded(str(payload.get("done_criteria") or payload.get("done") or ""), 200)
        raw_tier = str(payload.get("tier") or "mid").strip().lower()
        tier = raw_tier if raw_tier in _VALID_TASK_TIERS else "mid"
        deps_raw = payload.get("depends_on")
        if deps_raw is None:
            deps_raw = payload.get("depends") or ()
        if isinstance(deps_raw, str):
            depends_on = tuple(x.strip() for x in deps_raw.split(",") if x.strip())
        elif isinstance(deps_raw, (list, tuple, set)):
            depends_on = tuple(dict.fromkeys(str(x or "").strip() for x in deps_raw if str(x or "").strip()))
        else:
            depends_on = ()
        idle_timeout_s = _clamp_float(
            payload.get("idle_timeout_s") or payload.get("lease_ttl_s"),
            default=self._default_task_idle_timeout_s,
            minimum=MIN_TASK_IDLE_TIMEOUT_S,
            maximum=MAX_TASK_IDLE_TIMEOUT_S,
        )
        norm_title = _norm_text(title)
        dedup_key = sha256(f"{topic}\x00{norm_title}".encode("utf-8", errors="replace")).hexdigest()[:24]
        explicit_id = str(payload.get("task_id") or "").strip()
        task_id = explicit_id or f"tsk:{dedup_key[:16]}"
        now = float(self._clock())
        shard_idx = _shard_index(task_id)

        with self._task_shards[shard_idx]:
            shard_map = self._task_maps[shard_idx]
            existing = shard_map.get(task_id)
            if existing is not None:
                holder_act = self._get_agent_activity_lockfree(existing.claimed_by) if existing.claimed_by else None
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "deduplicated": True,
                    "task": existing.to_dict(now=now, holder_last_activity=holder_act),
                    "epoch": self._epoch,
                }
            epoch = self._next_epoch()
            rec = ResearchTaskItem(
                task_id=task_id,
                topic=topic,
                title=_bounded(title, 180),
                description=description,
                done_criteria=done_criteria,
                tier=tier,
                depends_on=depends_on,
                posted_by=posted_by,
                status="open",
                claimed_by=None,
                claimed_at=None,
                last_activity_at=None,
                idle_timeout_s=idle_timeout_s,
                lease_token=None,
                claim_history=(),
                expired_count=0,
                resolved_by=None,
                resolved_at=None,
                result_summary=None,
                result_claim_id=None,
                evidence_refs=(),
                created_at=now,
                updated_at=now,
                epoch=epoch,
                dedup_key=dedup_key,
            )
            shard_map[task_id] = rec
            self._task_snapshots[shard_idx] = dict(shard_map)
            self._task_shard_epochs[shard_idx] = epoch

        with self._task_order_lock:
            self._task_seq += 1
            if task_id not in self._task_order:
                self._task_order.append(task_id)
        self.touch_agent_activity(posted_by, now=now)
        self._bump_metric("tasks_posted")
        return {
            "ok": True,
            "board_id": self.board_id,
            "deduplicated": False,
            "task": rec.to_dict(now=now),
            "epoch": epoch,
        }

    def reap_expired_tasks(self, *, now: float | None = None) -> dict[str, Any]:
        """Reopen any claimed tasks whose holder has been idle past ``idle_timeout_s``."""
        ts = float(self._clock()) if now is None else float(now)
        seat_holder = self._active_planner_seat_holder_lockfree(ts)
        reopened: list[dict[str, Any]] = []
        for idx in range(_NUM_SHARDS):
            snap = self._task_snapshots[idx]
            candidates = [
                t.task_id
                for t in snap.values()
                if t.status == "claimed"
                and t.effective_status(
                    ts,
                    holder_last_activity=self._get_agent_activity_lockfree(t.claimed_by),
                    paused=bool(seat_holder and t.claimed_by == seat_holder),
                ) == "open"
            ]
            if not candidates:
                continue
            with self._task_shards[idx]:
                shard_map = self._task_maps[idx]
                changed = False
                last_ep = self._task_shard_epochs[idx]
                for tid in candidates:
                    cur = shard_map.get(tid)
                    if cur is None or cur.status != "claimed":
                        continue
                    holder_act = self._get_agent_activity_lockfree(cur.claimed_by)
                    paused = bool(seat_holder and cur.claimed_by == seat_holder)
                    if cur.effective_status(ts, holder_last_activity=holder_act, paused=paused) != "open":
                        continue
                    prev_holder = cur.claimed_by
                    ep = self._next_epoch()
                    last_ep = ep
                    updated = replace(
                        cur,
                        status="open",
                        claimed_by=None,
                        claimed_at=None,
                        last_activity_at=None,
                        lease_token=None,
                        expired_count=cur.expired_count + 1,
                        updated_at=ts,
                        epoch=ep,
                    )
                    shard_map[tid] = updated
                    changed = True
                    reopened.append({
                        "task_id": tid,
                        "previous_holder": prev_holder,
                        "expired_count": updated.expired_count,
                    })
                    if prev_holder:
                        self._push_inbox_item(
                            agent_id=prev_holder,
                            kind="claim_expired",
                            dedup_key=f"task_exp:{tid}:{updated.expired_count}:{prev_holder}",
                            text=(
                                f"Claim on {tid} ('{_bounded(cur.title, 70)}') expired after "
                                f"{int(cur.idle_timeout_s)}s idle and was reopened for peers."
                            ),
                            metadata={"task_id": tid, "expired_count": updated.expired_count},
                            now=ts,
                        )
                if changed:
                    self._task_snapshots[idx] = dict(shard_map)
                    self._task_shard_epochs[idx] = last_ep
        if reopened:
            self._bump_metric("tasks_expired_idle", len(reopened))
        return {
            "ok": True,
            "board_id": self.board_id,
            "reopened_count": len(reopened),
            "reopened": reopened,
            "epoch": self._epoch,
        }

    def claim_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Self-claim a specific task or the highest-priority open unblocked task."""
        agent_id = str(payload.get("agent_id") or "").strip()
        if not agent_id:
            raise ValueError("agent_id is required")
        requested_id = str(payload.get("task_id") or "").strip()
        topic_filter = _norm_token(payload.get("topic") or payload.get("topic_key"))
        allow_multiple = bool(payload.get("allow_multiple", False))
        override_timeout = payload.get("idle_timeout_s") or payload.get("lease_ttl_s")
        now = float(self._clock())

        # Reap idle-expired claims before checking availability.
        self.reap_expired_tasks(now=now)
        seat_holder = self._active_planner_seat_holder_lockfree(now)
        held = self._agent_held_tasks_lockfree(agent_id, now)
        held_ids = [t.task_id for t in held]
        if (
            not allow_multiple
            and len(held) >= self._max_task_claims_per_agent
            and (not requested_id or requested_id not in held_ids)
        ):
            return {
                "ok": True,
                "board_id": self.board_id,
                "claimed": False,
                "reason": "already_holds_claim",
                "held_task_ids": held_ids,
                "epoch": self._epoch,
            }

        def _try_claim_id(tid: str) -> dict[str, Any]:
            shard_idx = _shard_index(tid)
            with self._task_shards[shard_idx]:
                shard_map = self._task_maps[shard_idx]
                cur = shard_map.get(tid)
                if cur is None:
                    return {"ok": True, "board_id": self.board_id, "claimed": False, "reason": "not_found", "task_id": tid}
                holder_act = self._get_agent_activity_lockfree(cur.claimed_by) if cur.claimed_by else None
                paused = bool(seat_holder and cur.claimed_by == seat_holder)
                eff = cur.effective_status(now, holder_last_activity=holder_act, paused=paused)
                if eff == "resolved":
                    return {
                        "ok": True,
                        "board_id": self.board_id,
                        "claimed": False,
                        "reason": "already_resolved",
                        "task": cur.to_dict(now=now),
                    }
                if eff == "claimed" and cur.claimed_by != agent_id:
                    return {
                        "ok": True,
                        "board_id": self.board_id,
                        "claimed": False,
                        "reason": "already_claimed",
                        "held_by": cur.claimed_by,
                        "task": cur.to_dict(now=now, holder_last_activity=holder_act, paused=paused),
                    }
                unmet = self._unmet_task_dependencies_lockfree(cur.depends_on)
                if unmet:
                    return {
                        "ok": True,
                        "board_id": self.board_id,
                        "claimed": False,
                        "reason": "blocked_by_dependencies",
                        "unmet_dependencies": unmet,
                        "task": cur.to_dict(now=now),
                    }
                new_timeout = (
                    _clamp_float(
                        override_timeout,
                        default=cur.idle_timeout_s,
                        minimum=MIN_TASK_IDLE_TIMEOUT_S,
                        maximum=MAX_TASK_IDLE_TIMEOUT_S,
                    )
                    if override_timeout is not None
                    else cur.idle_timeout_s
                )
                renewed = eff == "claimed" and cur.claimed_by == agent_id
                epoch = self._next_epoch()
                tok = cur.lease_token if renewed and cur.lease_token else f"tl:{secrets.token_hex(8)}"
                history = cur.claim_history if renewed else (*cur.claim_history, (agent_id, now))
                updated = replace(
                    cur,
                    status="claimed",
                    claimed_by=agent_id,
                    claimed_at=cur.claimed_at if renewed else now,
                    last_activity_at=now,
                    idle_timeout_s=new_timeout,
                    lease_token=tok,
                    claim_history=history,
                    updated_at=now,
                    epoch=epoch,
                )
                shard_map[tid] = updated
                self._task_snapshots[shard_idx] = dict(shard_map)
                self._task_shard_epochs[shard_idx] = epoch

            self.touch_agent_activity(agent_id, now=now)
            if not renewed:
                self._bump_metric("tasks_claimed")
            return {
                "ok": True,
                "board_id": self.board_id,
                "claimed": True,
                "renewed": renewed,
                "lease_token": tok,
                "task": updated.to_dict(now=now, holder_last_activity=now, include_token=True),
                "epoch": epoch,
            }

        if requested_id:
            return _try_claim_id(requested_id)

        # Auto-select highest-tier, oldest open unblocked task.
        candidates: list[ResearchTaskItem] = []
        for snap in self._task_snapshots:
            for item in snap.values():
                if topic_filter and item.topic != topic_filter:
                    continue
                holder_act = self._get_agent_activity_lockfree(item.claimed_by) if item.claimed_by else None
                paused = bool(seat_holder and item.claimed_by == seat_holder)
                if item.effective_status(now, holder_last_activity=holder_act, paused=paused) != "open":
                    continue
                if self._unmet_task_dependencies_lockfree(item.depends_on):
                    continue
                candidates.append(item)
        candidates.sort(key=lambda t: (_TASK_TIER_RANK.get(t.tier, 1), t.created_at, t.task_id))
        for cand in candidates:
            res = _try_claim_id(cand.task_id)
            if res.get("claimed"):
                return res
        return {
            "ok": True,
            "board_id": self.board_id,
            "claimed": False,
            "reason": "no_open_tasks",
            "epoch": self._epoch,
        }

    def heartbeat_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Refresh ``last_activity_at`` on an active task claim (and agent activity)."""
        agent_id = str(payload.get("agent_id") or "").strip()
        task_id = str(payload.get("task_id") or "").strip()
        if not agent_id or not task_id:
            raise ValueError("agent_id and task_id are required")
        now = float(self._clock())
        self.reap_expired_tasks(now=now)
        shard_idx = _shard_index(task_id)
        with self._task_shards[shard_idx]:
            shard_map = self._task_maps[shard_idx]
            cur = shard_map.get(task_id)
            if cur is None:
                return {"ok": False, "board_id": self.board_id, "error": f"task not found: {task_id}"}
            if cur.status != "claimed" or cur.claimed_by != agent_id:
                return {
                    "ok": False,
                    "board_id": self.board_id,
                    "error": "task is not actively claimed by this agent",
                    "task": cur.to_dict(now=now),
                }
            epoch = self._next_epoch()
            updated = replace(cur, last_activity_at=now, updated_at=now, epoch=epoch)
            shard_map[task_id] = updated
            self._task_snapshots[shard_idx] = dict(shard_map)
            self._task_shard_epochs[shard_idx] = epoch
        self.touch_agent_activity(agent_id, now=now)
        return {
            "ok": True,
            "board_id": self.board_id,
            "task": updated.to_dict(now=now, holder_last_activity=now),
            "epoch": epoch,
        }

    def drop_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Voluntarily release a claimed task back to ``open`` so peers can claim it."""
        agent_id = str(payload.get("agent_id") or "").strip()
        task_id = str(payload.get("task_id") or "").strip()
        if not agent_id or not task_id:
            raise ValueError("agent_id and task_id are required")
        now = float(self._clock())
        shard_idx = _shard_index(task_id)
        with self._task_shards[shard_idx]:
            shard_map = self._task_maps[shard_idx]
            cur = shard_map.get(task_id)
            if cur is None:
                return {"ok": False, "board_id": self.board_id, "error": f"task not found: {task_id}"}
            if cur.status != "claimed" or (cur.claimed_by != agent_id and not payload.get("force")):
                return {
                    "ok": False,
                    "board_id": self.board_id,
                    "error": "task is not claimed by this agent",
                    "task": cur.to_dict(now=now),
                }
            epoch = self._next_epoch()
            updated = replace(
                cur,
                status="open",
                claimed_by=None,
                claimed_at=None,
                last_activity_at=None,
                lease_token=None,
                updated_at=now,
                epoch=epoch,
            )
            shard_map[task_id] = updated
            self._task_snapshots[shard_idx] = dict(shard_map)
            self._task_shard_epochs[shard_idx] = epoch
        self._bump_metric("tasks_dropped")
        return {
            "ok": True,
            "board_id": self.board_id,
            "dropped": True,
            "task": updated.to_dict(now=now),
            "epoch": epoch,
        }

    def resolve_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Mark a task resolved with result summary/claim ID and notify its author if different."""
        agent_id = str(payload.get("agent_id") or "").strip()
        task_id = str(payload.get("task_id") or "").strip()
        if not agent_id or not task_id:
            raise ValueError("agent_id and task_id are required")
        summary = _bounded(str(payload.get("result_summary") or payload.get("summary") or ""), 280)
        result_claim_id = str(payload.get("result_claim_id") or payload.get("claim_id") or "").strip() or None
        evidence_refs = _clean_refs(payload.get("evidence_refs"))
        supplied_token = str(payload.get("lease_token") or "").strip()
        force = bool(payload.get("force", False))
        now = float(self._clock())
        self.reap_expired_tasks(now=now)
        shard_idx = _shard_index(task_id)
        with self._task_shards[shard_idx]:
            shard_map = self._task_maps[shard_idx]
            cur = shard_map.get(task_id)
            if cur is None:
                return {"ok": False, "board_id": self.board_id, "error": f"task not found: {task_id}"}
            if cur.status == "resolved" and not force:
                return {
                    "ok": False,
                    "board_id": self.board_id,
                    "error": "task is already resolved",
                    "task": cur.to_dict(now=now),
                }
            if cur.status == "claimed" and cur.claimed_by != agent_id and not force:
                return {
                    "ok": False,
                    "board_id": self.board_id,
                    "error": f"task is claimed by {cur.claimed_by}",
                    "task": cur.to_dict(now=now),
                }
            if supplied_token and cur.lease_token and supplied_token != cur.lease_token and not force:
                return {
                    "ok": False,
                    "board_id": self.board_id,
                    "error": "stale lease_token",
                    "task": cur.to_dict(now=now),
                }
            epoch = self._next_epoch()
            updated = replace(
                cur,
                status="resolved",
                claimed_by=None,
                claimed_at=None,
                last_activity_at=None,
                lease_token=None,
                resolved_by=agent_id,
                resolved_at=now,
                result_summary=summary or cur.result_summary,
                result_claim_id=result_claim_id or cur.result_claim_id,
                evidence_refs=evidence_refs or cur.evidence_refs,
                updated_at=now,
                epoch=epoch,
            )
            shard_map[task_id] = updated
            self._task_snapshots[shard_idx] = dict(shard_map)
            self._task_shard_epochs[shard_idx] = epoch
        self.touch_agent_activity(agent_id, now=now)
        self._bump_metric("tasks_resolved")
        if updated.posted_by and updated.posted_by != agent_id:
            self._push_inbox_item(
                agent_id=updated.posted_by,
                kind="task_resolved",
                dedup_key=f"task_res:{task_id}:{updated.posted_by}",
                text=(
                    f"{task_id} ('{_bounded(updated.title, 60)}') resolved by {agent_id}: "
                    f"{_bounded(summary or 'done', 120)}"
                ),
                metadata={"task_id": task_id, "resolved_by": agent_id, "result_claim_id": result_claim_id},
                now=now,
            )
        return {
            "ok": True,
            "board_id": self.board_id,
            "resolved": True,
            "task": updated.to_dict(now=now),
            "epoch": epoch,
        }

    def get_tasks(
        self,
        *,
        topic: str = "",
        status: str = "",
        claimed_by: str = "",
        only_unblocked: bool = False,
        reap: bool = True,
    ) -> dict[str, Any]:
        """Read research tasks (optionally reaping idle-expired claims first)."""
        now = float(self._clock())
        if reap:
            self.reap_expired_tasks(now=now)
        norm_topic = _norm_token(topic)
        norm_status = _norm_token(status)
        norm_claimer = str(claimed_by or "").strip()
        seat_holder = self._active_planner_seat_holder_lockfree(now)

        items: list[dict[str, Any]] = []
        for snap in self._task_snapshots:
            for item in snap.values():
                if norm_topic and item.topic != norm_topic:
                    continue
                holder_act = self._get_agent_activity_lockfree(item.claimed_by) if item.claimed_by else None
                paused = bool(seat_holder and item.claimed_by == seat_holder)
                eff = item.effective_status(now, holder_last_activity=holder_act, paused=paused)
                if norm_status and eff != norm_status:
                    continue
                if norm_claimer and (eff != "claimed" or item.claimed_by != norm_claimer):
                    continue
                unmet = self._unmet_task_dependencies_lockfree(item.depends_on)
                if only_unblocked and unmet:
                    continue
                d = item.to_dict(now=now, holder_last_activity=holder_act, paused=paused)
                d["unmet_dependencies"] = unmet
                items.append(d)
        items.sort(key=lambda d: (_TASK_TIER_RANK.get(str(d["tier"]), 1), float(d["created_at"]), str(d["task_id"])))
        return {
            "ok": True,
            "board_id": self.board_id,
            "epoch": self._epoch,
            "count": len(items),
            "tasks": items,
        }

    # ------------------------------------------------------------------
    # 11. Optional Rotating Planner-Seat Check-In Hook ($0 deterministic)
    # ------------------------------------------------------------------

    def _build_planner_ledger_lockfree(self, now: float) -> dict[str, Any]:
        seat_holder = self._active_planner_seat_holder_lockfree(now)
        open_tasks = claimed_tasks = resolved_tasks = stalled_tasks = 0
        for snap in self._task_snapshots:
            for t in snap.values():
                holder_act = self._get_agent_activity_lockfree(t.claimed_by) if t.claimed_by else None
                paused = bool(seat_holder and t.claimed_by == seat_holder)
                eff = t.effective_status(now, holder_last_activity=holder_act, paused=paused)
                if eff == "open":
                    open_tasks += 1
                elif eff == "claimed":
                    claimed_tasks += 1
                    last_act = t.last_active_timestamp(holder_act)
                    if not paused and last_act is not None and (now - last_act) >= self._planner_seat_stall_s:
                        stalled_tasks += 1
                elif eff == "resolved":
                    resolved_tasks += 1
        refuted_claims = 0
        contradicted_claims = 0
        for snap in self._claim_snapshots:
            for bucket in snap.values():
                for c in bucket.values():
                    if c.status == "refuted":
                        refuted_claims += 1
                    elif c.status == "contradicted":
                        contradicted_claims += 1
        open_questions = sum(
            1
            for snap in self._question_snapshots
            for q in snap.values()
            if q.effective_status(now) == "open"
        )
        return {
            "open_tasks": open_tasks,
            "claimed_tasks": claimed_tasks,
            "stalled_tasks": stalled_tasks,
            "resolved_tasks": resolved_tasks,
            "refuted_claims": refuted_claims,
            "contradicted_claims": contradicted_claims,
            "open_questions": open_questions,
        }

    def _planner_seat_due_reason_lockfree(self, now: float, ledger: dict[str, Any]) -> str:
        seat = self._seat_snapshot
        if seat.is_active(now):
            return ""
        if ledger["stalled_tasks"] > 0:
            return "stalled_claim"
        if ledger["open_tasks"] == 0 and (ledger["claimed_tasks"] > 0 or ledger["resolved_tasks"] > 0):
            return "no_open_tasks"
        anchor = seat.last_completed_at if seat.last_completed_at is not None else self._created_at
        if (now - anchor) >= self._planner_seat_gap_s:
            return "interval"
        return ""

    def get_planner_seat(self) -> dict[str, Any]:
        """Lock-free CoW read of rotating planner-seat state and whether a check-in is due."""
        now = float(self._clock())
        ledger = self._build_planner_ledger_lockfree(now)
        due_reason = self._planner_seat_due_reason_lockfree(now, ledger)
        return {
            "ok": True,
            "board_id": self.board_id,
            "seat": self._seat_snapshot.to_dict(now=now),
            "due": bool(due_reason),
            "due_reason": due_reason,
            "ledger": ledger,
            "epoch": self._epoch,
        }

    def checkin_planner_seat(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Assign the rotating planner seat when due (or forced), avoiding consecutive repeats."""
        body = payload or {}
        now = float(self._clock())
        force = bool(body.get("force", False))
        caller_agent = str(body.get("agent_id") or "").strip()
        if caller_agent:
            self.touch_agent_activity(caller_agent, now=now)
        raw_candidates = body.get("candidate_agents") or ()
        if isinstance(raw_candidates, str):
            explicit_pool = [x.strip() for x in raw_candidates.split(",") if x.strip()]
        elif isinstance(raw_candidates, (list, tuple, set)):
            explicit_pool = [str(x or "").strip() for x in raw_candidates if str(x or "").strip()]
        else:
            explicit_pool = []

        self.reap_expired_tasks(now=now)
        with self._seat_lock:
            cur = self._seat_state
            # Expire timed-out seat first so rotation can proceed immediately (preserve last_completed_at so due stays True).
            if cur.seat_holder is not None and not cur.is_active(now):
                timed_out_holder = cur.seat_holder
                self._refresh_agent_task_activity_after_seat(timed_out_holder, now=now)
                recent = tuple((*cur.recent_holders, timed_out_holder))[-8:]
                cur = replace(
                    cur,
                    seat_holder=None,
                    assigned_at=None,
                    expires_at=None,
                    trigger="",
                    last_holder=timed_out_holder,
                    recent_holders=recent,
                )
                self._seat_state = cur
                self._seat_snapshot = cur
                self._bump_metric("planner_seats_timed_out")

            ledger = self._build_planner_ledger_lockfree(now)
            if cur.is_active(now):
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "assigned": False,
                    "reason": "seat_already_active",
                    "seat": cur.to_dict(now=now),
                    "ledger": ledger,
                    "epoch": self._epoch,
                }

            due_reason = str(body.get("trigger") or "").strip() if force else self._planner_seat_due_reason_lockfree(now, ledger)
            if force and not due_reason:
                due_reason = "manual"
            if not due_reason:
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "assigned": False,
                    "reason": "not_due",
                    "seat": cur.to_dict(now=now),
                    "ledger": ledger,
                    "epoch": self._epoch,
                }

            known = self._all_known_agents_lockfree()
            pool = sorted(set(explicit_pool)) if explicit_pool else sorted(known.keys())
            if not pool:
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "assigned": False,
                    "reason": "no_agents",
                    "seat": cur.to_dict(now=now),
                    "ledger": ledger,
                    "epoch": self._epoch,
                }

            # Avoid consecutive repeat of the previous seat holder when another peer exists.
            eligible = [a for a in pool if a != cur.last_holder] if (len(pool) > 1 and cur.last_holder) else list(pool)
            if not eligible:
                eligible = list(pool)
            recent_three = set(cur.recent_holders[-3:])
            chosen = min(
                eligible,
                key=lambda a: (
                    a in recent_three,
                    bool(self._agent_held_tasks_lockfree(a, now)),
                    known.get(a, 0.0),
                    a,
                ),
            )
            timeout_s = _clamp_float(
                body.get("timeout_s"),
                default=self._planner_seat_timeout_s,
                minimum=1.0,
                maximum=3600.0,
            )
            next_round = cur.round_number + 1
            new_state = replace(
                cur,
                seat_holder=chosen,
                assigned_at=now,
                expires_at=now + timeout_s,
                trigger=due_reason,
                round_number=next_round,
            )
            self._seat_state = new_state
            self._seat_snapshot = new_state
            epoch = self._next_epoch()

        self._bump_metric("planner_seats_assigned")
        self._push_inbox_item(
            agent_id=chosen,
            kind="planner_seat",
            dedup_key=f"seat:{next_round}:{chosen}",
            text=(
                f"Planner seat round {next_round} ({due_reason}): "
                f"open={ledger['open_tasks']} claimed={ledger['claimed_tasks']} "
                f"stalled={ledger['stalled_tasks']} refuted={ledger['refuted_claims']} "
                f"questions={ledger['open_questions']}. Review gaps and post/re-tier tasks."
            ),
            metadata={"round_number": next_round, "trigger": due_reason, "ledger": ledger},
            now=now,
        )
        return {
            "ok": True,
            "board_id": self.board_id,
            "assigned": True,
            "seat_holder": chosen,
            "seat": new_state.to_dict(now=now),
            "ledger": ledger,
            "epoch": epoch,
        }

    def complete_planner_seat(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Release the active rotating planner seat after check-in work finishes."""
        agent_id = str(payload.get("agent_id") or "").strip()
        if not agent_id:
            raise ValueError("agent_id is required")
        summary = _bounded(str(payload.get("summary") or ""), 240)
        force = bool(payload.get("force", False))
        now = float(self._clock())
        with self._seat_lock:
            cur = self._seat_state
            if not cur.is_active(now):
                return {
                    "ok": False,
                    "board_id": self.board_id,
                    "error": "no active planner seat",
                    "seat": cur.to_dict(now=now),
                }
            if cur.seat_holder != agent_id and not force:
                return {
                    "ok": False,
                    "board_id": self.board_id,
                    "error": f"planner seat is held by {cur.seat_holder}",
                    "seat": cur.to_dict(now=now),
                }
            finished_holder = cur.seat_holder or agent_id
            self._refresh_agent_task_activity_after_seat(finished_holder, now=now)
            recent = tuple((*cur.recent_holders, finished_holder))[-8:]
            new_state = replace(
                cur,
                seat_holder=None,
                assigned_at=None,
                expires_at=None,
                trigger="",
                last_holder=finished_holder,
                last_completed_at=now,
                recent_holders=recent,
                last_summary=summary,
            )
            self._seat_state = new_state
            self._seat_snapshot = new_state
            epoch = self._next_epoch()
        self.touch_agent_activity(agent_id, now=now)
        self._bump_metric("planner_seats_completed")
        return {
            "ok": True,
            "board_id": self.board_id,
            "completed": True,
            "seat": new_state.to_dict(now=now),
            "epoch": epoch,
        }


# ---------------------------------------------------------------------------
# Lease-Gated Read-Through Source Proxy (Mode 2 Tool Boundary)
# ---------------------------------------------------------------------------

_GENERIC_DECL_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var|function|class|interface|type|def)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
)


def extract_line_anchored_facts(
    rel_path: str,
    text: str,
    *,
    max_facts: int = 64,
) -> list[dict[str, Any]]:
    """Extract general, repo-agnostic line-anchored facts from a source file."""
    facts: list[dict[str, Any]] = []
    if not text:
        return facts
    lines = text.splitlines()
    norm = _normalize_file_path(rel_path)

    if norm.endswith(".py"):
        try:
            tree = ast.parse(text)
            seen_lines: set[int] = set()
            fn_scopes: list[tuple[str, ast.AST]] = []

            def _add_fact(lineno: int, symbol: str, raw: str) -> None:
                if len(facts) >= max_facts or lineno in seen_lines:
                    return
                cleaned = raw.strip()
                if not cleaned or cleaned.startswith("#"):
                    return
                seen_lines.add(lineno)
                facts.append(
                    {
                        "line": lineno,
                        "symbol": symbol,
                        "summary": _bounded(cleaned, 200),
                    }
                )

            for node in tree.body:
                lineno = int(getattr(node, "lineno", 1) or 1)
                raw_line = lines[lineno - 1] if 1 <= lineno <= len(lines) else ""
                if isinstance(node, ast.Assign):
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name):
                            _add_fact(lineno, tgt.id, raw_line)
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    _add_fact(lineno, node.target.id, raw_line)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _add_fact(lineno, node.name, raw_line)
                    fn_scopes.append((node.name, node))
                elif isinstance(node, ast.ClassDef):
                    _add_fact(lineno, node.name, raw_line)
                    for sub in node.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            sl = int(getattr(sub, "lineno", lineno) or lineno)
                            sraw = lines[sl - 1] if 1 <= sl <= len(lines) else ""
                            qname = f"{node.name}.{sub.name}"
                            _add_fact(sl, qname, sraw)
                            fn_scopes.append((qname, sub))
                        elif isinstance(sub, ast.Assign):
                            sl = int(getattr(sub, "lineno", lineno) or lineno)
                            sraw = lines[sl - 1] if 1 <= sl <= len(lines) else ""
                            for tgt in sub.targets:
                                if isinstance(tgt, ast.Name):
                                    _add_fact(sl, f"{node.name}.{tgt.id}", sraw)
                        elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
                            sl = int(getattr(sub, "lineno", lineno) or lineno)
                            sraw = lines[sl - 1] if 1 <= sl <= len(lines) else ""
                            _add_fact(sl, f"{node.name}.{sub.target.id}", sraw)
                if len(facts) >= max_facts:
                    break

            # Fill remaining fact budget with concise line-anchored body statements inside functions/methods
            # so cache-hit peers get exact line numbers for returns, raises, locks, and dispatch steps.
            for qname, fn_node in fn_scopes:
                if len(facts) >= max_facts:
                    break
                start_l = int(getattr(fn_node, "lineno", 1) or 1)
                end_l = int(getattr(fn_node, "end_lineno", start_l) or start_l)
                body = getattr(fn_node, "body", [])
                doc_end = 0
                if (
                    body
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)
                ):
                    doc_end = int(getattr(body[0], "end_lineno", 0) or 0)
                for lno in range(start_l + 1, min(end_l, len(lines)) + 1):
                    if len(facts) >= max_facts:
                        break
                    if lno <= doc_end:
                        continue
                    _add_fact(lno, qname, lines[lno - 1])

            # Fill any remaining budget with remaining non-empty lines so cached views are lossless
            # for small/medium files and peers never need to re-open the file on disk.
            for lno, raw_ln in enumerate(lines, start=1):
                if len(facts) >= max_facts:
                    break
                if raw_ln.strip():
                    _add_fact(lno, "", raw_ln)

            if facts:
                facts.sort(key=lambda f: int(f["line"]))
                return facts[:max_facts]
        except SyntaxError:
            pass

    for idx, line in enumerate(lines, start=1):
        m = _GENERIC_DECL_RE.match(line)
        if m:
            facts.append(
                {
                    "line": idx,
                    "symbol": m.group(1),
                    "summary": _bounded(line.strip(), 200),
                }
            )
            if len(facts) >= max_facts:
                break
    return facts


class ResearchSourceReadProxy:
    """Lease-gated read-through ``read_source`` tool proxy for Mode 2 research workers.

    Intercepts every corpus file read before ``open()``:
    1. Calls ``acquire_lease`` (in-process or over HTTP).
    2. On ``cache_hit``: returns shared line-anchored ``source_facts`` + ``claims``
       without touching the filesystem (zero duplicate disk reads).
    3. On ``in_flight`` contention: returns the auto-opened ``handoff_question_id``
       without touching the filesystem so the caller moves to unleased sources first.
    4. On ``acquired=True``: reads the file once, auto-extracts line-anchored facts,
       and publishes them to the shared source fact cache.
    """

    def __init__(
        self,
        corpus_root: Path | str,
        *,
        board: ResearchBoard | None = None,
        base_url: str = "",
        token: str = "",
        board_id: str = "default",
        timeout_s: float = 10.0,
    ) -> None:
        if board is None and not base_url:
            raise ValueError("Either board or base_url must be provided")
        self.corpus_root = Path(corpus_root).resolve()
        self.board = board
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.board_id = board_id
        self.timeout_s = timeout_s
        self._stats_lock = threading.Lock()
        self.disk_reads: list[str] = []
        self.cache_hits: int = 0
        self.handoffs_opened: int = 0

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if self.board is not None:
            if path == "/research/lease/acquire":
                return self.board.acquire_lease(body)
            if path == "/research/source/publish":
                return self.board.publish_source_facts(body)
            if path == "/research/lease/release":
                return self.board.release_lease(body)
            raise ValueError(f"Unsupported local route: {path}")
        payload = {**body, "board_id": self.board_id}
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def read_source(
        self,
        agent_id: str,
        rel_path: str,
        *,
        need: str = "",
        topic: str = "handoff",
        ttl_s: float = DEFAULT_SOURCE_LEASE_TTL_S,
        auto_extract: bool = True,
        release_after_extract: bool = True,
        allow_self_cache_hit: bool = True,
    ) -> dict[str, Any]:
        norm_rel = _normalize_file_path(rel_path)
        if not norm_rel:
            raise ValueError("rel_path is required")
        target = (self.corpus_root / norm_rel).resolve()
        try:
            target.relative_to(self.corpus_root)
        except ValueError as exc:
            raise ValueError(f"Path escapes corpus_root: {rel_path}") from exc

        acq = self._post(
            "/research/lease/acquire",
            {
                "agent_id": agent_id,
                "file_path": norm_rel,
                "ttl_s": ttl_s,
                "need": need,
                "topic": topic,
                "auto_handoff": True,
                "allow_self_cache_hit": allow_self_cache_hit,
            },
        )
        if acq.get("cache_hit"):
            with self._stats_lock:
                self.cache_hits += 1
            return {
                "ok": True,
                "source": "cache",
                "cache_hit": True,
                "in_flight": False,
                "disk_read": False,
                "path": norm_rel,
                "source_key": acq.get("source_key"),
                "held_by": acq.get("held_by"),
                "source_facts": acq.get("source_facts") or [],
                "claims": acq.get("claims") or [],
            }

        if not acq.get("acquired"):
            with self._stats_lock:
                self.handoffs_opened += 1
            return {
                "ok": True,
                "source": "handoff",
                "cache_hit": False,
                "in_flight": True,
                "disk_read": False,
                "path": norm_rel,
                "source_key": acq.get("source_key"),
                "held_by": acq.get("held_by"),
                "handoff_question_id": acq.get("handoff_question_id"),
            }

        if not target.is_file():
            return {"ok": False, "error": f"File not found: {norm_rel}", "disk_read": False}

        text = target.read_text(encoding="utf-8", errors="replace")
        with self._stats_lock:
            self.disk_reads.append(norm_rel)

        lease_obj = acq.get("lease") if isinstance(acq.get("lease"), dict) else {}
        lease_token = str(lease_obj.get("lease_token") or "")
        line_facts: list[dict[str, Any]] = []
        if auto_extract:
            line_facts = extract_line_anchored_facts(norm_rel, text)
            self._post(
                "/research/source/publish",
                {
                    "agent_id": agent_id,
                    "file_path": norm_rel,
                    "line_facts": line_facts,
                    "release_lease": release_after_extract,
                    "lease_token": lease_token,
                },
            )
        return {
            "ok": True,
            "source": "disk",
            "cache_hit": False,
            "in_flight": False,
            "disk_read": True,
            "path": norm_rel,
            "source_key": acq.get("source_key"),
            "content": text,
            "line_facts": line_facts,
            "lease_token": lease_token,
        }

    def duplicate_read_rate(self) -> float:
        with self._stats_lock:
            total = len(self.disk_reads)
            unique = len(set(self.disk_reads))
        if total == 0:
            return 0.0
        return round((total - unique) / total, 4)


def read_source_with_board(
    corpus_root: Path | str,
    board: ResearchBoard,
    agent_id: str,
    rel_path: str,
    *,
    need: str = "",
    topic: str = "handoff",
    auto_extract: bool = True,
    release_after_extract: bool = True,
) -> dict[str, Any]:
    """Convenience single-call wrapper around :class:`ResearchSourceReadProxy`."""
    proxy = ResearchSourceReadProxy(corpus_root, board=board)
    return proxy.read_source(
        agent_id,
        rel_path,
        need=need,
        topic=topic,
        auto_extract=auto_extract,
        release_after_extract=release_after_extract,
    )


def research_proxy_cli(argv: list[str] | None = None) -> int:
    """Sandbox-friendly CLI shim wrapping ResearchSourceReadProxy + /research/* routes.

    Reads defaults from SWARM_BOARD_URL, SWARM_BOARD_TOKEN, SWARM_BOARD_ID, SWARM_AGENT_ID
    so live Claude Code workers inside `bwrap` can invoke singleflight cached reads,
    contention handoffs, and shared hypothesis queue operations with concise shell calls.
    """
    import argparse
    import os
    import urllib.parse

    parser = argparse.ArgumentParser(prog="research_mode", description="Mode 2 ResearchBoard CLI shim")
    parser.add_argument("--url", default=os.environ.get("SWARM_BOARD_URL", ""), help="ResearchBoard base URL")
    parser.add_argument("--token", default=os.environ.get("SWARM_BOARD_TOKEN", ""), help="Bearer hook token")
    parser.add_argument("--board-id", default=os.environ.get("SWARM_BOARD_ID", "default"), help="Board ID")
    parser.add_argument("--agent-id", default=os.environ.get("SWARM_AGENT_ID", "worker"), help="Agent ID")
    parser.add_argument("--root", default=".", help="Corpus root directory (default: cwd)")

    sub = parser.add_subparsers(dest="cmd", required=True)

    p_read = sub.add_parser("read", help="Lease-gated singleflight read-through source read")
    p_read.add_argument("file_path", help="Relative corpus file path")
    p_read.add_argument("--need", default="", help="Short description of needed fact (used for auto-handoff)")
    p_read.add_argument("--topic", default="handoff", help="Topic slug for auto-handoff")

    p_brief = sub.add_parser("briefing", help="Fetch live delta briefing")
    p_brief.add_argument("--max-tokens", type=int, default=320)

    p_claim_h = sub.add_parser("claim-hyp", help="Claim next open hypothesis from shared queue")
    p_claim_h.add_argument("--topic", default="")

    p_res_h = sub.add_parser("resolve-hyp", help="Resolve a claimed hypothesis (deny/ruled_out -> auto ruled_out)")
    p_res_h.add_argument("hypothesis_id")
    p_res_h.add_argument("--outcome", choices=["confirmed", "ruled_out"], default="")
    p_res_h.add_argument("--polarity", choices=["affirm", "deny"], default="")
    p_res_h.add_argument("--evidence", required=True)
    p_res_h.add_argument("--refs", default="", help="Comma-separated file:line citations")

    sub.add_parser("hypotheses", help="List shared hypotheses")

    p_post_q = sub.add_parser("post-q", help="Post an open cross-module question")
    p_post_q.add_argument("--topic", default="handoff")
    p_post_q.add_argument("--question", required=True)
    p_post_q.add_argument("--context", default="")
    p_post_q.add_argument("--sources", default="", help="Comma-separated target files")

    p_ans_q = sub.add_parser("answer-q", help="Claim (if needed) and answer an open question")
    p_ans_q.add_argument("question_id")
    p_ans_q.add_argument("--answer", required=True)

    p_claim = sub.add_parser("post-claim", help="Post a structured claim to the shared board")
    p_claim.add_argument("--topic", default="audit")
    p_claim.add_argument("--subject", default="general")
    p_claim.add_argument("--statement", required=True)
    p_claim.add_argument("--refs", default="", help="Comma-separated file:line citations")
    p_claim.add_argument("--polarity", default="affirm")

    p_sync = sub.add_parser(
        "sync",
        help="Single-call atomic coordination sync (claim/resolve hypothesis, post/answer question, fetch delta briefing)",
    )
    p_sync.add_argument("--claim-hyp", nargs="?", const="auto", default="", help="Claim next (or named) open hypothesis before resolving")
    p_sync.add_argument("--hyp-id", default="", help="Existing hypothesis_id to resolve")
    p_sync.add_argument("--hyp-topic", default="", help="Optional topic filter for --claim-hyp")
    p_sync.add_argument("--outcome", choices=["confirmed", "ruled_out"], default="")
    p_sync.add_argument("--polarity", choices=["affirm", "deny"], default="")
    p_sync.add_argument("--evidence", default="", help="Evidence string when resolving a hypothesis")
    p_sync.add_argument("--refs", action="extend", nargs="+", default=[], help="Evidence citations (file:line, comma/space-separated or repeated)")
    p_sync.add_argument("--post-q", default="", help="Post a cross-module open question")
    p_sync.add_argument("--q-topic", default="handoff")
    p_sync.add_argument("--q-sources", default="", help="Comma-separated target files for --post-q")
    p_sync.add_argument("--answer-q-id", default="", help="Question ID to claim+answer (or 'auto' for first open peer question)")
    p_sync.add_argument("--answer", default="", help="Answer text for --answer-q-id")
    p_sync.add_argument("--post-claim", default="", help="Optional structured claim statement to post")
    p_sync.add_argument("--claim-topic", default="audit")
    p_sync.add_argument("--claim-subject", default="general")
    p_sync.add_argument("--briefing-tokens", type=int, default=120)

    args = parser.parse_args(argv)
    base_url = str(args.url or "").rstrip("/")
    token = str(args.token or "")
    board_id = str(args.board_id or "default")
    agent_id = str(args.agent_id or "worker")

    if not base_url:
        print(json.dumps({"ok": False, "error": "SWARM_BOARD_URL / --url is required"}))
        return 2

    def _http(method: str, path: str, *, body: dict[str, Any] | None = None, params: dict[str, str] | None = None) -> dict[str, Any]:
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = f"{base_url}{path}"
        data: bytes | None = None
        if method == "GET":
            q = {"board_id": board_id, **(params or {})}
            url = f"{url}?{urllib.parse.urlencode(q)}"
        else:
            headers["Content-Type"] = "application/json"
            data = json.dumps({"board_id": board_id, **(body or {})}).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _compact_piggyback_briefing(max_tokens: int = 120) -> str:
        """Fetch a compact (<=120-token) live delta briefing to piggyback onto read/sync responses."""
        parts: list[str] = []
        try:
            brief = _http(
                "GET",
                "/research/briefing",
                params={"agent_id": agent_id, "max_tokens": str(max_tokens)},
            )
        except Exception:
            brief = {}
        try:
            hyps_res = _http("GET", "/research/hypotheses")
        except Exception:
            hyps_res = {}

        open_qs = [
            q for q in (brief.get("open_questions") or [])
            if isinstance(q, dict) and q.get("posted_by") != agent_id and q.get("status") == "open"
        ]
        for q in open_qs[:3]:
            qid = str(q.get("question_id") or "")
            qtxt = str(q.get("question") or "")[:90]
            if qid and qtxt:
                parts.append(f"  OPEN_Q[{qid}]: {qtxt}")

        for ro in (brief.get("ruled_out") or [])[:3]:
            if isinstance(ro, dict):
                htxt = str(ro.get("hypothesis") or "")[:80]
                if htxt:
                    parts.append(f"  RULED_OUT: {htxt}")

        for cx in (brief.get("contradictions") or [])[:2]:
            if isinstance(cx, dict):
                ctxt = str(cx.get("summary") or cx.get("reason") or "")[:80]
                if ctxt:
                    parts.append(f"  CONTRADICTION: {ctxt}")

        open_hyps = [
            h for h in (hyps_res.get("hypotheses") or [])
            if isinstance(h, dict) and h.get("status") == "open"
        ]
        for h in open_hyps[:2]:
            hid = str(h.get("hypothesis_id") or "")
            htxt = str(h.get("hypothesis") or "")[:80]
            if hid and htxt:
                parts.append(f"  OPEN_HYP[{hid}]: {htxt}")

        if not parts:
            return ""
        text = "[DELTA_BRIEFING]\n" + "\n".join(parts)
        max_chars = max(120, int(max_tokens) * 4)
        return text[:max_chars]

    def _format_cache_hit(hit_res: dict[str, Any]) -> str:
        lines_out = [
            f"[CACHE_HIT] {hit_res['path']} (extracted by {hit_res.get('held_by', 'peer')}; 0 disk reads):"
        ]
        for f in hit_res.get("source_facts") or []:
            if isinstance(f, dict):
                lines_out.append(f"  {hit_res['path']}:{f.get('line')}: {f.get('summary')}")
        for c in (hit_res.get("claims") or [])[:8]:
            if isinstance(c, dict) and c.get("statement"):
                lines_out.append(f"  [PEER_CLAIM] {c.get('statement')}")
        delta = _compact_piggyback_briefing(120)
        if delta:
            lines_out.append(delta)
        return "\n".join(lines_out)

    if args.cmd == "read":
        req_path = str(args.file_path or "").strip()
        if req_path.startswith("file:"):
            req_path = req_path[len("file:"):]
        if req_path and "." not in Path(req_path).name:
            cand_py = f"{req_path}.py"
            if (Path(args.root) / cand_py).is_file():
                req_path = cand_py
        proxy = ResearchSourceReadProxy(
            Path(args.root),
            base_url=base_url,
            token=token,
            board_id=board_id,
        )
        res = proxy.read_source(
            agent_id,
            req_path,
            need=args.need,
            topic=args.topic,
            auto_extract=True,
            release_after_extract=True,
        )
        if not res.get("ok"):
            print(json.dumps(res))
            return 1
        if res.get("cache_hit"):
            print(_format_cache_hit(res))
            return 0
        if res.get("in_flight"):
            # Bounded stepped poll (total <= 2.0s) converts concurrent N=8 read races into immediate [CACHE_HIT]s.
            for wait_s in (0.05, 0.10, 0.15, 0.25, 0.35, 0.50, 0.60):
                time.sleep(wait_s)
                retry_res = proxy.read_source(
                    agent_id,
                    req_path,
                    need=args.need,
                    topic=args.topic,
                    auto_extract=True,
                    release_after_extract=True,
                )
                if retry_res.get("cache_hit"):
                    print(_format_cache_hit(retry_res))
                    return 0
                if retry_res.get("ok") and not retry_res.get("in_flight"):
                    res = retry_res
                    break
            else:
                msg = (
                    f"[IN_FLIGHT_HANDOFF] {res['path']} is currently leased by {res.get('held_by', 'peer')}; "
                    f"auto-opened handoff question {res.get('handoff_question_id')}. "
                    "Do NOT open this file directly; check briefing or retry this read command."
                )
                delta = _compact_piggyback_briefing(120)
                print(f"{msg}\n{delta}" if delta else msg)
                return 0
        content = str(res.get("content") or "")
        numbered = [f"{i}: {ln}" for i, ln in enumerate(content.splitlines(), start=1)]
        out_txt = (
            f"[DISK_READ] {res['path']} (published {len(res.get('line_facts') or [])} cached facts)\n"
            + "\n".join(numbered)
        )
        delta = _compact_piggyback_briefing(120)
        print(f"{out_txt}\n{delta}" if delta else out_txt)
        return 0

    if args.cmd == "briefing":
        res = _http("GET", "/research/briefing", params={"agent_id": agent_id, "max_tokens": str(args.max_tokens)})
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "claim-hyp":
        body: dict[str, Any] = {"agent_id": agent_id}
        if args.topic:
            body["topic"] = args.topic
        res = _http("POST", "/research/hypothesis/claim", body=body)
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "resolve-hyp":
        refs = [r.strip() for r in str(args.refs or "").split(",") if r.strip()]
        outcome = str(args.outcome or "").strip().lower()
        if not outcome:
            pol = str(args.polarity or "").strip().lower()
            outcome = "confirmed" if pol == "affirm" else "ruled_out"
        res = _http(
            "POST",
            "/research/hypothesis/resolve",
            body={
                "agent_id": agent_id,
                "hypothesis_id": args.hypothesis_id,
                "outcome": outcome,
                "evidence": args.evidence,
                "evidence_refs": refs,
            },
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "hypotheses":
        res = _http("GET", "/research/hypotheses")
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "post-q":
        srcs = [s.strip() for s in str(args.sources or "").split(",") if s.strip()]
        res = _http(
            "POST",
            "/research/question",
            body={
                "agent_id": agent_id,
                "topic": args.topic,
                "question": args.question,
                "context": args.context,
                "target_sources": srcs,
            },
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "answer-q":
        try:
            _http("POST", "/research/question/claim", body={"agent_id": agent_id, "question_id": args.question_id})
        except Exception:
            pass
        res = _http(
            "POST",
            "/research/question/answer",
            body={
                "agent_id": agent_id,
                "question_id": args.question_id,
                "answer": args.answer,
            },
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "post-claim":
        refs = [r.strip() for r in str(args.refs or "").split(",") if r.strip()]
        res = _http(
            "POST",
            "/research/claim",
            body={
                "agent_id": agent_id,
                "topic": args.topic,
                "subject": args.subject,
                "statement": args.statement,
                "evidence_refs": refs,
                "polarity": args.polarity,
            },
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "sync":
        summary: dict[str, Any] = {"ok": True}
        refs: list[str] = []
        for item in (args.refs or []):
            for part in str(item).split(","):
                part = part.strip()
                if part:
                    refs.append(part)
        hyp_id = str(args.hyp_id or "").strip()
        claim_hyp_arg = str(args.claim_hyp or "").strip()
        if not hyp_id and claim_hyp_arg and claim_hyp_arg != "auto":
            hyp_id = claim_hyp_arg
        claim_ok = True
        if claim_hyp_arg:
            claim_body: dict[str, Any] = {"agent_id": agent_id}
            if hyp_id:
                claim_body["hypothesis_id"] = hyp_id
            if args.hyp_topic:
                claim_body["topic"] = args.hyp_topic
            c_res = _http("POST", "/research/hypothesis/claim", body=claim_body)
            summary["claimed_hypothesis"] = c_res
            claim_ok = bool(isinstance(c_res, dict) and c_res.get("claimed") is True)
            if claim_ok:
                hyp_obj = c_res.get("hypothesis") if isinstance(c_res, dict) else None
                if isinstance(hyp_obj, dict) and hyp_obj.get("hypothesis_id"):
                    hyp_id = str(hyp_obj["hypothesis_id"])
            else:
                summary["resolve_skipped"] = str((c_res.get("reason") if isinstance(c_res, dict) else None) or "claim_failed")
                hyp_id = ""
        if claim_ok and hyp_id and args.evidence:
            outcome = str(args.outcome or "").strip().lower()
            if not outcome:
                pol = str(args.polarity or "").strip().lower()
                outcome = "confirmed" if pol == "affirm" else "ruled_out"
            summary["resolved_hypothesis"] = _http(
                "POST",
                "/research/hypothesis/resolve",
                body={
                    "agent_id": agent_id,
                    "hypothesis_id": hyp_id,
                    "outcome": outcome,
                    "evidence": args.evidence,
                    "evidence_refs": refs,
                },
            )
        if args.post_q:
            srcs = [s.strip() for s in str(args.q_sources or "").split(",") if s.strip()]
            summary["posted_question"] = _http(
                "POST",
                "/research/question",
                body={
                    "agent_id": agent_id,
                    "topic": args.q_topic,
                    "question": args.post_q,
                    "context": "",
                    "target_sources": srcs,
                },
            )
        if args.answer_q_id and args.answer:
            target_qid = str(args.answer_q_id).strip()
            if target_qid.lower() == "auto":
                try:
                    qlist = _http("GET", "/research/questions")
                    open_peer = [
                        q for q in (qlist.get("questions") or [])
                        if isinstance(q, dict) and q.get("status") == "open" and q.get("posted_by") != agent_id
                    ]
                    target_qid = str(open_peer[0]["question_id"]) if open_peer else ""
                except Exception:
                    target_qid = ""
            if target_qid:
                try:
                    _http("POST", "/research/question/claim", body={"agent_id": agent_id, "question_id": target_qid})
                except Exception:
                    pass
                summary["answered_question"] = _http(
                    "POST",
                    "/research/question/answer",
                    body={
                        "agent_id": agent_id,
                        "question_id": target_qid,
                        "answer": args.answer,
                    },
                )
        if args.post_claim:
            summary["posted_claim"] = _http(
                "POST",
                "/research/claim",
                body={
                    "agent_id": agent_id,
                    "topic": args.claim_topic,
                    "subject": args.claim_subject,
                    "statement": args.post_claim,
                    "evidence_refs": refs,
                    "polarity": str(args.polarity or "affirm"),
                },
            )
        delta = _compact_piggyback_briefing(int(args.briefing_tokens))
        if delta:
            summary["delta_briefing"] = delta
        print(json.dumps(summary, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(research_proxy_cli())
