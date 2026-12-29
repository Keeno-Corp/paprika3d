"""Durable defect & experiment ledger, run-ID attempt tags, and worker-hour accounting for Paprika Swarm.

Stdlib-only module vendored into `swarm/src/swarm_coordinator/recovery.py`.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import hashlib
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Sequence
from uuid import uuid4

ATTEMPTS_TAG_ROOT = "paprika-swarm/attempts"
_SAFE_RUN_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_FILE_HINT_RE = re.compile(
    r"(?:^|[\s`'\"(\[])([A-Za-z0-9_./-]+\.(?:html|htm|js|mjs|cjs|ts|tsx|jsx|css|json|glsl|wgsl))(?:$|[\s`'\".,:;)\]])"
)
_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "when", "does", "not",
        "are", "was", "were", "has", "have", "had", "still", "very", "too", "its", "can",
        "cannot", "cant", "could", "should", "would", "after", "before", "while", "during",
        "game", "wave", "player", "screen", "issue", "glitch", "bug", "fix", "needs", "need",
        "more", "less", "only", "also", "just", "over", "under", "near", "some", "all",
    }
)
_WORKER_INVOCATION_KINDS = frozenset(
    {"worker", "retry", "rejection_repair", "event_repair", "caller_repair", "recovery", "experiment"}
)
_HEX_SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")


def sanitize_run_id(raw: str | None) -> str:
    """Return a git-ref-safe run ID, generating a unique timestamped one when omitted."""
    cleaned = _SAFE_RUN_ID_RE.sub("-", str(raw or "").strip()).strip("-.")
    if not cleaned:
        return f"{int(time.time())}-{uuid4().hex[:8]}"
    return cleaned[:64]


def attempt_tag_prefix(run_id: str) -> str:
    return f"{ATTEMPTS_TAG_ROOT}/{sanitize_run_id(run_id)}"


def attempt_tag_name(run_id: str, wave: int, exp_idx: int | None = None) -> str:
    prefix = attempt_tag_prefix(run_id)
    if exp_idx is None:
        return f"{prefix}/wave-{int(wave)}"
    return f"{prefix}/wave-{int(wave)}-exp-{int(exp_idx)}"


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )


def tag_attempt(
    repo_root: Path | str,
    run_id: str,
    wave: int,
    sha: str,
    *,
    exp_idx: int | None = None,
) -> str | None:
    """Create or update a run-ID-namespaced attempt tag pointing to `sha` without touching other runs."""
    commit = str(sha or "").strip()
    if not commit or not _HEX_SHA_RE.match(commit):
        return None
    root = Path(repo_root).resolve()
    verified = _git(root, "rev-parse", "--verify", f"{commit}^{{commit}}")
    if verified.returncode != 0:
        return None
    full_sha = verified.stdout.strip()
    tag = attempt_tag_name(run_id, wave, exp_idx=exp_idx)
    res = _git(root, "tag", "-f", tag, full_sha)
    return tag if res.returncode == 0 else None


def list_run_attempt_refs(repo_root: Path | str, run_id: str) -> list[str]:
    """List full `refs/tags/paprika-swarm/attempts/<run_id>/*` refs present in `repo_root`."""
    root = Path(repo_root).resolve()
    ref_prefix = f"refs/tags/{attempt_tag_prefix(run_id)}"
    res = _git(root, "for-each-ref", "--format=%(refname)", ref_prefix)
    if res.returncode != 0:
        return []
    return sorted(line.strip() for line in res.stdout.splitlines() if line.strip())


def _stem_token(tok: str) -> str:
    if len(tok) >= 6 and tok.endswith("ing"):
        return tok[:-3]
    if len(tok) >= 5 and tok.endswith("ed"):
        return tok[:-2]
    if len(tok) >= 5 and tok.endswith("es"):
        return tok[:-2]
    if len(tok) >= 4 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def extract_file_hint(text: str) -> str | None:
    m = _FILE_HINT_RE.search(str(text or ""))
    return m.group(1).lstrip("./") if m else None


def finding_tokens(text: str) -> frozenset[str]:
    raw = str(text or "").lower()
    toks = {_stem_token(w) for w in _WORD_RE.findall(raw) if len(w) >= 2}
    filtered = frozenset(t for t in toks if t not in _STOPWORDS and len(t) >= 2)
    return filtered or frozenset(toks)


def token_jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def finding_fingerprint(text: str) -> str:
    tokens = sorted(finding_tokens(text))
    hint = extract_file_hint(text) or ""
    payload = f"{hint}|{' '.join(tokens)}".encode("utf-8")
    return "f-" + hashlib.sha1(payload).hexdigest()[:10]


def _write_json_atomic(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


class ExperimentLedger:
    """Durable record of swarm attempts, normalized findings, recovery actions, and worker-hour efficiency."""

    def __init__(self, path: Path | str, run_id: str) -> None:
        self.path = Path(path).resolve()
        self.run_id = sanitize_run_id(run_id)
        self.attempts: list[dict[str, Any]] = []
        self.findings: list[dict[str, Any]] = []
        self.invocations: list[dict[str, Any]] = []
        self.recovery_actions: list[dict[str, Any]] = []
        self.reassessments_used: int = 0

    @classmethod
    def load(cls, path: Path | str, run_id: str) -> "ExperimentLedger":
        ledger_path = Path(path).resolve()
        eff_run_id = sanitize_run_id(run_id)
        inst = cls(ledger_path, eff_run_id)
        if not ledger_path.is_file():
            return inst
        try:
            raw = json.loads(ledger_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return inst
        if not isinstance(raw, dict):
            return inst
        if isinstance(raw.get("run_id"), str) and raw["run_id"].strip():
            # Keep caller's explicit run_id if it differs from a prior run's file, or preserve on resume
            # when caller passed the restored run_id.
            if raw["run_id"].strip() == eff_run_id:
                inst.run_id = eff_run_id
        if isinstance(raw.get("attempts"), list):
            inst.attempts = [dict(a) for a in raw["attempts"] if isinstance(a, Mapping)]
        if isinstance(raw.get("findings"), list):
            inst.findings = [dict(f) for f in raw["findings"] if isinstance(f, Mapping)]
        if isinstance(raw.get("invocations"), list):
            inst.invocations = [dict(inv) for inv in raw["invocations"] if isinstance(inv, Mapping)]
        if isinstance(raw.get("recovery_actions"), list):
            inst.recovery_actions = [dict(act) for act in raw["recovery_actions"] if isinstance(act, Mapping)]
        if isinstance(raw.get("run_id"), str) and raw["run_id"].strip() == eff_run_id:
            inst.reassessments_used = max(0, int(raw.get("reassessments_used") or 0))
        else:
            inst.reassessments_used = 0
        return inst

    def record_invocation(
        self,
        *,
        wave: int,
        agent_id: str,
        kind: str,
        wall_s: float,
        cost_usd: float | None = None,
        status: str = "ok",
    ) -> dict[str, Any]:
        dur = float(wall_s) if (wall_s is not None and math.isfinite(float(wall_s)) and float(wall_s) >= 0.0) else 0.0
        cost: float | None = None
        if cost_usd is not None:
            try:
                c = float(cost_usd)
                if math.isfinite(c) and c >= 0.0:
                    cost = round(c, 6)
            except (TypeError, ValueError):
                cost = None
        entry = {
            "run_id": self.run_id,
            "wave": int(wave),
            "agent_id": str(agent_id),
            "kind": str(kind),
            "wall_s": round(dur, 3),
            "cost_usd": cost,
            "status": str(status),
            "ts": round(time.time(), 3),
        }
        self.invocations.append(entry)
        return entry

    def record_attempt(
        self,
        *,
        wave: int,
        kind: str,
        strategy: str,
        baseline_sha: str,
        sha: str,
        tag: str | None,
        verdict: str,
        baseline_score: float | None = None,
        score: float | None = None,
        strict_improvement: bool = False,
        summary: str = "",
        dead_end_reason: str = "",
        files_changed: Sequence[str] = (),
        wall_s: float = 0.0,
        cost_usd: float | None = None,
        exp_idx: int | None = None,
        target_finding_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        attempt_id = f"{self.run_id}:w{int(wave)}" + (f"-exp{int(exp_idx)}" if exp_idx is not None else "")
        # Ensure uniqueness if multiple attempts occur on the same wave
        existing_ids = {str(a.get("id") or "") for a in self.attempts}
        if attempt_id in existing_ids:
            suffix = 2
            while f"{attempt_id}-{suffix}" in existing_ids:
                suffix += 1
            attempt_id = f"{attempt_id}-{suffix}"
        entry: dict[str, Any] = {
            "id": attempt_id,
            "run_id": self.run_id,
            "wave": int(wave),
            "exp_idx": int(exp_idx) if exp_idx is not None else None,
            "kind": str(kind),
            "strategy": str(strategy),
            "baseline_sha": str(baseline_sha or ""),
            "sha": str(sha or ""),
            "tag": str(tag) if tag else None,
            "verdict": str(verdict),
            "baseline_score": float(baseline_score) if baseline_score is not None else None,
            "score": float(score) if score is not None else None,
            "strict_improvement": bool(strict_improvement),
            "summary": str(summary or "")[:600],
            "dead_end_reason": str(dead_end_reason or "")[:400],
            "files_changed": [str(p) for p in files_changed][:40],
            "wall_s": round(max(0.0, float(wall_s or 0.0)), 3),
            "cost_usd": round(float(cost_usd), 6) if cost_usd is not None and math.isfinite(float(cost_usd)) else None,
            "target_finding_ids": [str(fid) for fid in target_finding_ids],
            "ts": round(time.time(), 3),
        }
        self.attempts.append(entry)
        return entry

    def record_findings(
        self,
        wave: int,
        glitches: Sequence[str],
        *,
        attempt_id: str | None = None,
        rolled_back: bool = False,
        scored: bool = True,
        targeted_finding_ids: Sequence[str] = (),
    ) -> list[dict[str, Any]]:
        """Update normalized cross-wave findings from a critique's `glitches` list."""
        cleaned = [str(g).strip() for g in glitches if str(g).strip()]
        seen_ids: set[str] = set()
        for text in cleaned:
            toks = finding_tokens(text)
            hint = extract_file_hint(text)
            best_match: dict[str, Any] | None = None
            best_sim = 0.0
            for existing in self.findings:
                ex_hint = existing.get("file_hint")
                if hint and ex_hint and hint != ex_hint:
                    continue
                ex_toks = finding_tokens(str(existing.get("text") or ""))
                sim = token_jaccard(toks, ex_toks)
                if sim >= 0.55 and (sim > best_sim or (sim == best_sim and existing.get("status") == "open")):
                    best_sim = sim
                    best_match = existing
            if best_match is not None:
                prev_last = int(best_match.get("last_wave") or 0)
                best_match["text"] = text
                if hint and not best_match.get("file_hint"):
                    best_match["file_hint"] = hint
                best_match["last_wave"] = int(wave)
                seen_waves = list(best_match.get("seen_waves") or [])
                if int(wave) not in seen_waves:
                    seen_waves.append(int(wave))
                best_match["seen_waves"] = seen_waves
                if prev_last == int(wave):
                    best_match["consecutive_waves"] = max(1, int(best_match.get("consecutive_waves") or 1))
                elif prev_last == int(wave) - 1:
                    best_match["consecutive_waves"] = int(best_match.get("consecutive_waves") or 0) + 1
                else:
                    best_match["consecutive_waves"] = 1
                best_match["status"] = "open"
                if attempt_id and (
                    rolled_back
                    or best_match["id"] in targeted_finding_ids
                    or (best_match.get("authorized_owner") and best_match["consecutive_waves"] >= 2)
                ):
                    tried = list(best_match.get("tried_attempt_ids") or [])
                    if attempt_id not in tried:
                        tried.append(attempt_id)
                        best_match["tried_attempt_ids"] = tried
                        best_match["failed_fix_attempts"] = int(best_match.get("failed_fix_attempts") or 0) + 1
                seen_ids.add(str(best_match["id"]))
            else:
                fid = f"F-{len(self.findings) + 1:03d}"
                entry: dict[str, Any] = {
                    "id": fid,
                    "fingerprint": finding_fingerprint(text),
                    "text": text,
                    "file_hint": hint,
                    "first_wave": int(wave),
                    "last_wave": int(wave),
                    "seen_waves": [int(wave)],
                    "consecutive_waves": 1,
                    "failed_fix_attempts": 1 if (rolled_back and attempt_id) else 0,
                    "authorized_owner": None,
                    "tried_attempt_ids": [attempt_id] if (rolled_back and attempt_id) else [],
                    "status": "open",
                }
                self.findings.append(entry)
                seen_ids.add(fid)

        if scored and not rolled_back:
            for existing in self.findings:
                if existing.get("status") == "open" and str(existing.get("id")) not in seen_ids:
                    existing["status"] = "resolved"
                    existing["consecutive_waves"] = 0
        elif rolled_back and attempt_id:
            for fid in targeted_finding_ids:
                for existing in self.findings:
                    if existing.get("id") == fid and fid not in seen_ids:
                        tried = list(existing.get("tried_attempt_ids") or [])
                        if attempt_id not in tried:
                            tried.append(attempt_id)
                            existing["tried_attempt_ids"] = tried
                            existing["failed_fix_attempts"] = int(existing.get("failed_fix_attempts") or 0) + 1

        return [dict(f) for f in self.findings if f.get("status") == "open"]

    def record_recovery_action(
        self,
        *,
        wave: int,
        trigger: str,
        summary: str,
        finding_ids: Sequence[str] = (),
        owner_files: Sequence[str] = (),
        outcome: str = "",
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        action: dict[str, Any] = {
            "run_id": self.run_id,
            "wave": int(wave),
            "trigger": str(trigger),
            "summary": str(summary)[:400],
            "finding_ids": [str(fid) for fid in finding_ids],
            "owner_files": [str(p) for p in owner_files],
            "outcome": str(outcome),
            "ts": round(time.time(), 3),
            **(dict(extra) if extra else {}),
        }
        self.recovery_actions.append(action)
        return action

    def open_findings(self) -> list[dict[str, Any]]:
        return [f for f in self.findings if f.get("status") == "open"]

    def dead_ends_for_finding(self, finding_id: str) -> list[dict[str, Any]]:
        target = next((f for f in self.findings if f.get("id") == finding_id), None)
        tried_ids = set(target.get("tried_attempt_ids") or ()) if target else set()
        out: list[dict[str, Any]] = []
        for att in self.attempts:
            if att.get("verdict") in ("rolled_back", "tied", "rejected_syntax", "failed"):
                if (not tried_ids) or (att.get("id") in tried_ids) or (finding_id in (att.get("target_finding_ids") or ())):
                    out.append(att)
        return out[-6:]

    def metrics(self) -> dict[str, Any]:
        run_invs = [inv for inv in self.invocations if inv.get("run_id", self.run_id) == self.run_id]
        run_atts = [att for att in self.attempts if att.get("run_id", self.run_id) == self.run_id]
        run_acts = [act for act in self.recovery_actions if act.get("run_id", self.run_id) == self.run_id]
        total_worker_s = sum(
            float(inv.get("wall_s") or 0.0)
            for inv in run_invs
            if str(inv.get("kind") or "") in _WORKER_INVOCATION_KINDS
        )
        total_critic_s = sum(
            float(inv.get("wall_s") or 0.0)
            for inv in run_invs
            if str(inv.get("kind") or "") not in _WORKER_INVOCATION_KINDS
        )
        total_worker_hours = round(total_worker_s / 3600.0, 6)
        verified_promotions = sum(1 for att in run_atts if att.get("strict_improvement") is True)
        net_score_gain = 0.0
        for att in run_atts:
            if att.get("strict_improvement") is not True:
                continue
            sc = att.get("score")
            base = att.get("baseline_score")
            if isinstance(sc, (int, float)):
                base_val = float(base) if isinstance(base, (int, float)) and float(base) >= 0.0 else 0.0
                if float(sc) > base_val:
                    net_score_gain += float(sc) - base_val
        improvements_per_worker_hour = (
            round(verified_promotions / total_worker_hours, 4) if total_worker_hours > 0.0 else 0.0
        )
        net_score_gain_per_worker_hour = (
            round(net_score_gain / total_worker_hours, 4) if total_worker_hours > 0.0 else 0.0
        )
        preserved_failed_attempts = sum(
            1
            for att in run_atts
            if att.get("verdict") in ("rolled_back", "tied", "rejected_syntax", "failed")
        )
        return {
            "total_worker_seconds": round(total_worker_s, 3),
            "total_critic_seconds": round(total_critic_s, 3),
            "total_worker_hours": total_worker_hours,
            "verified_promotions": verified_promotions,
            "improvements_per_worker_hour": improvements_per_worker_hour,
            "net_score_gain": round(net_score_gain, 4),
            "net_score_gain_per_worker_hour": net_score_gain_per_worker_hour,
            "preserved_failed_attempts": preserved_failed_attempts,
            "recovery_actions": len(run_acts),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": 1,
            "run_id": self.run_id,
            "reassessments_used": self.reassessments_used,
            "metrics": self.metrics(),
            "findings": self.findings,
            "attempts": self.attempts,
            "invocations": self.invocations,
            "recovery_actions": self.recovery_actions,
        }

    def save(self) -> Path:
        _write_json_atomic(self.path, self.to_dict())
        return self.path


# ---------------------------------------------------------------------------
# Phase 2B: Inline HTML/JS syntax verification, dynamic file ownership,
# isolated recovery runner, and 4-trigger plateau recovery helpers.
# ---------------------------------------------------------------------------

_JS_SCRIPT_TYPES = frozenset(
    {"", "text/javascript", "application/javascript", "text/ecmascript", "application/ecmascript", "module"}
)
_SOURCE_EXTS = frozenset({".html", ".htm", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".css"})
_SKIP_DIR_PARTS = frozenset({"node_modules", "paprika-swarm", "paprika3d", "paprika-loop", ".git", "dist", "build"})
_GENERATED_HELPER_FILES = frozenset({"geo.js", "fx.js", "fx.d.ts", "navmesh.js"})


class _InlineScriptExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.scripts: list[tuple[bool, int, str]] = []
        self._in_script = False
        self._is_module = False
        self._start_line = 1
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "script":
            return
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        if attr_map.get("src"):
            return
        stype = attr_map.get("type", "").split(";", 1)[0].strip().lower()
        if stype not in _JS_SCRIPT_TYPES:
            return
        self._in_script = True
        self._is_module = stype == "module"
        self._start_line = self.getpos()[0]
        self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_script:
            body = "".join(self._buf)
            if body.strip():
                self.scripts.append((self._is_module, self._start_line, body))
            self._in_script = False
            self._buf = []


def extract_inline_html_scripts(html_text: str) -> list[tuple[bool, int, str]]:
    """Return `(is_module, start_line, body)` for every inline JS `<script>` block in `html_text`."""
    parser = _InlineScriptExtractor()
    parser.feed(html_text)
    parser.close()
    return parser.scripts


def verify_candidate_syntax(
    worktree: Path | str,
    base_sha: str,
    head_sha: str,
    *,
    paprika_bin: str | None = None,
    run_tests: bool = False,
    changed_files: Sequence[str] | None = None,
    test_timeout_s: float = 300.0,
) -> tuple[bool, list[str]]:
    """Syntax-check all modified `.js`/`.mjs`/`.cjs` files and inline `<script>` blocks in modified `.html` files."""
    wt = Path(worktree).resolve()
    errors: list[str] = []
    if changed_files is not None:
        rel_paths = [str(p).strip() for p in changed_files if str(p).strip()]
    elif base_sha and head_sha and base_sha != head_sha:
        diff = _git(wt, "diff", "--name-only", base_sha, head_sha)
        rel_paths = [ln.strip() for ln in diff.stdout.splitlines() if ln.strip()]
    else:
        st = _git(wt, "status", "--porcelain")
        rel_paths = [ln[3:].strip().split(" -> ")[-1] for ln in st.stdout.splitlines() if len(ln) >= 4]

    node_bin = shutil.which("node")
    if node_bin:
        with tempfile.TemporaryDirectory(prefix="paprika-syntax-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            for rel in rel_paths:
                full = wt / rel
                if not full.is_file():
                    continue
                low = rel.lower()
                if low.endswith((".js", ".mjs", ".cjs")):
                    try:
                        res = subprocess.run(
                            [node_bin, "--check", str(full)],
                            cwd=str(wt),
                            capture_output=True,
                            text=True,
                            timeout=20,
                            check=False,
                        )
                    except subprocess.TimeoutExpired:
                        errors.append(f"{rel}: node --check timed out after 20s")
                        continue
                    if res.returncode != 0:
                        detail = (res.stderr or res.stdout or "syntax error").strip()[:500]
                        errors.append(f"{rel}: {detail}")
                elif low.endswith((".html", ".htm")):
                    html_txt = full.read_text(encoding="utf-8", errors="replace")
                    blocks = extract_inline_html_scripts(html_txt)
                    for idx, (is_mod, line_no, body) in enumerate(blocks):
                        ext = ".mjs" if is_mod else ".cjs"
                        tmp_script = tmp_root / f"inline_{idx}{ext}"
                        tmp_script.write_text(body, encoding="utf-8")
                        try:
                            res = subprocess.run(
                                [node_bin, "--check", str(tmp_script)],
                                cwd=str(wt),
                                capture_output=True,
                                text=True,
                                timeout=20,
                                check=False,
                            )
                        except subprocess.TimeoutExpired:
                            errors.append(f"{rel}:<script> line {line_no}: node --check timed out after 20s")
                            continue
                        if res.returncode != 0:
                            detail = (res.stderr or res.stdout or "inline script syntax error").strip()[:500]
                            errors.append(f"{rel}:<script> line {line_no}: {detail}")

    if not errors and run_tests and paprika_bin and paprika_bin.strip() != "false":
        has_checks = (wt / "game-tests.json").is_file() or (wt / "game-contract.json").is_file()
        if has_checks:
            cmd = f"{paprika_bin} check --cwd . --url index.html --ci --json"
            check_timeout = max(30.0, float(test_timeout_s))
            try:
                res = subprocess.run(
                    cmd,
                    shell=True,
                    cwd=str(wt),
                    capture_output=True,
                    text=True,
                    timeout=check_timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                errors.append(f"paprika check --ci timed out after {int(check_timeout)}s")
            else:
                if res.returncode != 0:
                    detail = (res.stderr or res.stdout or "paprika check failed").strip()[:600]
                    errors.append(f"paprika check --ci failed: {detail}")

    return len(errors) == 0, errors


def _is_test_source_path(rel: str) -> bool:
    parts = [p.lower() for p in Path(rel).parts]
    if any(p in ("test", "tests", "__tests__") for p in parts[:-1]):
        return True
    name = parts[-1] if parts else ""
    return ".test." in name or ".spec." in name


def list_repo_source_files(repo_root: Path | str, ref: str = "HEAD", *, include_tests: bool = False) -> list[str]:
    """List tracked source files (`.html`, `.js`, `.ts`, `.css`, etc.) at `ref`, excluding dotfiles and tests by default."""
    root = Path(repo_root).resolve()
    res = _git(root, "ls-tree", "-r", "--name-only", ref)
    paths: list[str] = []
    if res.returncode == 0:
        candidates = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    else:
        candidates = [
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file()
        ]
    for rel in candidates:
        parts = Path(rel).parts
        if any(part in _SKIP_DIR_PARTS or part.startswith(".") for part in parts):
            continue
        if Path(rel).name in _GENERATED_HELPER_FILES:
            continue
        if not include_tests and _is_test_source_path(rel):
            continue
        if Path(rel).suffix.lower() in _SOURCE_EXTS:
            paths.append(rel)
    return sorted(paths)


def resolve_finding_owner_files(
    repo_root: Path | str,
    ref: str,
    finding: Mapping[str, Any],
    *,
    recent_files: Sequence[str] = (),
) -> list[str]:
    """Deterministically resolve owning source file(s) for a repeated finding, covering single-file `index.html`."""
    root = Path(repo_root).resolve()
    all_files = list_repo_source_files(root, ref, include_tests=True)
    source_files = [p for p in all_files if not _is_test_source_path(p)] or all_files
    if not source_files:
        return ["index.html"] if (root / "index.html").is_file() else []

    text = str(finding.get("text") or "")
    hint = str(finding.get("file_hint") or extract_file_hint(text) or "").strip()
    if hint:
        if hint in all_files:
            return [hint]
        suffix_matches = [p for p in all_files if p.endswith("/" + hint) or p == hint]
        if suffix_matches:
            return [suffix_matches[0]]

    # Single-file HTML game (e.g. index.html with inline script and no JS/TS modules)
    non_html = [p for p in source_files if not p.lower().endswith((".html", ".htm", ".css"))]
    if not non_html and "index.html" in source_files:
        return ["index.html"]

    toks = finding_tokens(text)
    recent_set = set(recent_files)
    scored: list[tuple[float, str]] = []
    for rel in source_files:
        score = 0.0
        path_toks = finding_tokens(rel.replace("/", " ").replace("-", " ").replace("_", " "))
        score += 3.0 * len(toks & path_toks)
        blob = _git(root, "show", f"{ref}:{rel}")
        if blob.returncode == 0 and blob.stdout:
            low_body = blob.stdout[:2_000_000].lower()
            hits = sum(1 for t in toks if len(t) >= 3 and t in low_body)
            score += float(hits)
            if rel == "index.html" and "<script" in low_body:
                score += 0.5
        if rel in recent_set:
            score += 0.75
        if score > 0.0:
            scored.append((score, rel))

    if scored:
        scored.sort(key=lambda item: (-item[0], item[1]))
        top_score = scored[0][0]
        owners = [rel for sc, rel in scored[:2] if sc >= max(1.0, top_score * 0.6)]
        return owners or [scored[0][1]]

    if "index.html" in source_files:
        return ["index.html"]
    if "src/main.js" in source_files:
        return ["src/main.js"]
    return [source_files[0]]


def unwrap_agent_output(raw: str) -> tuple[str, dict[str, Any]]:
    """Unwrap a Claude/adapter JSON result envelope if present; returns `(text, meta)`."""
    text = str(raw or "").strip()
    meta: dict[str, Any] = {}
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "result" and isinstance(obj.get("result"), str):
            meta = obj
            return str(obj["result"]), meta
    return text, meta


def parse_structured_json(raw: str) -> dict[str, Any] | None:
    """Extract a JSON dict from raw/fenced agent text (unwrapping adapter result envelopes first)."""
    inner, _meta = unwrap_agent_output(raw)
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", inner.strip())
    for candidate in (cleaned, inner.strip()):
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    # Fallback: locate outermost balanced `{...}` object in the text
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return None
    return None


def extract_competing_hypotheses(raw: str, *, max_items: int = 3) -> list[dict[str, Any]]:
    """Parse `COMPETING_HYPOTHESES` (or `competing_hypotheses` / `experiments`) from a fresh-context agent."""
    obj = parse_structured_json(raw)
    if not isinstance(obj, dict):
        return []
    raw_list = (
        obj.get("COMPETING_HYPOTHESES")
        or obj.get("competing_hypotheses")
        or obj.get("hypotheses")
        or obj.get("experiments")
    )
    if not isinstance(raw_list, list):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_list[:max_items], start=1):
        if isinstance(item, str) and item.strip():
            out.append({"name": f"hypothesis-{idx}", "approach": item.strip(), "files": []})
        elif isinstance(item, Mapping):
            approach = str(item.get("approach") or item.get("description") or item.get("plan") or item.get("hypothesis") or "").strip()
            if not approach:
                continue
            name = str(item.get("name") or item.get("id") or f"hypothesis-{idx}").strip()
            files = [str(f).strip() for f in (item.get("files") or ()) if str(f).strip()]
            out.append({"name": name, "approach": approach, "files": files})
    return out


def parse_reassessment_output(raw: str) -> dict[str, Any]:
    """Parse Trigger 4 fresh-context strategy reassessment JSON safely."""
    obj = parse_structured_json(raw)
    if not isinstance(obj, dict):
        return {"action": "stop", "diagnosis": "Unparseable reassessment output", "drop_tracks": [], "assignments": [], "experiments": []}
    action = str(obj.get("action") or "stop").strip().lower()
    if action not in ("pivot", "competing_experiments", "stop"):
        action = "stop"
    return {
        "action": action,
        "diagnosis": str(obj.get("diagnosis") or "").strip()[:600],
        "drop_tracks": [str(x).strip() for x in (obj.get("drop_tracks") or ()) if str(x).strip()][:10],
        "assignments": [x for x in (obj.get("assignments") or ()) if isinstance(x, (str, Mapping))][:8],
        "experiments": extract_competing_hypotheses(json.dumps({"experiments": obj.get("experiments") or []})),
    }


def _brief_excerpt(repo_root: Path, max_chars: int = 1500) -> str:
    brief = repo_root / "BRIEF.md"
    if not brief.is_file():
        return ""
    return brief.read_text(encoding="utf-8", errors="replace").strip()[:max_chars]


def build_trigger1_owner_prompt(
    finding: Mapping[str, Any],
    owner_files: Sequence[str],
    *,
    wave: int,
    dead_ends: Sequence[Mapping[str, Any]] = (),
) -> str:
    files_str = ", ".join(f"`{p}`" for p in owner_files)
    dead_block = ""
    if dead_ends:
        lines = [
            f"- Attempt `{d.get('id')}` ({d.get('verdict')}): {d.get('dead_end_reason') or d.get('summary') or 'failed'}"
            for d in dead_ends[-4:]
        ]
        dead_block = "\nPrevious unsuccessful attempts (DO NOT repeat these):\n" + "\n".join(lines) + "\n"
    return (
        f"AUTHORIZED DEFECT OWNER (Wave {wave}, Finding {finding.get('id')} — seen {finding.get('consecutive_waves', 2)} times).\n"
        f"You are explicitly authorized to edit ONLY these file(s): {files_str}.\n"
        f"Peer workers in this wave are kept off {files_str} so you can fix this cleanly without conflicts.\n"
        f"Unresolved finding to fix:\n- {finding.get('text')}\n"
        f"{dead_block}"
        "Verify your syntax (for HTML files, verify every inline <script> block; for JS files, run `node --check`), "
        "and commit your changes to your branch."
    )


def build_trigger2_fresh_prompt(
    repo_root: Path,
    finding: Mapping[str, Any],
    owner_files: Sequence[str],
    dead_ends: Sequence[Mapping[str, Any]],
) -> str:
    brief = _brief_excerpt(repo_root, 1500)
    dead_lines = [
        f"- Attempt `{d.get('id')}` (tag `{d.get('tag')}`, verdict `{d.get('verdict')}`, score={d.get('score')}): "
        f"{d.get('dead_end_reason') or d.get('summary') or 'did not resolve defect'}"
        for d in dead_ends[-6:]
    ] or ["- (none recorded)"]
    files_str = ", ".join(f"`{p}`" for p in owner_files) if owner_files else "(inspect repo)"
    return (
        "FRESH-CONTEXT ROOT-CAUSE RECOVERY (isolated worktree at frozen best commit).\n"
        "Two previous fix attempts failed to resolve this defect. Do NOT repeat the earlier approaches.\n\n"
        f"Isolated defect ({finding.get('id')}):\n{finding.get('text')}\n\n"
        f"Likely owning file(s): {files_str}\n\n"
        "Preserved dead-end history (FORBIDDEN to repeat):\n"
        + "\n".join(dead_lines)
        + (f"\n\nBRIEF.md excerpt:\n{brief}\n" if brief else "\n")
        + "\nChoose ONE of two outputs:\n"
        "Option A (Direct root-cause fix): Implement a fundamentally different root-cause fix in this isolated worktree, "
        "syntax-check it, and commit your changes.\n"
        "Option B (Competing hypotheses — make NO commit): If 2–3 genuinely distinct, mutually exclusive approaches could solve "
        "this best, make NO file edits or commits and respond ONLY with valid JSON:\n"
        '{"COMPETING_HYPOTHESES": [{"name": "approach-a", "approach": "...", "files": ["..."]}, {"name": "approach-b", "approach": "...", "files": ["..."]}]}'
    )


def build_trigger3_experiment_prompt(
    repo_root: Path,
    finding: Mapping[str, Any] | None,
    hypothesis: Mapping[str, Any],
    *,
    exp_idx: int,
    dead_ends: Sequence[Mapping[str, Any]] = (),
) -> str:
    brief = _brief_excerpt(repo_root, 1200)
    files = hypothesis.get("files") or ()
    files_hint = f"Target files: {', '.join(f'`{f}`' for f in files)}\n" if files else ""
    defect_block = f"Target defect ({finding.get('id')}): {finding.get('text')}\n" if finding else ""
    dead_block = ""
    if dead_ends:
        dead_block = "Avoid these dead ends:\n" + "\n".join(
            f"- {d.get('dead_end_reason') or d.get('summary') or d.get('id')}" for d in dead_ends[-4:]
        ) + "\n"
    return (
        f"COMPETING EXPERIMENT #{exp_idx} (`{hypothesis.get('name', f'exp-{exp_idx}')}`) from frozen best baseline.\n"
        "Your branch will be evaluated independently in a blind comparison against the baseline — it will NEVER be merged with rival experiments.\n"
        f"{defect_block}"
        f"Assigned approach: {hypothesis.get('approach')}\n"
        f"{files_hint}"
        f"{dead_block}"
        + (f"BRIEF.md excerpt:\n{brief}\n" if brief else "")
        + "Implement ONLY this approach cleanly, syntax-check all modified JS/HTML inline scripts, and commit your change in this isolated worktree."
    )


def build_trigger4_reassess_prompt(
    repo_root: Path,
    ledger: ExperimentLedger,
    *,
    ref: str = "HEAD",
) -> str:
    brief = _brief_excerpt(repo_root, 1800)
    files = list_repo_source_files(repo_root, ref)[:40]
    open_f = ledger.open_findings()[:8]
    recent_att = ledger.attempts[-8:]
    findings_txt = "\n".join(
        f"- {f.get('id')} (seen {f.get('consecutive_waves')}x, failed_fixes={f.get('failed_fix_attempts')}): {f.get('text')}"
        for f in open_f
    ) or "- (none)"
    attempts_txt = "\n".join(
        f"- {a.get('id')} [{a.get('strategy')}] verdict={a.get('verdict')} score={a.get('score')} files={a.get('files_changed', [])[:4]}: {a.get('dead_end_reason') or a.get('summary')[:120]}"
        for a in recent_att
    ) or "- (none)"
    return (
        "READ-ONLY STRATEGY REASSESSMENT (3+ unchanged waves — plateau recovery).\n"
        "Do NOT edit any files or make any commits. Diagnose why recent waves stalled and choose the next move.\n\n"
        f"Tracked source files:\n{', '.join(files) or '(none)'}\n\n"
        f"Open findings:\n{findings_txt}\n\n"
        f"Recent attempts from EXPERIMENTS.json:\n{attempts_txt}\n\n"
        + (f"BRIEF.md excerpt:\n{brief}\n\n" if brief else "")
        + "Respond ONLY with strict JSON:\n"
        '{"action": "pivot" | "competing_experiments" | "stop", '
        '"diagnosis": "concise root-cause diagnosis", '
        '"drop_tracks": ["..."], '
        '"assignments": [{"owner_files": ["..."], "task": "..."}], '
        '"experiments": [{"name": "...", "approach": "...", "files": ["..."]}]}'
    )


@dataclass(frozen=True)
class IsolatedExperimentSpec:
    agent_id: str
    task: str
    command: str
    timeout_s: float = 300.0
    read_only: bool = False
    exp_idx: int | None = None
    finding_ids: tuple[str, ...] = ()
    label: str = ""


@dataclass
class IsolatedExperimentResult:
    agent_id: str
    exp_idx: int | None
    base_sha: str
    commit_sha: str | None
    files_changed: list[str]
    returncode: int
    timed_out: bool
    stdout: str
    stderr: str
    result_text: str
    parsed_json: dict[str, Any] | None
    cost_usd: float | None
    tokens: int
    turns: int
    wall_s: float
    syntax_ok: bool
    syntax_errors: list[str]


def _link_recovery_runtime(repo_root: Path, wt: Path, shared_node_modules: Path | None) -> None:
    if shared_node_modules is not None and shared_node_modules.is_dir():
        dst = wt / "node_modules"
        if not dst.exists() and not dst.is_symlink():
            try:
                dst.symlink_to(shared_node_modules.resolve())
            except OSError:
                pass
    for name in ("geo.js", "fx.js", "fx.d.ts", "navmesh.js", ".mcp.json"):
        src = repo_root / name
        dst = wt / name
        if src.is_file() and not dst.exists():
            try:
                shutil.copy2(src, dst)
            except OSError:
                pass


def _inject_claude_budget_flag(command: str, harness: str, budget_usd: float | None) -> str:
    if str(harness or "claude").strip().lower() != "claude":
        return command
    if budget_usd is None or not math.isfinite(budget_usd) or budget_usd <= 0.0:
        return command
    if "--max-budget-usd" in command or "--adapter-exec" in command:
        return command
    if "claude" in shlex.split(command)[0:2]:
        return f"{command} --max-budget-usd {round(budget_usd, 2):.2f}"
    return command


def run_isolated_experiments(
    repo_root: Path | str,
    base_sha: str,
    specs: Sequence[IsolatedExperimentSpec],
    *,
    run_id: str,
    harness: str = "claude",
    shared_node_modules: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
    max_concurrency: int = 3,
    remaining_usd_budget: float | None = None,
    cancel_event: threading.Event | None = None,
    paprika_bin: str | None = None,
    run_tests: bool = False,
    verify_syntax: bool = True,
) -> list[IsolatedExperimentResult]:
    """Run 1..N isolated recovery/experiment agents on detached worktrees at frozen `base_sha`.

    Unlike `swarm_runner.run_swarm`:
    - Never touches `swarm/integration`, merge-train hooks, or auto-enqueue.
    - Never retries commitless agents (supporting Trigger 2 `COMPETING_HYPOTHESES` and Trigger 4 read-only JSON).
    - Captures full untruncated stdout so structured JSON responses are never truncated.
    - Cleans up every temporary worktree in `finally`.
    """
    from swarm_coordinator.claude_oauth_config import maybe_isolated_claude_config_dir
    from swarm_coordinator.paprika_swarm import PAPRIKA_ADAPTER_ENV, _CANCEL_EVENT, _run_managed_subprocess
    from swarm_coordinator.sandbox import SandboxPolicy, filter_sandbox_env

    root = Path(repo_root).resolve()
    spec_list = list(specs)
    if not spec_list:
        return []
    cancel = cancel_event or _CANCEL_EVENT
    git_common = _git(root, "rev-parse", "--git-common-dir").stdout.strip()
    common_dir = (root / git_common).resolve() if git_common else (root / ".git")
    wt_parent = common_dir / "swarm-coordinator" / "recovery"
    wt_parent.mkdir(parents=True, exist_ok=True)

    per_spec_budget: float | None = None
    if remaining_usd_budget is not None and math.isfinite(remaining_usd_budget) and remaining_usd_budget > 0.0:
        per_spec_budget = max(0.01, math.floor((remaining_usd_budget / max(1, len(spec_list))) * 100.0) / 100.0)

    def _run_one(spec: IsolatedExperimentSpec) -> IsolatedExperimentResult:
        t0 = time.monotonic()
        if cancel.is_set():
            return IsolatedExperimentResult(
                agent_id=spec.agent_id, exp_idx=spec.exp_idx, base_sha=base_sha, commit_sha=None,
                files_changed=[], returncode=143, timed_out=False, stdout="", stderr="cancelled",
                result_text="", parsed_json=None, cost_usd=None, tokens=0, turns=0, wall_s=0.0,
                syntax_ok=False, syntax_errors=["cancelled"],
            )
        safe_id = _SAFE_RUN_ID_RE.sub("-", spec.agent_id).strip("-") or "exp"
        wt = wt_parent / f"{sanitize_run_id(run_id)[:24]}-{safe_id}-{uuid4().hex[:6]}"
        add_res = _git(root, "worktree", "add", "--detach", str(wt), base_sha)
        if add_res.returncode != 0:
            return IsolatedExperimentResult(
                agent_id=spec.agent_id, exp_idx=spec.exp_idx, base_sha=base_sha, commit_sha=None,
                files_changed=[], returncode=1, timed_out=False, stdout="",
                stderr=f"git worktree add failed: {add_res.stderr.strip()}",
                result_text="", parsed_json=None, cost_usd=None, tokens=0, turns=0,
                wall_s=round(time.monotonic() - t0, 3), syntax_ok=False, syntax_errors=["worktree_add_failed"],
            )
        try:
            _link_recovery_runtime(root, wt, shared_node_modules)
            policy = SandboxPolicy()
            allowlist = (*policy.env_allowlist, *PAPRIKA_ADAPTER_ENV)
            merged_extra = dict(extra_env or {})
            merged_extra["SWARM_TASK"] = spec.task
            merged_extra["SWARM_AGENT_ID"] = spec.agent_id
            env = filter_sandbox_env(
                os.environ,
                SandboxPolicy(env_allowlist=allowlist),
                agent_id=spec.agent_id,
                extra_env=merged_extra,
            )
            if per_spec_budget is not None and str(harness).strip().lower() == "claude":
                env["PAPRIKA_RECOVERY_MAX_USD"] = f"{per_spec_budget:.2f}"
            # Never pass merge-train or sidecar vars into isolated recovery worktrees
            for strip_key in (
                "SWARM_MERGE_MODE", "SWARM_COORDINATOR_DB", "SWARM_SIDECAR_URL",
                "SWARM_SIDECAR_HOOK_TOKEN", "SWARM_SIDECAR_SESSION_TOKEN", "SWARM_BOARD_ID",
            ):
                env.pop(strip_key, None)

            claude_source_dir = (extra_env or {}).get("CLAUDE_CONFIG_DIR") or os.environ.get("CLAUDE_CONFIG_DIR")
            eff_cmd = _inject_claude_budget_flag(spec.command, harness, per_spec_budget)
            with maybe_isolated_claude_config_dir(
                harness,
                prefix=f"paprika-rec-{safe_id}-",
                source_dir=claude_source_dir,
                env=env,
            ) as claude_cfg_dir:
                run_env = dict(env)
                if claude_cfg_dir is not None:
                    run_env["CLAUDE_CONFIG_DIR"] = str(claude_cfg_dir)
                elif str(harness or "claude").strip().lower() == "claude" and claude_source_dir:
                    run_env["CLAUDE_CONFIG_DIR"] = str(claude_source_dir)
                elif str(harness or "claude").strip().lower() != "claude":
                    run_env.pop("CLAUDE_CONFIG_DIR", None)
                rc, stdout_txt, stderr_txt, timed_out = _run_managed_subprocess(
                    eff_cmd,
                    cwd=wt,
                    env=run_env,
                    timeout_s=float(spec.timeout_s),
                    label=spec.agent_id,
                    cancel_event=cancel,
                )

            result_text, meta = unwrap_agent_output(stdout_txt)
            parsed_json = parse_structured_json(stdout_txt)
            cost_usd: float | None = None
            raw_cost = meta.get("total_cost_usd")
            if isinstance(raw_cost, (int, float)) and math.isfinite(float(raw_cost)) and float(raw_cost) >= 0.0:
                cost_usd = round(float(raw_cost), 6)
            usage = meta.get("usage") if isinstance(meta.get("usage"), Mapping) else {}
            tokens = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
            turns = int(meta.get("num_turns") or 0)

            head_after = _git(wt, "rev-parse", "HEAD").stdout.strip()
            commit_sha: str | None = head_after if (head_after and head_after != base_sha) else None
            # If a non-read-only worker edited files without committing and did not return COMPETING_HYPOTHESES, commit cleanly.
            if not spec.read_only and commit_sha is None and not extract_competing_hypotheses(stdout_txt):
                st = _git(wt, "status", "--porcelain")
                if st.stdout.strip():
                    _git(wt, "add", "-A")
                    cm = _git(
                        wt,
                        "-c", "user.name=Paprika Swarm",
                        "-c", "user.email=paprika-swarm@local",
                        "commit", "-qm", f"recovery: {spec.agent_id}",
                    )
                    if cm.returncode == 0:
                        head_after = _git(wt, "rev-parse", "HEAD").stdout.strip()
                        if head_after and head_after != base_sha:
                            commit_sha = head_after

            files_changed: list[str] = []
            if commit_sha:
                diff = _git(wt, "diff", "--name-only", base_sha, commit_sha)
                files_changed = [ln.strip() for ln in diff.stdout.splitlines() if ln.strip()]

            syntax_ok = True
            syntax_errors: list[str] = []
            if commit_sha and verify_syntax and not spec.read_only:
                syntax_ok, syntax_errors = verify_candidate_syntax(
                    wt, base_sha, commit_sha, paprika_bin=paprika_bin, run_tests=run_tests, changed_files=files_changed,
                )

            return IsolatedExperimentResult(
                agent_id=spec.agent_id,
                exp_idx=spec.exp_idx,
                base_sha=base_sha,
                commit_sha=commit_sha,
                files_changed=files_changed,
                returncode=rc,
                timed_out=timed_out,
                stdout=stdout_txt,
                stderr=stderr_txt,
                result_text=result_text,
                parsed_json=parsed_json,
                cost_usd=cost_usd,
                tokens=tokens,
                turns=turns,
                wall_s=round(time.monotonic() - t0, 3),
                syntax_ok=syntax_ok,
                syntax_errors=syntax_errors,
            )
        finally:
            _git(root, "worktree", "remove", "--force", str(wt))
            shutil.rmtree(wt, ignore_errors=True)

    workers = max(1, min(int(max_concurrency), len(spec_list)))
    results: list[IsolatedExperimentResult] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_run_one, spec) for spec in spec_list]
        for fut in as_completed(futs):
            results.append(fut.result())
    results.sort(key=lambda r: (r.exp_idx if r.exp_idx is not None else 0, r.agent_id))
    return results


def apply_dynamic_ownership(
    repo_root: Path | str,
    ref: str,
    ledger: ExperimentLedger,
    tasks: Sequence[Any],
    *,
    wave_idx: int,
    repeat_threshold: int,
    worker_cmd: str,
    timeout_s: float = 300.0,
    pivot_assignments: Sequence[Any] = (),
) -> tuple[list[Any], list[str]]:
    """Apply Trigger 1 dynamic ownership (and any Trigger 4 pivot assignments) to wave tasks.

    Returns `(updated_tasks, targeted_finding_ids)`.
    """
    from swarm_coordinator.swarm_runner import WorkerTask

    root = Path(repo_root).resolve()
    targeted_ids: list[str] = []
    claimed_files: set[str] = set()
    injected: list[WorkerTask] = []

    # First honor any explicit pivot assignments from Trigger 4 reassessment.
    for idx, item in enumerate(pivot_assignments or (), start=1):
        if isinstance(item, Mapping):
            raw_files = [str(f).strip() for f in (item.get("owner_files") or item.get("files") or ()) if str(f).strip()]
            task_text = str(item.get("task") or item.get("approach") or "").strip()
        else:
            raw_files = []
            task_text = str(item).strip()
        if not task_text:
            continue
        if not raw_files:
            raw_files = list_repo_source_files(root, ref)[:2] or ["index.html"]
        claimed_files.update(raw_files)
        injected.append(
            WorkerTask(
                agent_id=f"w{wave_idx}-pivot-{idx}",
                branch=f"swarm/w{wave_idx}-pivot-{idx}",
                paths=tuple(raw_files),
                command=worker_cmd,
                task=(
                    f"STRATEGY PIVOT OWNER (Wave {wave_idx}). You own: {', '.join(f'`{p}`' for p in raw_files)}.\n"
                    f"{task_text}\n"
                    "Verify all JS and inline HTML <script> syntax before committing."
                ),
                timeout_s=timeout_s,
            )
        )

    from swarm_coordinator.policy import reached
    # Trigger 1: open finding seen >= repeat_threshold consecutive waves -> assign explicit owner.
    recent_files: list[str] = []
    for att in ledger.attempts[-3:]:
        recent_files.extend(str(p) for p in (att.get("files_changed") or ()))

    repeat_candidates = [
        f
        for f in ledger.open_findings()
        if reached(f.get("consecutive_waves"), repeat_threshold)
    ]
    repeat_candidates.sort(key=lambda f: (-int(f.get("consecutive_waves") or 0), str(f.get("id") or "")))
    for finding in repeat_candidates[:2]:
        fid = str(finding.get("id") or "")
        owner_files = list(finding.get("authorized_owner") or ())
        if not owner_files:
            owner_files = resolve_finding_owner_files(root, ref, finding, recent_files=recent_files)
            finding["authorized_owner"] = owner_files
            ledger.record_recovery_action(
                wave=wave_idx,
                trigger="trigger_1_owner",
                summary=f"Assigned dynamic owner {owner_files} for repeated finding {fid}",
                finding_ids=[fid],
                owner_files=owner_files,
                outcome="assigned",
            )
        if not owner_files or any(f in claimed_files for f in owner_files):
            continue
        claimed_files.update(owner_files)
        targeted_ids.append(fid)
        injected.append(
            WorkerTask(
                agent_id=f"w{wave_idx}-owner-{fid.lower()}",
                branch=f"swarm/w{wave_idx}-owner-{fid.lower()}",
                paths=tuple(owner_files),
                command=worker_cmd,
                task=build_trigger1_owner_prompt(
                    finding,
                    owner_files,
                    wave=wave_idx,
                    dead_ends=ledger.dead_ends_for_finding(fid),
                ),
                timeout_s=timeout_s,
            )
        )

    if not injected:
        return list(tasks), targeted_ids

    # Keep peer workers off dynamically claimed files so the authorized owner never collides.
    guarded_note = (
        f"\nOWNERSHIP GUARD: Do NOT modify {', '.join(f'`{p}`' for p in sorted(claimed_files))} "
        "— an authorized defect owner owns those file(s) in this wave.\n"
    )
    peers: list[Any] = []
    for t in tasks:
        remaining_paths = tuple(p for p in (getattr(t, "paths", ()) or ()) if p not in claimed_files)
        if getattr(t, "paths", ()) and not remaining_paths:
            continue
        updated_task = str(getattr(t, "task", "") or "") + guarded_note
        peers.append(
            WorkerTask(
                agent_id=t.agent_id,
                branch=t.branch,
                paths=remaining_paths,
                command=t.command,
                task=updated_task,
                timeout_s=getattr(t, "timeout_s", timeout_s),
            )
        )
    cap = len(tasks) if tasks else len(injected)
    combined = [*injected, *peers][: max(cap, len(injected))]
    kept_ids = {getattr(t, "agent_id", "") for t in combined}
    kept_targeted = [fid for fid in targeted_ids if f"w{wave_idx}-owner-{fid.lower()}" in kept_ids]
    return combined, kept_targeted


def select_winner_by_comparison(
    baseline_sha: str,
    candidates: Sequence[IsolatedExperimentResult],
    compare_fn: Callable[[str, str, int], tuple[str, dict[str, Any]]],
) -> tuple[IsolatedExperimentResult | None, list[dict[str, Any]]]:
    """Compare passing candidates against `baseline_sha`, advancing the challenger on a real tie.

    `compare_fn(left_sha, right_sha, idx)` returns `(outcome, info)` where `outcome` is
    `"candidate"` (right wins), `"baseline"` (left wins), or `"tie"`.
    """
    from swarm_coordinator.policy import valid_tie
    comparisons: list[dict[str, Any]] = []
    winners: list[IsolatedExperimentResult] = []
    cmp_idx = 0
    for cand in candidates:
        if not cand.commit_sha or not cand.syntax_ok:
            continue
        cmp_idx += 1
        outcome, info = compare_fn(baseline_sha, cand.commit_sha, cmp_idx)
        comparisons.append({
            "round": "vs_baseline",
            "index": cmp_idx,
            "baseline_sha": baseline_sha,
            "candidate_sha": cand.commit_sha,
            "agent_id": cand.agent_id,
            "outcome": outcome,
            "info": info,
        })
        if outcome == "candidate" or valid_tie(outcome, info):
            winners.append(cand)

    if not winners:
        return None, comparisons
    champ = winners[0]
    for challenger in winners[1:]:
        cmp_idx += 1
        outcome, info = compare_fn(champ.commit_sha or baseline_sha, challenger.commit_sha or "", cmp_idx)
        comparisons.append({
            "round": "playoff",
            "index": cmp_idx,
            "baseline_sha": champ.commit_sha,
            "candidate_sha": challenger.commit_sha,
            "agent_id": challenger.agent_id,
            "outcome": outcome,
            "info": info,
        })
        if outcome == "candidate" or valid_tie(outcome, info):
            champ = challenger
    return champ, comparisons


def _fallback_compare_pair(
    repo_root: Path,
    baseline_sha: str,
    candidate_sha: str,
    *,
    wave: int,
    cmp_idx: int,
    critic_cmd: str,
    harness: str,
    timeout_s: float,
    extra_env: Mapping[str, str] | None,
    cancel_event: threading.Event | None,
    shared_node_modules: Path | None,
    review_usd: float | None = None,
    focus: str = "",
) -> tuple[str, dict[str, Any]]:
    """Run `.git`-stripped blind A/B comparison via `review.stage_blind_pair`."""
    from swarm_coordinator import review
    from swarm_coordinator.claude_oauth_config import maybe_isolated_claude_config_dir
    from swarm_coordinator.paprika_swarm import PAPRIKA_ADAPTER_ENV, _CANCEL_EVENT, _run_managed_subprocess
    from swarm_coordinator.sandbox import SandboxPolicy, filter_sandbox_env

    t0 = time.monotonic()
    cancel = cancel_event or _CANCEL_EVENT
    agent_id = f"blind-ab-w{wave}-{cmp_idx}"
    if cancel.is_set():
        return "tie", {"wall_s": 0.0, "cost_usd": 0.0, "summary": "cancelled", "agent_id": agent_id}

    with review.stage_blind_pair(
        repo_root, baseline_sha, candidate_sha, shared_node_modules=shared_node_modules,
    ) as (pair_parent, dir_a, dir_b, mapping):
        prompt = review.blind_ab_prompt(dir_a, dir_b, wave=wave, focus=focus)
        policy = SandboxPolicy()
        allowlist = (*policy.env_allowlist, *PAPRIKA_ADAPTER_ENV)
        merged_extra = dict(extra_env or {})
        merged_extra["SWARM_TASK"] = prompt
        merged_extra["SWARM_AGENT_ID"] = agent_id
        env = filter_sandbox_env(
            os.environ,
            SandboxPolicy(env_allowlist=allowlist),
            agent_id=agent_id,
            extra_env=merged_extra,
        )
        env["PAPRIKA_REVIEW_KIND"] = "blind-ab"
        env["PAPRIKA_REVIEW_DEADLINE_MS"] = str(int((time.time() + timeout_s) * 1000))
        if review_usd is not None and math.isfinite(review_usd) and review_usd > 0.0:
            env["PAPRIKA_REVIEW_USD"] = f"{review_usd:.2f}"
        claude_source_dir = (extra_env or {}).get("CLAUDE_CONFIG_DIR") or os.environ.get("CLAUDE_CONFIG_DIR")
        eff_cmd = _inject_claude_budget_flag(critic_cmd, harness, review_usd)
        with maybe_isolated_claude_config_dir(
            harness, prefix=f"paprika-blind-{wave}-{cmp_idx}-", source_dir=claude_source_dir, env=env,
        ) as claude_cfg_dir:
            run_env = dict(env)
            if claude_cfg_dir is not None:
                run_env["CLAUDE_CONFIG_DIR"] = str(claude_cfg_dir)
            elif str(harness or "claude").strip().lower() == "claude" and claude_source_dir:
                run_env["CLAUDE_CONFIG_DIR"] = str(claude_source_dir)
            elif str(harness or "claude").strip().lower() != "claude":
                run_env.pop("CLAUDE_CONFIG_DIR", None)
            rc, stdout_txt, stderr_txt, timed_out = _run_managed_subprocess(
                eff_cmd, cwd=pair_parent, env=run_env, timeout_s=timeout_s, label=agent_id, cancel_event=cancel,
            )

    raw_out = stdout_txt or stderr_txt or ""
    _text, meta = unwrap_agent_output(raw_out)
    cost_usd = 0.0
    if isinstance(meta.get("total_cost_usd"), (int, float)) and math.isfinite(float(meta["total_cost_usd"])):
        cost_usd = max(0.0, float(meta["total_cost_usd"]))
    usage = meta.get("usage") if isinstance(meta.get("usage"), Mapping) else {}
    tokens = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
    outcome = "tie"
    parsed: dict[str, Any] = {}
    if rc == 0 and not timed_out and not meta.get("is_error"):
        outcome, parsed = review.parse_blind_ab_output(raw_out, mapping)
    return outcome, {
        "agent_id": agent_id,
        "mapping": dict(mapping),
        "regression": parsed.get("regression"),
        "inputs": parsed.get("inputs"), "a": parsed.get("a"), "b": parsed.get("b"),
        "split": parsed.get("split"),
        "retest": parsed.get("retest"),
        "raw_winner": parsed.get("winner"),
        "confidence": parsed.get("confidence"),
        "summary": parsed["summary"][:400] if isinstance(parsed.get("summary"), str) else "",
        "glitches": list(parsed.get("glitches") or ()),
        "lane_tasks": dict(parsed.get("lane_tasks") or {}) if isinstance(parsed.get("lane_tasks"), Mapping) else {},
        "returncode": rc,
        "timed_out": timed_out,
        "cost_usd": round(cost_usd, 6),
        "tokens": tokens,
        "wall_s": round(time.monotonic() - t0, 3),
    }


def run_competing_experiments_round(
    repo_root: Path | str,
    *,
    run_id: str,
    wave_idx: int,
    best_sha: str,
    hypotheses: Sequence[Mapping[str, Any]],
    finding: Mapping[str, Any] | None,
    ledger: ExperimentLedger,
    worker_cmd: str,
    critic_cmd: str,
    harness: str,
    max_workers: int,
    worker_timeout_s: float,
    critic_timeout_s: float,
    remaining_usd_fn: Callable[[], float | None],
    record_spend_fn: Callable[[str, float, int, str, str], None],
    shared_node_modules: Path | None,
    extra_env: Mapping[str, str] | None,
    paprika_bin: str | None,
    run_tests: bool,
    cancel_event: threading.Event | None = None,
    compare_override: Callable[[str, str, int], tuple[str, dict[str, Any]]] | None = None,
) -> tuple[IsolatedExperimentResult | None, list[dict[str, Any]]]:
    """Execute Trigger 3 parallel competing experiments from frozen `best_sha` and pick at most one winner."""
    root = Path(repo_root).resolve()
    cap = max(1, min(3, int(max_workers), len(hypotheses)))
    chosen = list(hypotheses)[:cap]
    finding_ids = (str(finding["id"]),) if finding and finding.get("id") else ()
    dead_ends = ledger.dead_ends_for_finding(finding_ids[0]) if finding_ids else []

    specs: list[IsolatedExperimentSpec] = []
    for idx, hyp in enumerate(chosen, start=1):
        specs.append(
            IsolatedExperimentSpec(
                agent_id=f"w{wave_idx}-exp-{idx}",
                task=build_trigger3_experiment_prompt(root, finding, hyp, exp_idx=idx, dead_ends=dead_ends),
                command=worker_cmd,
                timeout_s=worker_timeout_s,
                read_only=False,
                exp_idx=idx,
                finding_ids=finding_ids,
                label=str(hyp.get("name") or f"exp-{idx}"),
            )
        )

    rem_usd = remaining_usd_fn()
    if rem_usd is not None and rem_usd <= 0.0:
        return None, []

    results = run_isolated_experiments(
        root,
        best_sha,
        specs,
        run_id=run_id,
        harness=harness,
        shared_node_modules=shared_node_modules,
        extra_env=extra_env,
        max_concurrency=cap,
        remaining_usd_budget=rem_usd,
        cancel_event=cancel_event,
        paprika_bin=paprika_bin,
        run_tests=run_tests,
        verify_syntax=True,
    )

    passing: list[IsolatedExperimentResult] = []
    exp_tags: dict[str, str | None] = {}
    for res in results:
        ledger.record_invocation(
            wave=wave_idx,
            agent_id=res.agent_id,
            kind="experiment",
            wall_s=res.wall_s,
            cost_usd=res.cost_usd,
            status="ok" if (res.returncode == 0 and res.syntax_ok) else "failed",
        )
        record_spend_fn(
            "recovery",
            float(res.cost_usd or 0.0),
            res.tokens,
            "ok" if res.returncode == 0 else "failed",
            f"{res.agent_id} ({len(res.files_changed)} files)",
        )
        tag = tag_attempt(root, run_id, wave_idx, res.commit_sha or "", exp_idx=res.exp_idx) if res.commit_sha else None
        exp_tags[res.agent_id] = tag
        if not res.commit_sha:
            ledger.record_attempt(
                wave=wave_idx, exp_idx=res.exp_idx, kind="competing_experiment", strategy="competing_experiments",
                baseline_sha=best_sha, sha="", tag=None, verdict="failed",
                dead_end_reason="no commit produced", wall_s=res.wall_s, cost_usd=res.cost_usd,
                target_finding_ids=finding_ids,
            )
        elif not res.syntax_ok:
            ledger.record_attempt(
                wave=wave_idx, exp_idx=res.exp_idx, kind="competing_experiment", strategy="competing_experiments",
                baseline_sha=best_sha, sha=res.commit_sha, tag=tag, verdict="rejected_syntax",
                dead_end_reason="; ".join(res.syntax_errors)[:400], files_changed=res.files_changed,
                wall_s=res.wall_s, cost_usd=res.cost_usd, target_finding_ids=finding_ids,
            )
        else:
            passing.append(res)

    def _cmp(left_sha: str, right_sha: str, idx: int) -> tuple[str, dict[str, Any]]:
        if compare_override is not None:
            return compare_override(left_sha, right_sha, idx)
        rem_cmp = remaining_usd_fn()
        if rem_cmp is not None and rem_cmp <= 0.0:
            return "tie", {"summary": "budget exhausted before comparison", "wall_s": 0.0, "cost_usd": 0.0}
        outcome, info = _fallback_compare_pair(
            root, left_sha, right_sha, wave=wave_idx, cmp_idx=idx, critic_cmd=critic_cmd, harness=harness,
            timeout_s=critic_timeout_s, extra_env=extra_env, cancel_event=cancel_event,
            shared_node_modules=shared_node_modules, review_usd=rem_cmp,
        )
        ledger.record_invocation(
            wave=wave_idx,
            agent_id=str(info.get("agent_id") or f"blind-ab-w{wave_idx}-{idx}"),
            kind="blind_ab",
            wall_s=float(info.get("wall_s") or 0.0),
            cost_usd=float(info.get("cost_usd") or 0.0),
            status="ok" if int(info.get("returncode") or 0) == 0 else "failed",
        )
        record_spend_fn(
            "judge",
            float(info.get("cost_usd") or 0.0),
            int(info.get("tokens") or 0),
            "ok" if int(info.get("returncode") or 0) == 0 else "failed",
            f"blind-ab {outcome}",
        )
        return outcome, info

    winner, comparisons = select_winner_by_comparison(best_sha, passing, _cmp)
    for res in passing:
        if winner is not None and res.agent_id == winner.agent_id:
            continue
        cmp_rec = next((c for c in comparisons if c.get("agent_id") == res.agent_id), {})
        outcome = str(cmp_rec.get("outcome") or "tie")
        verdict = "tied" if outcome == "tie" else "rolled_back"
        ledger.record_attempt(
            wave=wave_idx, exp_idx=res.exp_idx, kind="competing_experiment", strategy="competing_experiments",
            baseline_sha=best_sha, sha=res.commit_sha or "", tag=exp_tags.get(res.agent_id), verdict=verdict,
            summary=str((cmp_rec.get("info") or {}).get("summary") or ""),
            dead_end_reason=f"blind A/B {outcome}", files_changed=res.files_changed,
            wall_s=res.wall_s, cost_usd=res.cost_usd, target_finding_ids=finding_ids,
        )

    ledger.record_recovery_action(
        wave=wave_idx,
        trigger="trigger_3_competing",
        summary=f"Ran {len(specs)} competing experiments from {best_sha[:8]}; winner={winner.agent_id if winner else 'none'}",
        finding_ids=finding_ids,
        outcome="promoted" if winner is not None else "no_winner",
        extra={"candidates": len(specs), "passing_syntax": len(passing), "comparisons": len(comparisons)},
    )
    return winner, comparisons


