"""Encapsulated Modal Sandbox backend for organic cloud worker microVMs.

Requires the optional `[cloud]` extra (`pip install 'swarm-coordinator[cloud]'`) at runtime,
keeping core `swarm-coordinator` 100% stdlib-only. Supports dependency-injected `modal_module`
for offline deterministic unit tests.

Key design guarantees:
- Active-CPU microVM billing (low base CPU/RAM that bursts during builds/tests and bills near $0
  while agents wait on LLM tokens).
- Hard `max_sandboxes`, `max_lifetime_s`, and `idle_timeout_s` caps on every spawn.
- Strict allowlist secret filtering via `filter_sandbox_env` (never leaks host bucket/cloud keys).
- Automatic Git repo clone + feature branch checkout inside `/workspace/repo`.
"""

from __future__ import annotations

import os
from pathlib import Path
import shlex
from typing import Any, Mapping

from swarm_coordinator.git_snoop import resolve_repo_context
from swarm_coordinator.sandbox import (
    ExecResult,
    SandboxHandle,
    SandboxPolicy,
    SandboxRegistry,
    _sanitize_id,
    filter_sandbox_env,
    validate_coordinator_url,
)

DEFAULT_MODAL_APP = "swarm-coordinator-sandboxes"
DEFAULT_MODAL_WORKDIR = "/workspace/repo"


class ModalSandboxBackend:
    """`SandboxBackend` backed by Modal Sandboxes (active-CPU microVMs)."""

    backend_name = "modal"

    def __init__(
        self,
        repo_root: Path | str | None = None,
        *,
        repo_url: str | None = None,
        app_name: str = DEFAULT_MODAL_APP,
        base_image: str = "python:3.12-slim",
        apt_packages: tuple[str, ...] = ("git", "curl", "ca-certificates"),
        pip_packages: tuple[str, ...] = (),
        policy: SandboxPolicy | None = None,
        registry_path: Path | str | None = None,
        modal_module: Any | None = None,
    ) -> None:
        self.policy = policy or SandboxPolicy()
        self.app_name = app_name
        self.base_image = base_image
        self.apt_packages = tuple(apt_packages)
        self.pip_packages = tuple(pip_packages)
        self._modal_override = modal_module

        resolved_reg: Path | None = Path(registry_path).resolve() if registry_path is not None else None
        detected_url = repo_url
        if repo_root is not None:
            ctx = resolve_repo_context(repo_root)
            if ctx is not None:
                if resolved_reg is None:
                    resolved_reg = (ctx.common_dir / "swarm-coordinator" / "sandboxes.json").resolve()
                if not detected_url:
                    import subprocess

                    proc = subprocess.run(
                        ["git", "remote", "get-url", "origin"],
                        cwd=str(ctx.toplevel),
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if proc.returncode == 0 and proc.stdout.strip():
                        detected_url = proc.stdout.strip()
        if resolved_reg is None:
            resolved_reg = (Path.cwd() / ".swarm-coordinator" / "sandboxes.json").resolve()
        self.repo_url = detected_url or ""
        self.registry = SandboxRegistry(resolved_reg)
        self._live_objects: dict[str, Any] = {}

    def _modal(self) -> Any:
        if self._modal_override is not None:
            return self._modal_override
        try:
            import modal  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "Modal SDK is not installed. Install optional cloud extra: pip install 'swarm-coordinator[cloud]'"
            ) from exc
        return modal

    def _build_image(self, modal_mod: Any) -> Any:
        img = modal_mod.Image.from_registry(self.base_image)
        if self.apt_packages:
            img = img.apt_install(*self.apt_packages)
        if self.pip_packages:
            img = img.pip_install(*self.pip_packages)
        return img

    def list_active(self) -> list[SandboxHandle]:
        items = [
            h
            for h in self.registry.load().values()
            if h.backend == self.backend_name and h.status != "destroyed"
        ]
        return sorted(items, key=lambda h: h.created_at)

    def spawn(
        self,
        agent_id: str,
        *,
        branch: str | None = None,
        base_ref: str = "main",
        extra_env: Mapping[str, str] | None = None,
    ) -> SandboxHandle:
        active = self.list_active()
        if len(active) >= self.policy.max_sandboxes:
            raise RuntimeError(
                f"Modal sandbox cap reached ({len(active)}/{self.policy.max_sandboxes}); destroy an existing sandbox first."
            )

        modal_mod = self._modal()
        safe_agent = _sanitize_id(agent_id)
        eff_branch = branch or f"swarm/{safe_agent}"
        filtered_env = filter_sandbox_env(
            os.environ,
            self.policy,
            agent_id=agent_id,
            extra_env=extra_env,
            include_base_path=False,
        )
        if filtered_env.get("SWARM_COORDINATOR_URL"):
            validate_coordinator_url(
                filtered_env["SWARM_COORDINATOR_URL"],
                allow_insecure_http=self.policy.allow_insecure_http,
            )

        app = modal_mod.App.lookup(self.app_name, create_if_missing=True)
        image = self._build_image(modal_mod)
        secrets = [modal_mod.Secret.from_dict(filtered_env)] if filtered_env else []

        create_kwargs: dict[str, Any] = {
            "app": app,
            "image": image,
            "cpu": self.policy.cpu,
            "memory": self.policy.memory_mb,
            "timeout": self.policy.max_lifetime_s,
            "idle_timeout": self.policy.idle_timeout_s,
            "block_network": self.policy.block_network,
        }
        if secrets:
            create_kwargs["secrets"] = secrets

        sb = modal_mod.Sandbox.create(**create_kwargs)
        object_id = str(getattr(sb, "object_id", f"modal-{safe_agent}"))
        sandbox_id = f"modal:{object_id}"
        self._live_objects[sandbox_id] = sb

        handle = SandboxHandle(
            sandbox_id=sandbox_id,
            backend=self.backend_name,
            agent_id=agent_id,
            branch=eff_branch,
            workdir=DEFAULT_MODAL_WORKDIR,
            status="running",
            metadata={
                "modal_object_id": object_id,
                "app_name": self.app_name,
                "repo_url": self.repo_url,
                "base_ref": base_ref,
                "env_keys": sorted(filtered_env.keys()),
                "cpu": self.policy.cpu,
                "memory_mb": self.policy.memory_mb,
                "max_lifetime_s": self.policy.max_lifetime_s,
                "idle_timeout_s": self.policy.idle_timeout_s,
            },
        )
        self.registry.put(handle)

        # Bootstrap isolated Git checkout inside the microVM when repo_url is configured
        if self.repo_url and not self.policy.block_network:
            clone_cmd = (
                f"mkdir -p {shlex.quote(str(Path(DEFAULT_MODAL_WORKDIR).parent))} && "
                f"git clone {shlex.quote(self.repo_url)} {shlex.quote(DEFAULT_MODAL_WORKDIR)} && "
                f"cd {shlex.quote(DEFAULT_MODAL_WORKDIR)} && "
                f"(git checkout {shlex.quote(eff_branch)} 2>/dev/null || "
                f"git checkout -b {shlex.quote(eff_branch)} {shlex.quote(base_ref)})"
            )
            boot_res = self._exec_raw(sb, clone_cmd, timeout=180.0)
            if boot_res.returncode != 0:
                self.destroy(handle)
                raise RuntimeError(
                    f"Modal sandbox git bootstrap failed (sandbox terminated): "
                    f"{(boot_res.stderr or boot_res.stdout).strip()[:400]}"
                )

        return handle

    def _get_sandbox(self, handle: SandboxHandle) -> Any:
        if handle.sandbox_id in self._live_objects:
            return self._live_objects[handle.sandbox_id]
        modal_mod = self._modal()
        obj_id = str(handle.metadata.get("modal_object_id") or handle.sandbox_id.removeprefix("modal:"))
        sb = modal_mod.Sandbox.from_id(obj_id)
        self._live_objects[handle.sandbox_id] = sb
        return sb

    def _exec_raw(self, sb: Any, command: str, *, timeout: float = 120.0) -> ExecResult:
        proc = sb.exec("bash", "-lc", command, timeout=int(timeout))
        if hasattr(proc, "wait"):
            proc.wait()
        stdout = proc.stdout.read() if hasattr(proc.stdout, "read") else str(getattr(proc, "stdout", "") or "")
        stderr = proc.stderr.read() if hasattr(proc.stderr, "read") else str(getattr(proc, "stderr", "") or "")
        rc = int(getattr(proc, "returncode", 0) or 0)
        return ExecResult(returncode=rc, stdout=stdout, stderr=stderr)

    def exec(
        self,
        handle: SandboxHandle,
        command: str,
        *,
        timeout: float = 120.0,
        extra_env: Mapping[str, str] | None = None,
    ) -> ExecResult:
        sb = self._get_sandbox(handle)
        prefix_parts: list[str] = []
        if extra_env:
            filtered = filter_sandbox_env(
                {},
                self.policy,
                agent_id=handle.agent_id,
                extra_env=extra_env,
                include_base_path=False,
            )
            if filtered.get("SWARM_COORDINATOR_URL"):
                validate_coordinator_url(
                    filtered["SWARM_COORDINATOR_URL"],
                    allow_insecure_http=self.policy.allow_insecure_http,
                )
            for k, v in sorted(filtered.items()):
                prefix_parts.append(f"export {k}={shlex.quote(v)}")
        prefix_parts.append(f"cd {shlex.quote(handle.workdir)} 2>/dev/null || true")
        prefix_parts.append(command)
        return self._exec_raw(sb, " && ".join(prefix_parts), timeout=timeout)

    def suspend(self, handle: SandboxHandle) -> dict[str, Any]:
        sb = self._get_sandbox(handle)
        snapshot_id = ""
        if hasattr(sb, "snapshot_filesystem"):
            snap_img = sb.snapshot_filesystem()
            snapshot_id = str(getattr(snap_img, "object_id", snap_img) or "")
            handle.metadata["snapshot_image_id"] = snapshot_id
        handle.status = "suspended"
        self.registry.put(handle)
        return {
            "sandbox_id": handle.sandbox_id,
            "status": "suspended",
            "snapshot_image_id": snapshot_id,
        }

    def destroy(self, handle: SandboxHandle) -> dict[str, Any]:
        try:
            sb = self._get_sandbox(handle)
            sb.terminate()
        except Exception:
            pass
        self._live_objects.pop(handle.sandbox_id, None)
        handle.status = "destroyed"
        self.registry.remove(handle.sandbox_id)
        return {"sandbox_id": handle.sandbox_id, "destroyed": True}
