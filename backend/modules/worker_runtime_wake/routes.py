"""Internal endpoint used only to wake the universal worker runtime.

Security contract:
- caller must present X-Worker-Queue-Sha;
- value must be a 40-character hexadecimal Git SHA;
- value must equal the current remote HEAD of refs/heads/worker/requests;
- endpoint cannot accept commands, paths, branches, or process names;
- endpoint can only restart the fixed supervisor service for the Universal Worker;
- Production is never touched.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, status
from fastapi.responses import JSONResponse

router = APIRouter(tags=["worker-runtime-internal"])

REPO_ROOT = Path("/app")
QUEUE_STATE_DIR = REPO_ROOT / ".git" / "universal-worker-queue"
RUNTIME_DIR = QUEUE_STATE_DIR / "runtime"
LAST_CYCLE = RUNTIME_DIR / "last_cycle_utc"
QUEUE_REF = "refs/heads/worker/requests"
CANONICAL_QUEUE_REMOTE = "https://github.com/rbalam/EDARSA_HUB.git"
DEV_BRANCH = "Edarsahub_Desarrollo"
WORKER_SERVICE = "edarsahub-universal-worker"
WATCHDOG_SERVICE = "edarsahub-bootstrap-watchdog"
SUPERVISOR_CONF_DIR = Path("/etc/supervisor/conf.d")
WATCHDOG_CONF_SOURCE = REPO_ROOT / "tools" / "bootstrap" / "edarsahub-bootstrap-watchdog.conf"
WORKER_CONF_SOURCE = REPO_ROOT / "tools" / "mirror_sync" / "edarsahub-universal-worker.conf"
LOCK_PATH = Path("/tmp/edarsahub-universal-worker-wake.lock")
COOLDOWN_PATH = Path("/tmp/edarsahub-universal-worker-wake.last")
WATCHDOG_RUNTIME_LOCK_PATH = Path(
    "/tmp/edarsahub-bootstrap-watchdog-runtime.lock"
)
WATCHDOG_RUNTIME_COOLDOWN_PATH = Path(
    "/tmp/edarsahub-bootstrap-watchdog-runtime.last"
)
WATCHDOG_RUNTIME_COOLDOWN_SECONDS = 30
WATCHDOG_SOURCE = (
    REPO_ROOT
    / "tools"
    / "bootstrap"
    / "edarsahub_bootstrap_watchdog.py"
)
PREFERRED_JOB_PATH = RUNTIME_DIR / "preferred_job.json"
PREFERRED_JOB_TTL_SECONDS = 300
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,120}$")
WORKER_TREE_STATE = RUNTIME_DIR / "active_worker_code_tree_sha"
WORKER_CODE_TREE_SPEC = "HEAD:tools/mirror_sync"
GIT_GUARD_PATH = REPO_ROOT / "tools" / "mirror_sync" / "git_divergence_guard.py"
WAKE_ROUTE_VERSION = "r43-cycle-heartbeat"
PLATFORM_MANAGED_SYSTEM_DEPS = ".emergent/system_deps.txt"

def _expected_platform_system_deps_drift() -> bool:
    current = REPO_ROOT / PLATFORM_MANAGED_SYSTEM_DEPS
    try:
        if not current.is_file() or current.read_bytes() != b"":
            return False
    except OSError:
        return False

    canonical = _runtime_git(
        "show",
        f"HEAD:{PLATFORM_MANAGED_SYSTEM_DEPS}",
    )
    if canonical.returncode != 0 or canonical.stdout.strip() != "git":
        return False

    staged = _runtime_git(
        "diff",
        "--cached",
        "--quiet",
        "--",
        PLATFORM_MANAGED_SYSTEM_DEPS,
    )
    if staged.returncode != 0:
        return False

    unstaged = _runtime_git(
        "diff",
        "--quiet",
        "--",
        PLATFORM_MANAGED_SYSTEM_DEPS,
    )
    return unstaged.returncode == 1

def _effective_runtime_status() -> str:
    dirty = _runtime_git(
        "status",
        "--porcelain=v1",
        "--untracked-files=all",
    )
    if dirty.returncode != 0:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="worker runtime worktree status unavailable",
        )

    lines = dirty.stdout.splitlines()
    if _expected_platform_system_deps_drift():
        lines = [
            line
            for line in lines
            if line != " M .emergent/system_deps.txt"
        ]
    return "\n".join(lines).strip()
# Runtime reload marker: ISCAM R18 recovery after public wake 502/404; no functional change.
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")


def _git_binary() -> str:
    """Resolve Git without depending exclusively on Supervisor PATH."""
    resolved = shutil.which("git")
    if resolved:
        return resolved

    for candidate in ("/usr/bin/git", "/usr/local/bin/git"):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="worker runtime git executable unavailable",
    )


def _github_api_queue_sha() -> str:
    request = urllib.request.Request(
        "https://api.github.com/repos/rbalam/EDARSA_HUB/git/ref/heads/worker/requests",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "EDARSAHUB-Universal-Worker-Wake",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="worker queue head unavailable [github-api]",
        ) from exc

    value = str(
        ((payload.get("object") or {}).get("sha"))
        or ""
    ).strip().lower()
    if not _SHA_RE.fullmatch(value):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="worker queue head unavailable [github-api-invalid-sha]",
        )
    return value


def _remote_queue_sha() -> str:
    last_error: Exception | None = None
    attempts: list[str] = []
    for label, remote in (("origin", "origin"), ("canonical", CANONICAL_QUEUE_REMOTE)):
        try:
            completed = subprocess.run(
                [_git_binary(), "ls-remote", remote, QUEUE_REF],
                cwd=str(REPO_ROOT),
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
        except subprocess.TimeoutExpired as exc:
            last_error = exc
            attempts.append(f"{label}=timeout")
            continue
        except OSError as exc:
            last_error = exc
            attempts.append(f"{label}=oserror")
            continue

        fields = completed.stdout.strip().split()
        if (
            completed.returncode == 0
            and len(fields) >= 2
            and fields[1] == QUEUE_REF
            and _SHA_RE.fullmatch(fields[0])
        ):
            return fields[0].lower()
        attempts.append(f"{label}=rc{completed.returncode}")

    try:
        return _github_api_queue_sha()
    except HTTPException as exc:
        attempts.append("github-api=failed")
        diagnostic = ",".join(attempts) if attempts else "no-attempt"
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"worker queue head unavailable [{diagnostic}]",
        ) from exc


def _runtime_git(*args: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [_git_binary(), *args],
            cwd=str(REPO_ROOT),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="worker runtime git unavailable") from exc


def _converge_development_if_safe() -> dict[str, str]:
    fetch = _runtime_git("fetch", "--quiet", "origin", DEV_BRANCH, timeout=90)
    if fetch.returncode != 0:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="worker runtime development fetch failed")
    branch = _runtime_git("branch", "--show-current").stdout.strip()
    local = _runtime_git("rev-parse", "HEAD").stdout.strip().lower()
    remote = _runtime_git("rev-parse", f"origin/{DEV_BRANCH}").stdout.strip().lower()
    if not _SHA_RE.fullmatch(local) or not _SHA_RE.fullmatch(remote):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="worker runtime development sha invalid")
    if local == remote:
        return {"state": "ALIGNED", "local_sha": local, "remote_sha": remote}
    if branch != DEV_BRANCH:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"worker runtime convergence blocked: wrong branch {branch}")
    if _runtime_git("merge-base", "--is-ancestor", local, remote).returncode != 0:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="worker runtime convergence blocked: non-fast-forward")
    if _effective_runtime_status():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="worker runtime convergence blocked: local worktree dirty",
        )
    if not GIT_GUARD_PATH.is_file():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="worker runtime canonical git guard unavailable",
        )
    try:
        refresh = subprocess.run(
            [
                sys.executable,
                str(GIT_GUARD_PATH),
                "refresh",
                "--repo",
                str(REPO_ROOT),
                "--expected-remote",
                remote,
                "--job-id",
                f"worker-runtime-wake-{os.getpid()}",
                "--owner",
                "worker-runtime-wake",
                "--owner-pid",
                str(os.getpid()),
            ],
            cwd=str(REPO_ROOT),
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="worker runtime canonical fast-forward unavailable",
        ) from exc
    if refresh.returncode != 0:
        detail = "canonical refresh failed"
        try:
            payload = json.loads((refresh.stdout or "").strip() or "{}")
            detail = str(payload.get("status") or detail)
        except (TypeError, ValueError):
            pass
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"worker runtime canonical fast-forward failed [{detail}]",
        )
    new_head = _runtime_git("rev-parse", "HEAD").stdout.strip().lower()
    if new_head != remote:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="worker runtime fast-forward verification failed",
        )
    return {"state": "FF_APPLIED", "local_sha": local, "remote_sha": remote, "new_sha": new_head}


def _current_worker_code_tree() -> str:
    try:
        completed = subprocess.run(
            [_git_binary(), "rev-parse", WORKER_CODE_TREE_SPEC],
            cwd=str(REPO_ROOT),
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="worker code tree unavailable") from exc
    value = completed.stdout.strip().lower()
    if completed.returncode != 0 or not _SHA_RE.fullmatch(value):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="worker code tree invalid")
    return value


def _active_worker_code_tree() -> str | None:
    try:
        value = WORKER_TREE_STATE.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return None
    return value if _SHA_RE.fullmatch(value) else None


def _heartbeat_age_seconds() -> float | None:
    try:
        # Receive time is transport telemetry and may be old on an idle,
        # healthy worker. The worker cycle is the canonical liveness signal.
        raw = LAST_CYCLE.read_text(encoding="utf-8").strip().replace("Z", "+00:00")
        value = datetime.fromisoformat(raw)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return max(0.0, time.time() - value.timestamp())
    except (OSError, ValueError):
        return None


def _active_job_id() -> str | None:
    try:
        value = (RUNTIME_DIR / "current_job_id").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not value:
        return None

    # Un current_job_id solo es autoritativo mientras exista su claim real.
    # Si el runtime reencolo/rechazo el job y processing ya esta vacio, el
    # puntero es huerfano y no debe impedir un wake/restart seguro.
    processing_job = QUEUE_STATE_DIR / "processing" / f"{value}.json"
    if not processing_job.is_file():
        return None
    return value


def _register_preferred_job(job_id: str, queue_sha: str) -> str | None:
    value = (job_id or "").strip()
    if not value:
        return None
    if not _JOB_ID_RE.fullmatch(value):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid preferred worker job id",
        )
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "job_id": value,
        "queue_sha": queue_sha,
        "registered_at_utc": datetime.now(timezone.utc).isoformat(),
        "expires_at_epoch": time.time() + PREFERRED_JOB_TTL_SECONDS,
    }
    temporary = RUNTIME_DIR / f".preferred_job.{os.getpid()}.{uuid.uuid4().hex[:10]}.tmp"
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, PREFERRED_JOB_PATH)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return value


def _run_supervisor_worker_action(action: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["supervisorctl", action, WORKER_SERVICE],
            cwd=str(REPO_ROOT),
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="worker supervisor unavailable",
        ) from exc


def _restart_worker() -> None:
    completed = _run_supervisor_worker_action("restart")
    if completed.returncode == 0:
        return

    started = _run_supervisor_worker_action("start")
    if started.returncode != 0:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="worker restart failed",
        )


def _is_production_environment() -> bool:
    env_name = (
        os.environ.get("EDARSA_ENV")
        or os.environ.get("APP_ENV")
        or os.environ.get("ENVIRONMENT")
        or "PREVIEW"
    ).upper()
    return "PROD" in env_name


def _supervisor_status(service: str) -> str:
    try:
        completed = subprocess.run(
            ["supervisorctl", "status", service],
            cwd=str(REPO_ROOT),
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return (completed.stdout or "").strip()


def _ensure_supervisor_definition(source: Path, destination: Path) -> bool:
    if not source.is_file():
        raise RuntimeError(f"missing supervisor definition: {source}")
    expected = source.read_text(encoding="utf-8")
    current = ""
    try:
        current = destination.read_text(encoding="utf-8")
    except OSError:
        pass
    if current == expected:
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(expected, encoding="utf-8")
    os.chmod(temporary, 0o644)
    os.replace(temporary, destination)
    return True


def _watchdog_process_start_epoch(
    pid: int,
) -> float | None:
    if pid <= 1:
        return None

    try:
        stat_fields = (
            Path(f"/proc/{pid}/stat")
            .read_text(encoding="utf-8")
            .split()
        )
        start_ticks = int(stat_fields[21])
        clock_ticks = os.sysconf(
            os.sysconf_names["SC_CLK_TCK"]
        )

        boot_epoch = None

        for line in Path("/proc/stat").read_text(
            encoding="utf-8"
        ).splitlines():
            if line.startswith("btime "):
                boot_epoch = int(line.split()[1])
                break

        if boot_epoch is None:
            return None

        return (
            float(boot_epoch)
            + float(start_ticks) / float(clock_ticks)
        )
    except (
        OSError,
        ValueError,
        IndexError,
        KeyError,
    ):
        return None


def _supervisor_running_pid(
    service: str,
) -> int | None:
    status_text = _supervisor_status(service)

    if "RUNNING" not in status_text:
        return None

    match = re.search(
        r"\bpid\s+(\d+)\b",
        status_text,
    )

    if match is None:
        return None

    pid = int(match.group(1))

    return pid if pid > 1 else None


def _watchdog_repo_is_canonical() -> tuple[bool, str]:
    if _is_production_environment():
        return False, "PRODUCTION_ENV"

    branch = _runtime_git(
        "branch",
        "--show-current",
    ).stdout.strip()

    if branch != DEV_BRANCH:
        return False, "WRONG_BRANCH"

    try:
        effective_dirty = _effective_runtime_status()
    except HTTPException:
        return False, "WORKTREE_STATUS_FAILED"

    if effective_dirty:
        return False, "WORKTREE_DIRTY"

    local = _runtime_git(
        "rev-parse",
        "HEAD",
    ).stdout.strip().lower()

    remote = _runtime_git(
        "rev-parse",
        f"origin/{DEV_BRANCH}",
    ).stdout.strip().lower()

    if (
        not _SHA_RE.fullmatch(local)
        or not _SHA_RE.fullmatch(remote)
    ):
        return False, "DEVELOPMENT_SHA_INVALID"

    if local != remote:
        return False, "DEVELOPMENT_NOT_CONVERGED"

    return True, "CANONICAL"


def _converge_running_watchdog_if_stale() -> dict[str, object]:
    if _is_production_environment():
        return {
            "state": "SKIPPED_PRODUCTION_ENV",
            "production_touched": False,
        }

    canonical, canonical_reason = (
        _watchdog_repo_is_canonical()
    )

    if not canonical:
        return {
            "state": "WATCHDOG_CONVERGENCE_DEFERRED",
            "reason": canonical_reason,
            "production_touched": False,
        }

    if not WATCHDOG_SOURCE.is_file():
        return {
            "state": "WATCHDOG_SOURCE_MISSING",
            "production_touched": False,
        }

    pid_before = _supervisor_running_pid(
        WATCHDOG_SERVICE
    )

    if pid_before is None:
        return {
            "state": "WATCHDOG_NOT_RUNNING",
            "production_touched": False,
        }

    process_start = _watchdog_process_start_epoch(
        pid_before
    )

    if process_start is None:
        return {
            "state": "WATCHDOG_PROCESS_IDENTITY_UNAVAILABLE",
            "pid": pid_before,
            "production_touched": False,
        }

    source_mtime = WATCHDOG_SOURCE.stat().st_mtime

    if source_mtime <= process_start:
        return {
            "state": "WATCHDOG_RUNTIME_CURRENT",
            "pid": pid_before,
            "production_touched": False,
        }

    WATCHDOG_RUNTIME_LOCK_PATH.touch(
        exist_ok=True
    )

    with WATCHDOG_RUNTIME_LOCK_PATH.open(
        "r+",
        encoding="utf-8",
    ) as lock_handle:
        try:
            fcntl.flock(
                lock_handle.fileno(),
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
        except BlockingIOError:
            return {
                "state": "WATCHDOG_CONVERGENCE_BUSY",
                "pid": pid_before,
                "production_touched": False,
            }

        now_epoch = time.time()

        try:
            last_epoch = float(
                WATCHDOG_RUNTIME_COOLDOWN_PATH
                .read_text(encoding="utf-8")
                .strip()
            )
        except (OSError, ValueError):
            last_epoch = 0.0

        if (
            now_epoch - last_epoch
            < WATCHDOG_RUNTIME_COOLDOWN_SECONDS
        ):
            return {
                "state": "WATCHDOG_CONVERGENCE_COOLDOWN",
                "pid": pid_before,
                "production_touched": False,
            }

        # Re-evaluate immediately before the Supervisor
        # mutation. Never use restart as Git convergence.
        canonical, canonical_reason = (
            _watchdog_repo_is_canonical()
        )

        if not canonical:
            return {
                "state": "WATCHDOG_CONVERGENCE_DEFERRED",
                "reason": canonical_reason,
                "pid": pid_before,
                "production_touched": False,
            }

        current_pid = _supervisor_running_pid(
            WATCHDOG_SERVICE
        )

        if current_pid != pid_before:
            return {
                "state": "WATCHDOG_ALREADY_REPLACED",
                "pid_before": pid_before,
                "pid_after": current_pid,
                "production_touched": False,
            }

        restarted = subprocess.run(
            [
                "supervisorctl",
                "restart",
                WATCHDOG_SERVICE,
            ],
            cwd=str(REPO_ROOT),
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )

        WATCHDOG_RUNTIME_COOLDOWN_PATH.write_text(
            str(now_epoch),
            encoding="utf-8",
        )

        if restarted.returncode != 0:
            return {
                "state": "WATCHDOG_RESTART_FAILED",
                "pid_before": pid_before,
                "output": (
                    restarted.stdout or ""
                )[-1000:],
                "production_touched": False,
            }

        deadline = time.time() + 15.0
        pid_after = None

        while time.time() < deadline:
            pid_after = _supervisor_running_pid(
                WATCHDOG_SERVICE
            )

            if (
                pid_after is not None
                and pid_after != pid_before
            ):
                break

            time.sleep(0.25)

        if (
            pid_after is None
            or pid_after == pid_before
        ):
            return {
                "state": "WATCHDOG_RESTART_NOT_PROVEN",
                "pid_before": pid_before,
                "pid_after": pid_after,
                "production_touched": False,
            }

        return {
            "state": "WATCHDOG_RUNTIME_RESTARTED",
            "reason": "WATCHDOG_CODE_STALE",
            "pid_before": pid_before,
            "pid_after": pid_after,
            "production_touched": False,
        }


def _ensure_recovery_supervisor_services() -> dict[str, object]:
    """Ensure Preview recovery services survive pod/backend restarts.

    This is intentionally independent from mirror-sync. It installs only the
    fixed watchdog and Universal Worker definitions, then starts those fixed
    services if Supervisor reports them down or unknown.
    """
    if _is_production_environment():
        return {
            "state": "SKIPPED_PRODUCTION_ENV",
            "production_touched": False,
        }

    changed = False
    changed = _ensure_supervisor_definition(
        WATCHDOG_CONF_SOURCE,
        SUPERVISOR_CONF_DIR / "edarsahub-bootstrap-watchdog.conf",
    ) or changed
    changed = _ensure_supervisor_definition(
        WORKER_CONF_SOURCE,
        SUPERVISOR_CONF_DIR / "edarsahub-universal-worker.conf",
    ) or changed

    if changed:
        for args in (["supervisorctl", "reread"], ["supervisorctl", "update"]):
            completed = subprocess.run(
                args,
                cwd=str(REPO_ROOT),
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if completed.returncode != 0:
                raise RuntimeError(f"supervisor refresh failed: {' '.join(args)}")

    states: dict[str, str] = {}
    for service in (WATCHDOG_SERVICE, WORKER_SERVICE):
        status_text = _supervisor_status(service)
        if "RUNNING" not in status_text:
            started = subprocess.run(
                ["supervisorctl", "start", service],
                cwd=str(REPO_ROOT),
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
            status_text = _supervisor_status(service)
            if started.returncode != 0 and "RUNNING" not in status_text:
                restarted = subprocess.run(
                    ["supervisorctl", "restart", service],
                    cwd=str(REPO_ROOT),
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                status_text = _supervisor_status(service)
                if restarted.returncode != 0 and "RUNNING" not in status_text:
                    raise RuntimeError(f"supervisor service unavailable: {service}")
        states[service] = status_text

    watchdog_runtime = (
        _converge_running_watchdog_if_stale()
    )

    return {
        "state": "RECOVERY_SERVICES_READY",
        "definitions_refreshed": changed,
        "services": states,
        "watchdog_runtime": watchdog_runtime,
        "production_touched": False,
    }


def ensure_worker_runtime_on_preview_startup() -> dict[str, object]:
    """Recover a stale Universal Worker whenever the Preview backend starts.

    This does not depend on the public wake endpoint. The endpoint cannot
    repair itself when the deployed backend is stale, so backend startup is
    the local recovery boundary.
    """
    if _is_production_environment():
        return {
            "state": "SKIPPED_PRODUCTION_ENV",
            "production_touched": False,
        }

    recovery_services = _ensure_recovery_supervisor_services()
    heartbeat_age = _heartbeat_age_seconds()
    if heartbeat_age is not None and heartbeat_age <= 90:
        return {
            "state": "ALREADY_HEALTHY",
            "heartbeat_age_seconds": round(heartbeat_age, 3),
            "recovery_services": recovery_services,
            "production_touched": False,
        }

    _restart_worker()
    return {
        "state": "WORKER_RESTART_REQUESTED",
        "heartbeat_age_seconds": round(heartbeat_age, 3) if heartbeat_age is not None else None,
        "service": WORKER_SERVICE,
        "recovery_services": recovery_services,
        "production_touched": False,
    }


@router.post("/internal/worker/wake", status_code=status.HTTP_202_ACCEPTED)
def wake_worker(
    x_worker_queue_sha: str | None = Header(default=None, alias="X-Worker-Queue-Sha"),
    x_worker_preferred_job_id: str | None = Header(default=None, alias="X-Worker-Preferred-Job-Id"),
):
    supplied = (x_worker_queue_sha or "").strip()
    if not _SHA_RE.fullmatch(supplied):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid worker queue proof",
        )

    current = _remote_queue_sha()
    if supplied.lower() != current:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="stale worker queue proof",
        )

    preferred_job_id = _register_preferred_job(x_worker_preferred_job_id or "", current)
    heartbeat_age = _heartbeat_age_seconds()
    active_job_id = _active_job_id()
    if active_job_id and heartbeat_age is not None and heartbeat_age <= 90:
        return {
            "accepted": True,
            "action": "active_job_preserved",
            "queue_sha": current,
            "active_job_id": active_job_id,
            "preferred_job_id": preferred_job_id,
            "heartbeat_age_seconds": round(heartbeat_age, 3),
            "runtime_convergence": {"state": "DEFERRED_ACTIVE_JOB"},
            "wake_route_version": WAKE_ROUTE_VERSION,
            "production_touched": False,
        }

    convergence = _converge_development_if_safe()
    current_worker_tree = _current_worker_code_tree()
    active_worker_tree = _active_worker_code_tree()
    worker_code_current = active_worker_tree == current_worker_tree
    if heartbeat_age is not None and heartbeat_age <= 90 and worker_code_current:
        return {
            "accepted": True,
            "action": "already_healthy",
            "queue_sha": current,
            "heartbeat_age_seconds": round(heartbeat_age, 3),
            "preferred_job_id": preferred_job_id,
            "worker_code_tree": current_worker_tree,
            "runtime_convergence": convergence,
            "wake_route_version": WAKE_ROUTE_VERSION,
            "production_touched": False,
        }

    LOCK_PATH.touch(exist_ok=True)
    with LOCK_PATH.open("r+", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="worker wake already in progress",
            ) from exc

        now = time.time()
        try:
            last = float(COOLDOWN_PATH.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            last = 0.0
        if now - last < 30:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="worker wake cooldown",
            )

        _restart_worker()
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        WORKER_TREE_STATE.write_text(current_worker_tree + "\n", encoding="utf-8")
        COOLDOWN_PATH.write_text(str(now), encoding="utf-8")

    requested_at = datetime.now(timezone.utc).isoformat()
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={
            "accepted": True,
            "action": "worker_restart_accepted",
            "service": WORKER_SERVICE,
            "queue_sha": current,
            "heartbeat_age_seconds": round(heartbeat_age, 3) if heartbeat_age is not None else None,
            "preferred_job_id": preferred_job_id,
            "worker_code_tree": current_worker_tree,
            "worker_code_changed": not worker_code_current,
            "runtime_convergence": convergence,
            "wake_route_version": WAKE_ROUTE_VERSION,
            "requested_at_utc": requested_at,
            "production_touched": False,
        },
    )
