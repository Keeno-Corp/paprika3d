"""Post-Milestone 5 Swarm Mode 3: Fitted Paprika3D-Specific Swarm Shared-State Board.

Provides a lock-free, 64-way sharded copy-on-write (CoW) shared-state store
(``PaprikaSceneBoard``) for parallel 3D game/scene agents, completely decoupled from
``DecisionBoardSlot.lock`` (0 acquisitions on any ``/paprika/*`` route):

1. **Asset & Entity Registry (``POST /paprika/asset``, ``POST /paprika/entity``, ``GET /paprika/assets``, ``GET /paprika/entities``)**:
   Tracks asset IDs, mesh/material/palette tokens, world-space 3D AABB bounding boxes
   ``(bounds_min, bounds_max)``, and scale units (``m``, ``cm``, ``mm``, ``world``, ``px``)
   with automatic spatial-overlap, missing-asset, asset-ID-drift, and unit-mismatch
   conflict detection.
2. **Event / State-Machine Contract Registry (``POST /paprika/event``, ``GET /paprika/events``)**:
   Tracks gameplay <-> physics <-> HUD <-> audio event names, emitters, listeners, and
   typed payload schemas with automatic dangling-subscriber and payload-schema-mismatch
   conflict detection.
3. **Scene-Region & Symbol Leases (``POST /paprika/lease/acquire``, ``/renew``, ``/release``, ``GET /paprika/leases``)**:
   O(1) TTL-backed leases on normalized ``(region_or_file, entity_or_symbol)`` keys
   preventing concurrent conflicting edits at N=64/N=128.
4. **Decaying Dead-End Repulsion (``POST /paprika/deadend``, ``GET /paprika/deadends``)**:
   Dual time + step decaying repulsion on failed ``bun test`` / ``tsc --noEmit`` /
   scene-invariant digests so peers avoid repeating already-failed approaches.
5. **Compact Delta Briefing (``GET /paprika/briefing``, ``POST /paprika/briefing``)**:
   Bounded-token per-worker delta briefing with per-agent cursor/epoch tracking.
6. **Paprika3D Static + Runtime Invariant Checker (``check_paprika_invariants``)**:
   Checks orphan asset refs, asset-ID drift, 3D bounding-box overlaps, unit mismatches,
   dangling event-bus emitters/listeners, TypeScript import/export contracts via
   ``ts_shared_state_extractor.py``, and optional ``bun test`` / ``bunx tsc --noEmit``.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, replace
from hashlib import sha256
import hmac
import importlib.util
import json
import math
from pathlib import Path
import posixpath
import re
import secrets
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Mapping, Sequence

_NUM_SHARDS = 64
_SHARD_MASK = _NUM_SHARDS - 1

DEFAULT_LEASE_TTL_S = 180.0
MIN_LEASE_TTL_S = 1.0
MAX_LEASE_TTL_S = 3600.0

DEFAULT_DEADEND_TTL_S = 600.0
DEFAULT_DEADEND_HALF_LIFE_S = 180.0
DEFAULT_DEADEND_HALF_LIFE_STEPS = 12.0
DEFAULT_DEADEND_MIN_WEIGHT = 0.25
DEFAULT_DEADEND_MAX_WEIGHT = 2.5

DEFAULT_PAPRIKA_BRIEFING_MAX_TOKENS = 360
MAX_PAPRIKA_BRIEFING_MAX_TOKENS = 2000
DEFAULT_PAPRIKA_WITNESS_MAX_TOKENS = 250
MAX_PAPRIKA_WITNESS_MAX_TOKENS = 250

_AABB_EPS = 1e-6

_VALID_ASSET_KINDS = frozenset({
    "mesh", "material", "palette", "texture", "audio", "prefab", "scene", "shader", "other",
})
_VALID_ENTITY_LAYERS = frozenset({
    "solid", "trigger", "terrain", "fx", "ui", "camera", "light", "other",
})
_VALID_EVENT_CHANNELS = frozenset({
    "gameplay", "physics", "hud", "audio", "input", "state", "system", "other",
})
_VALID_EVENT_ROLES = frozenset({"emitter", "listener", "both", "contract"})

_UNIT_ALIASES: dict[str, str] = {
    "m": "m",
    "meter": "m",
    "meters": "m",
    "metre": "m",
    "metres": "m",
    "cm": "cm",
    "centimeter": "cm",
    "centimeters": "cm",
    "mm": "mm",
    "millimeter": "mm",
    "millimeters": "mm",
    "world": "world",
    "unit": "world",
    "units": "world",
    "px": "px",
    "pixel": "px",
    "pixels": "px",
}
_UNIT_TO_METERS: dict[str, float] = {
    "m": 1.0,
    "world": 1.0,
    "cm": 0.01,
    "mm": 0.001,
}

_TYPE_ALIASES: dict[str, str] = {
    "num": "number",
    "float": "number",
    "int": "number",
    "integer": "number",
    "f32": "number",
    "f64": "number",
    "number": "number",
    "str": "string",
    "string": "string",
    "bool": "boolean",
    "boolean": "boolean",
    "vec2": "vec2",
    "vec3": "vec3",
    "vector3": "vec3",
    "aabb": "aabb",
    "object": "object",
    "record": "object",
    "array": "array",
    "list": "array",
    "null": "null",
    "void": "void",
    "any": "any",
    "unknown": "unknown",
}

_NON_ID_RE = re.compile(r"[^a-z0-9_.:/-]+")
_TOKEN_SPLIT_RE = re.compile(r"[a-z0-9]+")
_HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]+")
_TMP_PATH_RE = re.compile(r"/(?:tmp|var/folders)/[^\s:]+")
_LINE_NUM_RE = re.compile(r":\d+(?::\d+)?")


def _shard_index(key: str) -> int:
    return hash(key) & _SHARD_MASK


def _clamp_float(val: Any, *, default: float, minimum: float, maximum: float) -> float:
    if val is None:
        return default
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return max(minimum, min(maximum, parsed))


def _bounded(text: str, limit: int) -> str:
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(0, limit - 3)].rstrip() + "..."


def normalize_asset_id(raw: Any) -> str:
    cleaned = str(raw or "").strip().lower().replace("\\", "/")
    cleaned = _NON_ID_RE.sub("_", cleaned).strip("_/")
    return cleaned


def normalize_entity_id(raw: Any) -> str:
    cleaned = str(raw or "").strip().lower().replace("\\", "/")
    cleaned = _NON_ID_RE.sub("_", cleaned).strip("_/")
    return cleaned


def normalize_event_name(raw: Any) -> str:
    cleaned = str(raw or "").strip().lower()
    cleaned = _NON_ID_RE.sub(":", cleaned).strip(":")
    return cleaned


def normalize_scale_unit(raw: Any, *, default: str = "m") -> str:
    key = str(raw or "").strip().lower()
    if not key:
        return default
    return _UNIT_ALIASES.get(key, key)


def normalize_type_name(raw: Any) -> str:
    key = str(raw or "").strip().lower()
    if not key:
        return "unknown"
    if key.endswith("[]"):
        return "array"
    return _TYPE_ALIASES.get(key, key)


def _normalize_path_or_region(raw: Any) -> str:
    cleaned = str(raw or "").strip().replace("\\", "/")
    if not cleaned:
        return ""
    cleaned = cleaned.lstrip("/")
    if not cleaned:
        return ""
    norm = posixpath.normpath(cleaned).lstrip("/")
    return "" if norm in ("", ".") else norm.lower()


def normalize_scene_lease_key(
    region_or_file: str = "",
    entity_or_symbol: str = "",
    *,
    lease_key: str = "",
) -> tuple[str, str, str]:
    """Normalize ``(region_or_file, entity_or_symbol)`` into ``(canonical_key, region, symbol)``."""
    if lease_key and not region_or_file and not entity_or_symbol:
        raw = str(lease_key).strip()
        if "::" in raw:
            left, right = raw.split("::", 1)
            region_or_file = left
            entity_or_symbol = right
        else:
            region_or_file = raw
    norm_region = _normalize_path_or_region(region_or_file)
    norm_sym = str(entity_or_symbol or "").strip().lower()
    norm_sym = _NON_ID_RE.sub("_", norm_sym).strip("_")
    if not norm_region and not norm_sym:
        return "", "", ""
    if norm_region and norm_sym:
        return f"{norm_region}::{norm_sym}", norm_region, norm_sym
    if norm_region:
        return norm_region, norm_region, ""
    return f"symbol::{norm_sym}", "", norm_sym


def normalize_scene_deadend_digest(
    digest: str = "",
    *,
    kind: str = "",
    summary: str = "",
) -> tuple[str, str]:
    """Normalize a failed bun test / tsc / scene-invariant digest into ``(fingerprint, summary)``.

    Passing or empty digests return ``("", "")`` so PASS runs never become dead-ends.
    """
    raw = str(digest or "").strip()
    if not raw:
        raw = str(summary or "").strip()
    if not raw:
        return "", ""
    upper = raw.upper()
    if upper.startswith("PASS ") or upper == "PASS" or upper.startswith("OK "):
        return "", ""
    if raw.startswith("paprika_de:") and len(raw) >= 16:
        return raw[:36], _bounded(summary or raw, 200)
    normalized = _TMP_PATH_RE.sub("<tmp>", raw)
    normalized = _HEX_ADDR_RE.sub("<hex>", normalized)
    normalized = _LINE_NUM_RE.sub(":<line>", normalized)
    normalized = " ".join(normalized.lower().split())
    prefix = f"{kind.strip().lower()}:" if kind.strip() else ""
    fp = f"paprika_de:{sha256((prefix + normalized).encode('utf-8')).hexdigest()[:24]}"
    return fp, _bounded(summary or raw, 200)


def _parse_vec3(raw: Any, field_name: str) -> tuple[float, float, float]:
    if isinstance(raw, dict):
        vals = (raw.get("x"), raw.get("y"), raw.get("z"))
    elif isinstance(raw, (list, tuple)) and len(raw) == 3:
        vals = (raw[0], raw[1], raw[2])
    else:
        raise ValueError(f"{field_name} must be a 3-element [x, y, z] list or {{x, y, z}} dict")
    parsed: list[float] = []
    for v in vals:
        try:
            f = float(v)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field_name} contains non-numeric coordinate") from exc
        if not math.isfinite(f):
            raise ValueError(f"{field_name} contains non-finite coordinate")
        parsed.append(f)
    return (parsed[0], parsed[1], parsed[2])


def _extract_aabb(payload: dict[str, Any]) -> tuple[tuple[float, float, float] | None, tuple[float, float, float] | None]:
    """Parse ``(bounds_min, bounds_max)`` from explicit min/max or position + size/half_extents."""
    raw_min = payload.get("bounds_min")
    raw_max = payload.get("bounds_max")
    if raw_min is None and raw_max is None and isinstance(payload.get("bounds"), dict):
        b = payload["bounds"]
        raw_min = b.get("min") if "min" in b else b.get("bounds_min")
        raw_max = b.get("max") if "max" in b else b.get("bounds_max")
    if raw_min is not None and raw_max is not None:
        v_min = _parse_vec3(raw_min, "bounds_min")
        v_max = _parse_vec3(raw_max, "bounds_max")
        lo = (min(v_min[0], v_max[0]), min(v_min[1], v_max[1]), min(v_min[2], v_max[2]))
        hi = (max(v_min[0], v_max[0]), max(v_min[1], v_max[1]), max(v_min[2], v_max[2]))
        return lo, hi
    if raw_min is not None or raw_max is not None:
        raise ValueError("both bounds_min and bounds_max must be provided together")
    pos_raw = payload.get("position")
    if pos_raw is not None:
        pos = _parse_vec3(pos_raw, "position")
        if payload.get("half_extents") is not None:
            he = _parse_vec3(payload["half_extents"], "half_extents")
            hx, hy, hz = abs(he[0]), abs(he[1]), abs(he[2])
        elif payload.get("size") is not None:
            sz = _parse_vec3(payload["size"], "size")
            hx, hy, hz = abs(sz[0]) / 2.0, abs(sz[1]) / 2.0, abs(sz[2]) / 2.0
        else:
            return None, None
        return (pos[0] - hx, pos[1] - hy, pos[2] - hz), (pos[0] + hx, pos[1] + hy, pos[2] + hz)
    return None, None


def _scale_aabb_to_meters(
    bmin: tuple[float, float, float],
    bmax: tuple[float, float, float],
    unit: str,
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    factor = _UNIT_TO_METERS.get(unit)
    if factor is None:
        return None
    if factor == 1.0:
        return bmin, bmax
    return (
        (bmin[0] * factor, bmin[1] * factor, bmin[2] * factor),
        (bmax[0] * factor, bmax[1] * factor, bmax[2] * factor),
    )


def compute_aabb_overlap(
    a_min: tuple[float, float, float],
    a_max: tuple[float, float, float],
    b_min: tuple[float, float, float],
    b_max: tuple[float, float, float],
    *,
    a_unit: str = "m",
    b_unit: str = "m",
    eps: float = _AABB_EPS,
) -> tuple[float, tuple[float, float, float]] | None:
    """Return ``(overlap_volume_m3, (ox, oy, oz))`` if two 3D AABBs strictly overlap, else None."""
    scaled_a = _scale_aabb_to_meters(a_min, a_max, a_unit)
    scaled_b = _scale_aabb_to_meters(b_min, b_max, b_unit)
    if scaled_a is None or scaled_b is None:
        return None
    lo_a, hi_a = scaled_a
    lo_b, hi_b = scaled_b
    ox = min(hi_a[0], hi_b[0]) - max(lo_a[0], lo_b[0])
    if ox <= eps:
        return None
    oy = min(hi_a[1], hi_b[1]) - max(lo_a[1], lo_b[1])
    if oy <= eps:
        return None
    oz = min(hi_a[2], hi_b[2]) - max(lo_a[2], lo_b[2])
    if oz <= eps:
        return None
    return (round(ox * oy * oz, 6), (round(ox, 6), round(oy, 6), round(oz, 6)))


def _levenshtein(a: str, b: str, *, max_dist: int = 4) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > max_dist:
        return max_dist + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        row_min = i
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            curr.append(val)
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev = curr
    return prev[-1]


def find_drifted_asset_match(missing_id: str, registered_ids: Sequence[str]) -> str | None:
    """Detect whether ``missing_id`` is likely a drifted spelling of an existing registered asset ID."""
    if not missing_id or not registered_ids:
        return None
    miss_toks = set(_TOKEN_SPLIT_RE.findall(missing_id))
    best_id: str | None = None
    best_score = 0.0
    for cand in registered_ids:
        if cand == missing_id:
            return cand
        # Substring / prefix / suffix drift (e.g. "player_tank_mesh" vs "player_tank")
        if len(cand) >= 4 and len(missing_id) >= 4 and (cand in missing_id or missing_id in cand):
            score = min(len(cand), len(missing_id)) / max(len(cand), len(missing_id))
            if score >= 0.5 and score > best_score:
                best_score = score
                best_id = cand
            continue
        # Edit distance drift (e.g. "crate_wod" vs "crate_wood", "player_mesh" vs "player_meshs")
        dist = _levenshtein(missing_id, cand, max_dist=3)
        if dist <= 3 and max(len(missing_id), len(cand)) >= 4:
            score = 1.0 - (dist / max(len(missing_id), len(cand)))
            if score >= 0.6 and score > best_score:
                best_score = score
                best_id = cand
            continue
        # Token Jaccard drift (e.g. "wood_crate_v2" vs "crate_wood")
        cand_toks = set(_TOKEN_SPLIT_RE.findall(cand))
        if miss_toks and cand_toks:
            inter = len(miss_toks & cand_toks)
            union = len(miss_toks | cand_toks)
            jaccard = inter / union
            if inter >= 1 and jaccard >= 0.5 and jaccard > best_score:
                best_score = jaccard
                best_id = cand
    return best_id


# ---------------------------------------------------------------------------
# Immutable CoW data records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AssetRecord:
    asset_id: str
    kind: str
    mesh_token: str
    material_token: str
    palette_token: str
    scale_unit: str
    bounds_min: tuple[float, float, float] | None
    bounds_max: tuple[float, float, float] | None
    owner_agent: str
    source_file: str
    epoch: int
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "kind": self.kind,
            "mesh_token": self.mesh_token,
            "material_token": self.material_token,
            "palette_token": self.palette_token,
            "scale_unit": self.scale_unit,
            "bounds_min": list(self.bounds_min) if self.bounds_min is not None else None,
            "bounds_max": list(self.bounds_max) if self.bounds_max is not None else None,
            "owner_agent": self.owner_agent,
            "source_file": self.source_file,
            "epoch": self.epoch,
            "updated_at": round(self.updated_at, 3),
        }


@dataclass(frozen=True)
class EntityRecord:
    entity_id: str
    asset_id: str
    region: str
    layer: str
    scale_unit: str
    bounds_min: tuple[float, float, float] | None
    bounds_max: tuple[float, float, float] | None
    allow_overlap: bool
    owner_agent: str
    source_file: str
    epoch: int
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "asset_id": self.asset_id,
            "region": self.region,
            "layer": self.layer,
            "scale_unit": self.scale_unit,
            "bounds_min": list(self.bounds_min) if self.bounds_min is not None else None,
            "bounds_max": list(self.bounds_max) if self.bounds_max is not None else None,
            "allow_overlap": self.allow_overlap,
            "owner_agent": self.owner_agent,
            "source_file": self.source_file,
            "epoch": self.epoch,
            "updated_at": round(self.updated_at, 3),
        }


@dataclass(frozen=True)
class EventContractRecord:
    event_name: str
    channel: str
    payload_schema: tuple[tuple[str, str], ...]
    required_fields: tuple[str, ...]
    emitters: tuple[str, ...]
    listeners: tuple[str, ...]
    owner_agent: str
    source_file: str
    epoch: int
    updated_at: float
    participant_schemas: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = ()

    def schema_dict(self) -> dict[str, str]:
        return dict(self.payload_schema)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_name": self.event_name,
            "channel": self.channel,
            "payload_schema": dict(self.payload_schema),
            "required_fields": list(self.required_fields),
            "emitters": list(self.emitters),
            "listeners": list(self.listeners),
            "owner_agent": self.owner_agent,
            "source_file": self.source_file,
            "epoch": self.epoch,
            "updated_at": round(self.updated_at, 3),
        }


@dataclass(frozen=True)
class SceneConflict:
    conflict_id: str
    kind: str  # spatial_overlap | missing_asset | asset_id_drift | unit_mismatch | asset_contract_drift | dangling_subscriber | payload_schema_mismatch
    status: str  # open | resolved
    severity: str  # error | warning
    subjects: tuple[str, ...]
    detail: str
    suggestion: str
    epoch: int
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "conflict_id": self.conflict_id,
            "kind": self.kind,
            "status": self.status,
            "severity": self.severity,
            "subjects": list(self.subjects),
            "detail": self.detail,
            "suggestion": self.suggestion,
            "epoch": self.epoch,
            "updated_at": round(self.updated_at, 3),
        }


@dataclass(frozen=True)
class SceneLease:
    lease_key: str
    region_or_file: str
    entity_or_symbol: str
    agent_id: str
    lease_token: str
    acquired_at: float
    expires_at: float
    epoch: int
    scope_kind: str = "symbol"  # spatial | file | event_channel | symbol
    bounds_min: tuple[float, float, float] | None = None
    bounds_max: tuple[float, float, float] | None = None
    scale_unit: str = "m"

    def is_active(self, now: float) -> bool:
        return now < self.expires_at

    def to_public_dict(self, now: float) -> dict[str, Any]:
        out: dict[str, Any] = {
            "lease_key": self.lease_key,
            "region_or_file": self.region_or_file,
            "entity_or_symbol": self.entity_or_symbol,
            "agent_id": self.agent_id,
            "scope_kind": self.scope_kind,
            "ttl_remaining_s": round(max(0.0, self.expires_at - now), 3),
            "epoch": self.epoch,
        }
        if self.bounds_min is not None and self.bounds_max is not None:
            out["bounds_min"] = list(self.bounds_min)
            out["bounds_max"] = list(self.bounds_max)
            out["scale_unit"] = self.scale_unit
        return out


@dataclass(frozen=True)
class SceneDeadEnd:
    digest: str
    kind: str  # bun_test | tsc | scene_invariant | runtime
    region_or_file: str
    entity_or_symbol: str
    summary: str
    agent_id: str
    recorded_at: float
    ttl_s: float
    half_life_s: float
    half_life_steps: float
    base_weight: float
    recorded_step: int
    hits: int
    epoch: int

    def effective_weight(self, now: float, current_step: int) -> float:
        age_s = max(0.0, now - self.recorded_at)
        if age_s >= self.ttl_s:
            return 0.0
        time_decay = 0.5 ** (age_s / self.half_life_s) if self.half_life_s > 0 else 1.0
        step_delta = max(0, current_step - self.recorded_step)
        step_decay = 0.5 ** (step_delta / self.half_life_steps) if self.half_life_steps > 0 else 1.0
        return self.base_weight * time_decay * step_decay

    def to_dict(self, now: float, current_step: int) -> dict[str, Any]:
        return {
            "digest": self.digest,
            "kind": self.kind,
            "region_or_file": self.region_or_file,
            "entity_or_symbol": self.entity_or_symbol,
            "summary": self.summary,
            "agent_id": self.agent_id,
            "effective_weight": round(self.effective_weight(now, current_step), 4),
            "hits": self.hits,
            "epoch": self.epoch,
        }


# ---------------------------------------------------------------------------
# Unlabeled Context-Derived Contract Keys (Fleet G7) + Cross-Package TS/JSON/ECS
# ---------------------------------------------------------------------------

_PAPRIKA_G7_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "when", "then",
    "else", "true", "false", "null", "undefined", "void", "return", "const",
    "let", "var", "export", "import", "type", "interface", "class", "function",
    "async", "await", "default", "readonly", "public", "private", "protected",
    "string", "number", "boolean", "object", "record", "array", "promise",
    "unknown", "never", "any", "new", "extends", "implements", "as", "of", "in",
    "is", "to", "by", "on", "at", "or", "be", "an", "if", "do", "it",
})

_PAPRIKA_TASK_LABEL_RE = re.compile(
    r"\b(?:task|worker|agent|arm|run|step|rung|pair|case|question|item|ticket)[_-]?\d+\b"
    r"|\bq\d+\b"
    r"|\b[a-z]+(?:_|-)?\d{2,}\b",
    re.IGNORECASE,
)
_PAPRIKA_FILE_LINE_RE = re.compile(
    r"(?:[\w.-]+/)+[\w.-]+\.(?:ts|tsx|mts|cts|js|jsx|mjs|cjs|json|jsonc|py)(?::\d+(?::\d+)?)?",
    re.IGNORECASE,
)
_PAPRIKA_IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,48}")
_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|_+|-+")


def extract_paprika_context_tokens(text: str, *, max_tokens: int = 24) -> tuple[str, ...]:
    """Extract unlabeled domain/symbol tokens from raw context text (Fleet G7).

    Strips task/worker/agent IDs and file paths/line numbers so keys depend on
    semantic/structural context rather than supplied labels or filenames.
    """
    cleaned = _PAPRIKA_FILE_LINE_RE.sub(" ", str(text or ""))
    cleaned = _PAPRIKA_TASK_LABEL_RE.sub(" ", cleaned)
    seen: list[str] = []
    seen_set: set[str] = set()
    for match in _PAPRIKA_IDENT_RE.finditer(cleaned):
        raw_tok = match.group(0)
        parts = [raw_tok.lower()]
        split_parts = [p.lower() for p in _CAMEL_SPLIT_RE.split(raw_tok) if len(p) >= 2]
        if len(split_parts) > 1:
            parts.extend(split_parts)
        for tok in parts:
            if len(tok) < 2 or tok in _PAPRIKA_G7_STOPWORDS:
                continue
            if tok not in seen_set:
                seen_set.add(tok)
                seen.append(tok)
                if len(seen) >= max_tokens:
                    return tuple(seen)
    return tuple(seen)


def derive_contract_key(context_or_text: str, *, symbol_hint: str = "") -> str:
    """Derive a deterministic unlabeled contract key from context (Fleet G7)."""
    tokens = list(extract_paprika_context_tokens(context_or_text, max_tokens=16))
    if symbol_hint:
        for tok in extract_paprika_context_tokens(symbol_hint, max_tokens=8):
            if tok not in tokens:
                tokens.append(tok)
    canonical = "|".join(sorted(set(tokens))) if tokens else "empty"
    return f"ctx:{sha256(canonical.encode('utf-8')).hexdigest()[:12]}"


def _strip_ts_comments(src: str) -> str:
    """Remove // and /* */ comments while preserving string literals and newlines."""
    out: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = src[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    i += 1
                    out.append(src[i])
                elif c == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and src[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                if src[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_balanced(src: str, start_idx: int, open_ch: str, close_ch: str) -> tuple[str, int]:
    """Extract balanced delimited span starting at ``open_ch``."""
    if start_idx < 0 or start_idx >= len(src) or src[start_idx] != open_ch:
        return "", start_idx
    depth = 0
    i = start_idx
    n = len(src)
    while i < n:
        c = src[i]
        if c in ("'", '"', "`"):
            q = c
            i += 1
            while i < n:
                if src[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if src[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return src[start_idx + 1 : i], i + 1
        i += 1
    return src[start_idx + 1 :], n


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth_paren = depth_brace = depth_bracket = depth_angle = 0
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in ("'", '"', "`"):
            q = c
            buf.append(c)
            i += 1
            while i < n:
                buf.append(text[i])
                if text[i] == "\\" and i + 1 < n:
                    i += 1
                    buf.append(text[i])
                elif text[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if c == "(":
            depth_paren += 1
        elif c == ")":
            depth_paren = max(0, depth_paren - 1)
        elif c == "{":
            depth_brace += 1
        elif c == "}":
            depth_brace = max(0, depth_brace - 1)
        elif c == "[":
            depth_bracket += 1
        elif c == "]":
            depth_bracket = max(0, depth_bracket - 1)
        elif c == "<":
            depth_angle += 1
        elif c == ">":
            if i > 0 and text[i - 1] == "=":
                pass
            else:
                depth_angle = max(0, depth_angle - 1)
        if (
            c == sep
            and depth_paren == 0
            and depth_brace == 0
            and depth_bracket == 0
            and depth_angle == 0
        ):
            item = "".join(buf).strip()
            if item:
                parts.append(item)
            buf = []
        else:
            buf.append(c)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _compact_ws(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _parse_ts_fields(body: str) -> dict[str, str]:
    """Parse top-level field: type entries from an interface or object type body."""
    fields: dict[str, str] = {}
    cleaned = body.replace("\r\n", "\n")
    # Split on ';' or newlines at brace/paren/angle depth 0
    chunks: list[str] = []
    buf: list[str] = []
    dp = db = dk = da = 0
    for idx, c in enumerate(cleaned):
        if c == "(":
            dp += 1
        elif c == ")":
            dp = max(0, dp - 1)
        elif c == "{":
            db += 1
        elif c == "}":
            db = max(0, db - 1)
        elif c == "[":
            dk += 1
        elif c == "]":
            dk = max(0, dk - 1)
        elif c == "<":
            da += 1
        elif c == ">" and (idx == 0 or cleaned[idx - 1] != "="):
            da = max(0, da - 1)
        if c in (";", "\n", ",") and dp == 0 and db == 0 and dk == 0 and da == 0:
            item = "".join(buf).strip()
            if item:
                chunks.append(item)
            buf = []
        else:
            buf.append(c)
    tail = "".join(buf).strip()
    if tail:
        chunks.append(tail)

    field_re = re.compile(r"^(?:readonly\s+)?([A-Za-z_$][\w$]*\??)\s*(?::\s*(.+)|(\([^)]*\)\s*:\s*.+))$")
    for ch in chunks:
        m = field_re.match(ch)
        if m:
            fname = m.group(1).strip()
            ftype = _compact_ws(m.group(2) or m.group(3) or "unknown")
            fields[fname] = ftype[:120]
    return fields


def _compute_contract_abi_hash(
    *,
    kind: str,
    symbol: str,
    signature: str,
    fields: Mapping[str, str] | None = None,
    exports: Sequence[str] = (),
) -> str:
    payload = {
        "kind": str(kind or "symbol").strip().lower(),
        "symbol": str(symbol or "").strip(),
        "signature": _compact_ws(signature),
        "fields": {str(k): _compact_ws(v) for k, v in sorted((fields or {}).items())},
        "exports": sorted(str(e).strip() for e in exports if str(e).strip()),
    }
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


_TS_EXPORT_FN_RE = re.compile(
    r"\bexport\s+(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\(",
)
_TS_EXPORT_IFACE_RE = re.compile(
    r"\bexport\s+interface\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?(?:\s+extends\s+[^{]+)?\s*\{",
)
_TS_EXPORT_TYPE_RE = re.compile(
    r"\bexport\s+type\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*=\s*",
)
_TS_EXPORT_CLASS_RE = re.compile(
    r"\bexport\s+(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?(?:\s+extends\s+[^{]+)?\s*\{",
)
_TS_EXPORT_CONST_RE = re.compile(
    r"\bexport\s+const\s+([A-Za-z_$][\w$]*)\s*(?::\s*([^=]+?))?\s*=\s*",
)
_TS_BARREL_NAMED_RE = re.compile(
    r"\bexport\s+(?:type\s+)?\{([^}]*)\}\s*from\s*['\"]([^'\"]+)['\"]",
)
_TS_BARREL_STAR_RE = re.compile(
    r"\bexport\s+\*\s*(?:as\s+([A-Za-z_$][\w$]*)\s+)?from\s*['\"]([^'\"]+)['\"]",
)
_TS_IMPORT_RE = re.compile(
    r"\bimport\s+(?:type\s+)?(?:([A-Za-z_$][\w$]*)\s*,?\s*)?(?:\{([^}]*)\}|\*\s+as\s+([A-Za-z_$][\w$]*))?\s*from\s*['\"]([^'\"]+)['\"]",
)
_TS_ECS_SCHEMA_RE = re.compile(
    r"\b(?:createStore|createState|defineComponent|defineSchema)\s*(?:<[^>]*>)?\s*\(\s*\{",
)


def extract_cross_package_contracts(rel_path: str, raw_src: str) -> dict[str, Any]:
    """General cross-package TS/JSON/schema/barrel/ECS contract extractor.

    Zero repo-specific overfit heuristics: parses standard TypeScript exports,
    barrel re-exports, import bindings, JSON/schema manifests, and ECS/state
    typed-store shape definitions from any repository.
    """
    norm_path = str(rel_path or "").replace("\\", "/").strip()
    ext = Path(norm_path).suffix.lower()
    contracts: list[dict[str, Any]] = []
    imports: list[dict[str, Any]] = []
    barrels: list[dict[str, Any]] = []

    if ext in (".json", ".jsonc"):
        cleaned_json = _strip_ts_comments(raw_src)
        cleaned_json = re.sub(r",(\s*[}\]])", r"\1", cleaned_json)
        try:
            parsed = json.loads(cleaned_json)
        except Exception:
            parsed = None
        if isinstance(parsed, dict):
            fields: dict[str, str] = {}
            exports_list: list[str] = []
            for k, v in sorted(parsed.items()):
                if k == "exports" and isinstance(v, dict):
                    exports_list.extend(sorted(str(ek) for ek in v.keys()))
                    fields[k] = f"exports({len(v)})"
                    for ek, ev in sorted(v.items()):
                        target_str = ev if isinstance(ev, str) else json.dumps(ev, sort_keys=False, separators=(",", ":"))
                        fields[f"export:{ek}"] = str(target_str)[:120]
                elif k == "workspaces" and isinstance(v, list):
                    exports_list.extend(str(w) for w in v)
                    fields[k] = f"workspaces[{','.join(str(w) for w in v[:8])}]"
                elif k == "properties" and isinstance(v, dict):
                    for pk, pv in sorted(v.items()):
                        ptype = pv.get("type", "any") if isinstance(pv, dict) else type(pv).__name__
                        fields[str(pk)] = str(ptype)
                elif isinstance(v, dict):
                    fields[str(k)] = f"object({','.join(sorted(str(sk) for sk in list(v.keys())[:6]))})"
                elif isinstance(v, list):
                    fields[str(k)] = f"array({len(v)})"
                else:
                    fields[str(k)] = type(v).__name__
            pkg_name = str(parsed.get("name") or Path(norm_path).stem)
            sig = f"json:{pkg_name} keys={','.join(sorted(parsed.keys())[:10])}"
            contracts.append({
                "kind": "json_schema",
                "symbol": pkg_name,
                "file_path": norm_path,
                "signature": sig[:240],
                "fields": fields,
                "exports": exports_list,
                "context_tokens": list(extract_paprika_context_tokens(f"{pkg_name} {' '.join(fields.keys())} {' '.join(exports_list)}")),
                "abi_hash": _compute_contract_abi_hash(
                    kind="json_schema",
                    symbol=pkg_name,
                    signature=sig,
                    fields=fields,
                    exports=exports_list,
                ),
            })
        return {
            "file_path": norm_path,
            "contracts": contracts,
            "imports": imports,
            "barrels": barrels,
        }

    src = _strip_ts_comments(raw_src)

    # 1. Exported functions
    for m in _TS_EXPORT_FN_RE.finditer(src):
        sym = m.group(1)
        params_raw, end_paren = _extract_balanced(src, m.end() - 1, "(", ")")
        params = [_compact_ws(p) for p in _split_top_level(params_raw, ",") if p.strip()]
        after = src[end_paren : end_paren + 300]
        ret_type = ""
        inline_ret_m = re.match(r"\s*:\s*\{", after)
        if inline_ret_m:
            brace_pos = end_paren + inline_ret_m.end() - 1
            ret_body, end_brace = _extract_balanced(src, brace_pos, "{", "}")
            tail_m = re.match(r"([^{;=\n\r]*)", src[end_brace : end_brace + 120])
            tail = _compact_ws(tail_m.group(1)) if tail_m else ""
            ret_type = f"{{ {_compact_ws(ret_body)} }}{tail}"[:120]
        else:
            ret_m = re.match(r"\s*:\s*([^{;=]+)", after)
            if ret_m:
                ret_type = _compact_ws(ret_m.group(1))[:120]
        fields: dict[str, str] = {}
        for p in params:
            pm = re.match(r"^(?:\.\.\.)?([A-Za-z_$][\w$]*\??)\s*(?::\s*([^=]+))?(?:=\s*(.+))?$", p)
            if pm:
                pname = pm.group(1)
                ptype = _compact_ws(pm.group(2) or ("inferred" if pm.group(3) else "any"))[:80]
                fields[pname] = ptype
        sig = f"function {sym}({', '.join(params)}){': ' + ret_type if ret_type else ''}"
        contracts.append({
            "kind": "function",
            "symbol": sym,
            "file_path": norm_path,
            "signature": sig[:260],
            "fields": fields,
            "exports": [sym],
            "context_tokens": list(extract_paprika_context_tokens(f"{sym} {' '.join(fields.keys())} {ret_type}")),
            "abi_hash": _compute_contract_abi_hash(
                kind="function", symbol=sym, signature=sig, fields=fields, exports=[sym],
            ),
        })

    # 2. Exported interfaces
    for m in _TS_EXPORT_IFACE_RE.finditer(src):
        sym = m.group(1)
        body, _ = _extract_balanced(src, m.end() - 1, "{", "}")
        fields = _parse_ts_fields(body)
        field_summary = "; ".join(f"{k}: {v}" for k, v in list(fields.items())[:12])
        sig = f"interface {sym} {{ {field_summary} }}"
        contracts.append({
            "kind": "interface",
            "symbol": sym,
            "file_path": norm_path,
            "signature": sig[:260],
            "fields": fields,
            "exports": [sym],
            "context_tokens": list(extract_paprika_context_tokens(f"{sym} {' '.join(fields.keys())} {' '.join(fields.values())}")),
            "abi_hash": _compute_contract_abi_hash(
                kind="interface", symbol=sym, signature=sig, fields=fields, exports=[sym],
            ),
        })

    # 3. Exported type aliases
    for m in _TS_EXPORT_TYPE_RE.finditer(src):
        sym = m.group(1)
        pos = m.end()
        if pos < len(src) and src[pos] == "{":
            body, _ = _extract_balanced(src, pos, "{", "}")
            fields = _parse_ts_fields(body)
            field_summary = "; ".join(f"{k}: {v}" for k, v in list(fields.items())[:12])
            sig = f"type {sym} = {{ {field_summary} }}"
        else:
            semi = src.find(";", pos)
            nl = src.find("\n", pos)
            end_pos = min(x for x in (semi, nl, pos + 200, len(src)) if x >= pos)
            rhs = _compact_ws(src[pos:end_pos])[:180]
            fields = {}
            sig = f"type {sym} = {rhs}"
        contracts.append({
            "kind": "type",
            "symbol": sym,
            "file_path": norm_path,
            "signature": sig[:260],
            "fields": fields,
            "exports": [sym],
            "context_tokens": list(extract_paprika_context_tokens(f"{sym} {sig}")),
            "abi_hash": _compute_contract_abi_hash(
                kind="type", symbol=sym, signature=sig, fields=fields, exports=[sym],
            ),
        })

    # 4. Exported classes
    for m in _TS_EXPORT_CLASS_RE.finditer(src):
        sym = m.group(1)
        body, _ = _extract_balanced(src, m.end() - 1, "{", "}")
        methods: dict[str, str] = {}
        for mm in re.finditer(r"(?:^|\n)\s*(?:public\s+|readonly\s+|async\s+)*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*(?::\s*([^{;\n]+))?", body):
            mname = mm.group(1)
            if mname in ("if", "for", "while", "switch", "catch"):
                continue
            mparams = _compact_ws(mm.group(2))[:60]
            mret = _compact_ws(mm.group(3) or "")[:40]
            methods[mname] = f"({mparams}){': ' + mret if mret else ''}"
        sig = f"class {sym} methods=[{', '.join(sorted(methods.keys())[:10])}]"
        contracts.append({
            "kind": "class",
            "symbol": sym,
            "file_path": norm_path,
            "signature": sig[:260],
            "fields": methods,
            "exports": [sym],
            "context_tokens": list(extract_paprika_context_tokens(f"{sym} {' '.join(methods.keys())}")),
            "abi_hash": _compute_contract_abi_hash(
                kind="class", symbol=sym, signature=sig, fields=methods, exports=[sym],
            ),
        })

    # 5. Exported constants (typed or object literals / frozen tables)
    for m in _TS_EXPORT_CONST_RE.finditer(src):
        sym = m.group(1)
        ann = _compact_ws(m.group(2) or "")
        pos = m.end()
        fields = {}
        snippet = src[pos : pos + 240]
        brace_m = re.match(r"(?:Object\.freeze|deepFreeze)?\s*\(?\s*\{", snippet)
        if brace_m:
            open_idx = pos + brace_m.end() - 1
            body, _ = _extract_balanced(src, open_idx, "{", "}")
            for km in re.finditer(r"(?:^|[,{\n])\s*([A-Za-z_$][\w$]*)\s*:", body):
                fields[km.group(1)] = "key"
        sig = f"const {sym}{': ' + ann if ann else ''}" + (
            f" keys=[{', '.join(sorted(fields.keys())[:12])}]" if fields else ""
        )
        contracts.append({
            "kind": "const",
            "symbol": sym,
            "file_path": norm_path,
            "signature": sig[:260],
            "fields": fields,
            "exports": [sym],
            "context_tokens": list(extract_paprika_context_tokens(f"{sym} {ann} {' '.join(fields.keys())}")),
            "abi_hash": _compute_contract_abi_hash(
                kind="const", symbol=sym, signature=sig, fields=fields, exports=[sym],
            ),
        })

    # 6. Barrel re-exports
    barrel_exports: list[str] = []
    barrel_sources: list[str] = []
    for m in _TS_BARREL_NAMED_RE.finditer(src):
        names = [
            re.sub(r"^type\s+", "", _compact_ws(item)).split(" as ")[-1].strip()
            for item in m.group(1).split(",")
            if item.strip()
        ]
        target = m.group(2).strip()
        barrel_exports.extend(names)
        barrel_sources.append(target)
        barrels.append({"kind": "named", "exports": names, "from": target})
    for m in _TS_BARREL_STAR_RE.finditer(src):
        alias = (m.group(1) or "*").strip()
        target = m.group(2).strip()
        barrel_exports.append(alias)
        barrel_sources.append(target)
        barrels.append({"kind": "star", "exports": [alias], "from": target})
    if barrels:
        parent_str = Path(norm_path).parent.as_posix()
        barrel_scope = parent_str if parent_str not in ("", ".") else Path(norm_path).stem
        barrel_sym = f"barrel:{barrel_scope}"
        sig = f"barrel exports=[{', '.join(sorted(set(barrel_exports))[:16])}] from=[{', '.join(sorted(set(barrel_sources))[:8])}]"
        contracts.append({
            "kind": "barrel",
            "symbol": barrel_sym,
            "file_path": norm_path,
            "signature": sig[:260],
            "fields": {b["from"]: ",".join(b["exports"]) for b in barrels},
            "exports": sorted(set(barrel_exports)),
            "context_tokens": list(extract_paprika_context_tokens(f"{barrel_sym} {' '.join(barrel_exports)}")),
            "abi_hash": _compute_contract_abi_hash(
                kind="barrel",
                symbol=barrel_sym,
                signature=sig,
                fields={b["from"]: ",".join(b["exports"]) for b in barrels},
                exports=sorted(set(barrel_exports)),
            ),
        })

    # 7. General ECS / typed-array state schema shapes
    for idx, m in enumerate(_TS_ECS_SCHEMA_RE.finditer(src)):
        body, _ = _extract_balanced(src, m.end() - 1, "{", "}")
        ecs_fields: dict[str, str] = {}
        for km in re.finditer(r"\b([A-Za-z_$][\w$]*)\s*:\s*(?:'(f32|f64|i32|u32|u16|u8)'|\"(f32|f64|i32|u32|u16|u8)\"|list\s*\(|{)", body):
            ecs_fields[km.group(1)] = km.group(2) or km.group(3) or "struct"
        if ecs_fields:
            ecs_sym = f"ecs_schema:{Path(norm_path).stem}:{idx}"
            sig = f"ecs_schema({', '.join(f'{k}:{v}' for k, v in sorted(ecs_fields.items())[:12])})"
            contracts.append({
                "kind": "ecs_schema",
                "symbol": ecs_sym,
                "file_path": norm_path,
                "signature": sig[:260],
                "fields": ecs_fields,
                "exports": sorted(ecs_fields.keys()),
                "context_tokens": list(extract_paprika_context_tokens(f"ecs schema {' '.join(ecs_fields.keys())}")),
                "abi_hash": _compute_contract_abi_hash(
                    kind="ecs_schema",
                    symbol=ecs_sym,
                    signature=sig,
                    fields=ecs_fields,
                    exports=sorted(ecs_fields.keys()),
                ),
            })

    # 8. Cross-package / cross-module imports
    for m in _TS_IMPORT_RE.finditer(src):
        default_imp = (m.group(1) or "").strip()
        named_raw = (m.group(2) or "").strip()
        star_imp = (m.group(3) or "").strip()
        specifier = (m.group(4) or "").strip()
        imported_syms: list[str] = []
        if default_imp:
            imported_syms.append(default_imp)
        if star_imp:
            imported_syms.append(star_imp)
        if named_raw:
            for item in named_raw.split(","):
                cleaned_item = re.sub(r"^type\s+", "", _compact_ws(item))
                if cleaned_item:
                    imported_syms.append(cleaned_item.split(" as ")[0].strip())
        if specifier:
            imports.append({"from": specifier, "symbols": imported_syms})

    return {
        "file_path": norm_path,
        "contracts": contracts,
        "imports": imports,
        "barrels": barrels,
    }


@dataclass(frozen=True)
class ContractRecord:
    """Versioned cross-package TS/JSON/schema/barrel/ECS contract stored in PaprikaSceneBoard."""

    contract_key: str
    symbol: str
    kind: str
    file_path: str
    signature: str
    fields: dict[str, str]
    exports: tuple[str, ...]
    context_tokens: tuple[str, ...]
    abi_hash: str
    rcu_gen: int
    owner_agent: str
    epoch: int
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_key": self.contract_key,
            "symbol": self.symbol,
            "kind": self.kind,
            "file_path": self.file_path,
            "signature": self.signature,
            "fields": dict(self.fields),
            "exports": list(self.exports),
            "context_tokens": list(self.context_tokens),
            "abi_hash": self.abi_hash,
            "rcu_gen": self.rcu_gen,
            "owner_agent": self.owner_agent,
            "epoch": self.epoch,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class PaprikaWitnessCard:
    """Compact witness card (<= 250 tokens), delivered once per (symbol_or_contract, rcu_gen)."""

    contract_key: str
    symbol: str
    kind: str
    rcu_gen: int
    abi_hash: str
    file_path: str
    owner_agent: str
    tokens_est: int
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_key": self.contract_key,
            "symbol": self.symbol,
            "kind": self.kind,
            "rcu_gen": self.rcu_gen,
            "abi_hash": self.abi_hash,
            "file_path": self.file_path,
            "owner_agent": self.owner_agent,
            "tokens_est": self.tokens_est,
            "text": self.text,
        }


# ---------------------------------------------------------------------------
# Lock-free 64-way sharded CoW PaprikaSceneBoard
# ---------------------------------------------------------------------------


class PaprikaSceneBoard:
    """Lock-free 64-way sharded CoW shared-state board for Paprika3D 3D game/scene swarms.

    Zero acquisitions of ``DecisionBoardSlot.lock``; all read paths read immutable CoW
    per-shard snapshot dictionaries without taking any lock.
    """

    def __init__(
        self,
        board_id: str = "default",
        *,
        scene_unit: str = "m",
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.board_id = str(board_id or "default")
        self.scene_unit = normalize_scale_unit(scene_unit, default="m")
        self._clock = clock if clock is not None else time.monotonic

        self._epoch_lock = threading.Lock()
        self._epoch = 0
        self._step = 0

        # 64-way sharded tables + CoW snapshots
        self._asset_locks = [threading.Lock() for _ in range(_NUM_SHARDS)]
        self._asset_shards: list[dict[str, AssetRecord]] = [{} for _ in range(_NUM_SHARDS)]
        self._asset_snaps: list[dict[str, AssetRecord]] = [{} for _ in range(_NUM_SHARDS)]

        self._entity_locks = [threading.Lock() for _ in range(_NUM_SHARDS)]
        self._entity_shards: list[dict[str, EntityRecord]] = [{} for _ in range(_NUM_SHARDS)]
        self._entity_snaps: list[dict[str, EntityRecord]] = [{} for _ in range(_NUM_SHARDS)]

        self._event_locks = [threading.Lock() for _ in range(_NUM_SHARDS)]
        self._event_shards: list[dict[str, EventContractRecord]] = [{} for _ in range(_NUM_SHARDS)]
        self._event_snaps: list[dict[str, EventContractRecord]] = [{} for _ in range(_NUM_SHARDS)]

        self._conflict_locks = [threading.Lock() for _ in range(_NUM_SHARDS)]
        self._conflict_shards: list[dict[str, SceneConflict]] = [{} for _ in range(_NUM_SHARDS)]
        self._conflict_snaps: list[dict[str, SceneConflict]] = [{} for _ in range(_NUM_SHARDS)]

        self._lease_locks = [threading.Lock() for _ in range(_NUM_SHARDS)]
        self._lease_shards: list[dict[str, SceneLease]] = [{} for _ in range(_NUM_SHARDS)]
        self._lease_snaps: list[dict[str, SceneLease]] = [{} for _ in range(_NUM_SHARDS)]
        self._spatial_lease_lock = threading.Lock()

        self._deadend_locks = [threading.Lock() for _ in range(_NUM_SHARDS)]
        self._deadend_shards: list[dict[str, SceneDeadEnd]] = [{} for _ in range(_NUM_SHARDS)]
        self._deadend_snaps: list[dict[str, SceneDeadEnd]] = [{} for _ in range(_NUM_SHARDS)]

        self._cursor_locks = [threading.Lock() for _ in range(_NUM_SHARDS)]
        self._cursor_shards: list[dict[str, int]] = [{} for _ in range(_NUM_SHARDS)]
        self._cursor_snaps: list[dict[str, int]] = [{} for _ in range(_NUM_SHARDS)]

        # 64-way sharded CoW cross-package contract & witness-card tables
        self._rcu_gen_lock = threading.Lock()
        self._rcu_gen = 0
        self._contract_locks = [threading.Lock() for _ in range(_NUM_SHARDS)]
        self._contract_shards: list[dict[str, ContractRecord]] = [{} for _ in range(_NUM_SHARDS)]
        self._contract_snaps: list[dict[str, ContractRecord]] = [{} for _ in range(_NUM_SHARDS)]

        self._witness_cursor_locks = [threading.Lock() for _ in range(_NUM_SHARDS)]
        self._witness_cursor_shards: list[dict[str, dict[str, int]]] = [{} for _ in range(_NUM_SHARDS)]
        self._witness_cursor_snaps: list[dict[str, dict[str, int]]] = [{} for _ in range(_NUM_SHARDS)]

        self._metrics_lock = threading.Lock()
        self._metrics: dict[str, int] = {
            "assets_registered": 0,
            "entities_registered": 0,
            "events_registered": 0,
            "contracts_published": 0,
            "contracts_early_cutoff": 0,
            "witness_cards_delivered": 0,
            "witness_duplicates_suppressed": 0,
            "witness_tokens_est": 0,
            "conflicts_detected": 0,
            "conflicts_resolved": 0,
            "leases_acquired": 0,
            "lease_collisions_prevented": 0,
            "deadends_recorded": 0,
            "deadends_avoided_queries": 0,
            "briefings_served": 0,
            "briefing_tokens_est": 0,
        }

    def _next_epoch(self, *, bump_step: bool = False) -> int:
        with self._epoch_lock:
            self._epoch += 1
            if bump_step:
                self._step += 1
            return self._epoch

    def current_epoch(self) -> int:
        return self._epoch

    def _inc(self, key: str, delta: int = 1) -> None:
        with self._metrics_lock:
            self._metrics[key] = self._metrics.get(key, 0) + delta

    def _conflict_id(self, kind: str, subjects: Sequence[str]) -> str:
        canonical = f"{kind}|{'|'.join(sorted(str(s) for s in subjects))}"
        return f"pconf:{sha256(canonical.encode('utf-8')).hexdigest()[:16]}"

    def _upsert_conflict(
        self,
        *,
        kind: str,
        subjects: Sequence[str],
        detail: str,
        suggestion: str = "",
        severity: str = "error",
        now: float,
    ) -> SceneConflict:
        cid = self._conflict_id(kind, subjects)
        idx = _shard_index(cid)
        epoch = self._next_epoch()
        record = SceneConflict(
            conflict_id=cid,
            kind=kind,
            status="open",
            severity=severity,
            subjects=tuple(sorted(str(s) for s in subjects)),
            detail=_bounded(detail, 260),
            suggestion=_bounded(suggestion, 200),
            epoch=epoch,
            updated_at=now,
        )
        with self._conflict_locks[idx]:
            existing = self._conflict_shards[idx].get(cid)
            is_new_open = existing is None or existing.status != "open"
            self._conflict_shards[idx][cid] = record
            self._conflict_snaps[idx] = dict(self._conflict_shards[idx])
        if is_new_open:
            self._inc("conflicts_detected")
        return record

    def _resolve_conflict(self, conflict_id: str, *, now: float) -> bool:
        idx = _shard_index(conflict_id)
        with self._conflict_locks[idx]:
            existing = self._conflict_shards[idx].get(conflict_id)
            if existing is None or existing.status == "resolved":
                return False
            epoch = self._next_epoch()
            self._conflict_shards[idx][conflict_id] = replace(
                existing,
                status="resolved",
                epoch=epoch,
                updated_at=now,
            )
            self._conflict_snaps[idx] = dict(self._conflict_shards[idx])
        self._inc("conflicts_resolved")
        return True

    def _all_assets_lockfree(self) -> dict[str, AssetRecord]:
        out: dict[str, AssetRecord] = {}
        for snap in self._asset_snaps:
            if snap:
                out.update(snap)
        return out

    def _all_entities_lockfree(self) -> dict[str, EntityRecord]:
        out: dict[str, EntityRecord] = {}
        for snap in self._entity_snaps:
            if snap:
                out.update(snap)
        return out

    def _all_conflicts_lockfree(self) -> list[SceneConflict]:
        out: list[SceneConflict] = []
        for snap in self._conflict_snaps:
            if snap:
                out.extend(snap.values())
        return out

    def rebuild_contracts_from_files(
        self,
        accepted_files: Sequence[tuple[str, str, str]],
        *,
        canonical_unit: str | None = None,
    ) -> dict[str, int]:
        """Reset asset, entity, event, and conflict tables and replay strictly from accepted files."""
        unit = normalize_scale_unit(canonical_unit or self.scene_unit, default=self.scene_unit)
        accepted_agents = {str(aid).strip() for aid, _, _ in accepted_files if str(aid).strip()}
        preserved_typed_events: list[dict[str, Any]] = []
        for idx in range(_NUM_SHARDS):
            with self._event_locks[idx]:
                for ev_name, rec in self._event_shards[idx].items():
                    for p_agent, p_role, p_schema in rec.participant_schemas:
                        if p_agent in accepted_agents and p_schema:
                            preserved_typed_events.append({
                                "agent_id": p_agent,
                                "event_name": ev_name,
                                "role": p_role,
                                "channel": rec.channel,
                                "source_file": rec.source_file,
                                "payload_schema": dict(p_schema),
                            })
        for idx in range(_NUM_SHARDS):
            with self._asset_locks[idx]:
                self._asset_shards[idx].clear()
                self._asset_snaps[idx] = {}
            with self._entity_locks[idx]:
                self._entity_shards[idx].clear()
                self._entity_snaps[idx] = {}
            with self._event_locks[idx]:
                self._event_shards[idx].clear()
                self._event_snaps[idx] = {}
            with self._conflict_locks[idx]:
                self._conflict_shards[idx].clear()
                self._conflict_snaps[idx] = {}
            with self._contract_locks[idx]:
                self._contract_shards[idx].clear()
                self._contract_snaps[idx] = {}
            with self._witness_cursor_locks[idx]:
                self._witness_cursor_shards[idx].clear()
                self._witness_cursor_snaps[idx] = {}
        replayed = 0
        active_roles: set[tuple[str, str, str]] = set()
        for agent_id, rel_path, src in accepted_files:
            aid = str(agent_id).strip()
            sync_res = sync_paprika_file_to_board(self, aid, rel_path, src, canonical_unit=unit)
            ext = sync_res.get("extracted") or {}
            for ev in ext.get("emitted_events") or {}:
                active_roles.add((aid, str(ev), "emitter"))
            for ev in ext.get("listened_events") or []:
                active_roles.add((aid, str(ev), "listener"))
            replayed += 1
        for ev_payload in preserved_typed_events:
            aid = str(ev_payload["agent_id"])
            ev_name = str(ev_payload["event_name"])
            role = str(ev_payload["role"])
            if role == "emitter" and (aid, ev_name, "emitter") not in active_roles:
                continue
            if role == "listener" and (aid, ev_name, "listener") not in active_roles:
                continue
            if role == "both" and (aid, ev_name, "emitter") not in active_roles and (aid, ev_name, "listener") not in active_roles:
                continue
            if role == "contract" and (aid, ev_name, "emitter") not in active_roles and (aid, ev_name, "listener") not in active_roles:
                continue
            self.register_event(ev_payload)
        return {"files_replayed": replayed}

    # --- 1. Asset Registry ---

    def register_asset(self, payload: dict[str, Any]) -> dict[str, Any]:
        asset_id = normalize_asset_id(payload.get("asset_id") or payload.get("id"))
        if not asset_id:
            raise ValueError("asset_id is required")
        agent_id = str(payload.get("agent_id") or payload.get("owner_agent") or "unknown").strip() or "unknown"
        kind = str(payload.get("kind") or "mesh").strip().lower()
        if kind not in _VALID_ASSET_KINDS:
            kind = "other"
        mesh_token = str(payload.get("mesh_token") or payload.get("mesh") or "").strip()
        material_token = str(payload.get("material_token") or payload.get("material") or "").strip()
        palette_token = str(payload.get("palette_token") or payload.get("palette") or "").strip()
        scale_unit = normalize_scale_unit(payload.get("scale_unit") or payload.get("unit"), default=self.scene_unit)
        source_file = _normalize_path_or_region(payload.get("source_file") or payload.get("file_path") or "")
        overwrite = bool(payload.get("overwrite", False))
        bounds_min, bounds_max = _extract_aabb(payload)

        now = self._clock()
        epoch = self._next_epoch(bump_step=True)
        idx = _shard_index(asset_id)
        record = AssetRecord(
            asset_id=asset_id,
            kind=kind,
            mesh_token=mesh_token,
            material_token=material_token,
            palette_token=palette_token,
            scale_unit=scale_unit,
            bounds_min=bounds_min,
            bounds_max=bounds_max,
            owner_agent=agent_id,
            source_file=source_file,
            epoch=epoch,
            updated_at=now,
        )
        with self._asset_locks[idx]:
            prev = self._asset_shards[idx].get(asset_id)
            self._asset_shards[idx][asset_id] = record
            self._asset_snaps[idx] = dict(self._asset_shards[idx])
        self._inc("assets_registered")

        conflicts: list[SceneConflict] = []
        # Check scene unit mismatch
        if scale_unit != self.scene_unit and scale_unit != "px":
            conflicts.append(
                self._upsert_conflict(
                    kind="unit_mismatch",
                    subjects=[f"asset:{asset_id}", f"scene_unit:{self.scene_unit}"],
                    detail=f"Asset '{asset_id}' uses scale_unit='{scale_unit}', expected scene_unit='{self.scene_unit}'.",
                    suggestion=f"Normalize '{asset_id}' dimensions to '{self.scene_unit}'.",
                    now=now,
                )
            )
        else:
            self._resolve_conflict(
                self._conflict_id("unit_mismatch", [f"asset:{asset_id}", f"scene_unit:{self.scene_unit}"]),
                now=now,
            )

        # Check cross-agent contract drift on same asset_id
        if prev is not None and prev.owner_agent != agent_id and not overwrite:
            if prev.scale_unit != scale_unit:
                conflicts.append(
                    self._upsert_conflict(
                        kind="unit_mismatch",
                        subjects=[f"asset:{asset_id}"],
                        detail=(
                            f"Asset '{asset_id}' scale_unit changed from '{prev.scale_unit}' ({prev.owner_agent}) "
                            f"to '{scale_unit}' ({agent_id})."
                        ),
                        suggestion=f"Align '{asset_id}' on a single scale_unit ('{self.scene_unit}').",
                        now=now,
                    )
                )
            drifted_tokens: list[str] = []
            if prev.mesh_token and mesh_token and prev.mesh_token != mesh_token:
                drifted_tokens.append(f"mesh:{prev.mesh_token}->{mesh_token}")
            if prev.material_token and material_token and prev.material_token != material_token:
                drifted_tokens.append(f"material:{prev.material_token}->{material_token}")
            if prev.palette_token and palette_token and prev.palette_token != palette_token:
                drifted_tokens.append(f"palette:{prev.palette_token}->{palette_token}")
            if drifted_tokens:
                conflicts.append(
                    self._upsert_conflict(
                        kind="asset_contract_drift",
                        subjects=[f"asset:{asset_id}"],
                        detail=f"Asset '{asset_id}' token drift by {agent_id}: {', '.join(drifted_tokens)}.",
                        suggestion="Coordinate via scene lease or pass overwrite=true after updating consumers.",
                        severity="warning",
                        now=now,
                    )
                )

        # Resolve any open missing_asset / asset_id_drift conflicts waiting on this asset_id
        # and re-check entities referencing this asset for unit alignment.
        entities = self._all_entities_lockfree()
        for ent in entities.values():
            if ent.asset_id == asset_id:
                self._resolve_conflict(
                    self._conflict_id("missing_asset", [f"entity:{ent.entity_id}", f"asset:{asset_id}"]),
                    now=now,
                )
                self._resolve_conflict(
                    self._conflict_id("asset_id_drift", [f"entity:{ent.entity_id}", f"asset:{asset_id}"]),
                    now=now,
                )
                if ent.scale_unit != scale_unit:
                    conflicts.append(
                        self._upsert_conflict(
                            kind="unit_mismatch",
                            subjects=[f"entity:{ent.entity_id}", f"asset:{asset_id}"],
                            detail=(
                                f"Entity '{ent.entity_id}' uses unit '{ent.scale_unit}' "
                                f"but asset '{asset_id}' uses '{scale_unit}'."
                            ),
                            suggestion=f"Use '{scale_unit}' for entity '{ent.entity_id}'.",
                            now=now,
                        )
                    )
                else:
                    self._resolve_conflict(
                        self._conflict_id("unit_mismatch", [f"entity:{ent.entity_id}", f"asset:{asset_id}"]),
                        now=now,
                    )

        return {
            "ok": True,
            "board_id": self.board_id,
            "asset": record.to_dict(),
            "conflicts": [c.to_dict() for c in conflicts],
            "epoch": epoch,
        }

    def get_assets(
        self,
        *,
        kind: str = "",
        owner_agent: str = "",
        since_epoch: int = 0,
    ) -> dict[str, Any]:
        kind_f = kind.strip().lower()
        agent_f = owner_agent.strip()
        items: list[AssetRecord] = []
        for snap in self._asset_snaps:
            for rec in snap.values():
                if rec.epoch <= since_epoch:
                    continue
                if kind_f and rec.kind != kind_f:
                    continue
                if agent_f and rec.owner_agent != agent_f:
                    continue
                items.append(rec)
        items.sort(key=lambda r: (r.epoch, r.asset_id))
        return {
            "board_id": self.board_id,
            "scene_unit": self.scene_unit,
            "epoch": self._epoch,
            "count": len(items),
            "assets": [r.to_dict() for r in items],
        }

    # --- 2. Entity & Spatial Bounds Registry ---

    def register_entity(self, payload: dict[str, Any]) -> dict[str, Any]:
        entity_id = normalize_entity_id(payload.get("entity_id") or payload.get("id"))
        if not entity_id:
            raise ValueError("entity_id is required")
        asset_id = normalize_asset_id(payload.get("asset_id") or "")
        agent_id = str(payload.get("agent_id") or payload.get("owner_agent") or "unknown").strip() or "unknown"
        region = _normalize_path_or_region(payload.get("region") or "world") or "world"
        layer = str(payload.get("layer") or "solid").strip().lower()
        if layer not in _VALID_ENTITY_LAYERS:
            layer = "other"
        scale_unit = normalize_scale_unit(payload.get("scale_unit") or payload.get("unit"), default=self.scene_unit)
        allow_overlap = bool(payload.get("allow_overlap", False))
        source_file = _normalize_path_or_region(payload.get("source_file") or payload.get("file_path") or "")
        bounds_min, bounds_max = _extract_aabb(payload)

        now = self._clock()
        epoch = self._next_epoch(bump_step=True)
        idx = _shard_index(entity_id)
        record = EntityRecord(
            entity_id=entity_id,
            asset_id=asset_id,
            region=region,
            layer=layer,
            scale_unit=scale_unit,
            bounds_min=bounds_min,
            bounds_max=bounds_max,
            allow_overlap=allow_overlap,
            owner_agent=agent_id,
            source_file=source_file,
            epoch=epoch,
            updated_at=now,
        )
        with self._entity_locks[idx]:
            prev_record = self._entity_shards[idx].get(entity_id)
            self._entity_shards[idx][entity_id] = record
            self._entity_snaps[idx] = dict(self._entity_shards[idx])
        self._inc("entities_registered")

        # Resolve stale asset conflicts from the entity's previous asset_id when updated
        if prev_record is not None and prev_record.asset_id and prev_record.asset_id != asset_id:
            for stale_kind in ("missing_asset", "asset_id_drift", "unit_mismatch"):
                self._resolve_conflict(
                    self._conflict_id(stale_kind, [f"entity:{entity_id}", f"asset:{prev_record.asset_id}"]),
                    now=now,
                )

        conflicts: list[SceneConflict] = []
        assets = self._all_assets_lockfree()

        # Check asset existence / drift / unit mismatch
        if asset_id:
            asset = assets.get(asset_id)
            if asset is None:
                drifted = find_drifted_asset_match(asset_id, sorted(assets.keys()))
                if drifted is not None:
                    conflicts.append(
                        self._upsert_conflict(
                            kind="asset_id_drift",
                            subjects=[f"entity:{entity_id}", f"asset:{asset_id}"],
                            detail=(
                                f"Entity '{entity_id}' references unknown asset_id '{asset_id}', "
                                f"which resembles registered asset '{drifted}'."
                            ),
                            suggestion=f"Use registered asset_id '{drifted}' or register '{asset_id}'.",
                            now=now,
                        )
                    )
                else:
                    conflicts.append(
                        self._upsert_conflict(
                            kind="missing_asset",
                            subjects=[f"entity:{entity_id}", f"asset:{asset_id}"],
                            detail=f"Entity '{entity_id}' references unregistered asset_id '{asset_id}'.",
                            suggestion=f"Register '{asset_id}' via POST /paprika/asset before spawning.",
                            now=now,
                        )
                    )
            else:
                self._resolve_conflict(
                    self._conflict_id("missing_asset", [f"entity:{entity_id}", f"asset:{asset_id}"]),
                    now=now,
                )
                self._resolve_conflict(
                    self._conflict_id("asset_id_drift", [f"entity:{entity_id}", f"asset:{asset_id}"]),
                    now=now,
                )
                if asset.scale_unit != scale_unit:
                    conflicts.append(
                        self._upsert_conflict(
                            kind="unit_mismatch",
                            subjects=[f"entity:{entity_id}", f"asset:{asset_id}"],
                            detail=(
                                f"Entity '{entity_id}' uses scale_unit='{scale_unit}', "
                                f"but asset '{asset_id}' uses '{asset.scale_unit}'."
                            ),
                            suggestion=f"Align entity '{entity_id}' to '{asset.scale_unit}'.",
                            now=now,
                        )
                    )
                else:
                    self._resolve_conflict(
                        self._conflict_id("unit_mismatch", [f"entity:{entity_id}", f"asset:{asset_id}"]),
                        now=now,
                    )

        # Check entity scale_unit against scene_unit
        if scale_unit != self.scene_unit and scale_unit != "px":
            conflicts.append(
                self._upsert_conflict(
                    kind="unit_mismatch",
                    subjects=[f"entity:{entity_id}", f"scene_unit:{self.scene_unit}"],
                    detail=f"Entity '{entity_id}' uses scale_unit='{scale_unit}', expected scene_unit='{self.scene_unit}'.",
                    suggestion=f"Convert entity '{entity_id}' bounds to '{self.scene_unit}'.",
                    now=now,
                )
            )
        else:
            self._resolve_conflict(
                self._conflict_id("unit_mismatch", [f"entity:{entity_id}", f"scene_unit:{self.scene_unit}"]),
                now=now,
            )

        # Check 3D AABB spatial overlaps against all other entities
        other_entities = self._all_entities_lockfree()
        for other_id, other in other_entities.items():
            if other_id == entity_id:
                continue
            pair_cid = self._conflict_id("spatial_overlap", [f"entity:{entity_id}", f"entity:{other_id}"])
            should_check = (
                layer == "solid"
                and other.layer == "solid"
                and not allow_overlap
                and not other.allow_overlap
                and bounds_min is not None
                and bounds_max is not None
                and other.bounds_min is not None
                and other.bounds_max is not None
            )
            if not should_check:
                self._resolve_conflict(pair_cid, now=now)
                continue
            assert bounds_min is not None and bounds_max is not None
            assert other.bounds_min is not None and other.bounds_max is not None
            overlap = compute_aabb_overlap(
                bounds_min,
                bounds_max,
                other.bounds_min,
                other.bounds_max,
                a_unit=scale_unit,
                b_unit=other.scale_unit,
            )
            if overlap is not None:
                vol, extents = overlap
                conflicts.append(
                    self._upsert_conflict(
                        kind="spatial_overlap",
                        subjects=[f"entity:{entity_id}", f"entity:{other_id}"],
                        detail=(
                            f"Solid entities '{entity_id}' ({agent_id}) and '{other_id}' ({other.owner_agent}) "
                            f"overlap by {vol} m^3 (extents={extents})."
                        ),
                        suggestion=f"Separate '{entity_id}' and '{other_id}' AABBs or mark non-solid/allow_overlap.",
                        now=now,
                    )
                )
            else:
                self._resolve_conflict(pair_cid, now=now)

        return {
            "ok": True,
            "board_id": self.board_id,
            "entity": record.to_dict(),
            "conflicts": [c.to_dict() for c in conflicts],
            "epoch": epoch,
        }

    def get_entities(
        self,
        *,
        region: str = "",
        layer: str = "",
        asset_id: str = "",
        owner_agent: str = "",
        since_epoch: int = 0,
    ) -> dict[str, Any]:
        reg_f = _normalize_path_or_region(region)
        layer_f = layer.strip().lower()
        asset_f = normalize_asset_id(asset_id)
        agent_f = owner_agent.strip()
        items: list[EntityRecord] = []
        for snap in self._entity_snaps:
            for rec in snap.values():
                if rec.epoch <= since_epoch:
                    continue
                if reg_f and rec.region != reg_f:
                    continue
                if layer_f and rec.layer != layer_f:
                    continue
                if asset_f and rec.asset_id != asset_f:
                    continue
                if agent_f and rec.owner_agent != agent_f:
                    continue
                items.append(rec)
        items.sort(key=lambda r: (r.epoch, r.entity_id))
        return {
            "board_id": self.board_id,
            "epoch": self._epoch,
            "count": len(items),
            "entities": [r.to_dict() for r in items],
        }

    # --- 3. Event / State-Machine Contract Registry ---

    def register_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        event_name = normalize_event_name(payload.get("event_name") or payload.get("name"))
        if not event_name:
            raise ValueError("event_name is required")
        agent_id = str(payload.get("agent_id") or payload.get("owner_agent") or "unknown").strip() or "unknown"
        channel = str(payload.get("channel") or "gameplay").strip().lower()
        if channel not in _VALID_EVENT_CHANNELS:
            channel = "other"
        role = str(payload.get("role") or "contract").strip().lower()
        if role not in _VALID_EVENT_ROLES:
            raise ValueError(f"invalid event role: {role!r}")
        source_file = _normalize_path_or_region(payload.get("source_file") or payload.get("file_path") or "")

        raw_schema = payload.get("payload_schema") or payload.get("schema") or {}
        if not isinstance(raw_schema, dict):
            raise ValueError("payload_schema must be an object mapping field names to type names")
        in_schema: dict[str, str] = {}
        for k, v in raw_schema.items():
            fk = str(k or "").strip()
            if fk:
                in_schema[fk] = normalize_type_name(v)

        raw_req = payload.get("required_fields")
        if raw_req is None:
            in_required: set[str] = set(in_schema.keys()) if role in ("emitter", "both", "contract") else set()
        elif isinstance(raw_req, (list, tuple, set)):
            in_required = {str(x).strip() for x in raw_req if str(x).strip()}
        else:
            raise ValueError("required_fields must be a list of field names")

        now = self._clock()
        epoch = self._next_epoch(bump_step=True)
        idx = _shard_index(event_name)

        schema_mismatch_reasons: list[str] = []
        conflicts: list[SceneConflict] = []
        with self._event_locks[idx]:
            existing = self._event_shards[idx].get(event_name)
            if existing is None:
                merged_schema = dict(in_schema)
                merged_req = set(in_required)
                emitters = {agent_id} if role in ("emitter", "both") else set()
                listeners = {agent_id} if role in ("listener", "both") else set()
                owner = agent_id
                participants: dict[tuple[str, str], dict[str, str]] = {}
            else:
                merged_schema = existing.schema_dict()
                merged_req = set(existing.required_fields)
                emitters = set(existing.emitters)
                listeners = set(existing.listeners)
                owner = existing.owner_agent
                participants = {
                    (p_agent, p_role): dict(p_schema)
                    for p_agent, p_role, p_schema in existing.participant_schemas
                }
                if role in ("emitter", "both"):
                    emitters.add(agent_id)
                if role in ("listener", "both"):
                    listeners.add(agent_id)

            if role == "both":
                for prev_role in ("emitter", "listener", "contract"):
                    participants.pop((agent_id, prev_role), None)
                if in_schema or (agent_id, "both") not in participants:
                    participants[(agent_id, "both")] = dict(in_schema)
            elif (agent_id, "both") in participants:
                if in_schema:
                    participants[(agent_id, "both")] = dict(in_schema)
            elif in_schema or (agent_id, role) not in participants:
                participants[(agent_id, role)] = dict(in_schema)
            merged_req.update(in_required)

            # Rebuild merged schema and check ALL participants symmetrically
            # (catches emitter-first and listener-first missing fields and type conflicts,
            # and never clears a mismatch while an incompatible participant remains).
            rebuilt_schema: dict[str, str] = {}
            field_types: dict[str, tuple[str, str]] = {}  # field -> (concrete_type, agent_id)
            emitter_entries: list[tuple[str, dict[str, str]]] = []
            listener_entries: list[tuple[str, dict[str, str]]] = []

            for (p_agent, p_role), p_schema in sorted(participants.items()):
                if p_role in ("emitter", "both"):
                    emitter_entries.append((p_agent, p_schema))
                if p_role in ("listener", "both"):
                    listener_entries.append((p_agent, p_schema))
                for field, ftype in p_schema.items():
                    if field not in rebuilt_schema or rebuilt_schema[field] in ("any", "unknown"):
                        rebuilt_schema[field] = ftype
                    if ftype not in ("any", "unknown"):
                        prev_t = field_types.get(field)
                        if prev_t is None:
                            field_types[field] = (ftype, p_agent)
                        elif prev_t[0] != ftype:
                            schema_mismatch_reasons.append(
                                f"field '{field}' type mismatch: '{prev_t[0]}' ({prev_t[1]}) vs '{ftype}' ({p_agent})"
                            )

            for em_agent, em_schema in emitter_entries:
                if not em_schema:
                    continue
                if merged_req:
                    missing_req = sorted(f for f in merged_req if f not in em_schema)
                    if missing_req:
                        schema_mismatch_reasons.append(
                            f"emitter {em_agent} omits required fields {missing_req}"
                        )
                for ls_agent, ls_schema in listener_entries:
                    if not ls_schema:
                        continue
                    missing_ls = sorted(f for f in ls_schema if f not in em_schema)
                    if missing_ls:
                        schema_mismatch_reasons.append(
                            f"emitter {em_agent} omits field(s) {missing_ls} expected by listener {ls_agent}"
                        )

            participant_tuple = tuple(
                (p_agent, p_role, tuple(sorted(p_schema.items())))
                for (p_agent, p_role), p_schema in sorted(participants.items())
            )

            record = EventContractRecord(
                event_name=event_name,
                channel=channel if existing is None else existing.channel,
                payload_schema=tuple(sorted(rebuilt_schema.items())),
                required_fields=tuple(sorted(merged_req)),
                emitters=tuple(sorted(emitters)),
                listeners=tuple(sorted(listeners)),
                owner_agent=owner,
                source_file=source_file or (existing.source_file if existing else ""),
                epoch=epoch,
                updated_at=now,
                participant_schemas=participant_tuple,
            )
            self._event_shards[idx][event_name] = record
            self._event_snaps[idx] = dict(self._event_shards[idx])

            # Update dangling_subscriber and payload_schema_mismatch conflicts under the event shard lock
            # so concurrent listener + emitter registrations cannot race and leave stale open conflicts.
            if record.listeners and not record.emitters:
                existing_emitters = sorted(
                    ev_name
                    for snap in self._event_snaps
                    for ev_name, ev_rec in snap.items()
                    if ev_rec.emitters and ev_name != event_name
                )
                if existing_emitters:
                    sugg = (
                        f"Register an emitter for '{event_name}' or align event name with an existing "
                        f"emitter on the board: {existing_emitters[:8]}."
                    )
                else:
                    sugg = f"Register an emitter for '{event_name}' or align event name with an existing emitter."
                conflicts.append(
                    self._upsert_conflict(
                        kind="dangling_subscriber",
                        subjects=[f"event:{event_name}"],
                        detail=(
                            f"Event '{event_name}' has listener(s) {list(record.listeners)} but 0 registered emitters."
                        ),
                        suggestion=sugg,
                        now=now,
                    )
                )
            elif record.emitters:
                self._resolve_conflict(
                    self._conflict_id("dangling_subscriber", [f"event:{event_name}"]),
                    now=now,
                )

            if schema_mismatch_reasons:
                conflicts.append(
                    self._upsert_conflict(
                        kind="payload_schema_mismatch",
                        subjects=[f"event:{event_name}"],
                        detail=f"Event '{event_name}' payload mismatch: {'; '.join(schema_mismatch_reasons)}.",
                        suggestion=f"Align payload_schema for '{event_name}' to {dict(record.payload_schema)}.",
                        now=now,
                    )
                )
            else:
                self._resolve_conflict(
                    self._conflict_id("payload_schema_mismatch", [f"event:{event_name}"]),
                    now=now,
                )
        self._inc("events_registered")

        return {
            "ok": True,
            "board_id": self.board_id,
            "event": record.to_dict(),
            "conflicts": [c.to_dict() for c in conflicts],
            "epoch": epoch,
        }

    def get_events(
        self,
        *,
        channel: str = "",
        dangling_only: bool = False,
        since_epoch: int = 0,
    ) -> dict[str, Any]:
        ch_f = channel.strip().lower()
        items: list[EventContractRecord] = []
        for snap in self._event_snaps:
            for rec in snap.values():
                if rec.epoch <= since_epoch:
                    continue
                if ch_f and rec.channel != ch_f:
                    continue
                if dangling_only and not (rec.listeners and not rec.emitters):
                    continue
                items.append(rec)
        items.sort(key=lambda r: (r.epoch, r.event_name))
        return {
            "board_id": self.board_id,
            "epoch": self._epoch,
            "count": len(items),
            "events": [r.to_dict() for r in items],
        }

    def get_conflicts(
        self,
        *,
        kind: str = "",
        status: str = "open",
        since_epoch: int = 0,
    ) -> dict[str, Any]:
        kind_f = kind.strip().lower()
        status_f = status.strip().lower()
        items: list[SceneConflict] = []
        for rec in self._all_conflicts_lockfree():
            if rec.epoch <= since_epoch:
                continue
            if kind_f and rec.kind != kind_f:
                continue
            if status_f and status_f != "all" and rec.status != status_f:
                continue
            items.append(rec)
        items.sort(key=lambda r: (r.epoch, r.conflict_id))
        return {
            "board_id": self.board_id,
            "epoch": self._epoch,
            "count": len(items),
            "conflicts": [r.to_dict() for r in items],
        }

    # --- 4. O(1) Scene-Region & Symbol Leases ---

    def acquire_lease(self, payload: dict[str, Any]) -> dict[str, Any]:
        agent_id = str(payload.get("agent_id") or "").strip()
        if not agent_id:
            raise ValueError("agent_id is required")
        lease_key, region, symbol = normalize_scene_lease_key(
            str(payload.get("region_or_file") or payload.get("region") or payload.get("file_path") or ""),
            str(payload.get("entity_or_symbol") or payload.get("entity_id") or payload.get("symbol") or ""),
            lease_key=str(payload.get("lease_key") or ""),
        )
        if not lease_key:
            raise ValueError("region_or_file or entity_or_symbol is required")
        ttl_s = _clamp_float(
            payload.get("ttl_s"),
            default=DEFAULT_LEASE_TTL_S,
            minimum=MIN_LEASE_TTL_S,
            maximum=MAX_LEASE_TTL_S,
        )
        supplied_token = str(payload.get("lease_token") or "").strip()
        bmin, bmax = _extract_aabb(payload)
        scale_unit = normalize_scale_unit(payload.get("scale_unit"), default=self.scene_unit)
        raw_scope = str(payload.get("scope_kind") or "").strip().lower()
        explicit_scope = raw_scope in ("spatial", "file", "event_channel", "symbol")
        if explicit_scope:
            scope_kind = raw_scope
        elif bmin is not None and bmax is not None:
            scope_kind = "spatial"
        else:
            scope_kind = "symbol"

        now = self._clock()
        idx = _shard_index(lease_key)
        needs_cross_shard_guard = (bmin is not None and bmax is not None) or scope_kind in ("file", "event_channel")
        guard = self._spatial_lease_lock if needs_cross_shard_guard else nullcontext()

        with guard:
            # Cross-shard spatial AABB and scope-aware collision check against active peer leases.
            if bmin is not None and bmax is not None:
                for snap in self._lease_snaps:
                    for other in snap.values():
                        if not other.is_active(now) or other.agent_id == agent_id:
                            continue
                        if other.lease_key == lease_key:
                            continue
                        if other.bounds_min is not None and other.bounds_max is not None:
                            ov = compute_aabb_overlap(
                                bmin,
                                bmax,
                                other.bounds_min,
                                other.bounds_max,
                                a_unit=scale_unit,
                                b_unit=other.scale_unit,
                            )
                            if ov is not None:
                                vol, extents = ov
                                self._inc("lease_collisions_prevented")
                                return {
                                    "ok": True,
                                    "acquired": False,
                                    "collision": True,
                                    "collision_kind": "spatial_aabb",
                                    "overlap_volume_m3": vol,
                                    "overlap_extents": list(extents),
                                    "board_id": self.board_id,
                                    "lease_key": lease_key,
                                    "conflicting_lease_key": other.lease_key,
                                    "held_by": other.agent_id,
                                    "ttl_remaining_s": round(max(0.0, other.expires_at - now), 3),
                                    "epoch": other.epoch,
                                }
            elif scope_kind in ("file", "event_channel"):
                for snap in self._lease_snaps:
                    for other in snap.values():
                        if not other.is_active(now) or other.agent_id == agent_id:
                            continue
                        if other.lease_key == lease_key or other.scope_kind != scope_kind:
                            continue
                        same_scope = (
                            (scope_kind == "file" and region and other.region_or_file == region)
                            or (scope_kind == "event_channel" and symbol and other.entity_or_symbol == symbol)
                        )
                        if same_scope:
                            self._inc("lease_collisions_prevented")
                            return {
                                "ok": True,
                                "acquired": False,
                                "collision": True,
                                "collision_kind": f"scope_{scope_kind}",
                                "board_id": self.board_id,
                                "lease_key": lease_key,
                                "conflicting_lease_key": other.lease_key,
                                "held_by": other.agent_id,
                                "ttl_remaining_s": round(max(0.0, other.expires_at - now), 3),
                                "epoch": other.epoch,
                            }

            with self._lease_locks[idx]:
                existing = self._lease_shards[idx].get(lease_key)
                if existing is not None and existing.is_active(now):
                    if existing.agent_id != agent_id:
                        self._inc("lease_collisions_prevented")
                        return {
                            "ok": True,
                            "acquired": False,
                            "collision": True,
                            "collision_kind": "exact_key",
                            "board_id": self.board_id,
                            "lease_key": lease_key,
                            "held_by": existing.agent_id,
                            "ttl_remaining_s": round(max(0.0, existing.expires_at - now), 3),
                            "epoch": existing.epoch,
                        }
                    # Same agent re-acquiring: require matching lease_token to return token;
                    # never leak lease_token on unauthenticated renewal.
                    if supplied_token and hmac.compare_digest(existing.lease_token, supplied_token):
                        epoch = self._next_epoch()
                        renewed_scope = scope_kind if (explicit_scope or bmin is not None) else existing.scope_kind
                        renewed = replace(
                            existing,
                            expires_at=now + ttl_s,
                            epoch=epoch,
                            scope_kind=renewed_scope,
                            bounds_min=bmin if bmin is not None else existing.bounds_min,
                            bounds_max=bmax if bmax is not None else existing.bounds_max,
                            scale_unit=scale_unit if bmin is not None else existing.scale_unit,
                        )
                        self._lease_shards[idx][lease_key] = renewed
                        self._lease_snaps[idx] = dict(self._lease_shards[idx])
                        return {
                            "ok": True,
                            "acquired": True,
                            "renewed": True,
                            "board_id": self.board_id,
                            "lease_key": lease_key,
                            "lease_token": renewed.lease_token,
                            "lease": renewed.to_public_dict(now),
                            "epoch": epoch,
                        }
                    return {
                        "ok": True,
                        "acquired": False,
                        "collision": False,
                        "reason": "already_held_by_agent_token_required",
                        "board_id": self.board_id,
                        "lease_key": lease_key,
                        "held_by": existing.agent_id,
                        "ttl_remaining_s": round(max(0.0, existing.expires_at - now), 3),
                        "epoch": existing.epoch,
                    }

                # Free or expired -> grant new lease
                epoch = self._next_epoch()
                token = secrets.token_hex(16)
                lease = SceneLease(
                    lease_key=lease_key,
                    region_or_file=region,
                    entity_or_symbol=symbol,
                    agent_id=agent_id,
                    lease_token=token,
                    acquired_at=now,
                    expires_at=now + ttl_s,
                    epoch=epoch,
                    scope_kind=scope_kind,
                    bounds_min=bmin,
                    bounds_max=bmax,
                    scale_unit=scale_unit,
                )
                self._lease_shards[idx][lease_key] = lease
                self._lease_snaps[idx] = dict(self._lease_shards[idx])
        self._inc("leases_acquired")
        return {
            "ok": True,
            "acquired": True,
            "renewed": False,
            "board_id": self.board_id,
            "lease_key": lease_key,
            "lease_token": token,
            "lease": lease.to_public_dict(now),
            "epoch": epoch,
        }

    def renew_lease(self, payload: dict[str, Any]) -> dict[str, Any]:
        lease_key, _, _ = normalize_scene_lease_key(
            str(payload.get("region_or_file") or payload.get("region") or payload.get("file_path") or ""),
            str(payload.get("entity_or_symbol") or payload.get("entity_id") or payload.get("symbol") or ""),
            lease_key=str(payload.get("lease_key") or ""),
        )
        if not lease_key:
            raise ValueError("lease_key or region_or_file/entity_or_symbol is required")
        supplied_token = str(payload.get("lease_token") or "").strip()
        force = bool(payload.get("force", False))
        ttl_s = _clamp_float(
            payload.get("ttl_s"),
            default=DEFAULT_LEASE_TTL_S,
            minimum=MIN_LEASE_TTL_S,
            maximum=MAX_LEASE_TTL_S,
        )
        now = self._clock()
        idx = _shard_index(lease_key)
        with self._lease_locks[idx]:
            existing = self._lease_shards[idx].get(lease_key)
            if existing is None or not existing.is_active(now):
                return {"ok": True, "renewed": False, "reason": "not_found_or_expired", "lease_key": lease_key}
            if not force and (not supplied_token or not hmac.compare_digest(existing.lease_token, supplied_token)):
                return {"ok": True, "renewed": False, "reason": "invalid_lease_token", "lease_key": lease_key}
            epoch = self._next_epoch()
            renewed = replace(existing, expires_at=now + ttl_s, epoch=epoch)
            self._lease_shards[idx][lease_key] = renewed
            self._lease_snaps[idx] = dict(self._lease_shards[idx])
        return {
            "ok": True,
            "renewed": True,
            "board_id": self.board_id,
            "lease_key": lease_key,
            "lease": renewed.to_public_dict(now),
            "epoch": epoch,
        }

    def release_lease(self, payload: dict[str, Any]) -> dict[str, Any]:
        lease_key, _, _ = normalize_scene_lease_key(
            str(payload.get("region_or_file") or payload.get("region") or payload.get("file_path") or ""),
            str(payload.get("entity_or_symbol") or payload.get("entity_id") or payload.get("symbol") or ""),
            lease_key=str(payload.get("lease_key") or ""),
        )
        if not lease_key:
            raise ValueError("lease_key or region_or_file/entity_or_symbol is required")
        supplied_token = str(payload.get("lease_token") or "").strip()
        force = bool(payload.get("force", False))
        now = self._clock()
        idx = _shard_index(lease_key)
        with self._lease_locks[idx]:
            existing = self._lease_shards[idx].get(lease_key)
            if existing is None:
                return {"ok": True, "released": False, "reason": "not_found", "lease_key": lease_key}
            if existing.is_active(now) and not force:
                if not supplied_token or not hmac.compare_digest(existing.lease_token, supplied_token):
                    return {"ok": True, "released": False, "reason": "invalid_lease_token", "lease_key": lease_key}
            del self._lease_shards[idx][lease_key]
            self._lease_snaps[idx] = dict(self._lease_shards[idx])
        return {"ok": True, "released": True, "board_id": self.board_id, "lease_key": lease_key}

    def get_leases(
        self,
        *,
        agent_id: str = "",
        exclude_agent: str = "",
        region_or_file: str = "",
        since_epoch: int = 0,
    ) -> dict[str, Any]:
        now = self._clock()
        agent_f = agent_id.strip()
        excl_f = exclude_agent.strip()
        reg_f = _normalize_path_or_region(region_or_file)
        items: list[SceneLease] = []
        for snap in self._lease_snaps:
            for lease in snap.values():
                if not lease.is_active(now):
                    continue
                if lease.epoch <= since_epoch:
                    continue
                if agent_f and lease.agent_id != agent_f:
                    continue
                if excl_f and lease.agent_id == excl_f:
                    continue
                if reg_f and lease.region_or_file != reg_f:
                    continue
                items.append(lease)
        items.sort(key=lambda r: (r.epoch, r.lease_key))
        return {
            "board_id": self.board_id,
            "epoch": self._epoch,
            "count": len(items),
            "leases": [r.to_public_dict(now) for r in items],
        }

    # --- 5. Decaying Dead-End Repulsion ---

    def record_deadend(self, payload: dict[str, Any]) -> dict[str, Any]:
        agent_id = str(payload.get("agent_id") or "unknown").strip() or "unknown"
        kind = str(payload.get("kind") or "bun_test").strip().lower()
        region_or_file = _normalize_path_or_region(payload.get("region_or_file") or payload.get("file_path") or "")
        entity_or_symbol = str(payload.get("entity_or_symbol") or payload.get("symbol") or "").strip().lower()
        raw_digest = str(payload.get("digest") or payload.get("error_output") or "")
        raw_summary = str(payload.get("summary") or "")
        fp, summary = normalize_scene_deadend_digest(raw_digest, kind=kind, summary=raw_summary)
        if not fp:
            return {
                "ok": True,
                "recorded": False,
                "reason": "non_failure_or_empty_digest",
                "board_id": self.board_id,
            }
        ttl_s = _clamp_float(payload.get("ttl_s"), default=DEFAULT_DEADEND_TTL_S, minimum=1.0, maximum=86400.0)
        hl_s = _clamp_float(payload.get("half_life_s"), default=DEFAULT_DEADEND_HALF_LIFE_S, minimum=0.0, maximum=86400.0)
        hl_steps = _clamp_float(
            payload.get("half_life_steps"),
            default=DEFAULT_DEADEND_HALF_LIFE_STEPS,
            minimum=0.0,
            maximum=1000.0,
        )
        base_w = _clamp_float(
            payload.get("weight"),
            default=1.0,
            minimum=DEFAULT_DEADEND_MIN_WEIGHT,
            maximum=DEFAULT_DEADEND_MAX_WEIGHT,
        )
        now = self._clock()
        epoch = self._next_epoch(bump_step=True)
        step = self._step
        idx = _shard_index(fp)

        with self._deadend_locks[idx]:
            existing = self._deadend_shards[idx].get(fp)
            if existing is not None:
                hits = existing.hits + 1
                new_weight = min(DEFAULT_DEADEND_MAX_WEIGHT, max(existing.base_weight, base_w) + 0.25)
            else:
                hits = 1
                new_weight = base_w
            rec = SceneDeadEnd(
                digest=fp,
                kind=kind,
                region_or_file=region_or_file,
                entity_or_symbol=entity_or_symbol,
                summary=summary,
                agent_id=agent_id,
                recorded_at=now,
                ttl_s=ttl_s,
                half_life_s=hl_s,
                half_life_steps=hl_steps,
                base_weight=new_weight,
                recorded_step=step,
                hits=hits,
                epoch=epoch,
            )
            self._deadend_shards[idx][fp] = rec
            self._deadend_snaps[idx] = dict(self._deadend_shards[idx])
        self._inc("deadends_recorded")
        return {
            "ok": True,
            "recorded": True,
            "board_id": self.board_id,
            "deadend": rec.to_dict(now, step),
            "epoch": epoch,
        }

    def invalidate_deadends(self, payload: dict[str, Any]) -> dict[str, Any]:
        digest = str(payload.get("digest") or "").strip()
        reg_f = _normalize_path_or_region(payload.get("region_or_file") or payload.get("file_path") or "")
        sym_f = str(payload.get("entity_or_symbol") or payload.get("symbol") or "").strip().lower()
        removed = 0
        if digest:
            idx = _shard_index(digest)
            with self._deadend_locks[idx]:
                if digest in self._deadend_shards[idx]:
                    del self._deadend_shards[idx][digest]
                    self._deadend_snaps[idx] = dict(self._deadend_shards[idx])
                    removed = 1
            return {"ok": True, "removed": removed, "board_id": self.board_id}
        for idx in range(_NUM_SHARDS):
            with self._deadend_locks[idx]:
                to_del = [
                    k for k, rec in self._deadend_shards[idx].items()
                    if (not reg_f or rec.region_or_file == reg_f)
                    and (not sym_f or rec.entity_or_symbol == sym_f)
                ]
                for k in to_del:
                    del self._deadend_shards[idx][k]
                if to_del:
                    self._deadend_snaps[idx] = dict(self._deadend_shards[idx])
                    removed += len(to_del)
        return {"ok": True, "removed": removed, "board_id": self.board_id}

    def get_deadends(
        self,
        *,
        region_or_file: str = "",
        entity_or_symbol: str = "",
        kind: str = "",
        min_weight: float | None = None,
        since_epoch: int = 0,
    ) -> dict[str, Any]:
        now = self._clock()
        step = self._step
        threshold = DEFAULT_DEADEND_MIN_WEIGHT if min_weight is None else max(0.0, float(min_weight))
        reg_f = _normalize_path_or_region(region_or_file)
        sym_f = entity_or_symbol.strip().lower()
        kind_f = kind.strip().lower()
        items: list[tuple[float, SceneDeadEnd]] = []
        for snap in self._deadend_snaps:
            for rec in snap.values():
                if rec.epoch <= since_epoch:
                    continue
                if reg_f and rec.region_or_file and rec.region_or_file != reg_f:
                    continue
                if sym_f and rec.entity_or_symbol and rec.entity_or_symbol != sym_f:
                    continue
                if kind_f and rec.kind != kind_f:
                    continue
                w = rec.effective_weight(now, step)
                if w < threshold:
                    continue
                items.append((w, rec))
        items.sort(key=lambda pair: (-pair[0], -pair[1].epoch))
        if items:
            self._inc("deadends_avoided_queries")
        return {
            "board_id": self.board_id,
            "epoch": self._epoch,
            "count": len(items),
            "deadends": [rec.to_dict(now, step) for _, rec in items],
        }

    # --- 6. Compact Bounded-Token Delta Briefing ---

    def get_briefing(
        self,
        *,
        agent_id: str = "",
        since_epoch: int | None = None,
        max_tokens: int = DEFAULT_PAPRIKA_BRIEFING_MAX_TOKENS,
        region: str = "",
        peek: bool = False,
    ) -> dict[str, Any]:
        agent = str(agent_id or "").strip()
        reg_f = _normalize_path_or_region(region)
        max_tok = max(32, min(MAX_PAPRIKA_BRIEFING_MAX_TOKENS, int(max_tokens)))
        char_budget = max_tok * 4

        if since_epoch is None and agent:
            c_idx = _shard_index(agent)
            cursor = self._cursor_snaps[c_idx].get(agent, 0)
        else:
            cursor = max(0, int(since_epoch or 0))

        now = self._clock()
        step = self._step
        current_ep = self._epoch

        # Gather delta entries lock-free, prioritized by coordination criticality.
        sections: list[tuple[int, str]] = []  # (epoch, formatted_line)

        # 1. Open conflicts (highest priority — always show open conflicts newer than cursor)
        open_conflicts = [
            c for c in self._all_conflicts_lockfree()
            if c.status == "open" and c.epoch > cursor
        ]
        open_conflicts.sort(key=lambda c: (c.epoch, c.conflict_id))
        for c in open_conflicts:
            sections.append((c.epoch, f"[CONFLICT:{c.kind}] {c.detail} Fix: {c.suggestion}"))

        # 2. Changed assets
        assets = [
            a for a in self._all_assets_lockfree().values()
            if a.epoch > cursor and a.owner_agent != agent
        ]
        assets.sort(key=lambda a: (a.epoch, a.asset_id))
        for a in assets:
            toks = "/".join(t for t in (a.mesh_token, a.material_token, a.palette_token) if t)
            sections.append((
                a.epoch,
                f"[ASSET] {a.asset_id} ({a.kind}, unit={a.scale_unit}{', ' + toks if toks else ''}) by {a.owner_agent}",
            ))

        # 3. Changed entities & bounds
        entities = [
            e for e in self._all_entities_lockfree().values()
            if e.epoch > cursor and e.owner_agent != agent and (not reg_f or e.region == reg_f)
        ]
        entities.sort(key=lambda e: (e.epoch, e.entity_id))
        for e in entities:
            b_str = f"bounds={list(e.bounds_min)}..{list(e.bounds_max)}" if e.bounds_min and e.bounds_max else "no-bounds"
            sections.append((
                e.epoch,
                f"[ENTITY] {e.entity_id} asset={e.asset_id or 'none'} layer={e.layer} unit={e.scale_unit} {b_str} by {e.owner_agent}",
            ))

        # 4. Event contracts
        events: list[EventContractRecord] = []
        for snap in self._event_snaps:
            for ev in snap.values():
                if ev.epoch > cursor:
                    events.append(ev)
        events.sort(key=lambda ev: (ev.epoch, ev.event_name))
        for ev in events:
            schema_str = ",".join(f"{k}:{v}" for k, v in ev.payload_schema)
            sections.append((
                ev.epoch,
                f"[EVENT:{ev.channel}] {ev.event_name}({schema_str}) emitters={list(ev.emitters)} listeners={list(ev.listeners)}",
            ))

        # 5. Active peer leases
        leases: list[SceneLease] = []
        for snap in self._lease_snaps:
            for ls in snap.values():
                if ls.is_active(now) and ls.agent_id != agent and ls.epoch > cursor:
                    leases.append(ls)
        leases.sort(key=lambda ls: (ls.epoch, ls.lease_key))
        for ls in leases:
            sections.append((
                ls.epoch,
                f"[LEASE] {ls.lease_key} held by {ls.agent_id} ({round(max(0.0, ls.expires_at - now), 1)}s left)",
            ))

        # 6. Active dead-ends
        deadends: list[tuple[float, SceneDeadEnd]] = []
        for snap in self._deadend_snaps:
            for de in snap.values():
                if de.epoch > cursor:
                    w = de.effective_weight(now, step)
                    if w >= DEFAULT_DEADEND_MIN_WEIGHT:
                        deadends.append((w, de))
        deadends.sort(key=lambda pair: (-pair[0], pair[1].epoch))
        for w, de in deadends:
            sections.append((
                de.epoch,
                f"[DEADEND:{de.kind} w={w:.2f}] {de.region_or_file or de.entity_or_symbol}: {de.summary}",
            ))

        lines: list[str] = []
        used = 0
        max_included_epoch = cursor
        omitted_epochs: list[int] = []
        truncated = False
        for idx_s, (ep, line) in enumerate(sections):
            cost = len(line) + (1 if lines else 0)
            if used + cost > char_budget:
                if not lines:
                    # Guarantee forward progress even if first line exceeds budget
                    clipped = _bounded(line, max(24, char_budget))
                    lines.append(clipped)
                    used += len(clipped)
                    max_included_epoch = max(max_included_epoch, ep)
                    omitted_epochs = [rem_ep for rem_ep, _ in sections[idx_s + 1 :]]
                else:
                    omitted_epochs = [rem_ep for rem_ep, _ in sections[idx_s:]]
                truncated = True
                break
            lines.append(line)
            used += cost
            max_included_epoch = max(max_included_epoch, ep)

        text = "\n".join(lines)
        tokens_est = (len(text) + 3) // 4 if text else 0
        # Never advance past unpublished reserved epochs or past any omitted older item.
        if truncated and omitted_epochs:
            min_omitted_epoch = min(omitted_epochs)
            next_epoch = max(cursor, min(max_included_epoch, min_omitted_epoch - 1))
        else:
            next_epoch = max_included_epoch

        if agent and not peek and next_epoch > cursor:
            c_idx = _shard_index(agent)
            with self._cursor_locks[c_idx]:
                prev_c = self._cursor_shards[c_idx].get(agent, 0)
                if next_epoch > prev_c:
                    self._cursor_shards[c_idx][agent] = next_epoch
                    self._cursor_snaps[c_idx] = dict(self._cursor_shards[c_idx])

        self._inc("briefings_served")
        if tokens_est:
            self._inc("briefing_tokens_est", tokens_est)

        return {
            "board_id": self.board_id,
            "agent_id": agent,
            "since_epoch": cursor,
            "next_epoch": next_epoch,
            "epoch": current_ep,
            "truncated": truncated,
            "item_count": len(lines),
            "tokens_est": tokens_est,
            "briefing": text,
        }

    # -- Cross-package contracts & compact witness cards (b0-minimal Mode 3) --

    def current_rcu_gen(self) -> int:
        return self._rcu_gen

    def _next_rcu_gen(self) -> int:
        with self._rcu_gen_lock:
            self._rcu_gen += 1
            return self._rcu_gen

    def publish_contract(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Publish or update a cross-package TS/JSON/schema/barrel/ECS contract.

        Uses early-cutoff: if ``abi_hash`` is unchanged, ``rcu_gen`` does not advance.
        When ``contract_key``/``symbol`` is omitted, derives an unlabeled context key
        via ``derive_contract_key`` (Fleet G7).
        """
        if not isinstance(payload, dict):
            raise ValueError("contract payload must be a JSON object")

        agent = str(payload.get("owner_agent") or payload.get("agent_id") or "").strip() or "unknown"
        kind = str(payload.get("kind") or "symbol").strip().lower()
        file_path = str(payload.get("file_path") or payload.get("owned_file") or "").replace("\\", "/").strip()
        signature = _compact_ws(str(payload.get("signature") or ""))
        context_text = str(payload.get("context") or "")
        notes = _compact_ws(str(payload.get("notes") or ""))[:200]

        raw_fields = payload.get("fields")
        fields: dict[str, str] = {}
        if isinstance(raw_fields, Mapping):
            for k, v in raw_fields.items():
                ks = str(k).strip()
                if ks:
                    fields[ks] = _compact_ws(str(v))[:120]

        raw_exports = payload.get("exports")
        exports: tuple[str, ...] = tuple(
            sorted({str(e).strip() for e in (raw_exports or ()) if str(e).strip()})
        ) if isinstance(raw_exports, (list, tuple, set)) else ()

        symbol = str(payload.get("symbol") or "").strip()
        explicit_key = str(payload.get("contract_key") or payload.get("symbol_or_contract") or "").strip()
        if explicit_key:
            contract_key = explicit_key
        elif symbol:
            contract_key = f"{kind}:{symbol}@{file_path}" if file_path else f"{kind}:{symbol}"
        else:
            contract_key = derive_contract_key(
                f"{context_text} {signature} {' '.join(fields.keys())} {' '.join(exports)}",
                symbol_hint=kind,
            )
            symbol = contract_key

        ctx_tokens = extract_paprika_context_tokens(
            f"{symbol} {context_text} {signature} {' '.join(fields.keys())} {' '.join(exports)} {notes}",
            max_tokens=24,
        )
        abi_hash = str(payload.get("abi_hash") or "").strip() or _compute_contract_abi_hash(
            kind=kind,
            symbol=symbol,
            signature=signature,
            fields=fields,
            exports=exports,
        )

        sid = _shard_index(contract_key)
        conflicts: list[dict[str, Any]] = []
        with self._contract_locks[sid]:
            existing = self._contract_shards[sid].get(contract_key)
            if existing is not None and existing.abi_hash == abi_hash:
                self._inc("contracts_early_cutoff")
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "contract_key": contract_key,
                    "rcu_gen": existing.rcu_gen,
                    "changed": False,
                    "contract": existing.to_dict(),
                    "conflicts": [],
                }

            rcu_gen = self._next_rcu_gen()
            ep = self._next_epoch()
            rec = ContractRecord(
                contract_key=contract_key,
                symbol=symbol,
                kind=kind,
                file_path=file_path,
                signature=signature[:260],
                fields=fields,
                exports=exports,
                context_tokens=ctx_tokens,
                abi_hash=abi_hash,
                rcu_gen=rcu_gen,
                owner_agent=agent,
                epoch=ep,
                notes=notes,
            )
            self._contract_shards[sid][contract_key] = rec
            self._contract_snaps[sid] = dict(self._contract_shards[sid])

            if existing is not None and existing.owner_agent != agent:
                removed_fields = sorted(set(existing.fields.keys()) - set(rec.fields.keys()))
                changed_types = sorted(
                    k for k in (set(existing.fields.keys()) & set(rec.fields.keys()))
                    if existing.fields[k] != rec.fields[k]
                )
                removed_exports = sorted(set(existing.exports) - set(rec.exports))
                if removed_fields or changed_types or removed_exports:
                    detail_parts = []
                    if removed_fields:
                        detail_parts.append(f"removed fields={removed_fields[:5]}")
                    if changed_types:
                        detail_parts.append(f"changed types={changed_types[:5]}")
                    if removed_exports:
                        detail_parts.append(f"removed exports={removed_exports[:5]}")
                    c = self._upsert_conflict(
                        kind="contract_drift",
                        subjects=[contract_key, existing.owner_agent, agent],
                        detail=(
                            f"Cross-package contract '{symbol}' updated by {agent} "
                            f"(prev {existing.owner_agent}): {'; '.join(detail_parts)}"
                        ),
                        epoch=ep,
                    )
                    conflicts.append(c.to_dict())

        self._inc("contracts_published")
        return {
            "ok": True,
            "board_id": self.board_id,
            "contract_key": contract_key,
            "rcu_gen": rec.rcu_gen,
            "changed": True,
            "contract": rec.to_dict(),
            "conflicts": conflicts,
        }

    def sync_cross_package_file(
        self,
        rel_path: str,
        raw_src: str,
        *,
        agent_id: str,
        context: str = "",
    ) -> dict[str, Any]:
        """Extract and publish all cross-package TS/JSON/schema/barrel/ECS contracts in a file."""
        extracted = extract_cross_package_contracts(rel_path, raw_src)
        published: list[dict[str, Any]] = []
        active_keys: set[str] = set()
        changed_count = 0
        early_cutoff_count = 0
        conflicts: list[dict[str, Any]] = []
        norm_fp = extracted["file_path"]
        for item in extracted["contracts"]:
            res = self.publish_contract({
                **item,
                "owner_agent": agent_id,
                "context": context,
            })
            published.append(res)
            ck = str(res.get("contract_key") or "")
            if ck:
                active_keys.add(ck)
            if res.get("changed"):
                changed_count += 1
            else:
                early_cutoff_count += 1
            conflicts.extend(res.get("conflicts") or [])
        retired_count = 0
        if norm_fp:
            for sid in range(_NUM_SHARDS):
                with self._contract_locks[sid]:
                    stale = [
                        ck for ck, rec in self._contract_shards[sid].items()
                        if rec.file_path == norm_fp and ck not in active_keys
                    ]
                    if stale:
                        for ck in stale:
                            self._contract_shards[sid].pop(ck, None)
                        self._contract_snaps[sid] = dict(self._contract_shards[sid])
                        retired_count += len(stale)
        return {
            "ok": True,
            "board_id": self.board_id,
            "file_path": norm_fp,
            "contracts_extracted": len(extracted["contracts"]),
            "contracts_changed": changed_count,
            "contracts_early_cutoff": early_cutoff_count,
            "contracts_retired": retired_count,
            "imports": extracted["imports"],
            "barrels": extracted["barrels"],
            "rcu_gen": self._rcu_gen,
            "conflicts": conflicts,
            "published": published,
        }

    def get_contracts(
        self,
        *,
        contract_key: str = "",
        symbol: str = "",
        file_path: str = "",
        kind: str = "",
        since_rcu_gen: int = 0,
    ) -> dict[str, Any]:
        """Lock-free CoW read of published cross-package contracts."""
        ck_f = str(contract_key or "").strip()
        sym_f = str(symbol or "").strip()
        fp_f = str(file_path or "").replace("\\", "/").strip()
        kind_f = str(kind or "").strip().lower()
        items: list[dict[str, Any]] = []
        for snap in self._contract_snaps:
            for rec in snap.values():
                if rec.rcu_gen <= since_rcu_gen:
                    continue
                if ck_f and rec.contract_key != ck_f:
                    continue
                if sym_f and rec.symbol != sym_f:
                    continue
                if fp_f and rec.file_path != fp_f:
                    continue
                if kind_f and rec.kind != kind_f:
                    continue
                items.append(rec.to_dict())
        items.sort(key=lambda d: (d["rcu_gen"], d["contract_key"]))
        return {
            "board_id": self.board_id,
            "rcu_gen": self._rcu_gen,
            "count": len(items),
            "contracts": items,
        }

    def get_witness_cards(
        self,
        *,
        agent_id: str,
        context: str = "",
        symbols: Sequence[str] = (),
        files: Sequence[str] = (),
        contract_keys: Sequence[str] = (),
        max_tokens: int = DEFAULT_PAPRIKA_WITNESS_MAX_TOKENS,
        peek: bool = False,
        include_own: bool = False,
    ) -> dict[str, Any]:
        """Return compact witness cards (<= 250 tokens each), delivered once per (symbol_or_contract, rcu_gen).

        Matches relevant contracts via unlabeled context tokens (Fleet G7), imported
        symbols, contract keys, or file paths, without task-ID masks or preset labels.
        """
        agent = str(agent_id or "").strip() or "anonymous"
        tok_cap = max(16, min(int(max_tokens or DEFAULT_PAPRIKA_WITNESS_MAX_TOKENS), MAX_PAPRIKA_WITNESS_MAX_TOKENS))
        char_cap = tok_cap * 4

        key_set = {str(k).strip() for k in (contract_keys or ()) if str(k).strip()}
        sym_set = {str(s).strip() for s in (symbols or ()) if str(s).strip()}
        file_set = {str(f).replace("\\", "/").strip() for f in (files or ()) if str(f).strip()}
        ctx_tokens = set(extract_paprika_context_tokens(context, max_tokens=24))
        ctx_cleaned_for_idents = _PAPRIKA_TASK_LABEL_RE.sub(
            " ",
            re.sub(
                r"\b[\w.-]+\.(?:ts|tsx|mts|cts|js|jsx|mjs|cjs|json|jsonc|py)\b",
                " ",
                _PAPRIKA_FILE_LINE_RE.sub(" ", str(context or "")),
                flags=re.IGNORECASE,
            ),
        )
        ctx_raw_idents = set(re.findall(r"\b[A-Za-z_$][\w$]{2,}\b", ctx_cleaned_for_idents))
        has_filter = bool(key_set or sym_set or file_set or ctx_tokens or ctx_raw_idents)

        sid = _shard_index(agent)
        delivered_map = dict(self._witness_cursor_snaps[sid].get(agent, {}))

        candidates: list[tuple[int, ContractRecord]] = []
        for snap in self._contract_snaps:
            for rec in snap.values():
                if not include_own and rec.owner_agent == agent:
                    continue
                score = 0
                if rec.contract_key in key_set:
                    score += 100
                if rec.symbol in sym_set or any(e in sym_set for e in rec.exports):
                    score += 80
                if ctx_raw_idents and (
                    rec.symbol in ctx_raw_idents or any(e in ctx_raw_idents for e in rec.exports)
                ):
                    score += 60
                if rec.file_path and rec.file_path in file_set:
                    score += 40
                if ctx_tokens:
                    overlap = len(ctx_tokens & set(rec.context_tokens))
                    min_overlap = 2 if (score == 0 and len(ctx_tokens) >= 2) else 1
                    if overlap >= min_overlap:
                        score += overlap * 15
                if has_filter and score <= 0:
                    continue
                candidates.append((score, rec))

        candidates.sort(key=lambda pair: (-pair[0], -pair[1].rcu_gen, pair[1].contract_key))

        cards: list[dict[str, Any]] = []
        suppressed = 0
        total_tokens = 0
        newly_delivered: dict[str, int] = {}

        for _score, rec in candidates:
            prev_gen = delivered_map.get(rec.contract_key, 0)
            if prev_gen >= rec.rcu_gen:
                suppressed += 1
                continue
            fields_str = ", ".join(f"{k}:{v}" for k, v in list(rec.fields.items())[:8])
            parts = [
                f"[witness {rec.contract_key} gen={rec.rcu_gen} abi={rec.abi_hash}]",
                f"sig: {rec.signature}" if rec.signature else f"sym: {rec.symbol}",
            ]
            if fields_str:
                parts.append(f"fields: {fields_str}")
            if rec.exports and len(rec.exports) > 1:
                parts.append(f"exports: {', '.join(rec.exports[:8])}")
            if rec.notes:
                parts.append(f"note: {rec.notes}")
            card_text = " | ".join(parts)
            if len(card_text) > char_cap:
                card_text = card_text[: max(16, char_cap - 3)].rstrip() + "..."
            # Enforce both word-based and char/4 token estimates <= tok_cap
            words = card_text.split()
            if len(words) > tok_cap:
                card_text = " ".join(words[:tok_cap])
            tokens_est = max(1, min(tok_cap, max(len(card_text.split()), (len(card_text) + 3) // 4)))
            card = PaprikaWitnessCard(
                contract_key=rec.contract_key,
                symbol=rec.symbol,
                kind=rec.kind,
                rcu_gen=rec.rcu_gen,
                abi_hash=rec.abi_hash,
                file_path=rec.file_path,
                owner_agent=rec.owner_agent,
                tokens_est=tokens_est,
                text=card_text,
            )
            cards.append(card.to_dict())
            total_tokens += tokens_est
            newly_delivered[rec.contract_key] = rec.rcu_gen

        if newly_delivered and not peek:
            with self._witness_cursor_locks[sid]:
                cur = dict(self._witness_cursor_shards[sid].get(agent, {}))
                for ck, gen in newly_delivered.items():
                    if gen > cur.get(ck, 0):
                        cur[ck] = gen
                self._witness_cursor_shards[sid][agent] = cur
                self._witness_cursor_snaps[sid] = dict(self._witness_cursor_shards[sid])

        if cards:
            self._inc("witness_cards_delivered", len(cards))
            self._inc("witness_tokens_est", total_tokens)
        if suppressed:
            self._inc("witness_duplicates_suppressed", suppressed)

        return {
            "board_id": self.board_id,
            "agent_id": agent,
            "rcu_gen": self._rcu_gen,
            "max_tokens_per_card": tok_cap,
            "delivered_count": len(cards),
            "suppressed_duplicates": suppressed,
            "total_tokens_est": total_tokens,
            "cards": cards,
        }

    def telemetry(self) -> dict[str, Any]:
        now = self._clock()
        step = self._step
        active_leases = sum(
            1 for snap in self._lease_snaps for ls in snap.values() if ls.is_active(now)
        )
        active_deadends = sum(
            1 for snap in self._deadend_snaps for de in snap.values()
            if de.effective_weight(now, step) >= DEFAULT_DEADEND_MIN_WEIGHT
        )
        open_conflicts = sum(
            1 for snap in self._conflict_snaps for c in snap.values() if c.status == "open"
        )
        with self._metrics_lock:
            counts = dict(self._metrics)
        return {
            "board_id": self.board_id,
            "scene_unit": self.scene_unit,
            "epoch": self._epoch,
            "rcu_gen": self._rcu_gen,
            "assets": sum(len(s) for s in self._asset_snaps),
            "entities": sum(len(s) for s in self._entity_snaps),
            "events": sum(len(s) for s in self._event_snaps),
            "contracts": sum(len(s) for s in self._contract_snaps),
            "open_conflicts": open_conflicts,
            "active_leases": active_leases,
            "active_deadends": active_deadends,
            **counts,
        }


# ---------------------------------------------------------------------------
# Paprika3D Static + Runtime Invariant Checker
# ---------------------------------------------------------------------------

_TS_EXTRACTOR_CACHE: Any = None
_TS_EXTRACTOR_LOCK = threading.Lock()


def _load_ts_extractor() -> Any:
    """Load ``swarm-coordinator/scripts/ts_shared_state_extractor.py`` cleanly."""
    global _TS_EXTRACTOR_CACHE
    with _TS_EXTRACTOR_LOCK:
        if _TS_EXTRACTOR_CACHE is not None:
            return _TS_EXTRACTOR_CACHE
        scripts_dir = Path(__file__).resolve().parents[3] / "scripts"
        extractor_path = scripts_dir / "ts_shared_state_extractor.py"
        if not extractor_path.is_file():
            return None
        spec = importlib.util.spec_from_file_location("ts_shared_state_extractor", extractor_path)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        _TS_EXTRACTOR_CACHE = mod
        return mod


# Static pattern extractors for TypeScript Paprika3D modules
_ASSET_REG_CALL_RE = re.compile(
    r"""registerAsset\s*\(\s*['"]([A-Za-z0-9_.:/-]+)['"]"""
)
_ASSET_OBJ_ID_RE = re.compile(
    r"""(?:assetId|id)\s*:\s*['"]([A-Za-z0-9_.:/-]+)['"]"""
)
_ASSET_REF_CALL_RE = re.compile(
    r"""(?:getAsset|useAsset|loadAsset|requireAsset)\s*\(\s*['"]([A-Za-z0-9_.:/-]+)['"]"""
)
_ENTITY_ASSET_REF_RE = re.compile(
    r"""assetId\s*:\s*['"]([A-Za-z0-9_.:/-]+)['"]"""
)
_EVENT_EMIT_RE = re.compile(
    r"""\.\s*(?:emit|publish|dispatch)\s*\(\s*['"]([A-Za-z0-9_.:/-]+)['"]\s*(?:,\s*(\{[^{}]*\}))?"""
)
_EVENT_EMIT_IDENT_RE = re.compile(
    r"""\.\s*(?:emit|publish|dispatch)\s*\(\s*([A-Za-z_$][\w$]*)\s*(?:,\s*(\{[^{}]*\}))?"""
)
_EVENT_ON_RE = re.compile(
    r"""\.\s*(?:on|subscribe|once)\s*\(\s*['"]([A-Za-z0-9_.:/-]+)['"]"""
)
_EVENT_ON_IDENT_RE = re.compile(
    r"""\.\s*(?:on|subscribe|once)\s*\(\s*([A-Za-z_$][\w$]*)\s*,"""
)
_STRING_CONST_DECL_RE = re.compile(
    r"""\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::\s*string\s*)?=\s*['"]([A-Za-z0-9_.:/-]+)['"]"""
)
_OBJ_LITERAL_KEY_RE = re.compile(r"""(?:^|[{,])\s*([A-Za-z_$][\w$]*)\s*(?=:|\s*,|\s*\})""")
_STATIC_AABB_ENTITY_RE = re.compile(
    r"""entityId\s*:\s*['"]([A-Za-z0-9_.:/-]+)['"][^{}]{0,400}?"""
    r"""boundsMin\s*:\s*\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\][^{}]{0,120}?"""
    r"""boundsMax\s*:\s*\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]""",
    re.DOTALL,
)
_SCALE_UNIT_FIELD_RE = re.compile(r"""scaleUnit\s*:\s*['"]([A-Za-z]+)['"]""")
_LAYER_FIELD_RE = re.compile(r"""layer\s*:\s*['"]([A-Za-z]+)['"]""")
_ASSET_CATALOG_DECL_RE = re.compile(
    r"""\b(?:ASSETS|ASSET_CATALOG|ASSET_REGISTRY)\s*(?::[^=]+)?=\s*\{"""
)
_ASSET_CATALOG_KEY_RE = re.compile(r"""(?:^|[{,\n])\s*['"]?([A-Za-z0-9_.:/-]+)['"]?\s*:\s*\{""")


def _extract_asset_catalog_blocks(src: str) -> tuple[list[str], str]:
    """Extract balanced-brace object bodies for ASSETS/ASSET_CATALOG/ASSET_REGISTRY declarations."""
    blocks: list[str] = []
    spans: list[tuple[int, int]] = []
    for m in _ASSET_CATALOG_DECL_RE.finditer(src):
        open_idx = m.end() - 1
        depth = 0
        in_quote: str | None = None
        escaped = False
        end_idx = -1
        for i in range(open_idx, len(src)):
            ch = src[i]
            if in_quote is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == in_quote:
                    in_quote = None
                continue
            if ch in ("'", '"', "`"):
                in_quote = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end_idx = i
                    break
        if end_idx > open_idx:
            blocks.append(src[open_idx + 1 : end_idx])
            spans.append((m.start(), end_idx + 1))
    if not spans:
        return blocks, src
    parts: list[str] = []
    last = 0
    for s, e in spans:
        parts.append(src[last:s])
        last = e
    parts.append(src[last:])
    return blocks, "".join(parts)


def _iter_ts_source_files(project_root: Path) -> list[Path]:
    out: list[Path] = []
    for path in sorted(project_root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(project_root).as_posix()
        if any(part in ("node_modules", ".git", "dist", "build", "paprika3d") for part in path.parts):
            continue
        if path.suffix in (".ts", ".tsx", ".mts", ".js", ".mjs"):
            out.append(path)
    return out


def _is_test_file(rel_path: str) -> bool:
    low = rel_path.lower()
    return (
        low.startswith("tests/")
        or "/tests/" in low
        or ".test." in low
        or ".spec." in low
    )


def check_paprika_invariants(
    project_root: Path | str,
    *,
    board: PaprikaSceneBoard | None = None,
    scene_unit: str = "m",
    run_bun_test: bool = False,
    run_tsc: bool = False,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Run Paprika3D static + optional runtime (bun test / bunx tsc) invariant checks.

    Checks:
      1. TypeScript module surface & relative import/export contracts via ``ts_shared_state_extractor.py``.
      2. Orphan asset references & asset-ID drift across project modules (and optional board).
      3. 3D bounding-box overlaps & scale-unit mismatches (static entity defs + optional board).
      4. Dangling event-bus subscribers/emitters.
      5. Optional runtime ``bun test`` and ``bunx tsc --noEmit`` verification.
    """
    root = Path(project_root).resolve()
    canonical_unit = normalize_scale_unit(scene_unit, default="m")
    all_files = _iter_ts_source_files(root)
    rel_file_set = {p.relative_to(root).as_posix() for p in all_files}
    src_files = [p for p in all_files if not _is_test_file(p.relative_to(root).as_posix())]

    ts_ext = _load_ts_extractor()
    surfaces: dict[str, Any] = {}
    ts_contract_violations: list[dict[str, Any]] = []

    if ts_ext is not None:
        tsconfig = ts_ext.load_tsconfig_for_repo(root)
        workspace_pkgs = ts_ext.discover_workspace_packages(root)
        for path in all_files:
            rel = path.relative_to(root).as_posix()
            try:
                src = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            surfaces[rel] = ts_ext.extract_ts_surface(rel, src)

        for rel, surface in surfaces.items():
            for edge in surface.imports:
                if not edge.specifier.startswith("."):
                    continue
                resolved = ts_ext.resolve_ts_import(
                    edge.specifier,
                    rel,
                    rel_file_set,
                    tsconfig=tsconfig,
                    workspace_packages=workspace_pkgs,
                )
                target = resolved[0] if resolved else None
                if target is None:
                    ts_contract_violations.append({
                        "kind": "broken_ts_import",
                        "file": rel,
                        "line": edge.line,
                        "specifier": edge.specifier,
                        "detail": f"{rel}:{edge.line} imports missing module '{edge.specifier}'",
                    })
                    continue
                target_surf = surfaces.get(target)
                if target_surf is None:
                    continue
                exported_names = {s.name for s in target_surf.symbols if s.exported}
                # Also allow re-exported names on target
                for re_edge in target_surf.imports:
                    if re_edge.is_reexport:
                        if "*" in re_edge.names:
                            exported_names.add("*")
                        else:
                            exported_names.update(re_edge.names)
                if "*" in exported_names:
                    continue
                for sym in edge.names:
                    if sym in ("*", "default"):
                        continue
                    if sym not in exported_names:
                        ts_contract_violations.append({
                            "kind": "missing_ts_export",
                            "file": rel,
                            "line": edge.line,
                            "target": target,
                            "symbol": sym,
                            "detail": f"{rel}:{edge.line} imports '{sym}' not exported by '{target}'",
                        })

    # Static Paprika3D scene checks across non-test source files (strictly disk-authoritative)
    registered_assets: set[str] = set()
    referenced_assets: list[tuple[str, str]] = []  # (asset_id, file)
    emitted_events: dict[str, set[str]] = {}  # event -> files
    emitted_keys: dict[str, set[str]] = {}  # event -> union of payload keys
    listened_events: dict[str, set[str]] = {}  # event -> files
    has_unresolved_listener_ident = False
    static_entities: list[dict[str, Any]] = []
    unit_mismatches: list[dict[str, Any]] = []
    all_disk_clean_src: list[str] = []

    for path in src_files:
        rel = path.relative_to(root).as_posix()
        try:
            raw_src = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        extracted = extract_paprika_file_contracts(
            rel, raw_src, canonical_unit=canonical_unit, ts_ext=ts_ext
        )
        all_disk_clean_src.append(extracted["clean_src"])
        registered_assets.update(extracted["registered_assets"])
        for aid in extracted["referenced_assets"]:
            referenced_assets.append((aid, rel))
        for ev, keys in extracted["emitted_events"].items():
            emitted_events.setdefault(ev, set()).add(rel)
            if keys:
                emitted_keys.setdefault(ev, set()).update(keys)
        for ev in extracted["listened_events"]:
            listened_events.setdefault(ev, set()).add(rel)
        if extracted["has_unresolved_listener_ident"]:
            has_unresolved_listener_ident = True
        static_entities.extend(extracted["static_entities"])
        unit_mismatches.extend(extracted["unit_mismatches"])

    # Strict disk-authoritative board-vs-disk drift check: never mask missing disk
    # code with board-only registrations; flag board assets/entities absent on disk.
    board_disk_drift: list[dict[str, Any]] = []
    if board is not None:
        disk_blob = "\n".join(all_disk_clean_src)
        disk_entity_ids = {e["entity_id"] for e in static_entities}
        for aid, asset_rec in sorted(board._all_assets_lockfree().items()):
            if aid not in registered_assets:
                board_disk_drift.append({
                    "kind": "board_asset_missing_on_disk",
                    "asset_id": aid,
                    "owner_agent": asset_rec.owner_agent,
                    "detail": (
                        f"Asset '{aid}' registered on PaprikaSceneBoard by '{asset_rec.owner_agent}' "
                        "is missing from disk source files"
                    ),
                })
        for eid, ent_rec in sorted(board._all_entities_lockfree().items()):
            if eid not in disk_entity_ids and eid not in disk_blob:
                board_disk_drift.append({
                    "kind": "board_entity_missing_on_disk",
                    "entity_id": eid,
                    "owner_agent": ent_rec.owner_agent,
                    "detail": (
                        f"Entity '{eid}' registered on PaprikaSceneBoard by '{ent_rec.owner_agent}' "
                        "is missing from disk source files"
                    ),
                })

    # Compute orphan asset refs & drift
    orphan_assets: list[dict[str, Any]] = []
    seen_orphans: set[tuple[str, str]] = set()
    reg_sorted = sorted(registered_assets)
    for aid, rel in referenced_assets:
        if aid not in registered_assets and (aid, rel) not in seen_orphans:
            seen_orphans.add((aid, rel))
            suggestion = find_drifted_asset_match(aid, reg_sorted)
            orphan_assets.append({
                "kind": "asset_id_drift" if suggestion else "missing_asset",
                "asset_id": aid,
                "file": rel,
                "suggested_asset_id": suggestion,
                "detail": (
                    f"{rel} references unregistered asset '{aid}'"
                    + (f" (closest registered: '{suggestion}')" if suggestion else "")
                ),
            })

    # Compute static AABB spatial overlaps
    spatial_overlaps: list[dict[str, Any]] = []
    for i in range(len(static_entities)):
        a = static_entities[i]
        if a["layer"] != "solid":
            continue
        for j in range(i + 1, len(static_entities)):
            b = static_entities[j]
            if b["layer"] != "solid" or a["entity_id"] == b["entity_id"]:
                continue
            ov = compute_aabb_overlap(
                a["bounds_min"],
                a["bounds_max"],
                b["bounds_min"],
                b["bounds_max"],
                a_unit=a["scale_unit"],
                b_unit=b["scale_unit"],
            )
            if ov is not None:
                vol, extents = ov
                spatial_overlaps.append({
                    "kind": "spatial_overlap",
                    "entities": [a["entity_id"], b["entity_id"]],
                    "files": [a["file"], b["file"]],
                    "overlap_volume_m3": vol,
                    "overlap_extents": list(extents),
                    "detail": (
                        f"Solid entities '{a['entity_id']}' and '{b['entity_id']}' overlap by {vol} m^3"
                    ),
                })

    # Compute dangling event-bus subscribers & emitters
    dangling_subscribers: list[dict[str, Any]] = []
    for ev, files in sorted(listened_events.items()):
        if ev not in emitted_events:
            dangling_subscribers.append({
                "kind": "dangling_subscriber",
                "event_name": ev,
                "files": sorted(files),
                "detail": f"Event '{ev}' listened in {sorted(files)} has 0 emitters",
            })
    dangling_emitters: list[dict[str, Any]] = []
    for ev, files in sorted(emitted_events.items()):
        if ev not in listened_events:
            dangling_emitters.append({
                "kind": "dangling_emitter",
                "event_name": ev,
                "files": sorted(files),
                "detail": f"Event '{ev}' emitted in {sorted(files)} has 0 listeners",
            })

    # Include any open board conflicts if a live PaprikaSceneBoard was passed.
    # Reconcile stale dangling_subscriber conflicts for guessed event names that
    # the worker subsequently removed from source code when aligning to a peer emitter.
    board_open_conflicts: list[dict[str, Any]] = []
    if board is not None:
        raw_open = board.get_conflicts(status="open")["conflicts"]
        now = time.monotonic()
        for conflict in raw_open:
            if (
                len(all_files) > 0
                and not has_unresolved_listener_ident
                and conflict.get("kind") == "dangling_subscriber"
                and isinstance(conflict.get("subjects"), list)
                and len(conflict["subjects"]) == 1
                and isinstance(conflict["subjects"][0], str)
                and conflict["subjects"][0].startswith("event:")
            ):
                ev_name = conflict["subjects"][0][len("event:") :]
                if ev_name and ev_name not in listened_events:
                    cid = str(conflict.get("conflict_id") or "")
                    if cid:
                        board._resolve_conflict(cid, now=now)
                    continue
            board_open_conflicts.append(conflict)

    # Optional runtime checks (bun test / bunx tsc --noEmit) — strictly bun/bunx ONLY
    bun_test_res: dict[str, Any] | None = None
    if run_bun_test:
        try:
            proc = subprocess.run(
                ["bun", "test"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            combined = (proc.stdout + "\n" + proc.stderr).strip()
            fp, summary = (
                ("", "")
                if proc.returncode == 0
                else normalize_scene_deadend_digest(combined, kind="bun_test")
            )
            bun_test_res = {
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "output_tail": combined[-1200:],
                "deadend_digest": fp,
                "deadend_summary": summary,
            }
        except (OSError, subprocess.TimeoutExpired) as exc:
            fp, summary = normalize_scene_deadend_digest(str(exc), kind="bun_test")
            bun_test_res = {
                "ok": False,
                "returncode": -1,
                "output_tail": str(exc),
                "deadend_digest": fp,
                "deadend_summary": summary,
            }

    tsc_res: dict[str, Any] | None = None
    if run_tsc:
        try:
            proc = subprocess.run(
                ["bunx", "tsc", "--noEmit"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            combined = (proc.stdout + "\n" + proc.stderr).strip()
            fp, summary = (
                ("", "")
                if proc.returncode == 0
                else normalize_scene_deadend_digest(combined, kind="tsc")
            )
            tsc_res = {
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "output_tail": combined[-1200:],
                "deadend_digest": fp,
                "deadend_summary": summary,
            }
        except (OSError, subprocess.TimeoutExpired) as exc:
            fp, summary = normalize_scene_deadend_digest(str(exc), kind="tsc")
            tsc_res = {
                "ok": False,
                "returncode": -1,
                "output_tail": str(exc),
                "deadend_digest": fp,
                "deadend_summary": summary,
            }

    hard_violation_count = (
        len(ts_contract_violations)
        + len(orphan_assets)
        + len(board_disk_drift)
        + len(spatial_overlaps)
        + len(unit_mismatches)
        + len(dangling_subscribers)
        + sum(1 for c in board_open_conflicts if c.get("severity") == "error")
    )
    runtime_ok = (bun_test_res["ok"] if bun_test_res is not None else True) and (
        tsc_res["ok"] if tsc_res is not None else True
    )
    invariants_ok = hard_violation_count == 0 and runtime_ok

    return {
        "ok": invariants_ok,
        "project_root": str(root),
        "scene_unit": canonical_unit,
        "files_scanned": len(all_files),
        "registered_assets_count": len(registered_assets),
        "static_entities_count": len(static_entities),
        "hard_violation_count": hard_violation_count,
        "ts_contract_violations": ts_contract_violations,
        "orphan_assets": orphan_assets,
        "board_disk_drift": board_disk_drift,
        "spatial_overlaps": spatial_overlaps,
        "unit_mismatches": unit_mismatches,
        "dangling_subscribers": dangling_subscribers,
        "dangling_emitters": dangling_emitters,
        "board_open_conflicts": board_open_conflicts,
        "bun_test": bun_test_res,
        "tsc": tsc_res,
    }


# ---------------------------------------------------------------------------
# Auto-Extraction & Pre-Publish Commit Gate (Zero Dual-Write Mode 3 Boundary)
# ---------------------------------------------------------------------------


def extract_paprika_file_contracts(
    rel_path: str,
    raw_src: str,
    *,
    canonical_unit: str = "m",
    ts_ext: Any | None = None,
) -> dict[str, Any]:
    """Extract registered/referenced assets, static entities, events, and unit mismatches from one TS/JS file."""
    if ts_ext is None:
        try:
            ts_ext = _load_ts_extractor()
        except Exception:
            ts_ext = None
    clean_src = ts_ext.strip_ts_comments(raw_src) if ts_ext is not None else raw_src

    registered_assets: list[str] = []
    seen_reg: set[str] = set()
    referenced_assets: list[str] = []
    emitted_events: dict[str, set[str]] = {}
    listened_events: list[str] = []
    seen_listened: set[str] = set()
    has_unresolved_listener_ident = False
    static_entities: list[dict[str, Any]] = []
    unit_mismatches: list[dict[str, Any]] = []

    for m in _ASSET_REG_CALL_RE.finditer(clean_src):
        aid = normalize_asset_id(m.group(1))
        if aid and aid not in seen_reg:
            seen_reg.add(aid)
            registered_assets.append(aid)
    catalog_blocks, src_without_catalog = _extract_asset_catalog_blocks(clean_src)
    for block_body in catalog_blocks:
        for key_m in _ASSET_CATALOG_KEY_RE.finditer(block_body):
            aid = normalize_asset_id(key_m.group(1))
            if aid and aid not in seen_reg:
                seen_reg.add(aid)
                registered_assets.append(aid)
        for id_m in _ASSET_OBJ_ID_RE.finditer(block_body):
            aid = normalize_asset_id(id_m.group(1))
            if aid and aid not in seen_reg:
                seen_reg.add(aid)
                registered_assets.append(aid)

    for m in _ASSET_REF_CALL_RE.finditer(clean_src):
        aid = normalize_asset_id(m.group(1))
        if aid:
            referenced_assets.append(aid)
    for m in _ENTITY_ASSET_REF_RE.finditer(src_without_catalog):
        aid = normalize_asset_id(m.group(1))
        if aid:
            referenced_assets.append(aid)

    local_str_const_defs: dict[str, list[tuple[int, str]]] = {}
    for cm in _STRING_CONST_DECL_RE.finditer(clean_src):
        local_str_const_defs.setdefault(cm.group(1), []).append((cm.start(), cm.group(2)))

    def _resolve_local_const(ident: str, use_pos: int) -> str | None:
        defs = local_str_const_defs.get(ident)
        if not defs:
            return None
        chosen: str | None = None
        for decl_pos, val in defs:
            if decl_pos < use_pos:
                chosen = val
            else:
                break
        return chosen

    for m in _EVENT_EMIT_RE.finditer(clean_src):
        ev = normalize_event_name(m.group(1))
        if ev:
            bucket = emitted_events.setdefault(ev, set())
            if m.group(2):
                bucket.update(km.group(1) for km in _OBJ_LITERAL_KEY_RE.finditer(m.group(2)))
    for m in _EVENT_EMIT_IDENT_RE.finditer(clean_src):
        resolved_ev = _resolve_local_const(m.group(1), m.start())
        if resolved_ev:
            ev = normalize_event_name(resolved_ev)
            if ev:
                bucket = emitted_events.setdefault(ev, set())
                if m.group(2):
                    bucket.update(km.group(1) for km in _OBJ_LITERAL_KEY_RE.finditer(m.group(2)))
    for m in _EVENT_ON_RE.finditer(clean_src):
        ev = normalize_event_name(m.group(1))
        if ev and ev not in seen_listened:
            seen_listened.add(ev)
            listened_events.append(ev)
    for m in _EVENT_ON_IDENT_RE.finditer(clean_src):
        resolved_ev = _resolve_local_const(m.group(1), m.start())
        if resolved_ev:
            ev = normalize_event_name(resolved_ev)
            if ev and ev not in seen_listened:
                seen_listened.add(ev)
                listened_events.append(ev)
        else:
            has_unresolved_listener_ident = True

    for m in _STATIC_AABB_ENTITY_RE.finditer(clean_src):
        eid = normalize_entity_id(m.group(1))
        bmin = (float(m.group(2)), float(m.group(3)), float(m.group(4)))
        bmax = (float(m.group(5)), float(m.group(6)), float(m.group(7)))
        snippet = clean_src[max(0, m.start() - 60) : min(len(clean_src), m.end() + 140)]
        unit_m = _SCALE_UNIT_FIELD_RE.search(snippet)
        ent_unit = normalize_scale_unit(unit_m.group(1), default=canonical_unit) if unit_m else canonical_unit
        layer_m = _LAYER_FIELD_RE.search(snippet)
        ent_layer = layer_m.group(1).lower() if layer_m else "solid"
        static_entities.append({
            "entity_id": eid,
            "file": rel_path,
            "bounds_min": (min(bmin[0], bmax[0]), min(bmin[1], bmax[1]), min(bmin[2], bmax[2])),
            "bounds_max": (max(bmin[0], bmax[0]), max(bmin[1], bmax[1]), max(bmin[2], bmax[2])),
            "scale_unit": ent_unit,
            "layer": ent_layer,
        })
        if ent_unit != canonical_unit and ent_unit != "px":
            unit_mismatches.append({
                "kind": "unit_mismatch",
                "entity_id": eid,
                "file": rel_path,
                "scale_unit": ent_unit,
                "expected_unit": canonical_unit,
                "detail": f"Entity '{eid}' in {rel_path} uses scaleUnit='{ent_unit}', expected '{canonical_unit}'",
            })

    for um in _SCALE_UNIT_FIELD_RE.finditer(clean_src):
        u = normalize_scale_unit(um.group(1), default=canonical_unit)
        if u != canonical_unit and u != "px":
            if not any(x.get("file") == rel_path and x.get("scale_unit") == u for x in unit_mismatches):
                unit_mismatches.append({
                    "kind": "unit_mismatch",
                    "file": rel_path,
                    "scale_unit": u,
                    "expected_unit": canonical_unit,
                    "detail": f"{rel_path} declares scaleUnit='{u}', expected '{canonical_unit}'",
                })

    return {
        "rel_path": rel_path,
        "clean_src": clean_src,
        "registered_assets": registered_assets,
        "referenced_assets": referenced_assets,
        "emitted_events": {ev: sorted(keys) for ev, keys in emitted_events.items()},
        "listened_events": listened_events,
        "has_unresolved_listener_ident": has_unresolved_listener_ident,
        "static_entities": static_entities,
        "unit_mismatches": unit_mismatches,
    }


def sync_paprika_file_to_board(
    board: PaprikaSceneBoard,
    agent_id: str,
    rel_path: str,
    raw_src: str,
    *,
    canonical_unit: str = "m",
) -> dict[str, Any]:
    """Auto-extract assets, entities, and events from disk source and sync into ``PaprikaSceneBoard``."""
    extracted = extract_paprika_file_contracts(rel_path, raw_src, canonical_unit=canonical_unit)
    assets_synced = 0
    entities_synced = 0
    events_synced = 0
    conflicts: list[dict[str, Any]] = []

    for aid in extracted["registered_assets"]:
        res = board.register_asset(
            {
                "agent_id": agent_id,
                "asset_id": aid,
                "kind": "mesh",
                "file_path": rel_path,
            }
        )
        assets_synced += 1
        conflicts.extend(res.get("conflicts") or [])

    for ent in extracted["static_entities"]:
        res = board.register_entity(
            {
                "agent_id": agent_id,
                "entity_id": ent["entity_id"],
                "region": rel_path,
                "layer": ent["layer"],
                "scale_unit": ent["scale_unit"],
                "bounds_min": list(ent["bounds_min"]),
                "bounds_max": list(ent["bounds_max"]),
            }
        )
        entities_synced += 1
        conflicts.extend(res.get("conflicts") or [])

    for ev, payload_keys in extracted["emitted_events"].items():
        res = board.register_event(
            {
                "agent_id": agent_id,
                "event_name": ev,
                "role": "emitter",
                "payload_fields": payload_keys,
            }
        )
        events_synced += 1
        conflicts.extend(res.get("conflicts") or [])

    for ev in extracted["listened_events"]:
        res = board.register_event(
            {
                "agent_id": agent_id,
                "event_name": ev,
                "role": "listener",
            }
        )
        events_synced += 1
        conflicts.extend(res.get("conflicts") or [])

    xp_sync = board.sync_cross_package_file(rel_path, raw_src, agent_id=agent_id)
    conflicts.extend(xp_sync.get("conflicts") or [])

    return {
        "ok": True,
        "rel_path": rel_path,
        "assets_synced": assets_synced,
        "entities_synced": entities_synced,
        "events_synced": events_synced,
        "contracts_synced": xp_sync["contracts_extracted"],
        "contracts_changed": xp_sync["contracts_changed"],
        "rcu_gen": xp_sync["rcu_gen"],
        "conflicts": conflicts,
        "extracted": extracted,
    }


def gate_paprika_worker_commit(
    worktree_root: Path | str,
    owned_file: str,
    *,
    baseline_bytes: bytes | None,
    agent_id: str,
    board: PaprikaSceneBoard | None = None,
    scene_unit: str = "m",
) -> dict[str, Any]:
    """Pre-publish worker commit gate: enforce non-empty owned-file diff + scene invariants before syncing."""
    root = Path(worktree_root).resolve()
    target = (root / owned_file).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"owned_file escapes worktree_root: {owned_file}") from exc

    if not target.is_file():
        return {
            "accepted": False,
            "reason": "missing_owned_file",
            "conflicts": [{"kind": "missing_owned_file", "file": owned_file}],
            "reprompt": f"Owned file `{owned_file}` does not exist on disk. Write it before finishing.",
        }

    cur_bytes = target.read_bytes()
    if not cur_bytes.strip() or (baseline_bytes is not None and cur_bytes == baseline_bytes):
        return {
            "accepted": False,
            "reason": "empty_diff",
            "conflicts": [{"kind": "empty_diff", "file": owned_file}],
            "reprompt": (
                f"Your owned file `{owned_file}` is unmodified relative to baseline. "
                "Write your implementation to disk before finishing."
            ),
        }

    src = cur_bytes.decode("utf-8", errors="replace")
    canonical_unit = normalize_scale_unit(scene_unit, default="m")
    extracted = extract_paprika_file_contracts(owned_file, src, canonical_unit=canonical_unit)
    conflicts: list[dict[str, Any]] = list(extracted["unit_mismatches"])
    board_emitters: list[str] = []

    if board is not None:
        board_assets = set(board._all_assets_lockfree().keys())
        known_assets = board_assets | set(extracted["registered_assets"])
        known_assets_sorted = sorted(known_assets)
        for aid in extracted["referenced_assets"]:
            if aid not in known_assets:
                suggestion = find_drifted_asset_match(aid, known_assets_sorted)
                conflicts.append({
                    "kind": "asset_id_drift" if suggestion else "missing_asset",
                    "asset_id": aid,
                    "file": owned_file,
                    "suggested_asset_id": suggestion,
                    "detail": (
                        f"{owned_file} references unregistered asset '{aid}'"
                        + (f" (closest registered: '{suggestion}')" if suggestion else "")
                        + (f" (registered board assets: {known_assets_sorted})" if known_assets_sorted else "")
                    ),
                })

        ev_state = board.get_events()
        board_emitters = sorted(
            e["event_name"]
            for e in (ev_state.get("events") or [])
            if e.get("emitters")
        )
        all_emitted = set(board_emitters) | set(extracted["emitted_events"].keys())
        if board_emitters:
            for ev in extracted["listened_events"]:
                if ev not in all_emitted:
                    conflicts.append({
                        "kind": "dangling_subscriber",
                        "event_name": ev,
                        "file": owned_file,
                        "registered_emitters": board_emitters,
                        "detail": (
                            f"{owned_file} subscribes to '{ev}' which has 0 emitters "
                            f"(registered board emitters: {board_emitters})"
                        ),
                    })

        peer_entities = board._all_entities_lockfree()
        for ent in extracted["static_entities"]:
            if ent["layer"] != "solid":
                continue
            for peer in peer_entities.values():
                if peer.entity_id == ent["entity_id"] or peer.owner_agent == agent_id:
                    continue
                if peer.layer != "solid" or peer.bounds_min is None or peer.bounds_max is None:
                    continue
                ov = compute_aabb_overlap(
                    ent["bounds_min"],
                    ent["bounds_max"],
                    peer.bounds_min,
                    peer.bounds_max,
                    a_unit=ent["scale_unit"],
                    b_unit=peer.scale_unit,
                )
                if ov is not None:
                    vol, extents = ov
                    conflicts.append({
                        "kind": "spatial_overlap",
                        "entities": [ent["entity_id"], peer.entity_id],
                        "overlap_volume_m3": vol,
                        "overlap_extents": list(extents),
                        "detail": (
                            f"Solid entity '{ent['entity_id']}' overlaps peer entity '{peer.entity_id}' by {vol} m^3"
                        ),
                    })

    if conflicts:
        details = "; ".join(str(c.get("detail") or c.get("kind")) for c in conflicts[:4])
        return {
            "accepted": False,
            "reason": "scene_invariant_violation",
            "conflicts": conflicts,
            "board_emitters": board_emitters,
            "reprompt": (
                f"Pre-publish scene invariant check failed for `{owned_file}`: {details}. "
                "Fix the conflicts on disk before finishing."
            ),
        }

    synced = (
        sync_paprika_file_to_board(board, agent_id, owned_file, src, canonical_unit=canonical_unit)
        if board is not None
        else None
    )
    return {
        "accepted": True,
        "reason": "ok",
        "conflicts": [],
        "board_emitters": board_emitters,
        "synced": synced,
    }


def paprika_preflight_check_file(
    worktree_root: Path | str,
    owned_file: str,
    *,
    base_url: str,
    token: str = "",
    board_id: str = "default",
    agent_id: str = "worker",
    scene_unit: str = "m",
) -> dict[str, Any]:
    """Read-only HTTP pre-flight invariant check against a live PaprikaSceneBoard (inside worker turn budget)."""
    import json
    import urllib.parse
    import urllib.request

    root = Path(worktree_root).resolve()
    target = (root / owned_file).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"owned_file escapes worktree_root: {owned_file}") from exc
    if not target.is_file():
        return {
            "ok": False,
            "file": owned_file,
            "conflicts": [{"kind": "missing_owned_file", "file": owned_file, "detail": f"{owned_file} does not exist"}],
        }

    src = target.read_text(encoding="utf-8", errors="replace")
    canonical_unit = normalize_scale_unit(scene_unit, default="m")
    extracted = extract_paprika_file_contracts(owned_file, src, canonical_unit=canonical_unit)
    conflicts: list[dict[str, Any]] = list(extracted["unit_mismatches"])

    def _get(path: str) -> dict[str, Any]:
        q = urllib.parse.urlencode({"board_id": board_id})
        url = f"{base_url.rstrip('/')}{path}?{q}"
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    assets_res = _get("/paprika/assets")
    events_res = _get("/paprika/events")
    entities_res = _get("/paprika/entities")

    raw_assets = assets_res.get("assets") or []
    board_assets = {
        str(a.get("asset_id"))
        for a in (raw_assets.values() if isinstance(raw_assets, dict) else raw_assets)
        if isinstance(a, dict) and a.get("asset_id")
    }
    known_assets = board_assets | set(extracted["registered_assets"])
    known_assets_sorted = sorted(known_assets)
    for aid in extracted["referenced_assets"]:
        if aid not in known_assets:
            suggestion = find_drifted_asset_match(aid, known_assets_sorted)
            conflicts.append({
                "kind": "asset_id_drift" if suggestion else "missing_asset",
                "asset_id": aid,
                "file": owned_file,
                "suggested_asset_id": suggestion,
                "detail": (
                    f"{owned_file} references unregistered asset '{aid}'"
                    + (f" (closest registered: '{suggestion}')" if suggestion else "")
                    + (f" (registered board assets: {known_assets_sorted})" if known_assets_sorted else "")
                ),
            })

    board_emitters = sorted(
        str(e.get("event_name"))
        for e in (events_res.get("events") or [])
        if isinstance(e, dict) and e.get("event_name") and e.get("emitters")
    )
    all_emitted = set(board_emitters) | set(extracted["emitted_events"].keys())
    if board_emitters:
        for ev in extracted["listened_events"]:
            if ev not in all_emitted:
                conflicts.append({
                    "kind": "dangling_subscriber",
                    "event_name": ev,
                    "file": owned_file,
                    "registered_emitters": board_emitters,
                    "detail": (
                        f"{owned_file} subscribes to '{ev}' which has 0 emitters "
                        f"(registered board emitters: {board_emitters})"
                    ),
                })

    raw_entities = entities_res.get("entities") or []
    peer_entities = list(raw_entities.values()) if isinstance(raw_entities, dict) else list(raw_entities)
    for ent in extracted["static_entities"]:
        if ent["layer"] != "solid":
            continue
        for peer in peer_entities:
            if not isinstance(peer, dict):
                continue
            pid = str(peer.get("entity_id") or "")
            p_owner = str(peer.get("owner_agent") or "")
            if pid == ent["entity_id"] or (agent_id and p_owner == agent_id):
                continue
            if peer.get("layer") != "solid" or not peer.get("bounds_min") or not peer.get("bounds_max"):
                continue
            ov = compute_aabb_overlap(
                ent["bounds_min"],
                ent["bounds_max"],
                peer["bounds_min"],
                peer["bounds_max"],
                a_unit=ent["scale_unit"],
                b_unit=str(peer.get("scale_unit") or "m"),
            )
            if ov is not None:
                vol, extents = ov
                conflicts.append({
                    "kind": "spatial_overlap",
                    "entities": [ent["entity_id"], pid],
                    "overlap_volume_m3": vol,
                    "overlap_extents": list(extents),
                    "detail": f"Solid entity '{ent['entity_id']}' overlaps peer entity '{pid}' by {vol} m^3",
                })

    return {
        "ok": len(conflicts) == 0,
        "file": owned_file,
        "conflicts": conflicts,
        "registered_assets": known_assets_sorted,
        "registered_emitters": board_emitters,
    }


def paprika_proxy_cli(argv: list[str] | None = None) -> int:
    """Thin CLI for Mode 3 workers: read-only pre-flight invariant check inside symmetric turn budget."""
    import argparse
    import json
    import os

    parser = argparse.ArgumentParser(prog="paprika_mode", description="Mode 3 PaprikaSceneBoard CLI")
    parser.add_argument("--url", default=os.environ.get("SWARM_BOARD_URL", ""), help="Board HTTP URL")
    parser.add_argument("--token", default=os.environ.get("SWARM_BOARD_TOKEN", ""), help="Bearer token")
    parser.add_argument("--board-id", default=os.environ.get("SWARM_BOARD_ID", "default"), help="Board ID")
    parser.add_argument("--agent-id", default=os.environ.get("SWARM_AGENT_ID", "worker"), help="Agent ID")
    parser.add_argument("--root", default=".", help="Worktree root directory")
    parser.add_argument("--unit", default="m", help="Canonical scene unit")

    sub = parser.add_subparsers(dest="cmd", required=True)
    p_chk = sub.add_parser("check-file", help="Read-only pre-flight scene invariant check on an owned file")
    p_chk.add_argument("owned_file", help="Relative path to owned file")

    args = parser.parse_args(argv)
    if not str(args.url or "").strip():
        print(json.dumps({"ok": False, "error": "SWARM_BOARD_URL / --url is required"}))
        return 2
    if args.cmd == "check-file":
        res = paprika_preflight_check_file(
            Path(args.root),
            args.owned_file,
            base_url=str(args.url),
            token=str(args.token or ""),
            board_id=str(args.board_id or "default"),
            agent_id=str(args.agent_id or "worker"),
            scene_unit=str(args.unit or "m"),
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(paprika_proxy_cli())
