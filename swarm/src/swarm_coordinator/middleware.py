"""Mandatory pre-action coordination middleware for BYOA agents & workspaces."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from swarm_coordinator.board import ShadowNeuralBoard
from swarm_coordinator.git_snoop import (
    _run_git,
    _snapshot_worktree_commit,
    check_merge_tree,
    check_worktree_dry_merge,
    is_ancestor,
    list_head_commit_paths,
    normalize_repo_path,
    resolve_repo_context,
    snoop_git_state,
)
from swarm_coordinator.js_contract import (
    JS_SUFFIXES, js_contract_signatures, retract_stale_snooped_js_contracts, sync_js_contract_claims,
)
from swarm_coordinator.py_contract import retract_stale_snooped_contracts, sync_py_contract_claims
from swarm_coordinator.symbols import extract_file_surface, locate_edit_span


def git_js_paths(root: Path, *args: str) -> tuple[str, ...] | None:
    result = _run_git(list(args), cwd=root, errors="surrogateescape")
    if result.returncode != 0:
        return None
    return tuple(path for path in result.stdout.split("\0")
                 if path.endswith(JS_SUFFIXES) and not any("\udc80" <= char <= "\udcff" for char in path))


def untracked_js_paths(root: Path) -> tuple[str, ...]:
    return git_js_paths(root, "ls-files", "--others", "--exclude-standard", "-z") or ()


class CoordinatorMiddleware:
    """High-level BYOA coordinator enforcing automatic board updates, SSI skew, Git preflight, and ECN."""

    def __init__(
        self,
        *,
        board_id: str = "default",
        db_path: Path | str | None = None,
        ttl_seconds: float = 300.0,
        trace_path: Path | None = None,
        oracle_url: str | None = None,
        oracle_token: str | None = None,
        repo_root: Path | str | None = None,
        snooped_paths: list[str] | None = None,
        shell_changes: list[str] | None = None,
        shell_head_changed: bool = False,
    ) -> None:
        self.repo_root = Path(repo_root).resolve() if repo_root else None
        self._snooped_paths = snooped_paths
        self._shell_changes = shell_changes
        self._shell_head_changed = shell_head_changed
        self.board = ShadowNeuralBoard(
            board_id=board_id,
            db_path=db_path,
            ttl_seconds=ttl_seconds,
            trace_path=trace_path,
            oracle_url=oracle_url,
            oracle_token=oracle_token,
        )

    def close(self) -> None:
        self.board.close()

    def _norm(self, path: str, *, cwd: Path | str | None = None) -> str:
        if not path:
            return ""
        # L3-1: Only normalize against an enclosing Git repo when repo_root is set (or path is absolute);
        # prevents unscoped/in-memory coordinators from prepending a parent monorepo subdir prefix!
        if self.repo_root is None and not Path(path).is_absolute():
            return normalize_repo_path(path, cwd=None, toplevel=None)
        return normalize_repo_path(path, cwd=cwd or self.repo_root, toplevel=self.repo_root)

    def join(
        self,
        agent_id: str,
        *,
        role: str = "worker",
        worktree: str = "",
        branch: str = "",
        head_sha: str = "",
    ) -> dict[str, Any]:
        snap = self.board.join(agent_id, role=role, worktree=worktree, branch=branch, head_sha=head_sha)
        return {
            "agent_id": snap.agent_id,
            "epoch": self.board.deterministic.epoch,
            "board_footer": self.board.briefing(agent_id),
        }

    def leave(self, agent_id: str, *, reason: str = "session_end") -> dict[str, Any]:
        self.board.release_agent(agent_id, reason=reason)
        return {"agent_id": agent_id, "released": True, "epoch": self.board.deterministic.epoch}

    def on_read(
        self,
        agent_id: str,
        path: str = "",
        *,
        content: str | None = None,
        candidates: list[str] | None = None,
        cwd: Path | str | None = None,
        silence_on_clean: bool = True,
        suppress_same_file_overlap: bool = False,
    ) -> dict[str, Any]:
        norm_path = self._norm(path, cwd=cwd) if path else ""
        norm_cands = [self._norm(c, cwd=cwd) for c in (candidates or ()) if c]
        ecn = self.board.record_read(agent_id, norm_path, content=content, candidates=norm_cands)
        footer = self.board.briefing(
            agent_id,
            focus_paths=[norm_path] if norm_path else norm_cands[:4],
            candidates=([norm_path] if norm_path else []) + norm_cands,
            kind="read",
            silence_on_clean=silence_on_clean,
            suppress_same_file_overlap=suppress_same_file_overlap,
        )
        return {"path": norm_path, "ecn": ecn, "board_footer": footer}

    def on_preflight_edit(
        self,
        agent_id: str,
        path: str,
        *,
        symbol: str = "",
        old_string: str | None = None,
        content: str | None = None,
        start_line: int = 0,
        end_line: int = 0,
        base_epoch: int | None = None,
        cwd: Path | str | None = None,
        silence_on_clean: bool = True,
        suppress_same_file_overlap: bool = False,
    ) -> dict[str, Any]:
        """Strictly read-only edit preflight (never mutates active_edits -> zero deadlock)."""
        norm_path = self._norm(path, cwd=cwd)
        s_line, e_line, inferred_sym = (start_line, end_line, symbol)
        if content is not None and (old_string or start_line > 0) and not symbol:
            s_line, e_line, inferred_sym = locate_edit_span(
                norm_path, content, old_string=old_string, start_line=start_line, end_line=end_line
            )
        assessment = self.board.preflight_edit(
            agent_id,
            norm_path,
            symbol=inferred_sym,
            start_line=s_line,
            end_line=e_line,
            base_epoch=base_epoch,
        )
        footer = self.board.briefing(
            agent_id,
            query=f"edit {norm_path} {inferred_sym}",
            focus_paths=[norm_path],
            focus_symbols=[inferred_sym] if inferred_sym else None,
            kind="edit",
            silence_on_clean=silence_on_clean,
            suppress_same_file_overlap=suppress_same_file_overlap,
        )
        return {
            "path": norm_path,
            "symbol": inferred_sym,
            "span": [s_line, e_line],
            "conflict": asdict(assessment),
            "board_footer": footer,
        }

    def on_edit(
        self,
        agent_id: str,
        path: str,
        *,
        symbol: str = "",
        summary: str = "",
        base_epoch: int | None = None,
        old_string: str | None = None,
        content: str | None = None,
        start_line: int = 0,
        end_line: int = 0,
        metadata: dict[str, Any] | None = None,
        cwd: Path | str | None = None,
        silence_on_clean: bool = False,
        suppress_same_file_overlap: bool = False,
        include_footer: bool = True,
    ) -> dict[str, Any]:
        norm_path = self._norm(path, cwd=cwd)
        s_line, e_line, inferred_sym = (start_line, end_line, symbol)
        if content is not None and (old_string or start_line > 0) and not symbol:
            s_line, e_line, inferred_sym = locate_edit_span(
                norm_path, content, old_string=old_string, start_line=start_line, end_line=end_line
            )
        assessment = self.board.record_edit(
            agent_id,
            norm_path,
            symbol=inferred_sym,
            summary=summary,
            base_epoch=base_epoch,
            start_line=s_line,
            end_line=e_line,
            content=content,
            metadata=metadata,
        )
        if summary.startswith("PostToolUse:") and content and norm_path.endswith(JS_SUFFIXES):
            sync_js_contract_claims(
                self.board,
                agent_id,
                norm_path,
                content,
                focus_symbol=inferred_sym,
                added_text=old_string if old_string and old_string in content else "",
            )
        return {
            "path": norm_path,
            "symbol": inferred_sym,
            "conflict": asdict(assessment),
            "board_footer": self.board.briefing(
                agent_id,
                query=f"edit {norm_path} {inferred_sym}",
                focus_paths=[norm_path],
                focus_symbols=[inferred_sym] if inferred_sym else None,
                kind="edit",
                silence_on_clean=silence_on_clean,
                suppress_same_file_overlap=suppress_same_file_overlap,
            ) if include_footer else "",
        }

    def on_test(
        self,
        agent_id: str,
        *,
        passed: bool,
        summary: str = "",
        paths: list[str] | None = None,
        output: str = "",
        metadata: dict[str, Any] | None = None,
        cwd: Path | str | None = None,
        silence_on_clean: bool = False,
        suppress_same_file_overlap: bool = False,
    ) -> dict[str, Any]:
        norm_paths = [self._norm(p, cwd=cwd) for p in (paths or ()) if p]
        info = self.board.record_test(
            agent_id, passed=passed, summary=summary, paths=norm_paths, output=output, metadata=metadata,
        )
        cands = [f["test_name"] for f in info.get("failures", []) if not f["test_name"].startswith(("tb:", "loc:"))]
        return {
            "recorded": True,
            "passed": passed,
            "failures": info.get("failures", []),
            "ecn": info.get("ecn", {}),
            "board_footer": self.board.briefing(
                agent_id,
                focus_paths=norm_paths,
                candidates=cands,
                kind="test",
                silence_on_clean=silence_on_clean,
                suppress_same_file_overlap=suppress_same_file_overlap,
            ),
        }

    def on_share(
        self,
        agent_id: str,
        topic: str,
        claim: str,
        *,
        paths: list[str] | None = None,
        evidence: str = "",
        metadata: dict[str, Any] | None = None,
        predicate_key: str = "",
        cwd: Path | str | None = None,
    ) -> dict[str, Any]:
        """Minimal `s³` + `Surfacing Disagreement` write tool: share provenance-backed discovery/claim."""
        norm_paths = [self._norm(p, cwd=cwd) for p in (paths or ()) if p]
        res = self.board.record_claim(
            agent_id, topic, claim, paths=norm_paths, evidence=evidence, metadata=metadata, predicate_key=predicate_key,
            deliver_conflicts=True,
        )
        return {
            **res,
            "epoch": self.board.deterministic.epoch,
            "board_footer": self.board.briefing(agent_id, focus_paths=norm_paths),
        }

    def on_query(
        self,
        agent_id: str,
        *,
        topic: str = "",
        paths: list[str] | None = None,
        query: str = "",
        cwd: Path | str | None = None,
    ) -> dict[str, Any]:
        """Minimal `s³` + `MIGRO` deferred-selectivity read tool returning exact claims + disagreements."""
        norm_paths = [self._norm(p, cwd=cwd) for p in (paths or ()) if p]
        res = self.board.query_claims(topic=topic, paths=norm_paths, query=query, agent_id=agent_id)
        return {
            **res,
            "epoch": self.board.deterministic.epoch,
            "board_footer": self.board.briefing(agent_id, query=query, focus_paths=norm_paths),
        }

    def on_retract(self, agent_id: str, claim_id: int, *, reason: str = "") -> dict[str, Any]:
        ok = self.board.retract_claim(agent_id, claim_id, reason=reason)
        return {"retracted": ok, "claim_id": claim_id, "epoch": self.board.deterministic.epoch}

    def on_git_snoop(
        self,
        agent_id: str,
        repo_root: Path | str,
        *,
        git_cmd: str | None = None,
    ) -> dict[str, Any]:
        """Bus-snoop real Git HEAD & dirty hunks so direct git commits/shell edits sync the board."""
        snap = snoop_git_state(repo_root)
        if snap is None:
            return {"snooped": False}
        root = snap.toplevel
        status = self.board.snapshot()
        prev_agent = status["agents"].get(agent_id, {})
        prev_head = prev_agent.get("head_sha", "")

        # Register worktree/branch/HEAD metadata without emitting duplicate join events
        self.board.update_agent_git(agent_id, worktree=str(root), branch=snap.branch, head_sha=snap.head_sha)

        head_changed = bool(prev_head and snap.head_sha and prev_head != snap.head_sha)
        committed_paths = []
        if head_changed or git_cmd in ("commit", "merge", "rebase", "pull"):
            if git_cmd in ("commit", "merge") or head_changed:
                # L3-3: Record committed branch paths before releasing active_edits so peers see already-fixed files!
                committed_paths = list_head_commit_paths(root)
                if committed_paths and snap.branch:
                    self.board.deterministic.record_branch_commit(
                        agent_id,
                        snap.branch,
                        committed_paths,
                        head_sha=snap.head_sha,
                    )
                self.board.release_agent(
                    agent_id, reason=f"git_{git_cmd or 'head_advance'}", committed_paths=committed_paths,
                )
            if git_cmd in ("pull", "rebase", "checkout", "switch"):
                self.board.sync_base_epoch(agent_id, head_sha=snap.head_sha)

        retract_stale_snooped_contracts(self.board, agent_id, root)
        retract_stale_snooped_js_contracts(self.board, agent_id, root)

        def record_js_changes(path, content, base):
            before = _run_git(["show", f"{base}:{path}"], cwd=root)
            previous = js_contract_signatures(path, before.stdout) if before.returncode == 0 else {}
            changed = {symbol: signature for symbol, signature in js_contract_signatures(path, content).items()
                       if signature != previous.get(symbol)}
            if changed:
                sync_js_contract_claims(self.board, agent_id, path, content, snooped_signatures=changed)

        if git_cmd == "commit" and snap.head_sha:
            for path in [p for p in committed_paths if p.endswith(JS_SUFFIXES)][:12]:
                try:
                    committed = _run_git(["show", f"{snap.head_sha}:{path}"], cwd=root)
                    if committed.returncode == 0:
                        record_js_changes(path, committed.stdout, f"{snap.head_sha}^")
                except UnicodeError:
                    continue

        # L3-4: Merge dirty hunks per file (1 edit record per dirty file, not 4 noisy duplicates)
        by_path: dict[str, list[int]] = {}
        for hunk in snap.dirty_hunks:
            bounds = by_path.setdefault(hunk.path, [hunk.start_line, hunk.end_line])
            bounds[0] = min(bounds[0], hunk.start_line)
            bounds[1] = max(bounds[1], hunk.end_line)
        for h_path, (s_ln, e_ln) in list(by_path.items())[:12]:
            fpath = root / h_path
            content = fpath.read_text(encoding="utf-8", errors="replace") if fpath.is_file() else None
            resolved_s, resolved_e, inferred_sym = (s_ln, e_ln, "")
            if content is not None and s_ln > 0:
                resolved_s, resolved_e, inferred_sym = locate_edit_span(
                    h_path, content, start_line=s_ln, end_line=e_ln
                )
            self.board.record_edit(
                agent_id,
                h_path,
                symbol=inferred_sym,
                summary=f"git_snoop:{git_cmd or 'shell'}",
                start_line=resolved_s,
                end_line=resolved_e,
                content=content,
            )
            if content and h_path.endswith(".py") and snap.head_sha:
                try:
                    before = _run_git(["show", f"{snap.head_sha}:{h_path}"], cwd=root)
                except UnicodeError:
                    continue
                if before.returncode != 0:
                    continue
                previous = extract_file_surface(h_path, before.stdout).symbol_map()
                changed = {
                    symbol.name: symbol.sig_hash for symbol in extract_file_surface(h_path, content).symbols
                    if symbol.kind == "func"
                    and (symbol.name not in previous or symbol.sig_hash != previous[symbol.name].sig_hash)
                }
                if changed:
                    sync_py_contract_claims(self.board, agent_id, h_path, content, snooped_signatures=changed)
            elif content and h_path.endswith(JS_SUFFIXES) and snap.head_sha:
                try:
                    record_js_changes(h_path, content, snap.head_sha)
                except UnicodeError:
                    continue

        if self._snooped_paths is not None:
            self._snooped_paths.extend(self._shell_changes or ())
            if self._shell_head_changed:
                self._snooped_paths.extend(committed_paths or list_head_commit_paths(root))
            self._snooped_paths.extend(snap.dirty_paths)
            if self._shell_changes is None:
                self._snooped_paths.extend(untracked_js_paths(root))
        return {
            "snooped": True,
            "head_sha": snap.head_sha,
            "head_changed": head_changed,
            "dirty_paths": list(snap.dirty_paths),
            "board_footer": self.board.briefing(
                agent_id,
                focus_paths=list(snap.dirty_paths[:4]),
                silence_on_clean=True,
            ),
        }

    def on_preflight_merge(
        self,
        agent_id: str,
        repo_root: Path | str,
        *,
        target_ref: str | None = None,
        peer_worktrees: list[str] | None = None,
        max_peers: int = 4,
    ) -> dict[str, Any]:
        """Run real ~20ms `git merge-tree` against target branch and/or active peer worktrees (MergeGym + W1)."""
        root = Path(repo_root).resolve()
        ctx = resolve_repo_context(root)
        if ctx is None:
            return {"ok": False, "clean": True, "checks": [], "error": "not a git repository"}

        checks: list[dict[str, Any]] = []
        any_conflict = False
        if target_ref:
            res = check_merge_tree(root, ctx.head_sha, target_ref)
            checks.append({"against": target_ref, **asdict(res)})
            if not res.clean:
                any_conflict = True

        # Also check against registered peer worktrees (W1 speculative cross-worktree dry-merge!)
        peer_entries: list[tuple[str, str, str, str]] = []
        if peer_worktrees:
            for wt in peer_worktrees:
                peer_entries.append((wt, "", "", ""))
        else:
            snap = self.board.snapshot()
            for pid, info in snap["agents"].items():
                wt = info.get("worktree", "")
                if pid != agent_id and wt and Path(wt).is_dir() and Path(wt).resolve() != root:
                    peer_entries.append((wt, pid, str(info.get("branch") or ""), str(info.get("head_sha") or "")))
        for wt, pid, p_branch, p_head in peer_entries[:max_peers]:
            res = check_worktree_dry_merge(root, wt)
            entry = {"against_worktree": wt, **asdict(res)}
            if pid:
                entry["peer_agent"] = pid
            if p_branch:
                entry["peer_branch"] = p_branch
            if p_head:
                entry["peer_head_sha"] = p_head
            checks.append(entry)
            if not res.clean:
                any_conflict = True

        return {
            "ok": not any_conflict,
            "clean": not any_conflict,
            "checks": checks,
            "epoch": self.board.deterministic.epoch,
        }

    def check_unmerged_peer_branches(
        self,
        agent_id: str,
        repo_root: Path | str,
    ) -> list[dict[str, Any]]:
        """Check whether any earlier-committed peer branch conflicts with this worktree and is not yet merged."""
        root = Path(repo_root).resolve()
        ctx = resolve_repo_context(root)
        if ctx is None or not ctx.head_sha:
            return []
        peers = self.board.deterministic.list_earlier_committed_branches(agent_id, ctx.branch)
        if not peers:
            return []
        self_ref = _snapshot_worktree_commit(ctx.toplevel) or ctx.head_sha
        dirty_tree = self_ref != ctx.head_sha
        conflicts: list[dict[str, Any]] = []
        for peer in peers:
            peer_branch = peer["branch"]
            peer_sha = peer["head_sha"]
            peer_ref = peer_branch or peer_sha
            if not peer_ref:
                continue
            if is_ancestor(ctx.toplevel, peer_ref, ctx.head_sha):
                continue
            mt = check_merge_tree(ctx.toplevel, self_ref, peer_ref)
            if not mt.clean and not mt.error:
                conflicts.append(
                    {
                        "branch": peer_branch,
                        "agent_id": peer["agent_id"],
                        "head_sha": peer_sha,
                        "commit_seq": peer["commit_seq"],
                        "dirty_worktree": dirty_tree,
                        "conflicting_paths": list(mt.conflicting_paths),
                        "hunk_previews": list(mt.hunk_previews),
                    }
                )
        return conflicts

    def on_publish(
        self,
        agent_id: str,
        updates: dict[str, str | None],
        *,
        base_epoch: int | None = None,
        summary: str = "",
        cwd: Path | str | None = None,
    ) -> dict[str, Any]:
        norm_updates = {self._norm(k, cwd=cwd): v for k, v in updates.items()}
        ok, assessment = self.board.try_publish(
            agent_id,
            norm_updates,
            base_epoch=base_epoch,
            summary=summary,
        )
        return {
            "published": ok,
            "epoch": self.board.deterministic.epoch,
            "conflict": asdict(assessment),
            "board_footer": self.board.briefing(agent_id, focus_paths=sorted(norm_updates.keys())),
        }

    def sync(self, agent_id: str, epoch: int | None = None) -> dict[str, Any]:
        ep = self.board.sync_base_epoch(agent_id, epoch)
        return {"agent_id": agent_id, "base_epoch": ep, "board_footer": self.board.briefing(agent_id)}

    def status(self) -> dict[str, Any]:
        return self.board.snapshot()

    def on_checkpoint(
        self,
        agent_id: str,
        worktree: Path | str = "",
        *,
        branch: str = "",
        commit_sha: str = "",
        paths: list[str] | tuple[str, ...] = (),
        require_clean: bool = True,
    ) -> dict[str, Any]:
        """Enqueue a verified worker commit (local worktree OR remote pushed branch+commit_sha) onto the merge train."""
        int_state = self.board.get_integration_state(limit=1)
        if branch and commit_sha:
            if int_state.get("integration_branch") and branch == int_state["integration_branch"]:
                return {"queued": False, "error": "cannot_enqueue_integration_branch"}
            res = self.board.enqueue_checkpoint(agent_id, branch, commit_sha, paths=paths)
            return {**res, "epoch": self.board.deterministic.epoch}

        if not str(worktree).strip():
            return {"queued": False, "error": "worktree_or_branch_commit_required"}
        wt = Path(worktree).resolve()
        snap = snoop_git_state(wt)
        if snap is None or not snap.head_sha:
            return {"queued": False, "error": "not_a_git_worktree"}
        if int_state.get("integration_branch") and snap.branch == int_state["integration_branch"]:
            return {"queued": False, "error": "cannot_enqueue_integration_branch"}
        if require_clean and snap.dirty_paths:
            return {"queued": False, "error": "dirty_worktree", "dirty_paths": list(snap.dirty_paths[:8])}
        import subprocess
        sha_proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(wt), capture_output=True, text=True, check=False)
        eff_sha = sha_proc.stdout.strip() or snap.head_sha
        eff_paths = list(paths) if paths else list_head_commit_paths(wt)
        res = self.board.enqueue_checkpoint(agent_id, snap.branch, eff_sha, paths=eff_paths)
        return {**res, "epoch": self.board.deterministic.epoch}

    def on_train_status(self, *, limit: int = 20) -> dict[str, Any]:
        """Inspect merge-train queue depth, integration_head, and recent checkpoint outcomes."""
        return self.board.get_integration_state(limit=limit)

    def configure_guardrails(
        self,
        *,
        max_agent_usd: float | None = None,
        max_swarm_usd: float | None = None,
        max_turns_per_agent: int | None = None,
        max_consecutive_failures: int | None = None,
    ) -> dict[str, Any]:
        return self.board.configure_guardrails(
            max_agent_usd=max_agent_usd,
            max_swarm_usd=max_swarm_usd,
            max_turns_per_agent=max_turns_per_agent,
            max_consecutive_failures=max_consecutive_failures,
        )

    def on_report_usage(
        self,
        agent_id: str,
        *,
        cost_usd: float = 0.0,
        turns: int = 1,
    ) -> dict[str, Any]:
        """Record worker LLM spend/turns and return updated circuit-breaker state."""
        return self.board.record_agent_usage(agent_id, cost_usd=cost_usd, turns=turns)

    def on_guardrail_status(self, agent_id: str | None = None) -> dict[str, Any]:
        """Inspect per-agent and swarm LLM spend, turn counts, failure streaks, and pause state."""
        return self.board.get_guardrail_status(agent_id=agent_id)

    def resume_agent(self, agent_id: str) -> dict[str, Any]:
        """Resume a paused worker (or `*` to clear swarm-level pause)."""
        return self.board.resume_agent(agent_id)

    def on_pin_datum(
        self,
        topic: str,
        claim_text: str,
        *,
        paths: list[str] | None = None,
        evidence: str = "",
        operator_id: str = "operator",
    ) -> dict[str, Any]:
        """Pin a non-destructive operator datum (`authority='operator'`) without retracting peer claims."""
        norm_paths = [self._norm(p) for p in (paths or ()) if p]
        return self.board.pin_datum(
            topic,
            claim_text,
            paths=norm_paths,
            evidence=evidence,
            operator_id=operator_id,
        )

    def on_add_operator_rule(
        self,
        kind: str,
        pattern: str,
        *,
        symbol: str = "",
        pinned_sig_hash: str = "",
        pinned_contract_hash: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        """Add an operator `seal_test` or `pin_contract` rule."""
        return self.board.add_operator_rule(
            kind,
            self._norm(pattern) if not any(ch in pattern for ch in "*?[") else pattern.strip().lstrip("./"),
            symbol=symbol,
            pinned_sig_hash=pinned_sig_hash,
            pinned_contract_hash=pinned_contract_hash,
            reason=reason,
        )

    def on_remove_operator_rule(self, rule_id: int) -> dict[str, Any]:
        return {"removed": self.board.remove_operator_rule(rule_id), "rule_id": int(rule_id)}

    def on_list_operator_rules(self, *, kind: str | None = None) -> dict[str, Any]:
        return {"rules": self.board.list_operator_rules(kind=kind)}

    def match_sealed_path(self, path: str, *, cwd: Path | None = None, record_deny: bool = False) -> dict[str, Any] | None:
        return self.board.match_sealed_path(self._norm(path, cwd=cwd), record_deny=record_deny)

    def on_set_sync_hold(self, held: bool, *, reason: str = "") -> dict[str, Any]:
        return self.board.set_sync_hold(held, reason=reason)

    def on_configure_sync_triggers(
        self,
        *,
        hold_on_llm_resolver: bool | None = None,
        hold_on_paths: list[str] | tuple[str, ...] | None = None,
        hold_on_reject_streak: int | None = None,
    ) -> dict[str, Any]:
        return self.board.configure_sync_triggers(
            hold_on_llm_resolver=hold_on_llm_resolver,
            hold_on_paths=hold_on_paths,
            hold_on_reject_streak=hold_on_reject_streak,
        )

    def on_sync_damper_status(self) -> dict[str, Any]:
        return self.board.get_sync_damper_state()

    def on_list_tombstones(self, *, limit: int = 50) -> dict[str, Any]:
        return {"tombstones": self.board.list_tombstones(limit=limit)}

    def on_configure_lanes(self, prefixes: list[str] | tuple[str, ...]) -> dict[str, Any]:
        return {"lane_prefixes": self.board.configure_lanes(prefixes)}

    def briefing(
        self,
        agent_id: str,
        *,
        query: str = "",
        focus_paths: list[str] | None = None,
        focus_symbols: list[str] | None = None,
        kind: str = "",
        query_mode: str = "",
        silence_on_clean: bool = False,
    ) -> dict[str, Any]:
        norm_paths = [self._norm(p) for p in (focus_paths or ()) if p]
        return {
            "agent_id": agent_id,
            "epoch": self.board.deterministic.epoch,
            "briefing": self.board.briefing(
                agent_id,
                query=query,
                focus_paths=norm_paths,
                focus_symbols=focus_symbols,
                kind=kind,
                query_mode=query_mode,
                silence_on_clean=silence_on_clean,
            ),
        }


class CoordinatedInventoryWorkspace:
    """Duck-typed mandatory middleware wrapping `work_trace_workspace.InventoryWorkspace`."""

    def __init__(self, workspace: Any, middleware: CoordinatorMiddleware | None = None) -> None:
        self.workspace = workspace
        self.middleware = middleware or CoordinatorMiddleware(board_id="inventory-workspace")
        self.lanes = len(workspace.files)
        for lane in range(self.lanes):
            self.middleware.join(f"lane-{lane}", role="worker")

    def observe(self, lane: int, previous: Any) -> dict[str, Any]:
        obs = dict(self.workspace.observe(lane, previous))
        obs["swarm_board"] = self.middleware.board.briefing(f"lane-{lane}")
        return obs

    def execute(self, actions: list[dict[str, Any] | None] | tuple[dict[str, Any] | None, ...]) -> list[Any]:
        if len(actions) != self.lanes:
            raise ValueError("need one action per lane")

        local_actions: list[dict[str, Any] | None] = []
        publish_lanes: list[tuple[int, dict[str, Any]]] = []
        for lane, action in enumerate(actions):
            agent_id = f"lane-{lane}"
            if isinstance(action, dict) and action.get("op") == "publish":
                publish_lanes.append((lane, action))
                local_actions.append(None)
            else:
                if isinstance(action, dict) and action.get("op") in ("write", "append", "patch", "delete"):
                    path = str(action.get("path", ""))
                    if path:
                        text = action.get("text") if action.get("op") == "write" else self.workspace.files[lane].get(path)
                        self.middleware.on_edit(agent_id, path, summary=str(action.get("op")), content=text)
                elif isinstance(action, dict) and action.get("op") == "read":
                    path = str(action.get("path", ""))
                    if path:
                        self.middleware.on_read(agent_id, path, content=self.workspace.files[lane].get(path))
                elif isinstance(action, dict) and action.get("op") == "integrate":
                    self.middleware.sync(agent_id)
                local_actions.append(action)

        results = list(self.workspace.execute(local_actions))

        for lane, action in publish_lanes:
            agent_id = f"lane-{lane}"
            paths = list(action.get("paths", []))
            lane_files = self.workspace.files[lane]
            updates = {p: lane_files.get(p) for p in paths}
            preflight = self.middleware.on_publish(agent_id, updates, summary=f"publish {','.join(paths)}")
            if preflight["published"]:
                single_round = [action if i == lane else None for i in range(self.lanes)]
                pub_results = self.workspace.execute(single_round)
                res = pub_results[lane]
                results[lane] = _with_footer(res, preflight["board_footer"])
            else:
                advice = preflight["conflict"]["advice"]
                res_cls = type(results[lane])
                results[lane] = res_cls(
                    {"rebase_required": True, "reason": advice, "swarm_board": preflight["board_footer"]},
                    failed=True,
                )

        published_set = {lane for lane, _ in publish_lanes}
        for lane, action in enumerate(actions):
            if lane in published_set or action is None:
                continue
            focus = [str(action["path"])] if isinstance(action, dict) and "path" in action else None
            footer = self.middleware.board.briefing(f"lane-{lane}", focus_paths=focus)
            results[lane] = _with_footer(results[lane], footer)
        return results


def _with_footer(result: Any, footer: str) -> Any:
    obs = result.observation
    if isinstance(obs, dict):
        new_obs = dict(obs)
        new_obs["swarm_board"] = footer
    else:
        new_obs = f"{obs}\n\n{footer}" if footer else obs
    return type(result)(new_obs, failed=result.failed)
