"""Real-repo shadow-deploy smoke runner for the b0-minimal swarm-run sidecar daemon ($0 API).

Boots a real `swarm-sidecar serve --profile b0-minimal` daemon against any local git
repository (Python, TypeScript, or mixed) with isolated temp PID/port/RCU files,
executes multi-worker shadow verification (overlay sync, `/health`, `/telemetry`,
`/sidecar/{session/register,write,read,check,session/unregister}`), verifies bounded
local HTTP p95 latency (< 20 ms by default), sends SIGTERM, verifies graceful teardown
and runtime-file cleanup, and returns a concise JSON summary.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request

from swarm_coordinator.rcu_overlay import RCUOverlayStore
from swarm_coordinator.sidecar import DEFAULT_SIDECAR_PROFILE, VALID_MODES
from swarm_coordinator.subprocess_priority import deprioritize_command

_PAID_API_ENV_KEYS = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
)

_LANG_EXTENSIONS: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
}


def _percentile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 4)
    idx = max(0, min(len(ordered) - 1, int(round((q / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 4)


class _UnixHTTPConnection(HTTPConnection):
    def __init__(self, socket_path: str, timeout: float = 5.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    payload: Mapping[str, Any] | None = None,
    token: str | None = None,
    unix_socket: Path | None = None,
    timeout_s: float = 5.0,
) -> tuple[int, dict[str, Any], float]:
    headers: dict[str, str] = {"Accept": "application/json"}
    body: bytes | None = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"

    t0 = time.perf_counter_ns()
    if unix_socket is not None:
        conn = _UnixHTTPConnection(str(unix_socket), timeout=timeout_s)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            status = int(resp.status)
        finally:
            conn.close()
    else:
        req = urllib.request.Request(
            f"{base_url.rstrip('/')}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                status = int(resp.status)
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            raw = exc.read().decode("utf-8", errors="replace")
    elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
    data = json.loads(raw) if raw.strip() else {}
    return status, data, elapsed_ms


def _is_hidden_rel_path(rel: str) -> bool:
    return any(part.startswith(".") for part in rel.replace("\\", "/").split("/") if part)


def _spread_sample(pool: Sequence[str], k: int) -> list[str]:
    if k <= 0 or not pool:
        return []
    n = len(pool)
    if n <= k:
        return list(pool)
    return [pool[(i * n) // k] for i in range(k)]


def _discover_repo_files(repo_path: Path, limit: int = 16) -> tuple[list[str], list[str]]:
    """Inspect a local git repo read-only to identify languages and sample dominant-language source files."""
    max_samples = max(1, int(limit))
    candidates: list[str] = []
    try:
        proc = subprocess.run(
            deprioritize_command(["git", "-C", str(repo_path), "ls-files"]),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            candidates = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    except OSError:
        candidates = []

    if not candidates:
        for root, dirs, files in os.walk(repo_path):
            dirs[:] = sorted(
                d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}
            )
            for name in sorted(files):
                rel = os.path.relpath(os.path.join(root, name), repo_path)
                candidates.append(rel.replace("\\", "/"))
            if len(candidates) >= 4096:
                break

    repo_str = str(repo_path)
    by_lang: dict[str, list[str]] = {}
    for rel in candidates:
        ext = Path(rel).suffix.lower()
        lang = _LANG_EXTENSIONS.get(ext)
        if lang and os.path.isfile(os.path.join(repo_str, rel)):
            by_lang.setdefault(lang, []).append(rel)

    ranked_langs = sorted(by_lang.keys(), key=lambda lg: (-len(by_lang[lg]), lg))
    sampled: list[str] = []
    for lang in ranked_langs:
        remaining = max_samples - len(sampled)
        if remaining <= 0:
            break
        files = by_lang[lang]
        visible = [p for p in files if not _is_hidden_rel_path(p)]
        hidden = [p for p in files if _is_hidden_rel_path(p)]
        if visible:
            sampled.extend(_spread_sample(visible, remaining))
            remaining = max_samples - len(sampled)
        if remaining > 0 and hidden:
            sampled.extend(_spread_sample(hidden, remaining))

    if not sampled:
        sampled = candidates[:max_samples] or ["shadow_probe.py"]
    return sorted(by_lang.keys()) or ["unknown"], sampled


def _clean_zero_api_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in _PAID_API_ENV_KEYS:
        env.pop(key, None)
    return env


def _run_remote_shadow_smoke(
    *,
    repo_path: Path,
    coordinator_url: str,
    workers: int,
    rounds: int,
    mode: str,
    board_id: str,
    max_p95_ms: float,
    admin_token: str,
    hook_token: str,
    token_ttl_s: int,
    allow_insecure_http: bool,
    output: Path | str | None,
) -> dict[str, Any]:
    """Run multi-worker non-mutating shadow verification against a remote coordinator (e.g. https://swarm.keeno.dev)."""
    from swarm_coordinator.modes.build_mode import (
        BuildAffordanceClient,
        InstrumentedRemoteRCUClient,
        RemoteBoardSession,
    )
    from swarm_coordinator.rcu_overlay import _build_no_redirect_opener

    t_start = time.monotonic()
    languages, sample_files = _discover_repo_files(repo_path, limit=max(8, min(workers, 32)))
    errors: list[str] = []
    base_url = coordinator_url.strip().rstrip("/")
    parsed_url = urllib.parse.urlsplit(base_url)
    is_loopback = parsed_url.hostname in ("127.0.0.1", "localhost", "::1")
    eff_max_p95 = float(max_p95_ms)

    # 1. Public /health readiness & $0 profile check
    startup_health: dict[str, Any] = {}
    try:
        opener = _build_no_redirect_opener()
        with opener.open(urllib.request.Request(f"{base_url}/health", method="GET"), timeout=10.0) as resp:
            startup_health = json.loads(resp.read().decode("utf-8", errors="replace"))
            if resp.status != 200 or not startup_health.get("ok"):
                errors.append(f"/health failed: status={resp.status} body={startup_health}")
    except Exception as exc:
        errors.append(f"Remote /health failed: {exc}")

    neural_encoder_enabled = bool(startup_health.get("neural_encoder_enabled", False))
    gemini_enabled = bool(startup_health.get("gemini_enabled", False))
    external_api_calls = int(startup_health.get("external_api_calls", 0) or 0)
    if neural_encoder_enabled:
        errors.append("Expected neural_encoder_enabled=False on b0-minimal")
    if gemini_enabled:
        errors.append("Expected gemini_enabled=False on b0-minimal")
    if external_api_calls != 0:
        errors.append(f"Expected external_api_calls=0, got {external_api_calls}")

    eff_admin = str(admin_token or os.environ.get("SWARM_COORDINATOR_ADMIN_TOKEN") or "").strip()
    eff_hook = str(
        hook_token
        or os.environ.get("SWARM_COORDINATOR_HOOK_TOKEN")
        or os.environ.get("SWARM_COORDINATOR_TOKEN")
        or ""
    ).strip()

    tel_lock = threading.Lock()
    tel_sink: dict[str, Any] = {
        "pushes": 0,
        "pulls": 0,
        "retracts": 0,
        "conflicts": 0,
        "remote_generation": 0,
        "store_epoch": "",
        "latencies_ms": [],
    }
    worker_ops_completed = 0
    overlay_reads_verified = 0
    incremental_syncs_verified = 0
    scoped_tokens_minted = 0
    scoped_tokens_revoked = False
    scoped_tokens_revoked_count = 0
    aff_stats: dict[str, Any] = {}
    rcu_tel: dict[str, Any] = {}
    rcu_gen_after_sync = 0

    if not errors:
        try:
            with RemoteBoardSession(
                base_url,
                board_id,
                admin_token=eff_admin,
                hook_token=eff_hook,
                token_ttl_s=token_ttl_s,
                allow_insecure_http=allow_insecure_http,
            ) as sess:
                pub_tok = sess.mint_worker_token("shadow-publisher")
                worker_toks = {f"shadow-w{idx:02d}": sess.mint_worker_token(f"shadow-w{idx:02d}") for idx in range(workers)}

                pub_client = InstrumentedRemoteRCUClient(
                    base_url,
                    board_id=board_id,
                    token=pub_tok,
                    allow_insecure_http=allow_insecure_http,
                    telemetry_sink=tel_sink,
                    telemetry_lock=tel_lock,
                )
                aff = BuildAffordanceClient(
                    base_url,
                    admin_token=sess.board_admin_token,
                    hook_token=sess.default_hook_token,
                    board_id=board_id,
                    worker_tokens=worker_toks,
                )

                # 2. Push real repo sample files in 2 generations (seed gen 1, then gen 2 for incremental full_sync=False verification)
                real_samples = [rel for rel in sample_files[:4] if (repo_path / rel).is_file()]
                if len(real_samples) >= 2:
                    p1 = pub_client.push_worktree(
                        repo_path,
                        agent_id="shadow-publisher",
                        trigger="test_green",
                        paths=[real_samples[0]],
                        include_base=False,
                    )
                    gen1 = int(p1.get("generation") or 0)
                else:
                    gen1 = 0
                    errors.append("Need at least 2 readable sample files in repo for remote shadow RCU sync")

                with tempfile.TemporaryDirectory(prefix="swarm-remote-shadow-") as tmp:
                    tmp_dir = Path(tmp)
                    worker_stores = [RCUOverlayStore(tmp_dir / f"w-{idx:02d}") for idx in range(workers)]
                    worker_clients = [
                        InstrumentedRemoteRCUClient(
                            base_url,
                            board_id=board_id,
                            token=worker_toks[f"shadow-w{idx:02d}"],
                            allow_insecure_http=allow_insecure_http,
                            telemetry_sink=tel_sink,
                            telemetry_lock=tel_lock,
                        )
                        for idx in range(workers)
                    ]

                    # Prime every isolated worker cache at generation 1
                    if gen1 > 0:
                        for idx in range(workers):
                            worker_clients[idx].sync_to_local(worker_stores[idx])

                        # Push generation 2 with remaining sample files
                        p2 = pub_client.push_worktree(
                            repo_path,
                            agent_id="shadow-publisher",
                            trigger="test_green",
                            paths=real_samples[1:],
                            include_base=False,
                        )
                        rcu_gen_after_sync = int(p2.get("generation") or gen1)

                    def _run_remote_worker(idx: int) -> tuple[int, int, int, list[str]]:
                        wid = f"shadow-w{idx:02d}"
                        rel_file = sample_files[idx % len(sample_files)]
                        w_store = worker_stores[idx]
                        w_rcu = worker_clients[idx]
                        ops = 0
                        ov_ok = 0
                        inc_ok = 0
                        w_errs: list[str] = []

                        # Incremental pull from primed gen 1 -> gen 2 (full_sync=False)
                        if gen1 > 0 and rcu_gen_after_sync > gen1:
                            delta = w_rcu.pull_delta(
                                since_generation=w_store.remote_generation(),
                                since_epoch=w_store.remote_store_epoch() or None,
                                include_content=True,
                            )
                            ops += 1
                            if delta.get("ok") and delta.get("full_sync") is False:
                                inc_ok += 1
                            w_store.apply_wire_delta(delta)
                            pinned = w_store.pin_generation()
                            if pinned is not None and any(not e.deleted for e in pinned.files.values()):
                                ov_ok += 1
                            else:
                                w_errs.append(f"{wid}: isolated cache had no materialized overlay after sync")

                        for r_idx in range(rounds):
                            sym = f"shadow_sym_{idx}_{r_idx}"
                            acq = aff.acquire_lease(
                                wid,
                                rel_file,
                                sym,
                                ttl_s=60.0,
                                rcu_generation=w_store.remote_generation(),
                            )
                            ops += 1
                            lease_tok = str(((acq.get("lease") or {}) if isinstance(acq, Mapping) else {}).get("lease_token") or "")
                            if not acq.get("acquired") or not lease_tok:
                                w_errs.append(f"{wid}: /lease/acquire failed: {acq}")
                            dec = aff.check_decision(wid, rel_file, summary=f"shadow round {r_idx}", symbols=[sym])
                            ops += 1
                            if not dec.get("ok"):
                                w_errs.append(f"{wid}: /decision failed: {dec}")
                            deq = aff.query_deadends(
                                rel_file,
                                sym,
                                exclude_agent_id=wid,
                                rcu_generation=w_store.remote_generation(),
                            )
                            ops += 1
                            if not deq.get("ok"):
                                w_errs.append(f"{wid}: /deadend/query failed: {deq}")
                            if lease_tok:
                                rel = aff.release_lease(wid, rel_file, sym, lease_tok)
                                ops += 1
                                if not rel.get("released"):
                                    w_errs.append(f"{wid}: /lease/release failed: {rel}")

                        return ops, ov_ok, inc_ok, w_errs

                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        futs = [pool.submit(_run_remote_worker, i) for i in range(workers)]
                        for fut in as_completed(futs):
                            ops, ov_ok, inc_ok, w_errs = fut.result()
                            worker_ops_completed += ops
                            overlay_reads_verified += ov_ok
                            incremental_syncs_verified += inc_ok
                            errors.extend(w_errs)

                aff_stats = aff.snapshot_telemetry()
                rcu_tel = pub_client.snapshot_telemetry()
            scoped_tokens_minted = sess.scoped_tokens_minted
            scoped_tokens_revoked = sess.scoped_tokens_revoked
            scoped_tokens_revoked_count = sess.scoped_tokens_revoked_count
        except Exception as exc:
            errors.append(f"Remote shadow execution error: {exc}")

    all_lats = list(tel_sink.get("latencies_ms") or ())
    http_p50_ms = _percentile(all_lats, 50.0) if all_lats else float(aff_stats.get("http_p50_ms", 0.0))
    http_p95_ms = max(
        _percentile(all_lats, 95.0) if all_lats else 0.0,
        float(aff_stats.get("http_p95_ms", 0.0)),
    )
    http_max_ms = max(
        round(max(all_lats), 4) if all_lats else 0.0,
        float(aff_stats.get("http_max_ms", 0.0)),
    )
    if http_p95_ms >= eff_max_p95:
        errors.append(f"Remote client http_p95_ms={http_p95_ms:.2f} >= {eff_max_p95:.2f}")
    if overlay_reads_verified < workers:
        errors.append(f"Expected {workers} verified remote RCU overlay reads, got {overlay_reads_verified}")
    if incremental_syncs_verified < workers:
        errors.append(f"Expected {workers} incremental full_sync=False syncs, got {incremental_syncs_verified}")

    summary: dict[str, Any] = {
        "ok": len(errors) == 0,
        "passed": len(errors) == 0,
        "repo": str(repo_path),
        "repo_name": repo_path.name,
        "coordinator_url": base_url,
        "languages": languages,
        "sample_files_count": len(sample_files),
        "profile": startup_health.get("profile", "b0-minimal-edge"),
        "service_version": startup_health.get("version", ""),
        "mode": mode,
        "board_id": board_id,
        "transport": "https" if parsed_url.scheme == "https" else ("http-loopback" if is_loopback else "http"),
        "workers": workers,
        "rounds": rounds,
        "worker_ops_completed": worker_ops_completed,
        "overlay_reads_verified": overlay_reads_verified,
        "incremental_syncs_verified": incremental_syncs_verified,
        "rcu_gen": rcu_gen_after_sync,
        "remote_rcu_telemetry": rcu_tel,
        "affordance_telemetry": aff_stats,
        "scoped_tokens_minted": scoped_tokens_minted,
        "scoped_tokens_revoked": scoped_tokens_revoked,
        "scoped_tokens_revoked_count": scoped_tokens_revoked_count,
        "client_http_p50_ms": http_p50_ms,
        "client_http_p95_ms": http_p95_ms,
        "client_http_max_ms": http_max_ms,
        "max_p95_ms": eff_max_p95,
        "neural_encoder_enabled": neural_encoder_enabled,
        "gemini_enabled": gemini_enabled,
        "external_api_calls": external_api_calls,
        "external_api_cost_usd": 0.0,
        "elapsed_s": round(time.monotonic() - t_start, 3),
        "errors": errors,
    }
    if output is not None:
        out_path = Path(output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def run_shadow_sidecar_smoke(
    *,
    repo: Path | str,
    workers: int = 8,
    rounds: int = 3,
    mode: str = "build",
    profile: str = DEFAULT_SIDECAR_PROFILE,
    board_id: str | None = None,
    max_p95_ms: float | None = None,
    use_unix_socket: bool = False,
    startup_timeout_s: float = 15.0,
    shutdown_timeout_s: float = 5.0,
    output: Path | str | None = None,
    coordinator_url: str = "",
    admin_token: str = "",
    hook_token: str = "",
    token_ttl_s: int = 600,
    allow_insecure_http: bool = False,
) -> dict[str, Any]:
    """Boot the b0-minimal sidecar (or connect to a remote coordinator) against `repo` and verify multi-worker coordination."""
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise ValueError(f"Target repo path does not exist or is not a directory: {repo_path}")
    if mode not in (*VALID_MODES, "all"):
        raise ValueError(f"Unsupported mode {mode!r}; choose from {(*VALID_MODES, 'all')}")
    worker_count = max(1, int(workers))
    round_count = max(1, int(rounds))
    resolved_url = str(coordinator_url or "").strip().rstrip("/")
    resolved_board_id = (board_id or f"shadow-{repo_path.name}-{secrets.token_hex(3)}" if resolved_url else (board_id or f"shadow-{repo_path.name}")).strip() or "shadow"

    if resolved_url:
        parsed_u = urllib.parse.urlsplit(resolved_url)
        default_ceiling = 200.0 if parsed_u.hostname in ("127.0.0.1", "localhost", "::1") else 2000.0
        return _run_remote_shadow_smoke(
            repo_path=repo_path,
            coordinator_url=resolved_url,
            workers=worker_count,
            rounds=round_count,
            mode=mode,
            board_id=resolved_board_id,
            max_p95_ms=float(max_p95_ms if max_p95_ms is not None else default_ceiling),
            admin_token=admin_token,
            hook_token=hook_token,
            token_ttl_s=token_ttl_s,
            allow_insecure_http=allow_insecure_http,
            output=output,
        )

    eff_local_max_p95 = float(max_p95_ms if max_p95_ms is not None else 20.0)

    languages, sample_files = _discover_repo_files(repo_path, limit=max(8, min(worker_count, 32)))
    admin_token = f"adm-{secrets.token_hex(12)}"
    hook_token = f"wrk-{secrets.token_hex(12)}"
    errors: list[str] = []

    t_start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="swarm-shadow-sidecar-") as tmp:
        tmp_dir = Path(tmp)
        rcu_dir = tmp_dir / "rcu"
        pid_file = tmp_dir / "sidecar.pid"
        port_file = tmp_dir / "sidecar.port.json"
        sock_file = (tmp_dir / "sidecar.sock") if use_unix_socket else None

        cmd = [
            sys.executable,
            "-m",
            "swarm_coordinator.sidecar",
            "serve",
            "--mode",
            mode,
            "--profile",
            profile,
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--board-id",
            resolved_board_id,
            "--repo",
            str(repo_path),
            "--rcu-dir",
            str(rcu_dir),
            "--pid-file",
            str(pid_file),
            "--port-file",
            str(port_file),
            "--expected-workers",
            str(max(32, worker_count)),
        ]
        if sock_file is not None:
            cmd.extend(["--unix-socket", str(sock_file)])

        daemon_env = _clean_zero_api_env()
        daemon_env["SWARM_SIDECAR_TOKEN"] = admin_token
        daemon_env["SWARM_SIDECAR_HOOK_TOKEN"] = hook_token

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=daemon_env,
        )

        base_url = ""
        daemon_pid = proc.pid
        startup_health: dict[str, Any] = {}
        final_health: dict[str, Any] = {}
        telemetry_snap: dict[str, Any] = {}
        client_lat_ms: list[float] = []
        lat_lock = threading.Lock()
        rcu_gen_after_sync = 0
        published_shadow_paths: list[str] = []
        worker_ops_completed = 0
        overlay_reads_verified = 0
        clean_teardown = False
        exit_code: int | None = None

        try:
            # 1. Wait for port_file + /health readiness
            deadline = time.monotonic() + float(startup_timeout_s)
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    stderr_tail = (proc.stderr.read() if proc.stderr else "")[-800:]
                    errors.append(f"Daemon exited prematurely during startup (rc={proc.returncode}): {stderr_tail}")
                    break
                if port_file.is_file():
                    try:
                        meta = json.loads(port_file.read_text(encoding="utf-8"))
                        base_url = str(meta.get("url") or "")
                        if base_url:
                            st, hdata, _ = _http_json(
                                base_url,
                                "/health",
                                unix_socket=sock_file,
                                timeout_s=2.0,
                            )
                            if st == 200 and hdata.get("ok") and hdata.get("ready"):
                                startup_health = hdata
                                break
                    except Exception:
                        pass
                time.sleep(0.05)

            if not startup_health:
                errors.append(f"Timed out waiting for /health readiness after {startup_timeout_s:.1f}s")
            else:
                if not pid_file.is_file():
                    errors.append("PID file missing after daemon startup")
                else:
                    try:
                        recorded_pid = int(pid_file.read_text(encoding="utf-8").strip())
                        if recorded_pid != daemon_pid:
                            errors.append(f"PID file mismatch: recorded={recorded_pid} actual={daemon_pid}")
                    except ValueError:
                        errors.append("PID file did not contain an integer PID")

                # 2. Shadow RCU overlay sync using real repo files (isolated rcu_dir, repo untouched)
                rcu_store = RCUOverlayStore(rcu_dir)
                shadow_paths = [rel for rel in sample_files[:4] if (repo_path / rel).is_file()]
                if shadow_paths:
                    pub_gen = rcu_store.publish(
                        repo_path,
                        agent_id="shadow-sync",
                        trigger="test_green",
                        paths=shadow_paths,
                    )
                    pinned = rcu_store.pin_generation(pub_gen.generation) if pub_gen.generation else None
                    if pinned is not None:
                        published_shadow_paths = [
                            p for p, entry in pinned.files.items() if not entry.deleted
                        ]
                        rcu_gen_after_sync = int(pinned.generation)
                if not published_shadow_paths:
                    staging_dir = tmp_dir / "shadow-stage"
                    staging_dir.mkdir(parents=True, exist_ok=True)
                    probe_rel = "shadow_probe.py"
                    probe_dst = staging_dir / probe_rel
                    probe_dst.write_text("# shadow overlay probe\n", encoding="utf-8")
                    pub_gen = rcu_store.publish(
                        staging_dir,
                        agent_id="shadow-sync",
                        trigger="test_green",
                        paths=[probe_rel],
                    )
                    rcu_gen_after_sync = int(pub_gen.generation)
                    published_shadow_paths = [probe_rel]

                # 3. Multi-worker concurrent shadow verification
                parsed_base = urllib.parse.urlsplit(base_url)
                tcp_host = parsed_base.hostname or "127.0.0.1"
                tcp_port = int(parsed_base.port or 80)

                def _run_worker(idx: int) -> tuple[int, int]:
                    wid = f"shadow-w{idx:02d}"
                    rel_file = sample_files[idx % len(sample_files)]
                    worker_mode = VALID_MODES[idx % len(VALID_MODES)] if mode == "all" else mode
                    ops = 0
                    overlay_ok = 0
                    conn: HTTPConnection = (
                        _UnixHTTPConnection(str(sock_file), timeout=5.0)
                        if sock_file is not None
                        else HTTPConnection(tcp_host, tcp_port, timeout=5.0)
                    )

                    def _req(
                        path: str,
                        *,
                        method: str = "GET",
                        payload: Mapping[str, Any] | None = None,
                        token: str | None = None,
                    ) -> tuple[int, dict[str, Any], float]:
                        hdrs: dict[str, str] = {"Accept": "application/json", "Connection": "keep-alive"}
                        body_bytes: bytes | None = None
                        if payload is not None:
                            body_bytes = json.dumps(payload).encode("utf-8")
                            hdrs["Content-Type"] = "application/json"
                        if token:
                            hdrs["Authorization"] = f"Bearer {token}"
                        t0 = time.perf_counter_ns()
                        conn.request(method, path, body=body_bytes, headers=hdrs)
                        resp = conn.getresponse()
                        raw = resp.read().decode("utf-8", errors="replace")
                        elapsed = (time.perf_counter_ns() - t0) / 1e6
                        parsed_body = json.loads(raw) if raw.strip() else {}
                        return int(resp.status), parsed_body, elapsed

                    try:
                        st, reg_data, dt = _req(
                            "/sidecar/session/register",
                            method="POST",
                            payload={"agent_id": wid, "mode": worker_mode, "board_id": resolved_board_id},
                            token=hook_token,
                        )
                        with lat_lock:
                            client_lat_ms.append(dt)
                        if st != 200:
                            raise RuntimeError(f"{wid} register failed: HTTP {st} ({reg_data})")
                        session_token = str((reg_data.get("worker") or {}).get("session_token") or "")
                        ops += 1

                        try:
                            for r in range(round_count):
                                if worker_mode == "build":
                                    write_payload = {
                                        "agent_id": wid,
                                        "board_id": resolved_board_id,
                                        "mode": "build",
                                        "action": "publish_contract",
                                        "payload": {
                                            "agent_id": wid,
                                            "files_touched": [rel_file],
                                            "summary": f"shadow round {r} inspect {rel_file}",
                                            "symbols_changed": [f"shadow_sym_{idx}_{r}"],
                                        },
                                    }
                                    write_tok = hook_token
                                elif worker_mode == "research":
                                    write_payload = {
                                        "agent_id": wid,
                                        "board_id": resolved_board_id,
                                        "mode": "research",
                                        "action": "post_claim",
                                        "payload": {
                                            "agent_id": wid,
                                            "topic": "shadow",
                                            "subject": rel_file,
                                            "statement": f"shadow round {r} inspect {rel_file}",
                                            "evidence_refs": [f"{rel_file}:1"],
                                        },
                                    }
                                    write_tok = hook_token
                                else:
                                    write_payload = {
                                        "agent_id": wid,
                                        "board_id": resolved_board_id,
                                        "mode": "paprika",
                                        "action": "record_deadend",
                                        "payload": {
                                            "agent_id": wid,
                                            "digest": f"shadow:{rel_file}:{idx}:{r}",
                                            "summary": f"shadow round {r} check on {rel_file}",
                                            "target": rel_file,
                                            "reason": f"shadow round {r} check",
                                        },
                                    }
                                    write_tok = hook_token

                                st, wdata, dt = _req(
                                    "/sidecar/write",
                                    method="POST",
                                    payload=write_payload,
                                    token=write_tok,
                                )
                                with lat_lock:
                                    client_lat_ms.append(dt)
                                if st != 200 or (
                                    worker_mode == "paprika"
                                    and isinstance(wdata.get("result"), dict)
                                    and wdata["result"].get("recorded") is False
                                ):
                                    raise RuntimeError(f"{wid} write ({worker_mode}) r={r} failed: HTTP {st} ({wdata})")
                                ops += 1

                                overlay_target = published_shadow_paths[idx % len(published_shadow_paths)]
                                read_payload: dict[str, Any] = {
                                    "agent_id": wid,
                                    "board_id": resolved_board_id,
                                    "mode": worker_mode,
                                }
                                if worker_mode == "build":
                                    read_payload["path"] = overlay_target
                                    read_payload["focus_paths"] = [overlay_target]
                                st, rdata, dt = _req(
                                    "/sidecar/read",
                                    method="POST",
                                    payload=read_payload,
                                    token=hook_token,
                                )
                                with lat_lock:
                                    client_lat_ms.append(dt)
                                if st != 200:
                                    raise RuntimeError(f"{wid} read ({worker_mode}) r={r} failed: HTTP {st} ({rdata})")
                                if worker_mode == "build":
                                    if (
                                        not rdata.get("file_found")
                                        or not rdata.get("is_rcu")
                                        or int(rdata.get("rcu_generation") or 0) < rcu_gen_after_sync
                                    ):
                                        raise RuntimeError(
                                            f"{wid} overlay read mismatch for {overlay_target}: "
                                            f"file_found={rdata.get('file_found')}, is_rcu={rdata.get('is_rcu')}, "
                                            f"rcu_generation={rdata.get('rcu_generation')} < {rcu_gen_after_sync}"
                                        )
                                    overlay_ok += 1
                                ops += 1

                                st, _, dt = _req("/health")
                                with lat_lock:
                                    client_lat_ms.append(dt)
                                if st != 200:
                                    raise RuntimeError(f"{wid} /health r={r} failed: HTTP {st}")
                                ops += 1
                        finally:
                            unreg_payload: dict[str, Any] = {
                                "agent_id": wid,
                                "mode": worker_mode,
                                "board_id": resolved_board_id,
                            }
                            if session_token:
                                unreg_payload["session_token"] = session_token
                            st, _, dt = _req(
                                "/sidecar/session/unregister",
                                method="POST",
                                payload=unreg_payload,
                                token=hook_token,
                            )
                            with lat_lock:
                                client_lat_ms.append(dt)
                            if st == 200:
                                ops += 1
                    finally:
                        conn.close()
                    return ops, overlay_ok

                with ThreadPoolExecutor(max_workers=worker_count) as pool:
                    futures = [pool.submit(_run_worker, i) for i in range(worker_count)]
                    for fut in as_completed(futures):
                        try:
                            ops_done, ov_done = fut.result()
                            worker_ops_completed += ops_done
                            overlay_reads_verified += ov_done
                        except Exception as exc:
                            errors.append(str(exc))

                # 4. Final /health and /telemetry checks
                st_h, final_health, dt_h = _http_json(base_url, "/health", unix_socket=sock_file)
                client_lat_ms.append(dt_h)
                if st_h != 200:
                    errors.append(f"Final /health returned HTTP {st_h}")

                st_t, telemetry_snap, dt_t = _http_json(
                    base_url,
                    f"/telemetry?board_id={resolved_board_id}",
                    token=admin_token,
                    unix_socket=sock_file,
                )
                client_lat_ms.append(dt_t)
                if st_t != 200:
                    errors.append(f"/telemetry returned HTTP {st_t}")
        finally:
            # 5. Graceful SIGTERM teardown
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    exit_code = proc.wait(timeout=float(shutdown_timeout_s))
                    clean_teardown = exit_code == 0
                except subprocess.TimeoutExpired:
                    proc.kill()
                    exit_code = proc.wait(timeout=3.0)
                    clean_teardown = False
                    errors.append(f"Daemon did not exit within {shutdown_timeout_s:.1f}s after SIGTERM")
            else:
                exit_code = proc.returncode
                clean_teardown = False

        pid_file_cleaned = not pid_file.exists()
        port_file_cleaned = not port_file.exists()
        socket_cleaned = True if sock_file is None else (not sock_file.exists())

    local_http_p95_ms = float(final_health.get("local_http_p95_ms", 0.0) or 0.0)
    lock_wait_p95_ms = float(final_health.get("lock_wait_p95_ms", 0.0) or 0.0)
    client_http_p50_ms = _percentile(client_lat_ms, 50.0)
    client_http_p95_ms = _percentile(client_lat_ms, 95.0)
    client_http_max_ms = round(max(client_lat_ms), 4) if client_lat_ms else 0.0
    reported_rcu_gen = int(final_health.get("rcu_gen", 0) or 0)
    neural_encoder_enabled = bool(final_health.get("neural_encoder_enabled", True))
    gemini_enabled = bool(final_health.get("gemini_enabled", True))
    external_api_calls = int(final_health.get("external_api_calls", 0) or 0)

    if neural_encoder_enabled:
        errors.append("Expected neural_encoder_enabled=False on b0-minimal")
    if gemini_enabled:
        errors.append("Expected gemini_enabled=False on b0-minimal")
    if external_api_calls != 0:
        errors.append(f"Expected external_api_calls=0, got {external_api_calls}")
    if reported_rcu_gen < max(1, rcu_gen_after_sync):
        errors.append(f"Expected rcu_gen >= {max(1, rcu_gen_after_sync)}, got {reported_rcu_gen}")
    if local_http_p95_ms >= eff_local_max_p95:
        errors.append(f"Server local_http_p95_ms={local_http_p95_ms:.2f} >= {eff_local_max_p95:.2f}")
    if client_http_p95_ms >= eff_local_max_p95:
        errors.append(f"Client http_p95_ms={client_http_p95_ms:.2f} >= {eff_local_max_p95:.2f}")
    if mode in ("build", "all") and overlay_reads_verified == 0:
        errors.append("Expected at least one verified RCU overlay read in build mode")
    if not clean_teardown:
        errors.append(f"Graceful SIGTERM teardown failed (exit_code={exit_code})")
    if not pid_file_cleaned:
        errors.append("PID file was not removed on shutdown")
    if not port_file_cleaned:
        errors.append("Port file was not removed on shutdown")
    if not socket_cleaned:
        errors.append("Unix socket file was not removed on shutdown")

    summary: dict[str, Any] = {
        "passed": len(errors) == 0,
        "repo": str(repo_path),
        "repo_name": repo_path.name,
        "languages": languages,
        "sample_files_count": len(sample_files),
        "profile": final_health.get("profile", profile),
        "mode": final_health.get("mode", mode),
        "board_id": resolved_board_id,
        "transport": "unix" if use_unix_socket else "tcp",
        "workers": worker_count,
        "rounds": round_count,
        "worker_ops_completed": worker_ops_completed,
        "overlay_reads_verified": overlay_reads_verified,
        "rcu_gen": reported_rcu_gen,
        "local_http_p95_ms": local_http_p95_ms,
        "lock_wait_p95_ms": lock_wait_p95_ms,
        "client_http_p50_ms": client_http_p50_ms,
        "client_http_p95_ms": client_http_p95_ms,
        "client_http_max_ms": client_http_max_ms,
        "max_p95_ms": eff_local_max_p95,
        "neural_encoder_enabled": neural_encoder_enabled,
        "gemini_enabled": gemini_enabled,
        "external_api_calls": external_api_calls,
        "external_api_cost_usd": 0.0,
        "telemetry_ok": bool(telemetry_snap),
        "clean_teardown": clean_teardown,
        "exit_code": exit_code,
        "pid_file_cleaned": pid_file_cleaned,
        "port_file_cleaned": port_file_cleaned,
        "socket_cleaned": socket_cleaned,
        "elapsed_s": round(time.monotonic() - t_start, 3),
        "errors": errors,
    }

    if output is not None:
        out_path = Path(output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    return summary


def build_shadow_sidecar_parser(prog: str = "swarm-run shadow") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Boot the b0-minimal HTTP sidecar against any local git repo (Python or TypeScript), "
            "run multi-worker shadow verification ($0 external API), and verify <20 ms latency and clean teardown."
        ),
    )
    parser.add_argument("--repo", type=Path, required=True, help="Path to target local git repository.")
    parser.add_argument("--workers", type=int, default=8, help="Concurrent shadow worker count (default: 8).")
    parser.add_argument("--rounds", type=int, default=3, help="Shadow write/read/health rounds per worker (default: 3).")
    parser.add_argument("--mode", choices=(*VALID_MODES, "all"), default="build", help="Sidecar mode (default: build).")
    parser.add_argument("--profile", default=DEFAULT_SIDECAR_PROFILE, help="Sidecar profile (default: b0-minimal).")
    parser.add_argument("--board-id", default=None, help="Optional board_id (default: shadow-<repo>).")
    parser.add_argument(
        "--coordinator-url",
        default=os.environ.get("SWARM_COORDINATOR_URL", ""),
        help="Optional remote coordinator base URL (e.g. https://swarm.keeno.dev).",
    )
    parser.add_argument("--admin-token", default="", help="Optional admin token for minting/revoking ephemeral swb1 tokens.")
    parser.add_argument("--hook-token", default="", help="Optional pre-minted board-scoped swb1 hook token.")
    parser.add_argument("--token-ttl-s", type=int, default=600, help="TTL in seconds for auto-minted swb1 tokens (default: 600).")
    parser.add_argument("--max-p95-ms", type=float, default=None, help="Latency ceiling in ms for HTTP p95 (default: 20.0 local / 2000.0 remote).")
    parser.add_argument("--startup-timeout-s", type=float, default=30.0, help="Max seconds to wait for /health readiness (default: 30.0).")
    parser.add_argument("--unix-socket", action="store_true", help="Serve and probe over an isolated Unix domain socket.")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write the JSON summary.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output (default behavior).")
    return parser


def shadow_sidecar_main(argv: Sequence[str] | None = None, *, prog: str = "swarm-run shadow") -> int:
    parser = build_shadow_sidecar_parser(prog=prog)
    args = parser.parse_args(list(argv) if argv is not None else None)
    summary = run_shadow_sidecar_smoke(
        repo=args.repo,
        workers=args.workers,
        rounds=args.rounds,
        mode=args.mode,
        profile=args.profile,
        board_id=args.board_id,
        max_p95_ms=args.max_p95_ms,
        use_unix_socket=bool(args.unix_socket),
        startup_timeout_s=args.startup_timeout_s,
        output=args.output,
        coordinator_url=str(args.coordinator_url or ""),
        admin_token=str(args.admin_token or ""),
        hook_token=str(args.hook_token or ""),
        token_ttl_s=int(args.token_ttl_s or 600),
    )
    print(json.dumps(summary, indent=2, sort_keys=True), flush=True)
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(shadow_sidecar_main())
