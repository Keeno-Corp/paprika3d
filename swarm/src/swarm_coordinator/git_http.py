"""Ephemeral session bare-Git remote served over authenticated HTTP/HTTPS via `git http-backend`.

Eliminates GitHub branch spam, API rate limits, and worker credential exposure for 15–100
cloud or remote workers:
- Workers clone, fetch, and push feature branches exclusively against the isolated session
  bare repository co-located with `swarm-coordinator serve` (`/git/<repo_name>.git`).
- Only the verified green `swarm/integration` branch is ever pushed upstream to GitHub
  (via `SessionGitRemote.push_integration_to_upstream`).
- Zero external dependencies: delegates smart-HTTP Git protocol directly to `git-http-backend`.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from typing import Any


def _git(cwd: Path | None, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        check=check,
    )


def find_git_http_backend() -> Path:
    """Locate the `git-http-backend` CGI binary shipped with Git."""
    proc = _git(None, "--exec-path")
    if proc.returncode == 0 and proc.stdout.strip():
        cand = Path(proc.stdout.strip()) / "git-http-backend"
        if cand.is_file():
            return cand
    found = shutil.which("git-http-backend")
    if found:
        return Path(found)
    raise RuntimeError("git-http-backend binary not found; ensure Git is installed.")


class SessionGitRemote:
    """Manages an ephemeral bare Git mirror for an active swarm session."""

    def __init__(
        self,
        source_repo: Path | str,
        *,
        bare_root: Path | str | None = None,
        repo_name: str = "session.git",
        upstream_remote: str = "origin",
    ) -> None:
        self.source_repo = Path(source_repo).resolve()
        self.repo_name = repo_name if repo_name.endswith(".git") else f"{repo_name}.git"
        self.upstream_remote = upstream_remote
        self.project_root = (
            Path(bare_root).resolve()
            if bare_root is not None
            else (self.source_repo / ".git" / "swarm-coordinator" / "session-git").resolve()
        )
        self.bare_dir = (self.project_root / self.repo_name).resolve()

    def ensure_initialized(self, *, base_branch: str | None = None) -> Path:
        """Create (or refresh) the bare session mirror with `http.receivepack` enabled."""
        self.project_root.mkdir(parents=True, exist_ok=True)
        if not (self.bare_dir / "HEAD").is_file():
            if self.bare_dir.exists():
                shutil.rmtree(self.bare_dir, ignore_errors=True)
            res = _git(None, "clone", "--bare", str(self.source_repo), str(self.bare_dir))
            if res.returncode != 0:
                raise RuntimeError(
                    f"Failed to initialize bare session Git remote from {self.source_repo}: "
                    f"{(res.stderr or res.stdout).strip()[:400]}"
                )
        # Allow authenticated workers to push feature branches via smart HTTP
        _git(self.bare_dir, "config", "http.receivepack", "true", check=True)
        _git(self.bare_dir, "config", "http.uploadpack", "true", check=True)
        if base_branch:
            _git(self.bare_dir, "symbolic-ref", "HEAD", f"refs/heads/{base_branch}")
        return self.bare_dir

    def attach_to_repo(self, target_repo: Path | str, *, remote_name: str = "swarm-session") -> str:
        """Point `target_repo`'s `remote_name` at this local bare session repository."""
        target = Path(target_repo).resolve()
        existing = _git(target, "remote", "get-url", remote_name)
        if existing.returncode == 0:
            _git(target, "remote", "set-url", remote_name, str(self.bare_dir), check=True)
        else:
            _git(target, "remote", "add", remote_name, str(self.bare_dir), check=True)
        return remote_name

    def push_integration_to_upstream(
        self,
        integration_branch: str = "swarm/integration",
        *,
        upstream_url_or_remote: str | None = None,
    ) -> dict[str, Any]:
        """Push ONLY the verified green `integration_branch` from the session remote upstream."""
        target = upstream_url_or_remote or self.upstream_remote
        ref_check = _git(self.bare_dir, "show-ref", "--verify", "--quiet", f"refs/heads/{integration_branch}")
        if ref_check.returncode != 0:
            return {"pushed": False, "error": f"integration branch {integration_branch!r} not found in session remote"}
        # Fetch into FETCH_HEAD (never overwriting a checked-out linked worktree branch ref),
        # then push FETCH_HEAD directly to upstream so upstream credentials stay out of bare_dir.
        f_res = _git(
            self.source_repo,
            "fetch",
            str(self.bare_dir),
            f"refs/heads/{integration_branch}",
        )
        if f_res.returncode != 0:
            return {"pushed": False, "error": f"fetch failed: {(f_res.stderr or f_res.stdout).strip()[:300]}"}
        p_res = _git(
            self.source_repo,
            "push",
            target,
            f"FETCH_HEAD:refs/heads/{integration_branch}",
        )
        if p_res.returncode != 0:
            return {"pushed": False, "error": f"upstream push failed: {(p_res.stderr or p_res.stdout).strip()[:300]}"}
        head_sha = _git(self.bare_dir, "rev-parse", f"refs/heads/{integration_branch}").stdout.strip()
        return {"pushed": True, "branch": integration_branch, "head_sha": head_sha, "upstream": target}

    def handle_http_request(
        self,
        *,
        method: str,
        path_info: str,
        query_string: str = "",
        content_type: str = "",
        body: bytes = b"",
        remote_user: str = "swarm-worker",
        timeout: float = 120.0,
    ) -> tuple[int, dict[str, str], bytes]:
        """Dispatch one Git smart-HTTP request to `git-http-backend` CGI."""
        # Reject directory traversal attempts
        clean_path = "/" + path_info.lstrip("/")
        if ".." in clean_path.split("/"):
            return 403, {"Content-Type": "text/plain"}, b"forbidden path"

        backend = find_git_http_backend()
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GIT_PROJECT_ROOT": str(self.project_root),
            "GIT_HTTP_EXPORT_ALL": "1",
            "REQUEST_METHOD": method.upper(),
            "PATH_INFO": clean_path,
            "QUERY_STRING": query_string,
            "CONTENT_TYPE": content_type,
            "CONTENT_LENGTH": str(len(body)),
            "REMOTE_USER": remote_user,
        }
        proc = subprocess.run(
            [str(backend)],
            input=body,
            capture_output=True,
            env=env,
            timeout=timeout,
            check=False,
        )
        raw = proc.stdout or b""
        sep = b"\r\n\r\n" if b"\r\n\r\n" in raw else b"\n\n"
        if sep not in raw:
            err_txt = (proc.stderr or raw or b"git-http-backend error").decode("utf-8", errors="replace")
            return 500, {"Content-Type": "text/plain"}, err_txt.encode("utf-8")

        header_block, resp_body = raw.split(sep, 1)
        status_code = 200
        headers: dict[str, str] = {}
        for line in header_block.decode("iso-8859-1", errors="replace").splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            k_clean = k.strip()
            v_clean = v.strip()
            if k_clean.lower() == "status":
                try:
                    status_code = int(v_clean.split()[0])
                except ValueError:
                    status_code = 500
            else:
                headers[k_clean] = v_clean
        return status_code, headers, resp_body
