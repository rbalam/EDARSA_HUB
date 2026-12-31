#!/usr/bin/env python3
"""Canonical Git divergence/writer guard for EDARSAHUB Development."""
from __future__ import annotations
import argparse, json, os, subprocess, time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import os

DEV_BRANCH = "Edarsahub_Desarrollo"
MIRROR_BRANCH = os.getenv("EDARSAHUB_MIRROR_BRANCH", "mirror/emergent-live")
REMOTE = "origin"
LOCK_NAME = "git-writer.lock.d"
DEFAULT_LOCK_TTL_SECONDS = 7200
AUTHORIZED_LOCAL_AHEAD_EMAILS = {
    "worker-publisher@edarsahub.local",
    "worker@edarsahub.local",
}
MAX_AUTHORIZED_LOCAL_AHEAD_COMMITS = 20
PLATFORM_MANAGED_SYSTEM_DEPS = ".emergent/system_deps.txt"
PLATFORM_MANAGED_ONLY_PATHS = frozenset({
    ".emergent/system_deps.txt",
    "app.code-workspace",
})
PLATFORM_AUTO_COMMIT_EMAILS = frozenset({
    "github@emergent.sh",
    "emergent-agent-e1@emergent.sh",
})

def _expected_platform_system_deps_drift(repo: Path) -> bool:
    path = repo / PLATFORM_MANAGED_SYSTEM_DEPS
    if not path.is_file():
        return False
    try:
        if path.read_bytes() != b"":
            return False
    except OSError:
        return False
    canonical = _run(
        repo,
        "show",
        f"HEAD:{PLATFORM_MANAGED_SYSTEM_DEPS}",
        check=False,
    )
    if canonical.returncode != 0 or canonical.stdout.strip() != "git":
        return False
    staged = _run(
        repo,
        "diff",
        "--cached",
        "--quiet",
        "--",
        PLATFORM_MANAGED_SYSTEM_DEPS,
        check=False,
    )
    if staged.returncode != 0:
        return False
    unstaged = _run(
        repo,
        "diff",
        "--quiet",
        "--",
        PLATFORM_MANAGED_SYSTEM_DEPS,
        check=False,
    )
    return unstaged.returncode == 1

def _effective_status_lines(repo: Path) -> list[str]:
    lines = _run(
        repo,
        "status",
        "--porcelain=v1",
        "--untracked-files=all",
    ).stdout.splitlines()
    if _expected_platform_system_deps_drift(repo):
        lines = [
            line
            for line in lines
            if line != " M .emergent/system_deps.txt"
        ]
    return lines

class GitGuardError(RuntimeError):
    def __init__(self, code: str, evidence: dict[str, Any] | None = None):
        super().__init__(code); self.code = code; self.evidence = evidence or {}

def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def _run(repo: Path, *args: str, check: bool = True, env: dict[str, str] | None = None):
    run_env = dict(os.environ if env is None else env)
    if not str(run_env.get("HOME") or "").strip():
        run_env["HOME"] = "/root"
    r = subprocess.run(["git", *args], cwd=str(repo), text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=run_env, check=False)
    if check and r.returncode != 0:
        raise GitGuardError("GIT_COMMAND_FAILED", {"args": list(args), "returncode": r.returncode, "output": (r.stdout or "")[-2000:]})
    return r

def _git_dir(repo: Path) -> Path:
    raw = _run(repo, "rev-parse", "--git-dir").stdout.strip(); p = Path(raw)
    return (repo / p).resolve() if not p.is_absolute() else p.resolve()

def _parse_porcelain_paths(lines: list[str]) -> list[str]:
    paths: list[str] = []
    for raw in lines:
        if len(raw) < 4:
            continue
        body = raw[3:].strip()
        if " -> " in body:
            left, right = body.split(" -> ", 1)
            for part in (left.strip(), right.strip()):
                cleaned = part.strip('"')
                if cleaned:
                    paths.append(cleaned)
        else:
            cleaned = body.strip('"')
            if cleaned:
                paths.append(cleaned)
    return sorted(set(paths))


def _status_counts(repo: Path) -> dict[str, Any]:
    staged = unstaged = untracked = 0
    ignored_platform_drift = _expected_platform_system_deps_drift(repo)
    effective_lines = _effective_status_lines(repo)
    for line in effective_lines:
        if line.startswith("??"):
            untracked += 1
            continue
        if len(line) >= 2:
            if line[0] != " ":
                staged += 1
            if line[1] != " ":
                unstaged += 1
    dirty_paths = _parse_porcelain_paths(effective_lines)
    return {
        "worktree_dirty": bool(staged or unstaged or untracked),
        "staged_count": staged,
        "unstaged_count": unstaged,
        "untracked_count": untracked,
        "dirty_paths": dirty_paths,
        "platform_managed_system_deps_drift_ignored": ignored_platform_drift,
    }

def _normalize_rel_path(path: Any) -> str:
    raw = str(path or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    return raw.rstrip("/")


def _collect_commit_range_paths(
    repo: Path,
    base: str,
    tip: str,
    expected_count: int,
) -> tuple[list[str], bool]:
    if expected_count <= 0:
        return [], True
    if not base or not tip:
        return [], False
    rev = _run(repo, "rev-list", f"{base}..{tip}", check=False)
    if rev.returncode != 0:
        return [], False
    commits = [c.strip() for c in rev.stdout.splitlines() if c.strip()]
    if len(commits) != expected_count:
        return [], False
    paths: set[str] = set()
    for sha in commits:
        dt = _run(
            repo,
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            "-m",
            "--root",
            sha,
            check=False,
        )
        if dt.returncode != 0:
            return [], False
        for line in dt.stdout.splitlines():
            norm = _normalize_rel_path(line)
            if norm:
                paths.add(norm)
    return sorted(paths), True


def inspect_repository(repo: Path, *, fetch: bool = True) -> dict[str, Any]:
    repo = repo.resolve()
    if fetch: _run(repo, "fetch", REMOTE, DEV_BRANCH)
    branch = _run(repo, "branch", "--show-current").stdout.strip(); local = _run(repo, "rev-parse", "HEAD").stdout.strip(); remote = _run(repo, "rev-parse", f"{REMOTE}/{DEV_BRANCH}").stdout.strip()
    mb = _run(repo, "merge-base", local, remote, check=False); merge_base = mb.stdout.strip() if mb.returncode == 0 else ""
    counts = _run(repo, "rev-list", "--left-right", "--count", f"{local}...{remote}").stdout.split(); ahead, behind = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (0,0)
    dirty = _status_counts(repo)
    if dirty["worktree_dirty"]: classification = "DIRTY_WORKTREE"
    elif ahead == 0 and behind == 0: classification = "SYNC"
    elif ahead > 0 and behind == 0: classification = "LOCAL_AHEAD_ONLY"
    elif ahead == 0 and behind > 0: classification = "REMOTE_AHEAD_ONLY"
    else: classification = "DIVERGED"
    local_only = _run(repo, "log", "--format=%H", "--max-count=20", local, "--not", remote, check=False).stdout.splitlines(); remote_only = _run(repo, "log", "--format=%H", "--max-count=20", remote, "--not", local, check=False).stdout.splitlines()
    local_only_paths, local_only_paths_complete = _collect_commit_range_paths(repo, merge_base, local, ahead)
    remote_only_paths, remote_only_paths_complete = _collect_commit_range_paths(repo, merge_base, remote, behind)
    return {
        "current_branch": branch,
        "local_head": local,
        "remote_head": remote,
        "merge_base": merge_base,
        "ahead_count": ahead,
        "behind_count": behind,
        **dirty,
        "classification": classification,
        "local_only_commits": local_only,
        "remote_only_commits": remote_only,
        "local_only_paths": local_only_paths,
        "remote_only_paths": remote_only_paths,
        "local_only_paths_complete": local_only_paths_complete,
        "remote_only_paths_complete": remote_only_paths_complete,
    }


def _evaluate_isolated_history_safety(
    *,
    merge_base: str,
    ahead_count: int,
    behind_count: int,
    dirty_paths: list[str] | tuple[str, ...] | set[str] | None,
    local_only_paths: list[str] | tuple[str, ...] | set[str] | None,
    remote_only_paths: list[str] | tuple[str, ...] | set[str] | None,
    local_only_paths_complete: bool | None,
    remote_only_paths_complete: bool | None,
    requested_paths: list[str] | tuple[str, ...] | set[str] | None,
    matching_target_paths: list[str] | tuple[str, ...] | set[str] | None = None,
) -> dict[str, Any]:
    dirty_set = {_normalize_rel_path(p) for p in (dirty_paths or ()) if _normalize_rel_path(p)}
    local_set = {_normalize_rel_path(p) for p in (local_only_paths or ()) if _normalize_rel_path(p)}
    remote_set = {_normalize_rel_path(p) for p in (remote_only_paths or ()) if _normalize_rel_path(p)}
    req_set = {_normalize_rel_path(p) for p in (requested_paths or ()) if _normalize_rel_path(p)}
    matching_set = (
        {_normalize_rel_path(p) for p in (matching_target_paths or ()) if _normalize_rel_path(p)}
        & dirty_set
        & req_set
    )
    conflicting_dirty_set = dirty_set - matching_set
    if not req_set:
        return {
            "safe": False,
            "reason": "ISOLATED_SCOPE_REQUESTED_PATHS_REQUIRED",
            "scope_conflicts": [],
            "history_conflicts": [],
            "dirty_paths_preserved": sorted(dirty_set),
            "local_only_paths_preserved": sorted(local_set),
            "remote_only_paths_preserved": sorted(remote_set),
        }
    if (ahead_count > 0 or behind_count > 0) and not str(merge_base or "").strip():
        return {
            "safe": False,
            "reason": "ISOLATED_LOCAL_AHEAD_MISSING_MERGE_BASE",
            "scope_conflicts": [],
            "history_conflicts": [],
            "dirty_paths_preserved": sorted(dirty_set),
            "local_only_paths_preserved": sorted(local_set),
            "remote_only_paths_preserved": sorted(remote_set),
        }
    if ahead_count > 0 and local_only_paths_complete is not True:
        return {
            "safe": False,
            "reason": "ISOLATED_LOCAL_AHEAD_INCOMPLETE_PATH_ENUMERATION",
            "scope_conflicts": [],
            "history_conflicts": [],
            "dirty_paths_preserved": sorted(dirty_set),
            "local_only_paths_preserved": sorted(local_set),
            "remote_only_paths_preserved": sorted(remote_set),
        }
    if behind_count > 0 and remote_only_paths_complete is not True:
        return {
            "safe": False,
            "reason": "ISOLATED_REMOTE_AHEAD_INCOMPLETE_PATH_ENUMERATION",
            "scope_conflicts": [],
            "history_conflicts": [],
            "dirty_paths_preserved": sorted(dirty_set),
            "local_only_paths_preserved": sorted(local_set),
            "remote_only_paths_preserved": sorted(remote_set),
        }
    history_conflicts = sorted(local_set & remote_set) if (ahead_count > 0 and behind_count > 0) else []
    if history_conflicts:
        return {
            "safe": False,
            "reason": "ISOLATED_LOCAL_REMOTE_HISTORY_OVERLAP",
            "scope_conflicts": [],
            "history_conflicts": history_conflicts,
            "dirty_paths_preserved": sorted(dirty_set),
            "local_only_paths_preserved": sorted(local_set),
            "remote_only_paths_preserved": sorted(remote_set),
        }
    scope_conflicts = sorted((conflicting_dirty_set | local_set | remote_set) & req_set)
    if scope_conflicts:
        return {
            "safe": False,
            "reason": "GIT_WORKTREE_CONCURRENT_SCOPE_CONFLICT",
            "scope_conflicts": scope_conflicts,
            "history_conflicts": [],
            "dirty_paths_preserved": sorted(dirty_set),
            "matching_target_paths": sorted(matching_set),
            "local_only_paths_preserved": sorted(local_set),
            "remote_only_paths_preserved": sorted(remote_set),
        }
    return {
        "safe": True,
        "reason": "ISOLATED_EXECUTION_DISJOINT_FROM_LOCAL_AHEAD_AND_DIRTY",
        "scope_conflicts": [],
        "history_conflicts": [],
        "dirty_paths_preserved": sorted(dirty_set),
        "matching_target_paths": sorted(matching_set),
        "local_only_paths_preserved": sorted(local_set),
        "remote_only_paths_preserved": sorted(remote_set),
    }


def mutation_policy(
    state: dict[str, Any],
    *,
    allow_local_ahead: bool = False,
    requested_paths: list[str] | tuple[str, ...] | set[str] | None = None,
    isolated_worktree: bool = False,
    matching_target_paths: list[str] | tuple[str, ...] | set[str] | None = None,
) -> dict[str, Any]:
    if state.get("current_branch") != DEV_BRANCH:
        return {"allowed": False, "terminal_status": "GIT_DIVERGENCE_BLOCKED", "reason": "WRONG_CANONICAL_BRANCH"}
    ahead_count = int(state.get("ahead_count") or 0)
    behind_count = int(state.get("behind_count") or 0)
    if state.get("worktree_dirty"):
        if isolated_worktree:
            dirty_set = {_normalize_rel_path(p) for p in (state.get("dirty_paths") or ()) if _normalize_rel_path(p)}
            req_set = {_normalize_rel_path(p) for p in (requested_paths or ()) if _normalize_rel_path(p)}
            matching_set = (
                {_normalize_rel_path(p) for p in (matching_target_paths or ()) if _normalize_rel_path(p)}
                & dirty_set
                & req_set
            )
            conflicting_dirty_set = dirty_set - matching_set
            if ahead_count == 0 and behind_count == 0 and dirty_set and req_set:
                conflicts = sorted(conflicting_dirty_set & req_set)
                if not conflicts:
                    return {
                        "allowed": True,
                        "terminal_status": "ISOLATED_WORKTREE_DISJOINT_DIRTY",
                        "reason": (
                            "ISOLATED_EXECUTION_MATCHING_STAGED_TARGET"
                            if matching_set
                            else "ISOLATED_EXECUTION_DISJOINT_FROM_LOCAL_DIRTY"
                        ),
                        "isolated_worktree": True,
                        "local_checkout_refresh_deferred": True,
                        "dirty_paths_preserved": sorted(dirty_set),
                        "matching_target_paths": sorted(matching_set),
                        "scope_conflicts": [],
                    }
                return {
                    "allowed": False,
                    "terminal_status": "GIT_WORKTREE_NOT_CLEAN",
                    "reason": "GIT_WORKTREE_CONCURRENT_SCOPE_CONFLICT",
                    "isolated_worktree": True,
                    "scope_conflicts": conflicts,
                    "dirty_paths_preserved": sorted(dirty_set),
                    "matching_target_paths": sorted(matching_set),
                }
            if (ahead_count > 0 or behind_count > 0) and req_set:
                check = _evaluate_isolated_history_safety(
                    merge_base=str(state.get("merge_base") or ""),
                    ahead_count=ahead_count,
                    behind_count=behind_count,
                    dirty_paths=state.get("dirty_paths"),
                    local_only_paths=state.get("local_only_paths"),
                    remote_only_paths=state.get("remote_only_paths"),
                    local_only_paths_complete=state.get("local_only_paths_complete"),
                    remote_only_paths_complete=state.get("remote_only_paths_complete"),
                    requested_paths=requested_paths,
                    matching_target_paths=matching_target_paths,
                )
                if check["safe"]:
                    return {
                        "allowed": True,
                        "terminal_status": "ISOLATED_WORKTREE_DISJOINT_LOCAL_AHEAD",
                        "reason": check["reason"],
                        "isolated_worktree": True,
                        "local_checkout_refresh_deferred": True,
                        "dirty_paths_preserved": check["dirty_paths_preserved"],
                        "local_only_paths_preserved": check["local_only_paths_preserved"],
                        "remote_only_paths_preserved": check["remote_only_paths_preserved"],
                        "scope_conflicts": [],
                        "history_conflicts": [],
                    }
                return {
                    "allowed": False,
                    "terminal_status": "GIT_WORKTREE_NOT_CLEAN",
                    "reason": check["reason"],
                    "isolated_worktree": True,
                    "scope_conflicts": check["scope_conflicts"],
                    "history_conflicts": check["history_conflicts"],
                    "dirty_paths_preserved": check["dirty_paths_preserved"],
                    "local_only_paths_preserved": check["local_only_paths_preserved"],
                    "remote_only_paths_preserved": check["remote_only_paths_preserved"],
                }
        return {"allowed": False, "terminal_status": "GIT_WORKTREE_NOT_CLEAN", "reason": "GIT_WORKTREE_NOT_CLEAN"}
    c = state.get("classification")
    if c == "SYNC":
        return {"allowed": True, "terminal_status": "CERTIFIED_GIT_SYNC", "reason": "SYNC"}
    if isolated_worktree and ahead_count > 0 and requested_paths:
        check = _evaluate_isolated_history_safety(
            merge_base=str(state.get("merge_base") or ""),
            ahead_count=ahead_count,
            behind_count=behind_count,
            dirty_paths=state.get("dirty_paths"),
            local_only_paths=state.get("local_only_paths"),
            remote_only_paths=state.get("remote_only_paths"),
            local_only_paths_complete=state.get("local_only_paths_complete"),
            remote_only_paths_complete=state.get("remote_only_paths_complete"),
            requested_paths=requested_paths,
        )
        if check["safe"]:
            return {
                "allowed": True,
                "terminal_status": "ISOLATED_WORKTREE_DISJOINT_LOCAL_AHEAD",
                "reason": check["reason"],
                "isolated_worktree": True,
                "local_checkout_refresh_deferred": True,
                "dirty_paths_preserved": check["dirty_paths_preserved"],
                "local_only_paths_preserved": check["local_only_paths_preserved"],
                "remote_only_paths_preserved": check["remote_only_paths_preserved"],
                "scope_conflicts": [],
                "history_conflicts": [],
            }
        return {
            "allowed": False,
            "terminal_status": "GIT_DIVERGENCE_BLOCKED",
            "reason": check["reason"],
            "isolated_worktree": True,
            "scope_conflicts": check["scope_conflicts"],
            "history_conflicts": check["history_conflicts"],
            "local_only_paths_preserved": check["local_only_paths_preserved"],
            "remote_only_paths_preserved": check["remote_only_paths_preserved"],
        }
    if c == "LOCAL_AHEAD_ONLY":
        if allow_local_ahead:
            return {"allowed": True, "terminal_status": "LOCAL_AHEAD_ONLY", "reason": "EXPLICIT_LOCAL_OWNER_POLICY"}
        return {"allowed": False, "terminal_status": "GIT_DIVERGENCE_BLOCKED", "reason": "LOCAL_AHEAD_OWNERSHIP_UNPROVEN"}
    if c == "REMOTE_AHEAD_ONLY":
        return {"allowed": False, "terminal_status": "GIT_DIVERGENCE_BLOCKED", "reason": "NEEDS_FAST_FORWARD_REFRESH"}
    if c == "DIVERGED":
        return {"allowed": False, "terminal_status": "GIT_DIVERGENCE_BLOCKED", "reason": "GIT_DIVERGENCE_BLOCKED"}
    return {"allowed": False, "terminal_status": "GIT_DIVERGENCE_BLOCKED", "reason": "UNKNOWN_GIT_STATE"}

def requires_writer_lock(mode: str) -> bool:
    return str(mode or "MUTATION") not in {"READ_ONLY","READ_ONLY_SQL","SOFTRESTAURANT_FULL_HISTORY_RESYNC","MPRO_FULL_HISTORY_RESYNC","ISCAM_DETAIL_BACKFILL","ISCAM_PAYMENTS_ONLY_RESYNC","COMERCIAL_RANGE_RESYNC","COMERCIAL_OPEN_DAY_SYNC","SERVER_REGISTRY_METADATA_UPDATE","SQL_MIGRATION_DEVELOPMENT","FRONTEND_BUILD_CERTIFICATION"}

def _pid_alive(pid: int) -> bool:
    if pid <= 0: return False
    try: os.kill(pid,0); return True
    except OSError: return False

def _current_boot_id() -> str | None:
    try:
        val = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
        return val or None
    except OSError:
        return None

def _proc_start_info(pid: int) -> dict[str, Any]:
    if pid <= 0:
        return {}
    try:
        raw_stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        rparen = raw_stat.rfind(")")
        if rparen < 0:
            return {}
        fields = raw_stat[rparen + 2 :].split()
        # Field 22 in /proc/[pid]/stat is index 19 after comm + ')'
        start_ticks = int(fields[19])
        hz = os.sysconf(os.sysconf_names["SC_CLK_TCK"])
        uptime_s = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
        start_epoch = time.time() - uptime_s + (start_ticks / float(hz))
        return {
            "proc_starttime_ticks": start_ticks,
            "proc_start_epoch": start_epoch,
        }
    except Exception:
        return {}

def _read_json(path: Path) -> dict[str, Any]:
    try:
        d=json.loads(path.read_text(encoding="utf-8")); return d if isinstance(d,dict) else {}
    except Exception: return {}

def acquire_writer_lock(repo: Path, *, job_id: str, owner: str, owner_pid: int | None = None, stale_after_seconds: int = DEFAULT_LOCK_TTL_SECONDS) -> dict[str, Any]:
    lock_dir = _git_dir(repo.resolve()) / "universal-worker-queue" / LOCK_NAME
    lock_dir.parent.mkdir(parents=True, exist_ok=True)
    pid = int(owner_pid or os.getpid())
    stale_evidence = None
    current_boot_id = _current_boot_id()

    if lock_dir.exists():
        try:
            snapshot = lock_dir.stat()
        except FileNotFoundError as exc:
            raise GitGuardError("GIT_LOCK_BUSY", {"reason": "LOCK_CHANGED"}) from exc
        previous = _read_json(lock_dir / "owner.json")
        created = float(previous.get("created_epoch") or 0)
        previous_pid = int(previous.get("owner_pid") or 0)
        previous_pid_alive = _pid_alive(previous_pid)
        previous_boot_id = str(previous.get("owner_boot_id") or "").strip() or None
        previous_start_ticks = previous.get("owner_proc_starttime_ticks")
        live_proc = _proc_start_info(previous_pid) if previous_pid_alive else {}
        # mkdir precedes publication of owner.json. Missing metadata is not evidence of expiry.
        age = max(0.0, time.time() - (created if created > 0 else snapshot.st_mtime))

        # A process-owned lock cannot remain valid after its owner PID dies,
        # after a container/kernel reboot (boot_id changed), or when the OS
        # reuses the same PID for a newer process started after lock creation.
        dead_process_owner = previous_pid > 0 and not previous_pid_alive
        boot_id_changed = bool(
            previous_boot_id and current_boot_id and previous_boot_id != current_boot_id
        )
        pid_reused_ticks = (
            previous_pid_alive
            and previous_start_ticks is not None
            and live_proc.get("proc_starttime_ticks") is not None
            and int(live_proc["proc_starttime_ticks"]) != int(previous_start_ticks)
        )
        pid_reused_started_after_lock = (
            previous_pid_alive
            and created > 0
            and live_proc.get("proc_start_epoch") is not None
            and float(live_proc["proc_start_epoch"]) > (created + 1.0)
        )
        ttl_expired_unknown_owner = (
            previous_pid <= 0 and age >= stale_after_seconds
        )
        stale = (
            dead_process_owner
            or boot_id_changed
            or pid_reused_ticks
            or pid_reused_started_after_lock
            or ttl_expired_unknown_owner
        )

        if not stale:
            raise GitGuardError(
                "GIT_LOCK_BUSY",
                {
                    "lock_owner": previous,
                    "lock_dir": str(lock_dir),
                    "age_seconds": age,
                    "owner_pid_alive": previous_pid_alive,
                    "current_boot_id": current_boot_id,
                    "live_proc_start_info": live_proc,
                },
            )

        if dead_process_owner:
            recovery_reason = "OWNER_PID_DEAD"
        elif boot_id_changed:
            recovery_reason = "OWNER_BOOT_ID_CHANGED"
        elif pid_reused_ticks:
            recovery_reason = "OWNER_PID_REUSED_STARTTIME_MISMATCH"
        elif pid_reused_started_after_lock:
            recovery_reason = "OWNER_PID_REUSED_STARTED_AFTER_LOCK"
        else:
            recovery_reason = "TTL_EXPIRED_OWNER_UNKNOWN"
        preserved = lock_dir.with_name(
            "git-writer.lock.stale."
            f"{int(time.time())}."
            f"{previous.get('job_id', 'unknown')}"
        )
        # Serialize stale recovery on the original directory, without creating a second lock.
        import fcntl
        try:
            fd = os.open(lock_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                live = lock_dir.stat()
                if (not os.path.samestat(snapshot, os.fstat(fd))
                        or not os.path.samestat(snapshot, live)
                        or snapshot.st_mtime_ns != live.st_mtime_ns
                        or _read_json(lock_dir / "owner.json") != previous):
                    raise GitGuardError("GIT_LOCK_BUSY", {"reason": "LOCK_CHANGED"})
                os.replace(lock_dir, preserved)
            finally:
                os.close(fd)
        except (BlockingIOError, FileNotFoundError) as exc:
            raise GitGuardError("GIT_LOCK_BUSY", {"reason": "LOCK_CHANGED"}) from exc
        stale_evidence = {
            "previous": previous,
            "preserved_at": str(preserved),
            "age_seconds": age,
            "recovery_reason": recovery_reason,
            "current_boot_id": current_boot_id,
            "live_proc_start_info": live_proc,
        }

    try:
        lock_dir.mkdir()
    except FileExistsError as exc:
        raise GitGuardError(
            "GIT_LOCK_BUSY",
            {"lock_dir": str(lock_dir)},
        ) from exc

    owner_proc = _proc_start_info(pid)
    token = {
        "job_id": job_id,
        "owner": owner,
        "owner_pid": pid,
        "owner_boot_id": current_boot_id,
        "owner_proc_starttime_ticks": owner_proc.get("proc_starttime_ticks"),
        "owner_proc_start_epoch": owner_proc.get("proc_start_epoch"),
        "created_at_utc": utc_now(),
        "created_epoch": time.time(),
        "lock_dir": str(lock_dir),
        "stale_lock_recovered": stale_evidence,
    }
    (lock_dir / "owner.json").write_text(
        json.dumps(token, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return token

def release_writer_lock(repo: Path, token: dict[str, Any]) -> None:
    lock_dir=Path(str(token.get("lock_dir") or "")); current=_read_json(lock_dir/"owner.json") if lock_dir.is_dir() else {}
    if not lock_dir.is_dir(): raise GitGuardError("GIT_LOCK_BUSY", {"reason":"LOCK_DIRECTORY_MISSING"})
    if current.get("job_id") != token.get("job_id") or current.get("owner") != token.get("owner"): raise GitGuardError("GIT_LOCK_BUSY", {"reason":"LOCK_OWNERSHIP_MISMATCH","current":current})
    (lock_dir/"owner.json").unlink()
    try: lock_dir.rmdir()
    except OSError as exc: raise GitGuardError("GIT_LOCK_BUSY", {"reason":"LOCK_DIRECTORY_NOT_EMPTY","lock_dir":str(lock_dir)}) from exc

def prove_authorized_local_ahead(repo: Path, state: dict[str, Any]) -> dict[str, Any]:
    if state.get("current_branch") != DEV_BRANCH:
        raise GitGuardError("LOCAL_AHEAD_OWNERSHIP_UNPROVEN", {"reason": "WRONG_CANONICAL_BRANCH"})
    if state.get("worktree_dirty"):
        raise GitGuardError("GIT_WORKTREE_NOT_CLEAN", state)
    if state.get("classification") != "LOCAL_AHEAD_ONLY":
        raise GitGuardError("LOCAL_AHEAD_OWNERSHIP_UNPROVEN", {"reason": "NOT_LOCAL_AHEAD_ONLY", "classification": state.get("classification")})
    if state.get("merge_base") != state.get("remote_head"):
        raise GitGuardError("LOCAL_AHEAD_OWNERSHIP_UNPROVEN", {"reason": "REMOTE_NOT_ANCESTOR", "state": state})
    ahead = int(state.get("ahead_count") or 0)
    commits = list(state.get("local_only_commits") or [])
    if ahead < 1 or ahead > MAX_AUTHORIZED_LOCAL_AHEAD_COMMITS or len(commits) != ahead:
        raise GitGuardError("LOCAL_AHEAD_OWNERSHIP_UNPROVEN", {"reason": "UNSAFE_AHEAD_COUNT", "ahead_count": ahead, "enumerated_commits": len(commits)})
    evidence = []
    for sha in commits:
        parents = _run(repo, "rev-list", "--parents", "-n", "1", sha).stdout.strip().split()
        if len(parents) != 2:
            raise GitGuardError("LOCAL_AHEAD_OWNERSHIP_UNPROVEN", {"reason": "NON_LINEAR_LOCAL_COMMIT", "commit": sha, "parent_count": max(0, len(parents) - 1)})
        meta = _run(repo, "show", "-s", "--format=%H%x00%ae%x00%ce", sha).stdout.rstrip("\n").split("\x00")
        if len(meta) != 3:
            raise GitGuardError("LOCAL_AHEAD_OWNERSHIP_UNPROVEN", {"reason": "COMMIT_IDENTITY_UNREADABLE", "commit": sha})
        _, author_email, committer_email = meta
        author_email = author_email.strip().lower()
        committer_email = committer_email.strip().lower()
        if author_email not in AUTHORIZED_LOCAL_AHEAD_EMAILS or committer_email not in AUTHORIZED_LOCAL_AHEAD_EMAILS:
            raise GitGuardError("LOCAL_AHEAD_OWNERSHIP_UNPROVEN", {
                "reason": "UNAUTHORIZED_COMMIT_IDENTITY",
                "commit": sha,
                "author_email": author_email,
                "committer_email": committer_email,
            })
        evidence.append({"commit": sha, "author_email": author_email, "committer_email": committer_email})
    return {"classification":"LOCAL_AHEAD_ONLY","ownership":"AUTHORIZED_EDARSAHUB_WRITER","ahead_count":ahead,"remote_head":state["remote_head"],"local_head":state["local_head"],"commits":evidence}

def recover_authorized_local_ahead(repo: Path, state: dict[str, Any], *, job_id: str, owner: str) -> dict[str, Any]:
    lock_dir = _git_dir(repo.resolve()) / "universal-worker-queue" / LOCK_NAME
    current_lock = _read_json(lock_dir / "owner.json")
    if current_lock.get("job_id") != job_id or current_lock.get("owner") != owner:
        raise GitGuardError("GIT_LOCK_BUSY", {"reason": "LOCAL_AHEAD_RECOVERY_REQUIRES_OWNED_WRITER_LOCK", "current": current_lock})
    proof = prove_authorized_local_ahead(repo, state)
    local, remote = proof["local_head"], proof["remote_head"]
    recovery_branch = f"recovery/authorized-local-ahead/{local[:12]}"
    remote_recovery = _run(repo, "ls-remote", REMOTE, f"refs/heads/{recovery_branch}", check=False).stdout.strip().split()
    if remote_recovery:
        if remote_recovery[0] != local:
            raise GitGuardError("LOCAL_AHEAD_OWNERSHIP_UNPROVEN", {"reason": "RECOVERY_BRANCH_COLLISION", "branch": recovery_branch, "remote_sha": remote_recovery[0], "local_sha": local})
    else:
        preserved = authorized_push(repo,args=["push", REMOTE, f"{local}:refs/heads/{recovery_branch}"],job_id=job_id,owner=owner)
        if preserved.returncode != 0:
            raise GitGuardError("GIT_PUSH_FAILED", {"reason": "RECOVERY_REF_PUSH_FAILED", "branch": recovery_branch, "output": (preserved.stdout or "")[-2000:]})
    compare_and_swap(repo, remote)
    published = authorized_push(repo,args=["push", REMOTE, f"{local}:refs/heads/{DEV_BRANCH}"],job_id=job_id,owner=owner)
    if published.returncode != 0:
        raise GitGuardError("GIT_PUSH_FAILED", {"reason": "LOCAL_AHEAD_FAST_FORWARD_PUSH_FAILED", "output": (published.stdout or "")[-2000:]})
    post = post_push_verify(repo, local)
    return {"proof": proof, "recovery_branch": recovery_branch, "post_push": post}


def classify_platform_only_local_ahead(repo: Path, state: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fail-closed classification of local-only platform metadata commits on Edarsahub_Desarrollo.

    Returns eligible=True ONLY when every local-only commit ahead of origin/Edarsahub_Desarrollo
    is linear (1 parent), authored/committed by an Emergent platform identity, and modifies
    EXCLUSIVELY PLATFORM_MANAGED_ONLY_PATHS. Any application/config/test/doc commit fails closed
    so legitimate local work is NEVER dropped or overwritten.
    """
    st = state if isinstance(state, dict) else inspect_repository(repo)
    if st.get("current_branch") != DEV_BRANCH:
        return {"eligible": False, "reason": "WRONG_CANONICAL_BRANCH", "state": st, "commits": []}
    ahead = int(st.get("ahead_count") or 0)
    behind = int(st.get("behind_count") or 0)
    if ahead < 1 or behind != 0 or st.get("merge_base") != st.get("remote_head"):
        return {"eligible": False, "reason": f"NOT_LOCAL_AHEAD_ONLY:{st.get('classification')}", "state": st, "commits": []}
    # Inspect dirty working tree files: only allow platform-managed files to be dirty; any non-platform dirty file fails closed
    raw_status = _run(repo, "status", "--porcelain=v1", "--untracked-files=all", check=False).stdout.splitlines()
    dirty_non_platform = []
    for line in raw_status:
        if len(line) < 4:
            continue
        rel = line[3:].strip().split(" -> ")[-1].strip()
        if rel and rel not in PLATFORM_MANAGED_ONLY_PATHS:
            dirty_non_platform.append(rel)
    if dirty_non_platform:
        return {
            "eligible": False,
            "reason": "DIRTY_WORKTREE_NON_PLATFORM_FILES",
            "dirty_non_platform_paths": sorted(dirty_non_platform),
            "state": st,
            "commits": [],
        }

    commits = list(st.get("local_only_commits") or [])
    if ahead > MAX_AUTHORIZED_LOCAL_AHEAD_COMMITS or len(commits) != ahead:
        return {"eligible": False, "reason": "UNSAFE_AHEAD_COUNT", "state": st, "commits": []}

    inspected: list[dict[str, Any]] = []
    for sha in commits:
        parents = _run(repo, "rev-list", "--parents", "-n", "1", sha).stdout.strip().split()
        if len(parents) != 2:
            return {"eligible": False, "reason": "NON_LINEAR_LOCAL_COMMIT", "commit": sha, "commits": inspected}
        meta = _run(repo, "show", "-s", "--format=%H%x00%ae%x00%ce", sha).stdout.rstrip("\n").split("\x00")
        if len(meta) != 3:
            return {"eligible": False, "reason": "COMMIT_IDENTITY_UNREADABLE", "commit": sha, "commits": inspected}
        _, author_email, committer_email = meta
        ae = author_email.strip().lower()
        ce = committer_email.strip().lower()
        changed = [
            p.strip()
            for p in _run(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).stdout.splitlines()
            if p.strip()
        ]
        non_platform = sorted(p for p in changed if p not in PLATFORM_MANAGED_ONLY_PATHS)
        inspected.append({
            "commit": sha,
            "author_email": ae,
            "committer_email": ce,
            "changed_paths": changed,
            "non_platform_paths": non_platform,
        })
        if ae not in PLATFORM_AUTO_COMMIT_EMAILS or ce not in PLATFORM_AUTO_COMMIT_EMAILS:
            return {
                "eligible": False,
                "reason": "LOCAL_AHEAD_CONTAINS_NON_PLATFORM_AUTHOR",
                "commit": sha,
                "commits": inspected,
            }
        if not changed or non_platform:
            return {
                "eligible": False,
                "reason": "LOCAL_AHEAD_CONTAINS_NON_PLATFORM_CHANGES",
                "commit": sha,
                "non_platform_paths": non_platform,
                "commits": inspected,
            }

    return {
        "eligible": True,
        "reason": "PLATFORM_ONLY_LOCAL_AHEAD_VERIFIED",
        "local_head": st["local_head"],
        "remote_head": st["remote_head"],
        "ahead_count": ahead,
        "commits": inspected,
    }


def recover_platform_only_local_ahead(
    repo: Path,
    *,
    owner: str = "worker-runtime-recovery",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Non-destructively align Edarsahub_Desarrollo to origin after preserving platform-only local commits.

    Never executes git reset --hard, git push --force, or git clean.
    Preserves the local commit SHA on recovery/preserved-platform-<sha[:12]> and uses
    git reset --mixed <remote_head> so working-tree files remain intact.
    """
    env_name = str(os.environ.get("EDARSA_ENV") or os.environ.get("APP_ENV") or os.environ.get("ENVIRONMENT") or "").upper()
    if "PROD" in env_name:
        raise GitGuardError("PRODUCTION_ENV_FORBIDDEN", {"owner": owner})

    state = inspect_repository(repo)
    classification = classify_platform_only_local_ahead(repo, state)
    if not classification.get("eligible"):
        raise GitGuardError(
            str(classification.get("reason") or "LOCAL_AHEAD_NOT_PLATFORM_ONLY"),
            classification,
        )

    local_head = str(classification["local_head"])
    remote_head = str(classification["remote_head"])
    preserved_branch = f"recovery/preserved-platform-{local_head[:12]}"

    if dry_run:
        return {
            "recovered": False,
            "dry_run": True,
            "status": "ELIGIBLE_PLATFORM_ONLY_LOCAL_AHEAD",
            "local_head_before": local_head,
            "remote_head": remote_head,
            "preserved_branch": preserved_branch,
            "commits": classification["commits"],
            "production_touched": False,
        }

    existing_ref = _run(repo, "rev-parse", "--verify", f"refs/heads/{preserved_branch}", check=False)
    if existing_ref.returncode == 0:
        existing_sha = existing_ref.stdout.strip().lower()
        if existing_sha != local_head.lower():
            raise GitGuardError(
                "PRESERVATION_BRANCH_COLLISION",
                {"branch": preserved_branch, "existing_sha": existing_sha, "local_head": local_head},
            )
    else:
        _run(repo, "branch", preserved_branch, local_head)

    # Strictly non-destructive mixed reset: keeps working-tree files untouched, zero reset --hard!
    _run(repo, "reset", "--mixed", remote_head)
    after_head = _run(repo, "rev-parse", "HEAD").stdout.strip().lower()
    if after_head != remote_head.lower():
        raise GitGuardError(
            "PLATFORM_LOCAL_AHEAD_ALIGN_FAILED",
            {"expected": remote_head, "actual": after_head},
        )
    return {
        "recovered": True,
        "dry_run": False,
        "status": "RECOVERED_PLATFORM_LOCAL_AHEAD",
        "owner": owner,
        "local_head_before": local_head,
        "local_head_after": after_head,
        "remote_head": remote_head,
        "preserved_branch": preserved_branch,
        "commits_preserved": classification["commits"],
        "reset_mode": "mixed_non_destructive",
        "production_touched": False,
    }

def compare_and_swap(repo: Path, remote_at_start: str) -> str:
    _run(repo,"fetch",REMOTE,DEV_BRANCH); now=_run(repo,"rev-parse",f"{REMOTE}/{DEV_BRANCH}").stdout.strip()
    if now != remote_at_start: raise GitGuardError("REMOTE_MOVED_RETRY_REQUIRED", {"remote_at_start":remote_at_start,"remote_now":now})
    return now

def validate_commit_scope(repo: Path, base_sha: str, candidate_sha: str, allowed_paths: set[str]) -> list[str]:
    dirty=_run(repo,"status","--porcelain=v1","--untracked-files=all").stdout.strip()
    if dirty: raise GitGuardError("GIT_SCOPE_VIOLATION", {"reason":"POST_COMMIT_WORKTREE_NOT_CLEAN","status":dirty.splitlines()[:50]})
    actual={x.strip() for x in _run(repo,"diff","--name-only",base_sha,candidate_sha,"--").stdout.splitlines() if x.strip()}
    if actual != set(allowed_paths): raise GitGuardError("GIT_SCOPE_VIOLATION", {"allowed":sorted(allowed_paths),"actual":sorted(actual)})
    head=_run(repo,"rev-parse","HEAD").stdout.strip()
    if head != candidate_sha: raise GitGuardError("GIT_SCOPE_VIOLATION", {"reason":"JOB_HEAD_MISMATCH","head":head,"candidate":candidate_sha})
    return sorted(actual)

def scoped_push_env(job_id: str, owner: str, base: dict[str,str] | None=None) -> dict[str,str]:
    env=dict(base or os.environ); env["EDARSA_ALLOW_PUSH"]="1"; env["EDARSA_PUSH_JOB_ID"]=job_id; env["EDARSA_PUSH_OWNER"]=owner; return env

def authorized_push(repo: Path, *, args: list[str], job_id: str, owner: str, env_base: dict[str,str] | None=None):
    return _run(repo,*args,check=False,env=scoped_push_env(job_id,owner,env_base))

def post_push_verify(repo: Path, expected_sha: str) -> dict[str,Any]:
    _run(repo,"fetch",REMOTE,DEV_BRANCH); local=_run(repo,"rev-parse","HEAD").stdout.strip(); remote=_run(repo,"rev-parse",f"{REMOTE}/{DEV_BRANCH}").stdout.strip(); counts=_run(repo,"rev-list","--left-right","--count",f"{local}...{remote}").stdout.split(); ahead,behind=(int(counts[0]),int(counts[1])) if len(counts)==2 else (-1,-1); evidence={"local_after":local,"remote_after_push":remote,"ahead_after":ahead,"behind_after":behind,"topology":f"{ahead}/{behind}"}
    if local != expected_sha or remote != expected_sha or ahead != 0 or behind != 0: raise GitGuardError("GIT_PUSH_FAILED", evidence)
    evidence["terminal_status"]="CERTIFIED_GIT_SYNC"; return evidence

INDEX_LOCK_MIN_AGE_SECONDS = 30

def _index_lock_owner_pids(lock_path: Path) -> list[int]:
    owners: list[int] = []
    try:
        target = lock_path.resolve()
    except OSError:
        return owners
    proc = Path("/proc")
    if not proc.is_dir():
        return owners
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        fd_dir = entry / "fd"
        if not fd_dir.is_dir():
            continue
        try:
            fds = list(fd_dir.iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                if fd.resolve() == target:
                    owners.append(int(entry.name))
                    break
            except (OSError, RuntimeError, ValueError):
                continue
    return sorted(set(owners))

def recover_orphan_index_lock(repo: Path) -> dict[str, Any]:
    git_dir = _git_dir(repo.resolve())
    lock_path = git_dir / "index.lock"
    if not lock_path.exists():
        return {"state": "ABSENT"}
    try:
        stat = lock_path.stat()
    except OSError as exc:
        raise GitGuardError(
            "GIT_INDEX_LOCK_BUSY",
            {"reason": "INDEX_LOCK_STAT_FAILED", "path": str(lock_path)},
        ) from exc
    age_seconds = max(0.0, time.time() - stat.st_mtime)
    owners = _index_lock_owner_pids(lock_path)
    if owners or age_seconds < INDEX_LOCK_MIN_AGE_SECONDS:
        raise GitGuardError(
            "GIT_INDEX_LOCK_BUSY",
            {
                "reason": "INDEX_LOCK_ACTIVE_OR_FRESH",
                "path": str(lock_path),
                "owner_pids": owners,
                "age_seconds": age_seconds,
            },
        )
    dirty = _status_counts(repo)
    if dirty["worktree_dirty"]:
        raise GitGuardError(
            "GIT_WORKTREE_NOT_CLEAN",
            {"reason": "INDEX_LOCK_RECOVERY_REQUIRES_CLEAN_WORKTREE", **dirty},
        )
    recovery_dir = git_dir / "edarsahub-recovery"
    recovery_dir.mkdir(parents=True, exist_ok=True)
    preserved = recovery_dir / (
        "index.lock.stale."
        f"{int(time.time())}."
        f"{os.getpid()}"
    )
    os.replace(lock_path, preserved)
    return {
        "state": "ORPHAN_INDEX_LOCK_QUARANTINED",
        "path": str(lock_path),
        "preserved_at": str(preserved),
        "age_seconds": age_seconds,
        "owner_pids": owners,
    }

def fast_forward_refresh_with_held_lock(repo: Path, *, expected_remote: str, token: dict[str, Any]) -> dict[str, Any]:
    """Safely fast-forward Edarsahub_Desarrollo using an already-held writer lock (fail-closed)."""
    lock_dir = Path(str((token or {}).get("lock_dir") or ""))
    current = _read_json(lock_dir / "owner.json") if lock_dir.is_dir() else {}
    if (
        not lock_dir.is_dir()
        or current.get("job_id") != (token or {}).get("job_id")
        or current.get("owner") != (token or {}).get("owner")
    ):
        raise GitGuardError(
            "GIT_LOCK_BUSY",
            {"reason": "FAST_FORWARD_REQUIRES_OWNED_WRITER_LOCK", "current": current},
        )
    index_lock_recovery = recover_orphan_index_lock(repo)
    state = inspect_repository(repo, fetch=True)
    state["index_lock_recovery"] = index_lock_recovery
    if state["remote_head"] != expected_remote:
        raise GitGuardError("REMOTE_MOVED_RETRY_REQUIRED", {"expected_remote": expected_remote, "actual_remote": state["remote_head"]})
    if state["worktree_dirty"]:
        raise GitGuardError("GIT_WORKTREE_NOT_CLEAN", state)
    if state["classification"] == "SYNC":
        return state
    if state["classification"] != "REMOTE_AHEAD_ONLY" or state["merge_base"] != state["local_head"]:
        raise GitGuardError("GIT_DIVERGENCE_BLOCKED", state)
    local = state["local_head"]
    remote = state["remote_head"]
    rt = _run(repo, "read-tree", "-u", "-m", local, remote, check=False)
    if rt.returncode != 0:
        raise GitGuardError("GIT_DIVERGENCE_BLOCKED", {
            "reason": "FAST_FORWARD_WORKTREE_APPLY_FAILED",
            "output": (rt.stdout or "")[-2000:],
            "index_lock_recovery": index_lock_recovery,
        })
    ur = _run(repo, "update-ref", f"refs/heads/{DEV_BRANCH}", remote, local, check=False)
    if ur.returncode != 0:
        _run(repo, "read-tree", "-u", "-m", remote, local, check=False)
        raise GitGuardError("GIT_DIVERGENCE_BLOCKED", {
            "reason": "FAST_FORWARD_REF_CAS_FAILED",
            "output": (ur.stdout or "")[-2000:],
            "index_lock_recovery": index_lock_recovery,
        })
    final = inspect_repository(repo, fetch=False)
    final["index_lock_recovery"] = index_lock_recovery
    if final["classification"] != "SYNC" or final["worktree_dirty"]:
        raise GitGuardError("GIT_DIVERGENCE_BLOCKED", {
            "reason": "FAST_FORWARD_POSTCHECK_FAILED",
            "state": final,
        })
    return final

def fast_forward_refresh(repo: Path, *, expected_remote: str, job_id: str, owner: str, owner_pid: int | None=None) -> dict[str,Any]:
    token=acquire_writer_lock(repo,job_id=job_id,owner=owner,owner_pid=owner_pid)
    try:
        return fast_forward_refresh_with_held_lock(repo, expected_remote=expected_remote, token=token)
    finally:
        release_writer_lock(repo,token)




def reconcile_divergent_dev_mirror(
    repo: Path,
    *,
    development: str,
    mirror: str,
    merge_base: str,
    job_id: str,
    owner: str,
    remote: str = REMOTE,
    owner_pid: int | None = None,
) -> dict[str, Any]:
    token = acquire_writer_lock(
        repo,
        job_id=job_id,
        owner=owner,
        owner_pid=owner_pid,
    )
    try:
        index_lock_recovery = recover_orphan_index_lock(repo)
        dirty = _status_counts(repo)
        if dirty["worktree_dirty"]:
            raise GitGuardError("GIT_WORKTREE_NOT_CLEAN", dirty)

        _run(repo, "fetch", remote, DEV_BRANCH)
        _run(repo, "fetch", remote, MIRROR_BRANCH)
        development_now = _run(
            repo, "rev-parse", f"{remote}/{DEV_BRANCH}"
        ).stdout.strip()
        mirror_now = _run(
            repo, "rev-parse", f"{remote}/{MIRROR_BRANCH}"
        ).stdout.strip()
        if development_now != development or mirror_now != mirror:
            raise GitGuardError(
                "REMOTE_MOVED_RETRY_REQUIRED",
                {
                    "development_expected": development,
                    "development_now": development_now,
                    "mirror_expected": mirror,
                    "mirror_now": mirror_now,
                },
            )

        merge_tree = _run(
            repo,
            "merge-tree",
            "--write-tree",
            development,
            mirror,
            check=False,
        )
        if merge_tree.returncode != 0:
            return {
                "status": "BLOCKED_DIVERGENCE_CONFLICT",
                "converged": False,
                "safe": False,
                "auto_fix_applied": False,
                "development": development,
                "mirror_before": mirror,
                "mirror_after": mirror,
                "merge_base": merge_base,
                "merge_tree_output": (merge_tree.stdout or "")[-4000:],
                "index_lock_recovery": index_lock_recovery,
            }

        tree = (merge_tree.stdout or "").splitlines()[0].strip()
        commit_env = dict(os.environ)
        commit_env.update({
            "GIT_AUTHOR_NAME": "EDARSAHUB Worker Publisher",
            "GIT_AUTHOR_EMAIL": "worker-publisher@edarsahub.local",
            "GIT_COMMITTER_NAME": "EDARSAHUB Worker Publisher",
            "GIT_COMMITTER_EMAIL": "worker-publisher@edarsahub.local",
        })
        commit = _run(
            repo,
            "commit-tree",
            tree,
            "-p",
            development,
            "-p",
            mirror,
            "-m",
            "chore(worker): canonical DEV/MIRROR convergence",
            env=commit_env,
        ).stdout.strip()

        # CAS immediately before the atomic non-forced publication.
        _run(repo, "fetch", remote, DEV_BRANCH)
        _run(repo, "fetch", remote, MIRROR_BRANCH)
        if (
            _run(repo, "rev-parse", f"{remote}/{DEV_BRANCH}").stdout.strip()
            != development
            or _run(repo, "rev-parse", f"{remote}/{MIRROR_BRANCH}").stdout.strip()
            != mirror
        ):
            raise GitGuardError(
                "REMOTE_MOVED_RETRY_REQUIRED",
                {"reason": "REF_MOVED_BEFORE_CONVERGENCE_PUSH"},
            )

        push = authorized_push(
            repo,
            args=[
                "push",
                "--atomic",
                remote,
                f"{commit}:refs/heads/{DEV_BRANCH}",
                f"{commit}:refs/heads/{MIRROR_BRANCH}",
            ],
            job_id=job_id,
            owner=owner,
        )
        if push.returncode != 0:
            raise GitGuardError(
                "GIT_PUSH_FAILED",
                {"output": (push.stdout or "")[-4000:]},
            )

        # Local Development is a parent of the convergence commit, so this is
        # a strict local fast-forward with no history rewrite.
        local_before = _run(repo, "rev-parse", "HEAD").stdout.strip()
        if local_before == development:
            ff = _run(
                repo,
                "merge",
                "--ff-only",
                commit,
                check=False,
            )
            if ff.returncode != 0:
                raise GitGuardError(
                    "GIT_DIVERGENCE_BLOCKED",
                    {
                        "reason": "LOCAL_CONVERGENCE_FAST_FORWARD_FAILED",
                        "output": (ff.stdout or "")[-2000:],
                    },
                )

        _run(repo, "fetch", remote, DEV_BRANCH)
        _run(repo, "fetch", remote, MIRROR_BRANCH)
        final_local = _run(repo, "rev-parse", "HEAD").stdout.strip()
        final_development = _run(
            repo, "rev-parse", f"{remote}/{DEV_BRANCH}"
        ).stdout.strip()
        final_mirror = _run(
            repo, "rev-parse", f"{remote}/{MIRROR_BRANCH}"
        ).stdout.strip()
        final_dirty = _status_counts(repo)
        parents = _run(
            repo, "show", "-s", "--format=%P", commit
        ).stdout.strip().split()

        if (
            final_dirty["worktree_dirty"]
            or final_local != commit
            or final_development != commit
            or final_mirror != commit
            or parents != [development, mirror]
        ):
            raise GitGuardError(
                "GIT_DIVERGENCE_BLOCKED",
                {
                    "reason": "DIVERGENCE_CONVERGENCE_POSTCHECK_FAILED",
                    "local": final_local,
                    "development": final_development,
                    "mirror": final_mirror,
                    "parents": parents,
                    "dirty": final_dirty,
                },
            )

        return {
            "status": "MERGED_CONVERGED_PASS",
            "converged": True,
            "safe": True,
            "auto_fix_applied": True,
            "local": final_local,
            "development": final_development,
            "mirror_before": mirror,
            "mirror_after": final_mirror,
            "merge_base": merge_base,
            "convergence_commit": commit,
            "parents": parents,
            "history_preserved": True,
            "worktree_dirty": False,
            "force_push": False,
            "reset_used": False,
            "rebase_used": False,
            "index_lock_recovery": index_lock_recovery,
        }
    finally:
        release_writer_lock(repo, token)


def classify_submit_convergence(
    *,
    local: str,
    development: str,
    mirror: str,
    local_merge_base: str,
    mirror_merge_base: str,
    worktree_dirty: bool,
    dirty_paths: list[str] | tuple[str, ...] | set[str] | None = None,
    requested_paths: list[str] | tuple[str, ...] | set[str] | None = None,
    ahead_count: int = 0,
    behind_count: int = 0,
    local_only_paths: list[str] | tuple[str, ...] | set[str] | None = None,
    remote_only_paths: list[str] | tuple[str, ...] | set[str] | None = None,
    local_only_paths_complete: bool | None = None,
    remote_only_paths_complete: bool | None = None,
) -> dict[str, Any]:
    evidence = {
        "local": local,
        "development": development,
        "mirror": mirror,
        "local_merge_base": local_merge_base,
        "mirror_merge_base": mirror_merge_base,
        "worktree_dirty": worktree_dirty,
        "local_fast_forward_safe": False,
        "mirror_fast_forward_safe": False,
    }

    has_history_isolation = bool(
        requested_paths
        and (
            int(ahead_count or 0) > 0
            or (worktree_dirty and int(behind_count or 0) > 0)
            or (local != development and local_only_paths_complete is not None)
        )
    )
    if has_history_isolation:
        eff_ahead = int(ahead_count or 0)
        eff_behind = int(behind_count or 0)
        if local != development and eff_ahead == 0 and eff_behind == 0:
            eff_ahead = 1
            eff_behind = 0 if local_merge_base == development else 1
        check = _evaluate_isolated_history_safety(
            merge_base=local_merge_base,
            ahead_count=eff_ahead,
            behind_count=eff_behind,
            dirty_paths=dirty_paths,
            local_only_paths=local_only_paths,
            remote_only_paths=remote_only_paths,
            local_only_paths_complete=local_only_paths_complete,
            remote_only_paths_complete=remote_only_paths_complete,
            requested_paths=requested_paths,
        )
        if check["safe"]:
            if mirror == development:
                return {
                    **evidence,
                    "status": "CONVERGED_ISOLATED_LOCAL_DIRTY_DISJOINT",
                    "converged": True,
                    "safe": True,
                    "local_checkout_refresh_deferred": True,
                    "dirty_paths_preserved": check["dirty_paths_preserved"],
                    "local_only_paths_preserved": check["local_only_paths_preserved"],
                    "remote_only_paths_preserved": check["remote_only_paths_preserved"],
                    "scope_conflicts": [],
                    "history_conflicts": [],
                }
            if mirror_merge_base == mirror:
                return {
                    **evidence,
                    "mirror_fast_forward_safe": True,
                    "status": "SAFE_MIRROR_FF_ISOLATED_LOCAL_DIRTY_DISJOINT",
                    "converged": False,
                    "safe": True,
                    "local_checkout_refresh_deferred": True,
                    "dirty_paths_preserved": check["dirty_paths_preserved"],
                    "local_only_paths_preserved": check["local_only_paths_preserved"],
                    "remote_only_paths_preserved": check["remote_only_paths_preserved"],
                    "scope_conflicts": [],
                    "history_conflicts": [],
                }
        return {
            **evidence,
            "status": "BLOCKED_LOCAL_DIRTY" if worktree_dirty else "BLOCKED_DIVERGENCE",
            "converged": False,
            "safe": False,
            "reason": check["reason"],
            "scope_conflicts": check["scope_conflicts"],
            "history_conflicts": check["history_conflicts"],
            "dirty_paths_preserved": check["dirty_paths_preserved"],
            "local_only_paths_preserved": check["local_only_paths_preserved"],
            "remote_only_paths_preserved": check["remote_only_paths_preserved"],
        }

    if worktree_dirty:
        dirty_set = {_normalize_rel_path(p) for p in (dirty_paths or ()) if _normalize_rel_path(p)}
        req_set = {_normalize_rel_path(p) for p in (requested_paths or ()) if _normalize_rel_path(p)}
        if dirty_set and req_set and dirty_set.isdisjoint(req_set):
            if mirror == development:
                return {
                    **evidence,
                    "status": "CONVERGED_ISOLATED_LOCAL_DIRTY_DISJOINT",
                    "converged": True,
                    "safe": True,
                    "local_checkout_refresh_deferred": True,
                    "dirty_paths_preserved": sorted(dirty_set),
                    "scope_conflicts": [],
                }
            if mirror_merge_base == mirror:
                return {
                    **evidence,
                    "mirror_fast_forward_safe": True,
                    "status": "SAFE_MIRROR_FF_ISOLATED_LOCAL_DIRTY_DISJOINT",
                    "converged": False,
                    "safe": True,
                    "local_checkout_refresh_deferred": True,
                    "dirty_paths_preserved": sorted(dirty_set),
                    "scope_conflicts": [],
                }
        conflicts = sorted(dirty_set & req_set) if (dirty_set and req_set) else []
        return {
            **evidence,
            "status": "BLOCKED_LOCAL_DIRTY",
            "converged": False,
            "safe": False,
            "scope_conflicts": conflicts,
        }

    # Never move local when MIRROR is already ahead/diverged.
    if mirror != development:
        if mirror_merge_base == mirror:
            evidence["mirror_fast_forward_safe"] = True
        elif mirror_merge_base == development:
            return {
                **evidence,
                "status": "BLOCKED_MIRROR_AHEAD",
                "converged": False,
                "safe": False,
            }
        else:
            return {
                **evidence,
                "status": "BLOCKED_DIVERGENCE",
                "converged": False,
                "safe": False,
            }

    if local != development:
        if local_merge_base == local:
            evidence["local_fast_forward_safe"] = True
        elif local_merge_base == development:
            return {
                **evidence,
                "status": "BLOCKED_LOCAL_NOT_DEVELOPMENT",
                "converged": False,
                "safe": False,
            }
        else:
            return {
                **evidence,
                "status": "BLOCKED_DIVERGENCE",
                "converged": False,
                "safe": False,
            }

    if (
        local == development
        and mirror == development
    ):
        return {
            **evidence,
            "status": "CONVERGED_PASS",
            "converged": True,
            "safe": True,
        }

    return {
        **evidence,
        "status": "SAFE_FAST_FORWARD",
        "converged": False,
        "safe": True,
    }


def ensure_submit_convergence(
    repo: Path,
    *,
    job_id: str,
    owner: str,
    remote: str = REMOTE,
    owner_pid: int | None = None,
    requested_paths: list[str] | tuple[str, ...] | set[str] | None = None,
) -> dict[str, Any]:
    if remote != REMOTE:
        return {
            "status": "BLOCKED_REMOTE_UNSUPPORTED",
            "converged": False,
            "safe": False,
            "auto_fix_applied": False,
            "reason": "CANONICAL_REMOTE_REQUIRED",
        }

    auto_fix_applied = False
    local_fix = None
    mirror_before = None
    mirror_after = None
    index_lock_recovery = None

    try:
        state = inspect_repository(repo, fetch=True)

        if state.get("current_branch") != DEV_BRANCH:
            return {
                **state,
                "status": "BLOCKED_LOCAL_NOT_DEVELOPMENT",
                "converged": False,
                "safe": False,
                "auto_fix_applied": False,
            }

        _run(repo, "fetch", remote, MIRROR_BRANCH)

        local = state["local_head"]
        development = state["remote_head"]
        mirror_before = _run(
            repo,
            "rev-parse",
            f"{remote}/{MIRROR_BRANCH}",
        ).stdout.strip()

        local_merge_base = _run(
            repo,
            "merge-base",
            local,
            development,
            check=False,
        ).stdout.strip()

        mirror_merge_base = _run(
            repo,
            "merge-base",
            mirror_before,
            development,
            check=False,
        ).stdout.strip()

        decision = classify_submit_convergence(
            local=local,
            development=development,
            mirror=mirror_before,
            local_merge_base=local_merge_base,
            mirror_merge_base=mirror_merge_base,
            worktree_dirty=bool(state.get("worktree_dirty")),
            dirty_paths=state.get("dirty_paths"),
            requested_paths=requested_paths,
            ahead_count=int(state.get("ahead_count") or 0),
            behind_count=int(state.get("behind_count") or 0),
            local_only_paths=state.get("local_only_paths"),
            remote_only_paths=state.get("remote_only_paths"),
            local_only_paths_complete=state.get("local_only_paths_complete"),
            remote_only_paths_complete=state.get("remote_only_paths_complete"),
        )
        if decision["status"] == "CONVERGED_ISOLATED_LOCAL_DIRTY_DISJOINT":
            return {
                **decision,
                "mirror_before": mirror_before,
                "mirror_after": mirror_before,
                "auto_fix_applied": False,
            }

        if decision["status"] == "SAFE_MIRROR_FF_ISOLATED_LOCAL_DIRTY_DISJOINT":
            token = acquire_writer_lock(
                repo,
                job_id=job_id,
                owner=owner,
                owner_pid=owner_pid,
            )
            try:
                push = authorized_push(
                    repo,
                    args=[
                        "push",
                        remote,
                        f"{development}:refs/heads/{MIRROR_BRANCH}",
                    ],
                    job_id=job_id,
                    owner=owner,
                )
                if push.returncode != 0:
                    return {
                        "status": "BLOCKED_PUSH_REJECTED",
                        "converged": False,
                        "safe": False,
                        "auto_fix_applied": False,
                        "local": local,
                        "development": development,
                        "mirror_before": mirror_before,
                        "mirror_after": mirror_before,
                        "push_output": (push.stdout or "")[-2000:],
                    }
                _run(repo, "fetch", remote, MIRROR_BRANCH)
                mirror_after = _run(
                    repo,
                    "rev-parse",
                    f"{remote}/{MIRROR_BRANCH}",
                ).stdout.strip()
                if mirror_after != development:
                    return {
                        "status": "BLOCKED_PUSH_REJECTED",
                        "converged": False,
                        "safe": False,
                        "auto_fix_applied": False,
                        "local": local,
                        "development": development,
                        "mirror_before": mirror_before,
                        "mirror_after": mirror_after,
                    }
                return {
                    **decision,
                    "status": "CONVERGED_ISOLATED_LOCAL_DIRTY_DISJOINT",
                    "converged": True,
                    "safe": True,
                    "mirror": mirror_after,
                    "mirror_before": mirror_before,
                    "mirror_after": mirror_after,
                    "auto_fix_applied": True,
                }
            finally:
                release_writer_lock(repo, token)

        if (
            decision["status"] == "BLOCKED_DIVERGENCE"
            and local == development
            and mirror_before != development
            and mirror_merge_base not in {mirror_before, development}
        ):
            return reconcile_divergent_dev_mirror(
                repo,
                development=development,
                mirror=mirror_before,
                merge_base=mirror_merge_base,
                job_id=job_id,
                owner=owner,
                remote=remote,
                owner_pid=owner_pid,
            )

        if decision["status"].startswith("BLOCKED"):
            return {
                **decision,
                "mirror_before": mirror_before,
                "mirror_after": mirror_before,
                "auto_fix_applied": False,
            }

        if decision["local_fast_forward_safe"]:
            try:
                local_fix = fast_forward_refresh(
                    repo,
                    expected_remote=development,
                    job_id=job_id,
                    owner=owner,
                    owner_pid=owner_pid,
                )
            except GitGuardError as exc:
                mapping = {
                    "GIT_INDEX_LOCK_BUSY":
                        "BLOCKED_INDEX_LOCK_ACTIVE_OR_RECENT",
                    "GIT_WORKTREE_NOT_CLEAN":
                        "BLOCKED_LOCAL_DIRTY",
                    "GIT_DIVERGENCE_BLOCKED":
                        "BLOCKED_DIVERGENCE",
                    "REMOTE_MOVED_RETRY_REQUIRED":
                        "BLOCKED_CONVERGENCE_MOVED",
                }
                return {
                    "status": mapping.get(exc.code, "BLOCKED_DIVERGENCE"),
                    "converged": False,
                    "safe": False,
                    "auto_fix_applied": False,
                    "reason": exc.code,
                    "evidence": exc.evidence,
                    "mirror_before": mirror_before,
                    "mirror_after": mirror_before,
                }

            auto_fix_applied = True

        # Re-read all refs after LOCAL convergence.
        _run(repo, "fetch", remote, DEV_BRANCH)
        _run(repo, "fetch", remote, MIRROR_BRANCH)

        state_after_local = inspect_repository(
            repo,
            fetch=False,
        )

        development = _run(
            repo,
            "rev-parse",
            f"{remote}/{DEV_BRANCH}",
        ).stdout.strip()

        local = state_after_local["local_head"]

        if (
            state_after_local.get("worktree_dirty")
            or local != development
        ):
            return {
                "status": "BLOCKED_CONVERGENCE_MOVED",
                "converged": False,
                "safe": False,
                "auto_fix_applied": auto_fix_applied,
                "local": local,
                "development": development,
                "mirror_before": mirror_before,
                "mirror_after": mirror_before,
            }

        mirror_current = _run(
            repo,
            "rev-parse",
            f"{remote}/{MIRROR_BRANCH}",
        ).stdout.strip()

        if mirror_current != development:
            mirror_merge_base = _run(
                repo,
                "merge-base",
                mirror_current,
                development,
                check=False,
            ).stdout.strip()

            if mirror_merge_base != mirror_current:
                if mirror_merge_base == development:
                    return {
                        "status": "BLOCKED_MIRROR_AHEAD",
                        "converged": False,
                        "safe": False,
                        "auto_fix_applied": auto_fix_applied,
                        "local": local,
                        "development": development,
                        "mirror_before": mirror_before,
                        "mirror_after": mirror_current,
                    }

                return {
                    "status": "BLOCKED_DIVERGENCE",
                    "converged": False,
                    "safe": False,
                    "auto_fix_applied": auto_fix_applied,
                    "local": local,
                    "development": development,
                    "mirror_before": mirror_before,
                    "mirror_after": mirror_current,
                }

            token = acquire_writer_lock(
                repo,
                job_id=job_id,
                owner=owner,
                owner_pid=owner_pid,
            )

            try:
                index_lock_recovery = recover_orphan_index_lock(
                    repo
                )

                push = authorized_push(
                    repo,
                    args=[
                        "push",
                        remote,
                        f"{development}:refs/heads/{MIRROR_BRANCH}",
                    ],
                    job_id=job_id,
                    owner=owner,
                )

                if push.returncode != 0:
                    return {
                        "status": "BLOCKED_PUSH_REJECTED",
                        "converged": False,
                        "safe": False,
                        "auto_fix_applied": auto_fix_applied,
                        "local": local,
                        "development": development,
                        "mirror_before": mirror_before,
                        "mirror_after": mirror_current,
                        "index_lock_recovery": index_lock_recovery,
                        "push_output": (
                            push.stdout or ""
                        )[-2000:],
                    }

                _run(
                    repo,
                    "fetch",
                    remote,
                    MIRROR_BRANCH,
                )

                mirror_after = _run(
                    repo,
                    "rev-parse",
                    f"{remote}/{MIRROR_BRANCH}",
                ).stdout.strip()

                if mirror_after != development:
                    return {
                        "status": "BLOCKED_PUSH_REJECTED",
                        "converged": False,
                        "safe": False,
                        "auto_fix_applied": auto_fix_applied,
                        "local": local,
                        "development": development,
                        "mirror_before": mirror_before,
                        "mirror_after": mirror_after,
                        "index_lock_recovery": index_lock_recovery,
                    }

                auto_fix_applied = True

            except GitGuardError as exc:
                mapping = {
                    "GIT_INDEX_LOCK_BUSY":
                        "BLOCKED_INDEX_LOCK_ACTIVE_OR_RECENT",
                    "GIT_LOCK_BUSY":
                        "BLOCKED_WRITER_LOCK_BUSY",
                }

                return {
                    "status": mapping.get(
                        exc.code,
                        "BLOCKED_PUSH_REJECTED",
                    ),
                    "converged": False,
                    "safe": False,
                    "auto_fix_applied": auto_fix_applied,
                    "local": local,
                    "development": development,
                    "mirror_before": mirror_before,
                    "mirror_after": mirror_current,
                    "reason": exc.code,
                    "evidence": exc.evidence,
                }

            finally:
                release_writer_lock(
                    repo,
                    token,
                )

        _run(repo, "fetch", remote, DEV_BRANCH)
        _run(repo, "fetch", remote, MIRROR_BRANCH)

        final_state = inspect_repository(
            repo,
            fetch=False,
        )

        final_development = _run(
            repo,
            "rev-parse",
            f"{remote}/{DEV_BRANCH}",
        ).stdout.strip()

        final_mirror = _run(
            repo,
            "rev-parse",
            f"{remote}/{MIRROR_BRANCH}",
        ).stdout.strip()

        if (
            final_state.get("worktree_dirty")
            or final_state.get("local_head") != final_development
            or final_mirror != final_development
        ):
            return {
                "status": "BLOCKED_CONVERGENCE_POSTCHECK",
                "converged": False,
                "safe": False,
                "auto_fix_applied": auto_fix_applied,
                "local": final_state.get("local_head"),
                "development": final_development,
                "mirror_before": mirror_before,
                "mirror_after": final_mirror,
                "worktree_dirty": final_state.get(
                    "worktree_dirty"
                ),
                "local_fix": local_fix,
                "index_lock_recovery": index_lock_recovery,
            }

        return {
            "status": (
                "FAST_FORWARDED_PASS"
                if auto_fix_applied
                else "CONVERGED_PASS"
            ),
            "converged": True,
            "safe": True,
            "auto_fix_applied": auto_fix_applied,
            "local": final_state["local_head"],
            "development": final_development,
            "mirror_before": mirror_before,
            "mirror_after": final_mirror,
            "worktree_dirty": False,
            "classification": "SYNC",
            "local_fix": local_fix,
            "index_lock_recovery": index_lock_recovery,
        }

    except GitGuardError as exc:
        mapping = {
            "GIT_INDEX_LOCK_BUSY":
                "BLOCKED_INDEX_LOCK_ACTIVE_OR_RECENT",
            "GIT_LOCK_BUSY":
                "BLOCKED_WRITER_LOCK_BUSY",
            "GIT_WORKTREE_NOT_CLEAN":
                "BLOCKED_LOCAL_DIRTY",
        }

        return {
            "status": mapping.get(
                exc.code,
                "BLOCKED_DIVERGENCE",
            ),
            "converged": False,
            "safe": False,
            "auto_fix_applied": auto_fix_applied,
            "reason": exc.code,
            "evidence": exc.evidence,
            "mirror_before": mirror_before,
            "mirror_after": mirror_after,
        }



def reseed_mirror_from_development(
    repo: Path,
    *,
    development: str,
    mirror: str,
    job_id: str,
    owner: str,
    remote: str = REMOTE,
    owner_pid: int | None = None,
) -> dict[str, Any]:
    """Converge Preview Mirror hacia el árbol exacto de Desarrollo.

    Desarrollo permanece inmutable. El commit de convergencia utiliza el
    árbol exacto de development y conserva el mirror anterior como segundo
    padre, por lo que la actualización remota del mirror es fast-forward.
    """

    token = acquire_writer_lock(
        repo,
        job_id=job_id,
        owner=owner,
        owner_pid=owner_pid,
    )

    try:
        index_lock_recovery = recover_orphan_index_lock(repo)

        dirty = _status_counts(repo)
        if dirty["worktree_dirty"]:
            raise GitGuardError(
                "GIT_WORKTREE_NOT_CLEAN",
                {
                    "reason":
                        "MIRROR_RESEED_REQUIRES_CLEAN_SHARED_WORKTREE",
                    **dirty,
                },
            )

        _run(repo, "fetch", remote, DEV_BRANCH)
        _run(repo, "fetch", remote, MIRROR_BRANCH)

        development_now = _run(
            repo,
            "rev-parse",
            f"{remote}/{DEV_BRANCH}",
        ).stdout.strip()

        mirror_now = _run(
            repo,
            "rev-parse",
            f"{remote}/{MIRROR_BRANCH}",
        ).stdout.strip()

        if development_now != development or mirror_now != mirror:
            raise GitGuardError(
                "REMOTE_MOVED_RETRY_REQUIRED",
                {
                    "development_expected": development,
                    "development_now": development_now,
                    "mirror_expected": mirror,
                    "mirror_now": mirror_now,
                },
            )

        if development == mirror:
            return {
                "status": "MIRROR_ALREADY_CONVERGED",
                "development": development,
                "mirror_before": mirror,
                "mirror_after": mirror,
                "development_moved": False,
                "history_preserved": True,
                "index_lock_recovery": index_lock_recovery,
            }

        development_tree = _run(
            repo,
            "rev-parse",
            f"{development}^{{tree}}",
        ).stdout.strip()

        commit_env = dict(os.environ)
        commit_env.update(
            {
                "GIT_AUTHOR_NAME": "EDARSAHUB Worker",
                "GIT_AUTHOR_EMAIL": "worker@edarsahub.local",
                "GIT_COMMITTER_NAME": "EDARSAHUB Worker",
                "GIT_COMMITTER_EMAIL": "worker@edarsahub.local",
            }
        )

        reseed_commit = _run(
            repo,
            "commit-tree",
            development_tree,
            "-p",
            development,
            "-p",
            mirror,
            "-m",
            "chore(mirror): canonical reseed from development",
            env=commit_env,
        ).stdout.strip()

        parents = _run(
            repo,
            "show",
            "-s",
            "--format=%P",
            reseed_commit,
        ).stdout.strip().split()

        if parents != [development, mirror]:
            raise GitGuardError(
                "MIRROR_RESEED_PARENT_CONTRACT_FAILED",
                {
                    "expected": [development, mirror],
                    "actual": parents,
                },
            )

        candidate_tree = _run(
            repo,
            "rev-parse",
            f"{reseed_commit}^{{tree}}",
        ).stdout.strip()

        if candidate_tree != development_tree:
            raise GitGuardError(
                "MIRROR_RESEED_TREE_MISMATCH",
                {
                    "development_tree": development_tree,
                    "candidate_tree": candidate_tree,
                },
            )

        _run(repo, "fetch", remote, DEV_BRANCH)
        _run(repo, "fetch", remote, MIRROR_BRANCH)

        development_pre_push = _run(
            repo,
            "rev-parse",
            f"{remote}/{DEV_BRANCH}",
        ).stdout.strip()

        mirror_pre_push = _run(
            repo,
            "rev-parse",
            f"{remote}/{MIRROR_BRANCH}",
        ).stdout.strip()

        if (
            development_pre_push != development
            or mirror_pre_push != mirror
        ):
            raise GitGuardError(
                "REMOTE_MOVED_RETRY_REQUIRED",
                {
                    "reason":
                        "REF_MOVED_BEFORE_MIRROR_RESEED_PUBLICATION",
                    "development_expected": development,
                    "development_now": development_pre_push,
                    "mirror_expected": mirror,
                    "mirror_now": mirror_pre_push,
                },
            )

        push = authorized_push(
            repo,
            args=[
                "push",
                remote,
                f"{reseed_commit}:refs/heads/{MIRROR_BRANCH}",
            ],
            job_id=job_id,
            owner=owner,
        )

        if push.returncode != 0:
            raise GitGuardError(
                "GIT_PUSH_FAILED",
                {
                    "reason":
                        "MIRROR_RESEED_FAST_FORWARD_PUBLICATION_FAILED",
                    "output":
                        (push.stdout or "")[-2000:],
                },
            )

        _run(repo, "fetch", remote, DEV_BRANCH)
        _run(repo, "fetch", remote, MIRROR_BRANCH)

        final_development = _run(
            repo,
            "rev-parse",
            f"{remote}/{DEV_BRANCH}",
        ).stdout.strip()

        final_mirror = _run(
            repo,
            "rev-parse",
            f"{remote}/{MIRROR_BRANCH}",
        ).stdout.strip()

        final_tree = _run(
            repo,
            "rev-parse",
            f"{final_mirror}^{{tree}}",
        ).stdout.strip()

        if final_development != development:
            raise GitGuardError(
                "MIRROR_RESEED_DEVELOPMENT_MOVED",
                {
                    "expected": development,
                    "actual": final_development,
                },
            )

        if final_mirror != reseed_commit:
            raise GitGuardError(
                "MIRROR_RESEED_REMOTE_MISMATCH",
                {
                    "expected": reseed_commit,
                    "actual": final_mirror,
                },
            )

        if final_tree != development_tree:
            raise GitGuardError(
                "MIRROR_RESEED_TREE_MISMATCH",
                {
                    "development_tree": development_tree,
                    "mirror_tree": final_tree,
                },
            )

        ancestor = _run(
            repo,
            "merge-base",
            "--is-ancestor",
            mirror,
            final_mirror,
            check=False,
        )

        if ancestor.returncode != 0:
            raise GitGuardError(
                "MIRROR_RESEED_HISTORY_NOT_PRESERVED",
                {
                    "mirror_before": mirror,
                    "mirror_after": final_mirror,
                },
            )

        return {
            "status": "CERTIFIED_MIRROR_RESEEDED",
            "development": development,
            "development_after": final_development,
            "development_moved": False,
            "mirror_before": mirror,
            "mirror_after": final_mirror,
            "history_preserved": True,
            "reseed_commit": reseed_commit,
            "development_tree": development_tree,
            "mirror_tree_after": final_tree,
            "tree_matches_development": True,
            "development_ref_updated": False,
            "index_lock_recovery": index_lock_recovery,
        }

    finally:
        release_writer_lock(repo, token)



def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(
        dest="command",
        required=True,
    )

    i = sub.add_parser("inspect")
    i.add_argument("--repo", default="/app")
    i.add_argument("--no-fetch", action="store_true")

    a = sub.add_parser("acquire-lock")
    a.add_argument("--repo", default="/app")
    a.add_argument("--job-id", required=True)
    a.add_argument("--owner", required=True)
    a.add_argument("--owner-pid", type=int, default=0)

    r = sub.add_parser("release-lock")
    r.add_argument("--repo", default="/app")
    r.add_argument("--job-id", required=True)
    r.add_argument("--owner", required=True)

    f = sub.add_parser("refresh")
    f.add_argument("--repo", default="/app")
    f.add_argument("--expected-remote", required=True)
    f.add_argument("--job-id", required=True)
    f.add_argument("--owner", required=True)
    f.add_argument("--owner-pid", type=int, default=0)

    d = sub.add_parser("doctor")
    d.add_argument("--repo", default="/app")
    d.add_argument("--job-id", default="UNIVERSAL-WORKER-CONVERGENCE-DOCTOR")
    d.add_argument("--owner", default="universal-worker-convergence-doctor")
    d.add_argument("--owner-pid", type=int, default=0)
    d.add_argument("--auto-fix", action="store_true")
    d.add_argument("--json", action="store_true")

    args = p.parse_args()
    repo = Path(args.repo).resolve()

    guard_error = False
    try:
        if args.command == "inspect":
            payload = inspect_repository(
                repo,
                fetch=not args.no_fetch,
            )

        elif args.command == "acquire-lock":
            payload = acquire_writer_lock(
                repo,
                job_id=args.job_id,
                owner=args.owner,
                owner_pid=args.owner_pid or None,
            )

        elif args.command == "release-lock":
            ld = (
                _git_dir(repo)
                / "universal-worker-queue"
                / LOCK_NAME
            )
            cur = _read_json(ld / "owner.json")
            token = {
                **cur,
                "job_id": args.job_id,
                "owner": args.owner,
                "lock_dir": str(ld),
            }
            release_writer_lock(repo, token)
            payload = {"released": True}

        elif args.command == "refresh":
            payload = fast_forward_refresh(
                repo,
                expected_remote=args.expected_remote,
                job_id=args.job_id,
                owner=args.owner,
                owner_pid=args.owner_pid or None,
            )

        else:
            if not args.auto_fix:
                payload = {
                    "status": "AUTO_FIX_REQUIRED",
                    "converged": False,
                    "safe": False,
                }
                print(
                    json.dumps(
                        payload,
                        ensure_ascii=False,
                    )
                )
                return 2

            payload = ensure_submit_convergence(
                repo,
                job_id=args.job_id,
                owner=args.owner,
                owner_pid=args.owner_pid or None,
            )

    except GitGuardError as exc:
        guard_error = True
        payload = {
            "status": exc.code,
            "evidence": exc.evidence,
            "converged": False,
            "safe": False,
        }

    print(
        json.dumps(
            payload,
            ensure_ascii=False,
        )
    )

    if guard_error:
        return 1

    if args.command == "acquire-lock":
        return 0 if bool(payload.get("lock_dir") and payload.get("job_id")) else 1

    if args.command == "release-lock":
        return 0 if payload.get("released") is True else 1

    if args.command in {"inspect", "refresh"}:
        return 0 if bool(payload.get("local_head")) else 1

    return 0 if payload.get("status") in {
        "CONVERGED_PASS",
        "FAST_FORWARDED_PASS",
        "MERGED_CONVERGED_PASS",
    } else 1


if __name__ == "__main__":
    raise SystemExit(main())
