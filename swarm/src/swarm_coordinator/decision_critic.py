"""Zero-dependency stdlib client for Google's Gemini Decisions API (`gemini-decision-1`).

Evaluates multimodal game screenshots + `BRIEF.md` / `LOOK.md` / `CHARACTERS.md` sheets
against typed `noul` (yes/no), `choice` (lane routing), and `score` (rubric) questions in
a single ~150-250 ms prefill pass with zero output tokens.
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import ssl
import time
from typing import Any, Callable, Mapping, Sequence
import urllib.error
import urllib.request

GEMINI_DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
DEFAULT_DECISION_MODEL = "gemini-decision-1"
DECISION_MODEL_V2 = "gemini-decision-2"
DEFAULT_BEHAVIORAL_MODEL = "gemini-3.5-flash-lite"
GEMINI_FREE_TIER_API_KEY_ENV = "GEMINI_FREE_TIER_API_KEY"
BEHAVIORAL_INPUT_USD_PER_TOKEN = "0.0000003"
BEHAVIORAL_OUTPUT_USD_PER_TOKEN = "0.0000025"
_LOG = logging.getLogger(__name__)
_request_sink: ContextVar[Callable[[str, str, bytes], None] | None] = ContextVar(
    "gemini_request_sink", default=None,
)


@contextmanager
def capture_gemini_requests(sink: Callable[[str, str, bytes], None]):
    token = _request_sink.set(sink)
    try:
        yield
    finally:
        _request_sink.reset(token)

_LANE_CHOICES: dict[str, str] = {
    "world-terrain": "Ground, court/arena surface, platforms, walls, arches, trees, props, or layout/z-fighting bugs.",
    "player-controls": "Primary hero mesh, character face/proportions, rigged GLB scaling, or movement/jump feel.",
    "entities-ai": "Opponent, NPCs, collectibles, ball/projectiles, or dynamic entity placement.",
    "lighting-look": "Sky/background color, fog haze, lighting, shadows, camera framing, or signature shader/post-pass.",
    "hud-menus": "Scoreboard, controls overlay, typography, HUD styling, or HUD occluding gameplay.",
    "none": "No blocking visual defect; build looks cohesive and ready.",
}

_UNIVERSAL_VISUAL_CHECKS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "not_empty_scaffold",
        "world-terrain",
        "Is this a real 3D game scene rather than an empty scaffold (such as a bare orange cube on a flat green plane)?",
        "A real game environment with recognizable world geometry, props, and styled subject is visible.",
        "Only a bare placeholder cube/plane or mostly blank canvas is visible.",
    ),
    (
        "play_surface_visible",
        "world-terrain",
        "Is the main playable surface (court, arena floor, plaza, or platforms) clearly visible and not swallowed or hidden by another slab or tray?",
        "The main playable floor/court and its markings or platforms read cleanly.",
        "The playable surface is occluded, swallowed by an outer container, or unreadable.",
    ),
    (
        "hero_readable",
        "player-controls",
        "Is the main player character clearly visible, properly proportioned (not squashed/distorted/invisible), and readable against the background?",
        "The player character has a clear, recognizable, undistorted silhouette with good contrast.",
        "The player is invisible, heavily distorted, clipped offscreen, or blends into the background.",
    ),
    (
        "sky_and_lighting_cohesive",
        "lighting-look",
        "Do the sky/background, fog, and lighting look cohesive and match the requested mood and palette (not washed out into flat grey or muddy beige haze)?",
        "Lighting, sky, and palette feel intentional, vivid, and consistent with LOOK.md.",
        "Sky or fog is washed out, wrong color, overly murky, or flatly lit.",
    ),
    (
        "signature_visual_present",
        "lighting-look",
        "Is the signature visual style requested in BRIEF.md and LOOK.md visibly present in the rendered pixels (e.g., miniature diorama framing/stylization, dither/toon/pixel pass, or requested environment theme)?",
        "The requested signature art direction and stylization are visibly legible in the screenshot.",
        "The image looks like generic default Three.js with the signature visual style missing.",
    ),
    (
        "shadows_clean",
        "lighting-look",
        "Are shadows and contact shadows clean and natural (no giant muddy blobs, severe coplanar z-fighting flicker seams, or detached floating characters)?",
        "Shadows ground objects cleanly without distracting blotches or z-fighting seams.",
        "Oversized dark blotches, obvious coplanar z-fighting seams, or floating subjects distract from the scene.",
    ),
    (
        "hud_clean_non_occluding",
        "hud-menus",
        "Is the HUD cleanly styled to match the game's aesthetic and positioned without covering the player, opponent, or main action?",
        "HUD looks styled for the game and stays clear of key characters and gameplay.",
        "HUD uses raw unstyled text/boxes, floats awkwardly across the play area, or covers a character.",
    ),
    (
        "hero_assets_loaded",
        "world-terrain",
        "Do the hero landmarks/props mentioned in BRIEF.md and CHARACTERS.md appear visibly loaded and well-framed (not missing or replaced by crude bare primitives)?",
        "Key landmarks and props described in the brief are visibly present and well-composed.",
        "Signature landmarks/trees/arches are missing, clipped away, or crude placeholder lollipops/boxes.",
    ),
)


def _ssl_context() -> ssl.SSLContext:
    for candidate in ("/etc/ssl/cert.pem", "/opt/homebrew/etc/openssl@3/cert.pem"):
        if os.path.isfile(candidate):
            return ssl.create_default_context(cafile=candidate)
    return ssl.create_default_context()


def _resolve_env_or_dotenv(env_names: Sequence[str], explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    for name in env_names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    env_file = Path.home() / ".claude" / ".env"
    if env_file.is_file():
        for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() in env_names:
                cleaned = v.strip().strip('"').strip("'")
                if cleaned:
                    return cleaned
    return ""


def resolve_gemini_api_key(explicit: str | None = None) -> str:
    return _resolve_env_or_dotenv(("GEMINI_API_KEY", "GOOGLE_API_KEY"), explicit)


def resolve_gemini_free_tier_api_key(explicit: str | None = None) -> str:
    return _resolve_env_or_dotenv((GEMINI_FREE_TIER_API_KEY_ENV,), explicit)


def is_gemini_credit_exhausted(exc: BaseException) -> bool:
    """Return True when Gemini rejected a request for depleted prepaid credits (HTTP 402)."""
    return isinstance(exc, DecisionHTTPError) and exc.status == 402


def _encode_image_part(path: Path) -> dict[str, Any]:
    mime, _ = mimetypes.guess_type(str(path))
    if not mime or not mime.startswith("image/"):
        mime = "image/png"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return {"type": "image", "data": b64, "mime_type": mime}


def extract_sheet_checks(look_md: str, brief_md: str = "", *, max_checks: int = 5) -> list[str]:
    """Extract numbered or bulleted visual check lines from `LOOK.md` (`## Checks`) and `BRIEF.md` (`## Must have`)."""
    checks: list[str] = []

    def _grab_section(md: str, header_re: str) -> list[str]:
        m = re.search(header_re, md, flags=re.IGNORECASE | re.MULTILINE)
        if not m:
            return []
        tail = md[m.end() :]
        nxt = re.search(r"^##\s+", tail, flags=re.MULTILINE)
        body = tail[: nxt.start()] if nxt else tail
        out: list[str] = []
        for ln in body.splitlines():
            s = re.sub(r"^\s*(?:[-*]|\d+[.)])\s+", "", ln).strip()
            if len(s) >= 12:
                out.append(s[:220])
        return out

    for item in _grab_section(look_md, r"^##\s+Checks\b[^\n]*$"):
        if item not in checks:
            checks.append(item)
        if len(checks) >= max_checks:
            return checks
    for item in _grab_section(brief_md, r"^##\s+Must\s+have\b[^\n]*$"):
        if item not in checks and not re.search(r"window\.__game|game-tests\.json|check --ci", item, re.I):
            checks.append(item)
        if len(checks) >= max_checks:
            return checks
    return checks


def build_visual_decision_payload(
    *,
    screenshots: Sequence[Path],
    brief_md: str = "",
    look_md: str = "",
    characters_md: str = "",
    telemetry_text: str = "",
    look_board: Path | None = None,
    prev_screenshot: Path | None = None,
    model: str = DEFAULT_DECISION_MODEL,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Build a Gemini Decisions API multimodal request plus a map of `question_id -> owning_lane`."""
    input_parts: list[dict[str, Any]] = []
    context_lines: list[str] = [
        "Evaluate the rendered 3D game screenshot(s) and runtime telemetry below against the project sheets."
    ]
    if brief_md.strip():
        context_lines.append(f"\n=== BRIEF.md ===\n{brief_md.strip()[:2200]}")
    if look_md.strip():
        context_lines.append(f"\n=== LOOK.md ===\n{look_md.strip()[:1800]}")
    if characters_md.strip():
        context_lines.append(f"\n=== CHARACTERS.md ===\n{characters_md.strip()[:1400]}")
    if telemetry_text.strip():
        context_lines.append(f"\n=== RUNTIME TELEMETRY & CHECKS ===\n{telemetry_text.strip()[:1800]}")
    input_parts.append({"type": "text", "text": "\n".join(context_lines)})

    if look_board is not None and look_board.is_file():
        input_parts.append({"type": "text", "text": "Reference Look Board (refs/sheets/LOOK.png):"})
        input_parts.append(_encode_image_part(look_board))

    if prev_screenshot is not None and prev_screenshot.is_file():
        input_parts.append({"type": "text", "text": "Previous build screenshot (BEFORE the latest wave/commit):"})
        input_parts.append(_encode_image_part(prev_screenshot))

    for idx, shot in enumerate(screenshots, start=1):
        if shot.is_file():
            input_parts.append({"type": "text", "text": f"Current live game screenshot #{idx} ({shot.name}):"})
            input_parts.append(_encode_image_part(shot))

    questions: dict[str, dict[str, Any]] = {}
    question_lanes: dict[str, str] = {}

    for qid, lane, instr, t_desc, f_desc in _UNIVERSAL_VISUAL_CHECKS:
        questions[qid] = {
            "type": "noul",
            "instructions": instr,
            "criteria": {"true_description": t_desc, "false_description": f_desc},
        }
        question_lanes[qid] = lane

    for i, check_text in enumerate(extract_sheet_checks(look_md, brief_md), start=1):
        qid = f"sheet_check_{i}"
        questions[qid] = {
            "type": "noul",
            "instructions": f"Does the current game screenshot satisfy this sheet requirement? Requirement: {check_text}",
            "criteria": {
                "true_description": "Visibly satisfied in the current rendered screenshot.",
                "false_description": "Missing, broken, or contradicted in the current rendered screenshot.",
            },
        }
        question_lanes[qid] = "lighting-look" if re.search(r"sky|fog|light|shadow|shader|dither|pixel|camera|blur", check_text, re.I) else (
            "hud-menus" if re.search(r"hud|score|ui|button|font|panel", check_text, re.I) else (
                "player-controls" if re.search(r"player|hero|character|face|head|hand|racquet|rob\b", check_text, re.I) else "world-terrain"
            )
        )

    if telemetry_text.strip():
        questions["runtime_telemetry_clean"] = {
            "type": "noul",
            "instructions": "Are the runtime telemetry and checks clean (zero asset 404s, zero console errors, no severe non-uniform SkinnedMesh distortion, and no severe geometry overlap/penetration)?",
            "criteria": {
                "true_description": "Telemetry reports zero 404s, zero runtime errors, and no critical rig/collision defects.",
                "false_description": "Telemetry reports 404 asset failures, runtime errors, severe SkinnedMesh scale distortion, or deep collision overlap.",
            },
        }
        question_lanes["runtime_telemetry_clean"] = "player-controls"

    if prev_screenshot is not None and prev_screenshot.is_file():
        questions["improved_over_prev"] = {
            "type": "noul",
            "instructions": "Compared to the previous build screenshot, did the current screenshot visually improve (or maintain an already-good build without regression)? Answer false if both are still an empty scaffold or if the current build regressed.",
            "criteria": {
                "true_description": "Current screenshot shows a real game that improved or preserved quality with no regression.",
                "false_description": "Current screenshot regressed (lost geometry, worse lighting, new clipping) or remains an empty/broken scaffold.",
            },
        }
        question_lanes["improved_over_prev"] = "lighting-look"

    questions["primary_failing_lane"] = {
        "type": "choice",
        "instructions": "Which single subsystem lane owns the most impactful remaining visual defect in the current screenshot? Choose 'none' if the build looks polished.",
        "criteria": dict(_LANE_CHOICES),
    }
    questions["overall_visual_tier"] = {
        "type": "score",
        "instructions": "Rate the overall visual quality and faithfulness to BRIEF.md / LOOK.md from 0 (broken/empty) to 4 (polished indie-grade diorama/game).",
        "criteria": [
            "Empty scaffold, blank canvas, or severely broken scene.",
            "Crude primitives, missing signature assets/surfaces, or broken framing.",
            "Playable scene with several visible defects (missing hero asset, muddy lighting, occluded parts).",
            "Cohesive, recognizable game matching the theme with only minor visual blemishes.",
            "Polished, charming, faithful to the brief and look sheet with crisp silhouettes, lighting, and HUD.",
        ],
    }

    payload = {"model": model, "input": input_parts, "questions": questions}
    return payload, question_lanes


class DecisionHTTPError(RuntimeError):
    def __init__(self, status: int, retry_after_s: float | None, input_tokens_per_minute: int | None = None) -> None:
        super().__init__(f"Decisions API HTTP {status}")
        self.status = status
        self.retry_after_s = retry_after_s
        self.input_tokens_per_minute = input_tokens_per_minute


def post_decisions(
    endpoint: str, headers: dict[str, str], body: bytes, timeout_s: float,
) -> dict[str, Any]:
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s, context=_ssl_context()) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        with exc:
            raw = exc.read().decode("utf-8", errors="replace")
            safe_body = raw
            for header, value in headers.items():
                if value and header.casefold() in {"authorization", "x-goog-api-key"}:
                    credential = value.split(" ", 1)[-1] if header.casefold() == "authorization" else value
                    if credential:
                        safe_body = safe_body.replace(credential, "[REDACTED SECRET]")
            _LOG.warning("Decisions API HTTP %d response: %s", exc.code, safe_body)
            retry_after = None
            input_tokens_per_minute = None
            if exc.code == 429:
                body_delay = re.search(r"retry (?:again )?in\s+(\d+(?:\.\d+)?)\s*s", raw, re.I)
                header_delay = (exc.headers or {}).get("Retry-After", "").strip()
                delays = ([float(body_delay[1])] if body_delay else [])
                if re.fullmatch(r"\d+(?:\.\d+)?", header_delay):
                    delays.append(float(header_delay))
                retry_after = max(delays, default=None)
                quota = re.search(r"(?:input_token_count|input tokens).*?(?:per[ _]minute|/min).*?limit:\s*(\d+)",
                                  raw, re.I)
                if quota:
                    input_tokens_per_minute = int(quota[1])
        raise DecisionHTTPError(exc.code, retry_after, input_tokens_per_minute) from None


def call_gemini_decisions(
    payload: Mapping[str, Any],
    *,
    api_key: str | None = None,
    endpoint: str = GEMINI_DECISIONS_URL,
    timeout_s: float = 30.0,
    transport: Callable[[str, dict[str, str], bytes, float], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], float]:
    """POST a Decisions API payload and return `(response_json, latency_ms)`."""
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if transport is None:
        key = resolve_gemini_api_key(api_key)
        if not key:
            raise RuntimeError("Missing GEMINI_API_KEY (or GOOGLE_API_KEY) for Gemini Decisions API.")
        headers["x-goog-api-key"] = key

    if (sink := _request_sink.get()) is not None:
        sink("decisions", str(payload.get("model", "")), body)
    t0 = time.monotonic()
    if transport is not None:
        resp = transport(endpoint, headers, body, timeout_s)
        return resp, (time.monotonic() - t0) * 1000.0

    resp = post_decisions(endpoint, headers, body, timeout_s)
    return resp, (time.monotonic() - t0) * 1000.0


def call_gemini_generate_content(
    payload: Mapping[str, Any],
    *,
    api_key: str,
    model: str = DEFAULT_BEHAVIORAL_MODEL,
    timeout_s: float = 30.0,
) -> tuple[dict[str, Any], float]:
    """POST a GenerateContent payload and return `(response_json, latency_ms)`."""
    key = resolve_gemini_api_key(api_key)
    if not key:
        raise RuntimeError("Missing GEMINI_API_KEY (or GOOGLE_API_KEY) for GenerateContent.")
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    body = json.dumps(payload).encode("utf-8")
    if (sink := _request_sink.get()) is not None:
        sink("generateContent", model, body)
    t0 = time.monotonic()
    response = post_decisions(endpoint, headers, body, timeout_s)
    return response, (time.monotonic() - t0) * 1000.0


def generate_content_usage(result: Mapping[str, Any]) -> dict[str, Any]:
    usage = result.get("usageMetadata") or {}
    input_tokens = usage.get("promptTokenCount")
    output_tokens = (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0)
    total_tokens = usage.get("totalTokenCount")
    if total_tokens is None and input_tokens is not None:
        total_tokens = input_tokens + output_tokens
    return {
        "total_input_tokens": input_tokens,
        "total_output_tokens": output_tokens,
        "total_tokens": total_tokens,
    }


def grade_screenshots_with_decision_model(
    *,
    screenshots: Sequence[Path],
    brief_md: str = "",
    look_md: str = "",
    characters_md: str = "",
    telemetry_text: str = "",
    look_board: Path | None = None,
    prev_screenshot: Path | None = None,
    api_key: str | None = None,
    model: str = DEFAULT_DECISION_MODEL,
    pass_threshold: float = 0.65,
    transport: Callable[[str, dict[str, str], bytes, float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run multimodal visual grading via `gemini-decision-1` and return calibrated 0-10 score + failed checks by lane."""
    payload, question_lanes = build_visual_decision_payload(
        screenshots=screenshots,
        brief_md=brief_md,
        look_md=look_md,
        characters_md=characters_md,
        telemetry_text=telemetry_text,
        look_board=look_board,
        prev_screenshot=prev_screenshot,
        model=model,
    )
    resp, latency_ms = call_gemini_decisions(payload, api_key=api_key, transport=transport)
    answers = resp.get("answers") or {}
    questions_spec = payload["questions"]

    checklist: dict[str, dict[str, Any]] = {}
    failed_checks: list[dict[str, Any]] = []
    lane_failures: dict[str, list[str]] = {}
    probs: list[float] = []

    for qid, lane in question_lanes.items():
        ans = answers.get(qid) or {}
        p = float(ans.get("noul", 0.5))
        conf = float(ans.get("confidence", 0.0))
        passed = p >= pass_threshold
        checklist[qid] = {
            "prob": round(p, 4),
            "confidence": round(conf, 4),
            "passed": passed,
            "lane": lane,
            "instructions": questions_spec[qid]["instructions"],
        }
        if qid != "improved_over_prev":
            probs.append(p)
        if not passed:
            failed_checks.append({"id": qid, "prob": round(p, 4), "lane": lane, "check": questions_spec[qid]["instructions"]})
            lane_failures.setdefault(lane, []).append(f"[{qid} p={p:.2f}] {questions_spec[qid]['instructions']}")

    tier_ans = answers.get("overall_visual_tier") or {}
    tier_score_0_4 = float(tier_ans.get("score", 2.0))
    tier_10 = max(0.0, min(10.0, (tier_score_0_4 / 4.0) * 10.0))
    checklist_10 = (sum(probs) / len(probs) * 10.0) if probs else tier_10
    # Calibrated blend: 65% concrete checklist probability average + 35% overall visual tier rubric
    calibrated_score = round(0.65 * checklist_10 + 0.35 * tier_10, 2)

    # Gate empty scaffolds so bare cubes never get inflated scores
    not_empty_p = float((answers.get("not_empty_scaffold") or {}).get("noul", 1.0))
    if not_empty_p < 0.35:
        calibrated_score = round(min(calibrated_score, 1.8 * not_empty_p / 0.35 + 0.5), 2)

    primary_lane_ans = answers.get("primary_failing_lane") or {}
    improved_ans = answers.get("improved_over_prev")
    failed_checks.sort(key=lambda x: x["prob"])
    usage = resp.get("usage") or {}
    input_tokens = int(usage.get("total_input_tokens") or usage.get("total_tokens") or 0)
    est_usd = round((input_tokens / 1_000_000.0) * 0.10, 6)

    return {
        "model": model,
        "latency_ms": round(latency_ms, 1),
        "input_tokens": input_tokens,
        "est_usd": est_usd,
        "calibrated_score": calibrated_score,
        "checklist_score_10": round(checklist_10, 2),
        "tier_score_10": round(tier_10, 2),
        "passed_count": sum(1 for k, v in checklist.items() if k != "improved_over_prev" and v["passed"]),
        "total_checks": sum(1 for k in checklist if k != "improved_over_prev"),
        "primary_failing_lane": primary_lane_ans.get("choice", "none"),
        "primary_lane_probs": primary_lane_ans.get("probabilities") or {},
        "improved_over_prev": (
            {"prob": round(float(improved_ans.get("noul", 0.5)), 4), "passed": float(improved_ans.get("noul", 0.5)) >= 0.5}
            if isinstance(improved_ans, dict)
            else None
        ),
        "failed_checks": failed_checks,
        "lane_failures": lane_failures,
        "checklist": checklist,
    }


def vet_asset_preview(
    preview_images: Sequence[Path],
    *,
    item_description: str,
    style_notes: str = "",
    audit_text: str = "",
    api_key: str | None = None,
    model: str = DEFAULT_DECISION_MODEL,
    pass_threshold: float = 0.60,
    transport: Callable[[str, dict[str, str], bytes, float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Vet a Stage 0 candidate asset preview (`model_look` or thumbnail) via `gemini-decision-1` before committing."""
    parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"Evaluate this candidate 3D asset preview for a Three.js game.\n"
                f"Requested item: {item_description.strip()[:400]}\n"
                + (f"Target art style / palette: {style_notes.strip()[:500]}\n" if style_notes.strip() else "")
                + (f"Model audit telemetry: {audit_text.strip()[:500]}\n" if audit_text.strip() else "")
            ),
        }
    ]
    for img in preview_images:
        if img.is_file():
            parts.append(_encode_image_part(img))

    questions: dict[str, dict[str, Any]] = {
        "matches_requested_item": {
            "type": "noul",
            "instructions": f"Does this 3D model actually depict the requested item ({item_description.strip()[:160]})?",
            "criteria": {
                "true_description": "Clearly recognizable as the requested character, prop, or landmark.",
                "false_description": "Wrong object, abstract blob, or unrelated subject.",
            },
        },
        "matches_art_style": {
            "type": "noul",
            "instructions": "Does this asset's visual style, palette, and proportions fit the requested game look (not clashing photoreal/muddy/bloated)?",
            "criteria": {
                "true_description": "Style, materials, and proportions fit the requested aesthetic cleanly.",
                "false_description": "Harsh style clash (e.g. muddy photoreal scan in a bright stylized game) or bloated textures.",
            },
        },
        "geometry_clean_not_distorted": {
            "type": "noul",
            "instructions": "Is the geometry clean, upright, properly proportioned, and free of severe distortion, clipping, or broken rig scaling?",
            "criteria": {
                "true_description": "Clean silhouette, upright orientation, normal proportions, healthy audit stats.",
                "false_description": "Squashed/stretched axes, upside down, broken rig, or excessive texture/triangle bloat.",
            },
        },
    }
    payload = {"model": model, "input": parts, "questions": questions}
    resp, latency_ms = call_gemini_decisions(payload, api_key=api_key, transport=transport)
    answers = resp.get("answers") or {}
    checks: dict[str, dict[str, Any]] = {}
    failed_reasons: list[str] = []
    probs: list[float] = []
    for qid in ("matches_requested_item", "matches_art_style", "geometry_clean_not_distorted"):
        p = float((answers.get(qid) or {}).get("noul", 0.5))
        passed = p >= pass_threshold
        checks[qid] = {"prob": round(p, 4), "passed": passed}
        probs.append(p)
        if not passed:
            failed_reasons.append(f"{qid} (p={p:.2f})")
    usage = resp.get("usage") or {}
    input_tokens = int(usage.get("total_input_tokens") or usage.get("total_tokens") or 0)
    est_usd = round((input_tokens / 1_000_000.0) * 0.10, 6)
    avg_p = sum(probs) / len(probs) if probs else 0.0
    return {
        "ok": len(failed_reasons) == 0,
        "score": round(avg_p * 10.0, 2),
        "failed_reasons": failed_reasons,
        "checks": checks,
        "latency_ms": round(latency_ms, 1),
        "est_usd": est_usd,
    }


def _cli_main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Gemini Decisions API helper for Paprika Swarm.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_vet = sub.add_parser("vet", help="Vet a Stage 0 candidate asset preview image via gemini-decision-1.")
    p_vet.add_argument("--item", required=True)
    p_vet.add_argument("--style", default="")
    p_vet.add_argument("--audit", default="")
    p_vet.add_argument("images", nargs="+", type=Path)
    args = parser.parse_args(argv)
    if args.cmd == "vet":
        if not resolve_gemini_api_key():
            print(json.dumps({"ok": True, "skipped": True, "reason": "no GEMINI_API_KEY"}))
            return 0
        res = vet_asset_preview(
            args.images,
            item_description=args.item,
            style_notes=args.style,
            audit_text=args.audit,
        )
        print(json.dumps(res, indent=2))
        return 0 if res["ok"] else 2
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main())
