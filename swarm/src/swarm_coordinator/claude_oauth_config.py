"""Disposable per-worker ``CLAUDE_CONFIG_DIR`` OAuth isolation for parallel Claude Code workers.

When multiple headless Claude Code OAuth workers run concurrently on one host, sharing a
writable ``~/.claude`` directory causes two failures:
  1. Workers race on ``.claude.json`` / ``backups/`` / lock files inside ``CLAUDE_CONFIG_DIR``.
  2. Single-use OAuth ``refreshToken`` rotation inside ``.credentials.json`` invalidates the
     host login and logs out sibling workers.

This module creates a fresh disposable ``0700`` ``CLAUDE_CONFIG_DIR`` per worker invocation,
seeds only ``.credentials.json`` (never settings/skills/hooks) with ``refreshToken`` stripped
whenever a non-empty ``accessToken`` is present, sets ``.credentials.json`` to ``0444``
(read-only across UID mappings / bwrap namespaces), and removes the disposable directory on
exit without ever mutating the host's source credentials.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

CREDENTIALS_FILENAME = ".credentials.json"
CREDENTIALS_MODE = 0o444
CONFIG_DIR_MODE = 0o700

_SAFE_PREFIX_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def strip_oauth_refresh_tokens(payload: Any) -> Any:
    """Return a copy of *payload* with ``refreshToken`` removed wherever ``accessToken`` is present."""
    if isinstance(payload, dict):
        has_access_token = isinstance(payload.get("accessToken"), str) and bool(payload["accessToken"].strip())
        out: dict[Any, Any] = {}
        for key, value in payload.items():
            if has_access_token and key == "refreshToken":
                continue
            out[key] = strip_oauth_refresh_tokens(value)
        return out
    if isinstance(payload, list):
        return [strip_oauth_refresh_tokens(item) for item in payload]
    return payload


def sanitize_claude_credentials_bytes(raw: bytes) -> bytes:
    """Strip single-use ``refreshToken`` fields from JSON credentials when ``accessToken`` is present."""
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return raw
    if not isinstance(parsed, (dict, list)):
        return raw
    sanitized = strip_oauth_refresh_tokens(parsed)
    return (json.dumps(sanitized, indent=2, sort_keys=True) + "\n").encode("utf-8")


def resolve_claude_config_source_dir(
    *,
    source_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Locate the host Claude Code config directory to seed credentials from."""
    if source_dir is not None and str(source_dir).strip():
        return Path(source_dir).expanduser()
    environ = os.environ if env is None else env
    raw_cfg = str(environ.get("CLAUDE_CONFIG_DIR", "")).strip()
    if raw_cfg:
        return Path(raw_cfg).expanduser()
    raw_home = str(environ.get("HOME", "")).strip()
    if raw_home:
        return Path(raw_home).expanduser() / ".claude"
    return Path.home() / ".claude"


def seed_isolated_claude_config_dir(
    dest_dir: Path | str,
    *,
    source_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Copy only ``.credentials.json`` into *dest_dir*, strip ``refreshToken``, and chmod ``0444``."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    src_dir = resolve_claude_config_source_dir(source_dir=source_dir, env=env)
    cred_src = src_dir / CREDENTIALS_FILENAME
    if not cred_src.is_file():
        return None

    cred_dst = dest / CREDENTIALS_FILENAME
    if cred_src.resolve() == cred_dst.resolve():
        raise ValueError(f"Refusing to seed isolated Claude credentials in-place: {cred_dst}")

    sanitized = sanitize_claude_credentials_bytes(cred_src.read_bytes())
    if cred_dst.exists() or cred_dst.is_symlink():
        try:
            os.chmod(cred_dst, 0o600)
        except OSError:
            pass
        cred_dst.unlink()
    cred_dst.write_bytes(sanitized)
    os.chmod(cred_dst, CREDENTIALS_MODE)
    return cred_dst


def cleanup_isolated_claude_config_dir(config_dir: Path | str) -> None:
    """Remove a disposable Claude config directory, including ``0444`` read-only files."""
    root = Path(config_dir)
    if not root.exists():
        return

    for walk_root, dir_names, file_names in os.walk(root, topdown=True):
        try:
            os.chmod(walk_root, CONFIG_DIR_MODE)
        except OSError:
            pass
        for name in file_names:
            path = os.path.join(walk_root, name)
            if not os.path.islink(path):
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
        for name in dir_names:
            path = os.path.join(walk_root, name)
            if not os.path.islink(path):
                try:
                    os.chmod(path, CONFIG_DIR_MODE)
                except OSError:
                    pass
    shutil.rmtree(root, ignore_errors=True)


def _sanitize_prefix(prefix: str) -> str:
    cleaned = _SAFE_PREFIX_RE.sub("-", str(prefix or "").strip()).strip("-.")
    if not cleaned:
        return "swarm-claude-cfg-"
    return cleaned if cleaned.endswith("-") else f"{cleaned}-"


@contextmanager
def isolated_claude_config_dir(
    *,
    prefix: str = "swarm-claude-cfg-",
    source_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    base_dir: Path | str | None = None,
) -> Iterator[Path]:
    """Yield a disposable ``CLAUDE_CONFIG_DIR`` with ``0444`` sanitized ``.credentials.json``."""
    cfg_dir = Path(
        tempfile.mkdtemp(
            prefix=_sanitize_prefix(prefix),
            dir=str(base_dir) if base_dir is not None else None,
        )
    )
    try:
        os.chmod(cfg_dir, CONFIG_DIR_MODE)
        seed_isolated_claude_config_dir(cfg_dir, source_dir=source_dir, env=env)
        yield cfg_dir
    finally:
        cleanup_isolated_claude_config_dir(cfg_dir)


@contextmanager
def maybe_isolated_claude_config_dir(
    harness: str = "claude",
    *,
    prefix: str = "swarm-claude-cfg-",
    source_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    base_dir: Path | str | None = None,
) -> Iterator[Path | None]:
    """Yield a disposable 0444 CLAUDE_CONFIG_DIR only for Claude OAuth file/token auth."""
    if str(harness or "claude").strip().lower() != "claude":
        yield None
        return
    environ = os.environ if env is None else env
    has_oauth_token = bool(str(environ.get("CLAUDE_CODE_OAUTH_TOKEN") or "").strip())
    src_dir = resolve_claude_config_source_dir(source_dir=source_dir, env=environ)
    has_creds_file = (src_dir / CREDENTIALS_FILENAME).is_file()
    if not (has_oauth_token or has_creds_file):
        yield None
        return
    with isolated_claude_config_dir(
        prefix=prefix,
        source_dir=source_dir,
        env=environ,
        base_dir=base_dir,
    ) as cfg_dir:
        yield cfg_dir
