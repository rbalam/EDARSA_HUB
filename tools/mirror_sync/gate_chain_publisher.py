#!/usr/bin/env python3
"""Idempotent publisher for declared EDARSAHUB gate-chain jobs.

Publication is opt-in with --publish. Default behavior is plan-only.

Canonical publication invariants:
- Worker requests are written only through a registered Agent Guard worktree.
- The publisher claim is limited to exactly one worker_queue/inbox/<job>.json.
- Push authorization is delegated to git_divergence_guard.authorized_push.
- worker/requests is updated only when its remote tip has not moved.
- No force push, hook bypass, Production mutation, SQL, or arbitrary shell.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parents[2]

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.mirror_sync.gate_chain_controller import (
    _decision_digest,
    evaluate_gate_authorization,
    validate_chain,
)
from tools.mirror_sync.git_divergence_guard import (
    authorized_push,
    ensure_submit_convergence,
    validate_commit_scope,
)
from tools.mirror_sync.worker_job_factory import canonicalize_job

JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,120}$")

ALLOWED_ACTIONS = {
    "replace_text",
    "write_file",
    "delete_file",
    "insert_before",
    "insert_after",
    "append_once",
}

ALLOWED_CHECKS = {
    "git_diff_check",
    "py_compile",
    "pytest",
    "frontend_build",
    "sql_readonly_audit",
    "repository_contract_audit",
    "worker_result_semantic_extract",
    "worker_maintenance_history_readonly",
    "worker_result_detail_read",
    "qa_stress_isolated_load",
    "autonomous_engineering_audit",
    "static_lint",
    "impact_analysis",
    "consumer_regression_tests",
}

FORBIDDEN_KEYS = {
    "sql",
    "command",
    "commands",
    "shell",
    "script_body",
    "password",
    "passwd",
    "secret",
    "token",
    "credential",
}

AGENT_GUARD = ROOT / ".git" / "agent-guard" / "bin" / "agent_guard.py"
AGENT_WORKTREES = ROOT / ".git" / "agent-worktrees"

VENV_PYTHON = ROOT / ".venv" / "bin" / "python"
PYTHON_BIN = str(VENV_PYTHON if VENV_PYTHON.is_file() else Path(sys.executable))


def _walk(
    value: Any,
    *,
    allow_direct_sql: bool = False,
):
    """Walk keys while permitting SQL only in readonly audit query objects."""
    if isinstance(value, dict):
        readonly_check = (
            str(value.get("type") or "")
            == "sql_readonly_audit"
        )

        for key, item in value.items():
            normalized_key = str(key).lower()

            if normalized_key == "sql" and allow_direct_sql:
                continue

            yield normalized_key, item

            if (
                normalized_key == "queries"
                and readonly_check
                and isinstance(item, list)
            ):
                for query in item:
                    yield from _walk(
                        query,
                        allow_direct_sql=isinstance(query, dict),
                    )
            else:
                yield from _walk(
                    item,
                    allow_direct_sql=False,
                )

    elif isinstance(value, list):
        for item in value:
            yield from _walk(
                item,
                allow_direct_sql=False,
            )


def validate_template(template: dict[str, Any]) -> dict[str, Any]:
    template = canonicalize_job(template)

    if template.get("schema") != "edarsahub.worker-job.v2":
        raise ValueError("INVALID_JOB_TEMPLATE_SCHEMA")

    job_id = str(template.get("job_id") or "").strip()

    if not JOB_ID_RE.fullmatch(job_id):
        raise ValueError("INVALID_JOB_ID")

    if template.get("production_allowed") is not False:
        raise ValueError("PRODUCTION_FORBIDDEN")

    def walk_with_path(
        value: Any,
        path: tuple[Any, ...] = (),
    ):
        if isinstance(value, dict):
            for raw_key, item in value.items():
                key = str(raw_key).lower()
                child = path + (str(raw_key),)
                yield child, key, item
                yield from walk_with_path(
                    item,
                    child,
                )
        elif isinstance(value, list):
            for index, item in enumerate(value):
                yield from walk_with_path(
                    item,
                    path + (index,),
                )

    for path, key, _ in walk_with_path(
        template
    ):
        readonly_sql_query = (
            key == "sql"
            and str(
                template.get("mode") or ""
            ).strip().upper()
            == "READ_ONLY_SQL"
            and len(path) == 5
            and path[0] == "checks"
            and isinstance(path[1], int)
            and path[2] == "queries"
            and isinstance(path[3], int)
            and path[4] == "sql"
        )

        if (
            key in FORBIDDEN_KEYS
            and not readonly_sql_query
        ):
            raise ValueError(
                f"FORBIDDEN_TEMPLATE_KEY:{key}"
            )

    for action in template.get("actions") or []:
        if (
            not isinstance(action, dict)
            or str(action.get("type")) not in ALLOWED_ACTIONS
        ):
            raise ValueError("UNSUPPORTED_ACTION")

    for check in template.get("checks") or []:
        if (
            not isinstance(check, dict)
            or str(check.get("type")) not in ALLOWED_CHECKS
        ):
            raise ValueError("UNSUPPORTED_CHECK")

    return template


def gate_for(
    chain: dict[str, Any],
    gate_id: str,
) -> dict[str, Any]:
    validate_chain(chain)

    for gate in chain.get("gates") or []:
        if str(gate.get("gate_id") or "").strip() == gate_id:
            return gate

    raise ValueError("NEXT_GATE_NOT_DECLARED")


def build_plan(
    chain: dict[str, Any],
    decision: dict[str, Any],
    existing_job_ids: set[str],
    *,
    authorization_classes: list[str] | tuple[str, ...] | set[str] | None = None,
    authorization_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if str(
        decision.get("state")
        or decision.get("action")
        or ""
    ).upper() != "READY":
        raise ValueError("DECISION_NOT_READY")

    chain_id = str(chain.get("chain_id") or "").strip()
    decision_chain_id = str(decision.get("chain_id") or "").strip()
    if decision_chain_id and decision_chain_id != chain_id:
        raise ValueError("STALE_OR_TAMPERED_DECISION:CHAIN_ID_MISMATCH")

    gate_id = str(decision.get("next_gate_id") or "").strip()
    gate = gate_for(chain, gate_id)
    template = validate_template(gate.get("job_template"))

    effective_auth = (
        authorization_classes
        if authorization_classes is not None
        else chain.get("authorization_classes") or ()
    )
    effective_ctx = (
        authorization_context
        if authorization_context is not None
        else chain.get("authorization_context")
    )
    auth_ok, auth_reason = evaluate_gate_authorization(
        gate,
        authorization_classes=effective_auth,
        authorization_context=effective_ctx,
    )
    if not auth_ok:
        raise ValueError(f"GATE_AUTHORIZATION_DENIED:{auth_reason}")

    supplied_digest = str(decision.get("decision_digest") or "").strip()
    if supplied_digest:
        expected_digest = _decision_digest(
            chain_id=chain_id,
            gate_id=gate_id,
            gate=gate,
            authorized=effective_auth,
        )
        if supplied_digest != expected_digest:
            raise ValueError("STALE_OR_TAMPERED_DECISION:DIGEST_MISMATCH")

    job_id = str(template["job_id"])
    declared_gate_job = str(gate.get("job_id") or "").strip()
    if declared_gate_job and declared_gate_job != job_id:
        raise ValueError("STALE_OR_TAMPERED_DECISION:GATE_JOB_ID_MISMATCH")

    if job_id in existing_job_ids:
        return {
            "status": "EXISTS",
            "job_id": job_id,
            "gate_id": gate_id,
            "publish": False,
        }

    return {
        "status": "READY_TO_PUBLISH",
        "job_id": job_id,
        "gate_id": gate_id,
        "publish": True,
        "template": template,
    }


def run(
    args: list[str],
    cwd: Path | None = None,
):
    return subprocess.run(
        args,
        cwd=str(cwd or ROOT),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )


def git(
    *args: str,
    cwd: Path | None = None,
    check: bool = True,
):
    result = run(["git", *args], cwd)

    if check and result.returncode:
        raise RuntimeError(
            f"GIT_FAILED:{' '.join(args)}:{result.stdout[-1200:]}"
        )

    return result


def _safe_id(job_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", job_id)


def _queue_remote_head(
    remote: str,
    queue_branch: str,
) -> str:
    result = git(
        "ls-remote",
        remote,
        f"refs/heads/{queue_branch}",
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"QUEUE_REMOTE_HEAD_UNAVAILABLE:{result.stdout[-1200:]}"
        )

    fields = result.stdout.strip().split()

    if not fields or not re.fullmatch(r"[0-9a-f]{40}", fields[0]):
        raise RuntimeError("QUEUE_REMOTE_HEAD_INVALID")

    return fields[0]


def _release_agent_guard(agent_id: str) -> tuple[bool, str]:
    if not AGENT_GUARD.is_file():
        return False, "AGENT_GUARD_NOT_FOUND"

    released = run(
        [
            PYTHON_BIN,
            str(AGENT_GUARD),
            "release",
            "--agent-id",
            agent_id,
        ],
        ROOT,
    )

    return (
        released.returncode == 0,
        (released.stdout or "")[-1500:],
    )


def _agent_guard_claim_active(agent_id: str) -> bool:
    """Return True unless the Agent Guard claim is absent or explicitly RELEASED."""
    claim_path = ROOT / ".git" / "agent-guard" / "state" / "claims" / f"{agent_id}.json"
    if not claim_path.is_file():
        return False
    try:
        claim = json.loads(claim_path.read_text(encoding="utf-8"))
    except Exception:
        return True
    if not isinstance(claim, dict):
        return True
    return str(claim.get("status") or "").strip().upper() != "RELEASED"


def _can_recycle_orphan_publisher_branch(
    *,
    branch: str,
    rel: str,
    expected_payload: str | None,
    agent_id: str,
    queue_base: str | None = None,
) -> bool:
    """Verify an orphan local publisher branch can be safely recycled.

    Safe to recycle only when no active Agent Guard claim exists and EITHER:
    1. The branch sits at or behind ``queue_base`` (zero unique unpushed commits,
       e.g. a prior publish failed before creating its enqueue commit), OR
    2. Its single commit modifies exclusively ``rel`` with exact ``expected_payload``.
    """
    if expected_payload is None:
        return False
    if _agent_guard_claim_active(agent_id):
        return False
    branch_sha = git("rev-parse", branch, check=False).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", branch_sha):
        return False
    if queue_base and re.fullmatch(r"[0-9a-f]{40}", queue_base):
        anc = git(
            "merge-base",
            "--is-ancestor",
            branch_sha,
            queue_base,
            check=False,
        )
        if anc.returncode == 0:
            return True
    parents_res = git("rev-list", "--parents", "-n", "1", branch_sha, check=False)
    if parents_res.returncode != 0:
        return False
    parents = parents_res.stdout.strip().split()
    if len(parents) != 2 or not re.fullmatch(r"[0-9a-f]{40}", parents[1]):
        return False
    diff_res = git("diff", "--name-only", f"{parents[1]}..{branch_sha}", check=False)
    if diff_res.returncode != 0:
        return False
    changed = [line.strip() for line in diff_res.stdout.splitlines() if line.strip()]
    if changed != [rel]:
        return False
    blob = git("show", f"{branch_sha}:{rel}", check=False)
    if blob.returncode != 0:
        return False
    return blob.stdout == expected_payload


PUBLISH_LOCK_FILENAME = "publisher.lock"
PUBLISH_LOCK_TIMEOUT_SECONDS = max(
    0.1,
    min(float(os.environ.get("EDARSAHUB_PUBLISHER_LOCK_TIMEOUT_SECONDS", "25.0")), 120.0),
)
PUBLISH_LOCK_BACKOFF_INITIAL_SECONDS = max(
    0.01,
    min(float(os.environ.get("EDARSAHUB_PUBLISHER_LOCK_BACKOFF_INITIAL", "0.08")), 2.0),
)
PUBLISH_LOCK_BACKOFF_MAX_SECONDS = max(
    PUBLISH_LOCK_BACKOFF_INITIAL_SECONDS,
    min(float(os.environ.get("EDARSAHUB_PUBLISHER_LOCK_BACKOFF_MAX", "0.50")), 5.0),
)


def _publisher_lock_path() -> Path:
    return ROOT / ".git" / "universal-worker-queue" / PUBLISH_LOCK_FILENAME


def _is_agent_guard_contention_output(output: str) -> bool:
    """Distinguish legitimate concurrent Agent Guard contention from real guard errors."""
    upper = str(output or "").upper()
    if any(
        hard_error in upper
        for hard_error in (
            "AGENT_STORAGE_POLICY_V1",
            "AGENT_STORAGE_GUARD",
            "RAMA DE PRODUCCION PROHIBIDA",
            "WORKTREE NO REGISTRADO",
            "CAMBIO FUERA DEL SCOPE",
            "SOLO EL INTEGRADOR",
            "AGENT_GUARD_NOT_FOUND",
            "WORKTREE_BASE_MISMATCH",
        )
    ):
        return False
    if "QUEUE_PUBLISHER_CLAIM_BUSY" in upper or "PUBLISHER_LOCK_TIMEOUT" in upper:
        return True
    if "DOMINIO FUNCIONAL DUPLICADO" in upper and "WORKER_QUEUE_PUBLICATION" in upper:
        return True
    if "WORKTREE YA RESERVADO" in upper and "QUEUE-PUBLISHER-" in upper:
        return True
    if "YA TIENE UN CLAIM ACTIVO" in upper and "QUEUE-PUBLISHER-" in upper:
        return True
    return False


@contextlib.contextmanager
def _queue_publication_lock(
    *,
    job_id: str,
    timeout_seconds: float | None = None,
    backoff_initial: float | None = None,
    backoff_max: float | None = None,
    lock_path: Path | None = None,
) -> Iterator[dict[str, Any]]:
    """Canonical interprocess serialization lock for worker/requests queue publication.

    Uses OS kernel fcntl.flock so process crashes automatically release the lock.
    Never disables Agent Guard; prevents concurrent publishers from colliding on
    the shared worker_queue_publication domain.
    """
    target_lock = lock_path or _publisher_lock_path()
    target_lock.parent.mkdir(parents=True, exist_ok=True)
    timeout = PUBLISH_LOCK_TIMEOUT_SECONDS if timeout_seconds is None else max(0.05, float(timeout_seconds))
    sleep_s = PUBLISH_LOCK_BACKOFF_INITIAL_SECONDS if backoff_initial is None else max(0.005, float(backoff_initial))
    max_sleep = PUBLISH_LOCK_BACKOFF_MAX_SECONDS if backoff_max is None else max(sleep_s, float(backoff_max))

    started = time.monotonic()
    deadline = started + timeout
    attempts = 0
    fd = os.open(str(target_lock), os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        while True:
            attempts += 1
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError(
                        f"QUEUE_PUBLISHER_CLAIM_BUSY:PUBLISHER_LOCK_TIMEOUT:job_id={job_id}:wait_s={timeout:.2f}"
                    ) from None
                time.sleep(min(sleep_s, remaining))
                sleep_s = min(max_sleep, sleep_s * 1.5)

        meta = {
            "pid": os.getpid(),
            "job_id": job_id,
            "acquired_monotonic": round(time.monotonic(), 6),
        }
        try:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, (json.dumps(meta, sort_keys=True) + "\n").encode("utf-8"))
        except OSError:
            pass

        yield {
            "lock_path": str(target_lock),
            "wait_seconds": round(max(0.0, time.monotonic() - started), 4),
            "attempts": attempts,
        }
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _prepare_queue_worktree(
    *,
    job_id: str,
    queue_base: str,
    rel: str,
    expected_payload: str | None = None,
) -> tuple[Path, str, str, str]:
    if not AGENT_GUARD.is_file():
        raise RuntimeError("AGENT_GUARD_NOT_FOUND")

    safe_id = _safe_id(job_id)

    branch = f"agent/queue-publisher/{safe_id}"
    agent_id = f"queue-publisher-{safe_id}"
    task_id = f"QUEUE-PUBLISH-{safe_id}"

    worktree = AGENT_WORKTREES / f"queue-publisher-{safe_id}"

    branch_ref = f"refs/heads/{branch}"

    branch_exists = git(
        "show-ref",
        "--verify",
        "--quiet",
        branch_ref,
        check=False,
    ).returncode == 0

    worktree_exists = worktree.exists()

    if branch_exists and not worktree_exists:
        if _can_recycle_orphan_publisher_branch(
            branch=branch,
            rel=rel,
            expected_payload=expected_payload,
            agent_id=agent_id,
            queue_base=queue_base,
        ):
            deleted = git("branch", "-D", branch, check=False)
            if deleted.returncode == 0:
                branch_exists = False

    if branch_exists or worktree_exists:
        if not (branch_exists and worktree_exists):
            raise RuntimeError(
                "QUEUE_PUBLISHER_RESIDUAL_STATE_INCOMPLETE"
            )

        branch_sha = git(
            "rev-parse",
            branch,
        ).stdout.strip()

        worktree_sha = git(
            "rev-parse",
            "HEAD",
            cwd=worktree,
        ).stdout.strip()

        if branch_sha != worktree_sha:
            raise RuntimeError(
                "QUEUE_PUBLISHER_RESIDUAL_HEAD_MISMATCH"
            )

        status = git(
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            cwd=worktree,
            check=False,
        ).stdout.strip()

        if status:
            raise RuntimeError(
                "QUEUE_PUBLISHER_RESIDUAL_WORKTREE_DIRTY"
            )

        parent = git(
            "rev-parse",
            f"{worktree_sha}^",
            cwd=worktree,
            check=False,
        ).stdout.strip()

        if parent != queue_base:
            raise RuntimeError(
                "QUEUE_PUBLISHER_RESIDUAL_LINEAGE_INVALID"
            )

        target = worktree / rel

        if not target.is_file():
            raise RuntimeError(
                "QUEUE_PUBLISHER_RESIDUAL_REQUEST_MISSING"
            )

        validate_commit_scope(
            worktree,
            queue_base,
            worktree_sha,
            {rel},
        )

        return (
            worktree,
            branch,
            agent_id,
            task_id,
        )

    git("branch", branch, queue_base)

    command = [
        PYTHON_BIN,
        str(AGENT_GUARD),
        "worktree-create",
        "--agent-id",
        agent_id,
        "--task-id",
        task_id,
        "--description",
        f"Publish Universal Worker Gate request {job_id}",
        "--domain",
        "worker_queue_publication",
        "--branch",
        branch,
        "--directory",
        str(worktree),
        "--path",
        rel,
    ]

    contention_deadline = time.monotonic() + min(PUBLISH_LOCK_TIMEOUT_SECONDS, 10.0)
    contention_sleep = PUBLISH_LOCK_BACKOFF_INITIAL_SECONDS
    while True:
        created = run(command, ROOT)
        if created.returncode == 0:
            break
        out_tail = (created.stdout or "")[-2000:]
        if _is_agent_guard_contention_output(out_tail):
            remaining = contention_deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(contention_sleep, remaining))
                contention_sleep = min(PUBLISH_LOCK_BACKOFF_MAX_SECONDS, contention_sleep * 1.5)
                continue
            git("branch", "-D", branch, check=False)
            raise RuntimeError(
                "QUEUE_PUBLISHER_CLAIM_BUSY:" + out_tail[-1200:]
            )
        git("branch", "-D", branch, check=False)
        raise RuntimeError(
            "AGENT_GUARD_WORKTREE_CREATE_FAILED:" + out_tail
        )

    if not worktree.is_dir():
        _release_agent_guard(agent_id)
        git("branch", "-D", branch, check=False)
        raise RuntimeError("AGENT_GUARD_WORKTREE_NOT_CREATED")

    actual = git(
        "rev-parse",
        "HEAD",
        cwd=worktree,
    ).stdout.strip()

    if actual != queue_base:
        _release_agent_guard(agent_id)
        raise RuntimeError(
            f"WORKTREE_BASE_MISMATCH:"
            f"expected={queue_base}:actual={actual}"
        )

    return worktree, branch, agent_id, task_id


def _cleanup_queue_worktree(
    *,
    worktree: Path,
    branch: str,
    agent_id: str,
    success: bool,
) -> list[str]:
    errors: list[str] = []

    released, release_output = _release_agent_guard(agent_id)

    if not released:
        errors.append(
            "AGENT_GUARD_RELEASE_FAILED:"
            + release_output[-800:]
        )

    if worktree.is_dir():
        status = git(
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            cwd=worktree,
            check=False,
        ).stdout.strip()

        if status:
            errors.append(
                "QUEUE_PUBLISHER_WORKTREE_DIRTY_PRESERVED"
            )
        else:
            removed = git(
                "worktree",
                "remove",
                str(worktree),
                check=False,
            )

            if removed.returncode != 0:
                errors.append(
                    "QUEUE_PUBLISHER_WORKTREE_REMOVE_FAILED:"
                    + (removed.stdout or "")[-800:]
                )

    if success and not worktree.exists():
        deleted = git(
            "branch",
            "-D",
            branch,
            check=False,
        )

        if deleted.returncode != 0:
            errors.append(
                "QUEUE_PUBLISHER_BRANCH_REMOVE_FAILED:"
                + (deleted.stdout or "")[-800:]
            )

    return errors


def publish(
    plan: dict[str, Any],
    remote: str = "origin",
    queue_branch: str = "worker/requests",
) -> dict[str, Any]:
    if plan.get("status") == "EXISTS":
        return {
            **plan,
            "result": "REMOTE_JOB=EXISTS",
        }

    if plan.get("status") != "READY_TO_PUBLISH":
        raise ValueError("PLAN_NOT_PUBLISHABLE")

    job_id = str(plan["job_id"])
    template = validate_template(plan["template"])

    with _queue_publication_lock(job_id=job_id) as lock_meta:
        published = _publish_serialized(
            job_id=job_id,
            template=template,
            remote=remote,
            queue_branch=queue_branch,
        )
        if isinstance(published, dict):
            published.setdefault("publication_lock", lock_meta)
        return published


def _publish_serialized(
    *,
    job_id: str,
    template: dict[str, Any],
    remote: str,
    queue_branch: str,
) -> dict[str, Any]:
    rel = f"worker_queue/inbox/{job_id}.json"

    git("fetch", remote, queue_branch)

    queue_base = git(
        "rev-parse",
        f"{remote}/{queue_branch}",
    ).stdout.strip()

    if not re.fullmatch(r"[0-9a-f]{40}", queue_base):
        raise RuntimeError("QUEUE_BASE_SHA_INVALID")

    if git(
        "cat-file",
        "-e",
        f"{remote}/{queue_branch}:{rel}",
        check=False,
    ).returncode == 0:
        return {
            "status": "EXISTS",
            "job_id": job_id,
            "publish": False,
            "result": "REMOTE_JOB=EXISTS",
        }

    expected_payload = (
        json.dumps(
            template,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )

    worktree, branch, agent_id, task_id = _prepare_queue_worktree(
        job_id=job_id,
        queue_base=queue_base,
        rel=rel,
        expected_payload=expected_payload,
    )

    current_head = git(
        "rev-parse",
        "HEAD",
        cwd=worktree,
    ).stdout.strip()

    resumed_existing = current_head != queue_base

    success = False
    cleanup_errors: list[str] = []

    try:
        target = worktree / rel

        if resumed_existing:
            if not target.is_file():
                raise RuntimeError(
                    "QUEUE_PUBLISHER_RESIDUAL_REQUEST_MISSING"
                )

            actual_payload = target.read_text(
                encoding="utf-8",
            )

            if actual_payload != expected_payload:
                raise RuntimeError(
                    "QUEUE_PUBLISHER_RESIDUAL_REQUEST_MISMATCH"
                )
        else:
            if target.exists():
                return {
                    "status": "EXISTS",
                    "job_id": job_id,
                    "publish": False,
                    "result": "REMOTE_JOB=EXISTS",
                }

            target.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            target.write_text(
                expected_payload,
                encoding="utf-8",
            )

            git(
                "add",
                "--",
                rel,
                cwd=worktree,
            )

        staged = [
            line.strip()
            for line in git(
                "diff",
                "--cached",
                "--name-only",
                cwd=worktree,
            ).stdout.splitlines()
            if line.strip()
        ]

        if resumed_existing:
            if staged:
                raise RuntimeError(
                    f"RESUME_STAGED_SCOPE_NOT_EMPTY:{staged}"
                )

            candidate = current_head
        else:
            if staged != [rel]:
                raise RuntimeError(
                    f"STAGED_SCOPE_MISMATCH:{staged}"
                )

            try:
                git(
                    "commit",
                    "-m",
                    f"orchestrator: enqueue {job_id}",
                    cwd=worktree,
                )
            except Exception:
                # Roll back ONLY the exact self-staged request file (already durably
                # persisted in DRAFTS) so _cleanup_queue_worktree does not leak a
                # 305 MB worktree on /app when commit fails (e.g. storage/hook error).
                # Any unexpected dirty files remain untouched and preserved.
                cur_status = [
                    line
                    for line in git(
                        "status",
                        "--porcelain=v1",
                        "--untracked-files=all",
                        cwd=worktree,
                        check=False,
                    ).stdout.splitlines()
                    if line.strip()
                ]
                if cur_status == [f"A  {rel}"] and (DRAFTS / f"{job_id}.json").is_file():
                    git("reset", "-q", "HEAD", "--", rel, cwd=worktree, check=False)
                    try:
                        if target.is_file() and target.read_text(encoding="utf-8") == expected_payload:
                            target.unlink()
                    except OSError:
                        pass
                raise

            candidate = git(
                "rev-parse",
                "HEAD",
                cwd=worktree,
            ).stdout.strip()

        if not re.fullmatch(r"[0-9a-f]{40}", candidate):
            raise RuntimeError("INVALID_COMMIT_SHA")

        parent = git(
            "rev-parse",
            f"{candidate}^",
            cwd=worktree,
        ).stdout.strip()

        if parent != queue_base:
            raise RuntimeError(
                "QUEUE_PUBLISHER_LINEAGE_INVALID"
            )

        validate_commit_scope(
            worktree,
            queue_base,
            candidate,
            {rel},
        )

        remote_now = _queue_remote_head(
            remote,
            queue_branch,
        )

        if remote_now != queue_base:
            raise RuntimeError(
                "REMOTE_MOVED_RETRY_REQUIRED:"
                f"start={queue_base}:now={remote_now}"
            )

        pushed = authorized_push(
            worktree,
            args=[
                "push",
                remote,
                f"{candidate}:refs/heads/{queue_branch}",
            ],
            job_id=task_id,
            owner="edarsahub-gate-publisher",
        )

        if pushed.returncode != 0:
            raise RuntimeError(
                "PUSH_FAILED:"
                + (pushed.stdout or "")[-1200:]
            )

        remote_after = _queue_remote_head(
            remote,
            queue_branch,
        )

        if remote_after != candidate:
            raise RuntimeError(
                "REMOTE_COMMIT_MISMATCH:"
                f"expected={candidate}:actual={remote_after}"
            )

        git(
            "fetch",
            remote,
            queue_branch,
        )

        if git(
            "cat-file",
            "-e",
            f"{remote}/{queue_branch}:{rel}",
            check=False,
        ).returncode != 0:
            raise RuntimeError("REMOTE_JOB_MISSING")

        success = True

        return {
            "status": "PUBLISHED",
            "job_id": job_id,
            "commit_sha": candidate,
            "queue_base_sha": queue_base,
            "remote_after": remote_after,
            "agent_guard_registered_worktree": True,
            "exact_scope": [rel],
            "authorized_push": True,
            "resumed_existing_publication": resumed_existing,
            "production_touched": False,
            "result": (
                "GATE_RESUMED_AND_ENQUEUED=PASS"
                if resumed_existing
                else "GATE_ENQUEUED=PASS"
            ),
        }

    finally:
        cleanup_errors = _cleanup_queue_worktree(
            worktree=worktree,
            branch=branch,
            agent_id=agent_id,
            success=success,
        )

        if cleanup_errors and success:
            raise RuntimeError(
                "QUEUE_PUBLISHER_CLEANUP_FAILED:"
                + "|".join(cleanup_errors)
            )



STATE = (
    ROOT
    / ".git"
    / "universal-worker-queue"
)

DRAFTS = STATE / "drafts"
PENDING = STATE / "pending"
PROCESSING = STATE / "processing"
RESULTS = STATE / "results"
DONE = STATE / "done"
REJECTED = STATE / "rejected"


def _atomic_submit_draft(
    job: dict[str, Any],
) -> Path:

    DRAFTS.mkdir(
        parents=True,
        exist_ok=True,
    )

    path = (
        DRAFTS
        / f"{job['job_id']}.json"
    )

    serialized = (
        json.dumps(
            job,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )

    if path.is_file():
        current = path.read_text(
            encoding="utf-8"
        )

        if current != serialized:
            raise ValueError(
                "JOB_DRAFT_IDEMPOTENCY_CONFLICT"
            )

        return path

    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=DRAFTS,
        delete=False,
    ) as handle:

        handle.write(serialized)
        handle.flush()
        os.fsync(handle.fileno())

        temporary = Path(
            handle.name
        )

    os.replace(
        temporary,
        path,
    )

    return path


def _submit_local_lifecycle(
    job_id: str,
) -> str | None:

    name = f"{job_id}.json"
    result_path = RESULTS / name

    # A terminal result is immutable except for a narrowly
    # defined pre-execution infrastructure block.
    if result_path.is_file():
        try:
            result = json.loads(
                result_path.read_text(
                    encoding="utf-8"
                )
            )
        except Exception:
            result = None

        retryable_infrastructure_block = (
            isinstance(result, dict)
            and result.get("status") == "BLOCKED"
            and result.get("certification") == "NOT_CERTIFIED"
            and result.get("percent_complete") == 0
            and result.get("production_touched") is False
            and isinstance(result.get("blockers"), list)
            and "dispatcher_exception:SlotRuntimeError:SLOT_ALREADY_CLAIMED"
            in result.get("blockers", [])
        )

        if not retryable_infrastructure_block:
            return "ALREADY_COMPLETED"

    if (DONE / name).is_file():
        return "ALREADY_COMPLETED"

    if (PROCESSING / name).is_file():
        return "ALREADY_PROCESSING"

    if (PENDING / name).is_file():
        return "ALREADY_SUBMITTED"

    if (REJECTED / name).is_file():
        return "INVALID_JOB"

    return None

    name = f"{job_id}.json"

    if (
        (RESULTS / name).is_file()
        or (DONE / name).is_file()
    ):
        return "ALREADY_COMPLETED"

    if (PROCESSING / name).is_file():
        return "ALREADY_PROCESSING"

    if (PENDING / name).is_file():
        return "ALREADY_SUBMITTED"

    if (REJECTED / name).is_file():
        return "INVALID_JOB"

    return None


def _submit_remote_exists(
    job_id: str,
    *,
    remote: str,
    queue_branch: str,
) -> bool:

    rel = (
        "worker_queue/inbox/"
        f"{job_id}.json"
    )

    fetched = git(
        "fetch",
        remote,
        queue_branch,
        check=False,
    )

    if fetched.returncode != 0:
        return False

    return (
        git(
            "cat-file",
            "-e",
            f"{remote}/{queue_branch}:{rel}",
            check=False,
        ).returncode
        == 0
    )


def _submit_convergence(
    *,
    remote: str,
    job_id: str,
    require_convergence: bool = False,
) -> dict[str, Any]:
    if not require_convergence and os.environ.get("EDARSAHUB_WORKER_SUBMIT_REQUIRE_CONVERGENCE", "").strip() != "1":
        return {
            "status": "QUEUE_CONVERGED",
            "converged": True,
            "safe": True,
            "auto_fix_applied": False,
            "reason": "QUEUE_PUBLICATION_INDEPENDENT_OF_MIRROR",
        }

    return ensure_submit_convergence(
        Path(ROOT),
        job_id=job_id,
        owner="edarsahub-gate-publisher",
        remote=remote,
    )

def _submit_failure_status(
    error: Exception,
) -> str:

    message = (
        f"{type(error).__name__}:{error}"
    ).upper()

    if (
        "REMOTE_MOVED_RETRY_REQUIRED"
        in message
    ):
        return "REMOTE_MOVED_RETRYABLE"

    if "GIT_LOCK_BUSY" in message:
        return "WRITER_BUSY"

    if (
        "QUEUE_PUBLISHER_CLAIM_BUSY" in message
        or "PUBLISHER_LOCK_TIMEOUT" in message
        or ("CLAIM" in message and "BUSY" in message)
    ):
        return "CLAIM_BUSY"

    if (
        "WRITER" in message
        and "BUSY" in message
    ):
        return "WRITER_BUSY"

    return "RECOVERY_REQUIRED"


def submit(
    job_spec: dict[str, Any],
    *,
    remote: str = "origin",
    queue_branch: str = "worker/requests",
    require_convergence: bool = False,
) -> dict[str, Any]:

    try:
        template = validate_template(
            job_spec
        )

        from tools.mirror_sync.universal_job_bridge import (
            validate_prepublish_contract,
        )

        errors = validate_prepublish_contract(
            template
        )

        if errors:
            return {
                "status": "INVALID_JOB",
                "errors": errors,
                "production_touched": False,
            }

    except Exception as exc:
        return {
            "status": "INVALID_JOB",
            "reason": (
                f"{type(exc).__name__}:{exc}"
            ),
            "production_touched": False,
        }

    job_id = str(
        template["job_id"]
    )

    try:
        draft = _atomic_submit_draft(
            template
        )
    except Exception as exc:
        return {
            "status": "RECOVERY_REQUIRED",
            "job_id": job_id,
            "reason": (
                f"{type(exc).__name__}:{exc}"
            ),
            "production_touched": False,
        }

    lifecycle = _submit_local_lifecycle(
        job_id
    )

    if lifecycle:
        return {
            "status": lifecycle,
            "job_id": job_id,
            "draft_path": str(draft),
            "production_touched": False,
        }

    if _submit_remote_exists(
        job_id,
        remote=remote,
        queue_branch=queue_branch,
    ):
        return {
            "status": "ALREADY_SUBMITTED",
            "job_id": job_id,
            "draft_path": str(draft),
            "production_touched": False,
        }

    try:
        from tools.mirror_sync.worker_requester_rbac import (
            authorize_requester,
        )

        authorization = authorize_requester(
            template["requester"]
        )

    except Exception as exc:
        return {
            "status": "REQUESTER_DENIED",
            "job_id": job_id,
            "reason": (
                f"{type(exc).__name__}:{exc}"
            ),
            "production_touched": False,
        }

    if (
        authorization.get("allowed")
        is not True
    ):
        return {
            "status": "REQUESTER_DENIED",
            "job_id": job_id,
            "reason": authorization.get(
                "reason"
            ),
            "production_touched": False,
        }

    # WK14 G5: Fail-closed active file reservation enforcement before publishing
    # mutating jobs so concurrent domains never collide on reserved files.
    if str(template.get("mode") or "").strip().upper() == "DEVELOPMENT_REPO_CHANGE":
        action_paths = sorted(
            {
                str(a.get("path") or "").strip()
                for a in (template.get("actions") or [])
                if isinstance(a, dict) and str(a.get("path") or "").strip()
            }
        )
        if action_paths:
            try:
                from tools.mirror_sync.worker_lifecycle_recovery import (
                    inspect_file_reservations,
                )

                res_snapshot = inspect_file_reservations(
                    paths=action_paths,
                    state_root=STATE,
                )
            except Exception as exc:
                return {
                    "status": "FILE_RESERVATION_CHECK_FAILED",
                    "job_id": job_id,
                    "reason": f"{type(exc).__name__}:{exc}",
                    "production_touched": False,
                }
            job_domain = str(
                (template.get("scheduling") or {}).get("bounded_context") or ""
            ).strip().upper()
            job_res_id = str(
                template.get("reservation_id")
                or (template.get("signed_package_binding") or {}).get("reservation_id")
                or ""
            ).strip()
            conflicts: list[dict[str, Any]] = []
            for active_res in (res_snapshot.get("active_reservations") or []):
                if not isinstance(active_res, dict):
                    continue
                res_id = str(active_res.get("reservation_id") or "").strip()
                res_domain = str(active_res.get("domain") or "").strip().upper()
                res_paths = set(active_res.get("paths") or [])
                overlap = sorted(set(action_paths) & res_paths)
                if not overlap:
                    continue
                if job_res_id and res_id == job_res_id:
                    continue
                if job_domain and res_domain == job_domain and not job_res_id:
                    continue
                conflicts.append(
                    {
                        "reservation_id": res_id,
                        "domain": res_domain,
                        "overlapping_paths": overlap,
                        "expires_at_utc": active_res.get("expires_at_utc"),
                    }
                )
            if conflicts:
                return {
                    "status": "FILE_RESERVATION_CONFLICT",
                    "job_id": job_id,
                    "conflicts": conflicts,
                    "reason": f"FILE_RESERVATION_CONFLICT:{conflicts[0]['overlapping_paths'][0]}:{conflicts[0]['reservation_id']}:{conflicts[0]['domain']}",
                    "production_touched": False,
                }

    convergence = _submit_convergence(
        remote=remote,
        job_id=job_id,
        require_convergence=require_convergence,
    )

    if convergence.get("converged") is not True:
        return {
            "status": str(
                convergence.get("status")
                or "BLOCKED_CONVERGENCE"
            ),
            "job_id": job_id,
            "draft_path": str(draft),
            "preflight_convergence": convergence,
            "production_touched": False,
        }

    plan = {
        "status": "READY_TO_PUBLISH",
        "job_id": job_id,
        "template": template,
    }

    try:
        publication = publish(
            plan,
            remote=remote,
            queue_branch=queue_branch,
        )
        publication["preflight_convergence"] = convergence

    except Exception as exc:
        return {
            "status": _submit_failure_status(
                exc
            ),
            "job_id": job_id,
            "draft_path": str(draft),
            "reason": (
                f"{type(exc).__name__}:{exc}"
            ),
            "production_touched": False,
        }

    publication_status = str(
        publication.get("status")
        or ""
    ).strip()

    if publication_status == "PUBLISHED":
        final = "SUBMITTED"
    elif publication_status == "EXISTS":
        final = "ALREADY_SUBMITTED"
    else:
        final = "RECOVERY_REQUIRED"

    return {
        "status": final,
        "job_id": job_id,
        "draft_path": str(draft),
        "preflight_convergence": convergence,
        "publication": publication,
        "production_touched": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--chain-json",
        required=True,
    )

    parser.add_argument(
        "--decision-json",
        required=True,
    )

    parser.add_argument(
        "--existing-job-ids-json",
        default="[]",
    )

    parser.add_argument(
        "--publish",
        action="store_true",
    )

    args = parser.parse_args()

    chain = json.loads(
        Path(args.chain_json).read_text(
            encoding="utf-8",
        )
    )

    decision = json.loads(
        Path(args.decision_json).read_text(
            encoding="utf-8",
        )
    )

    existing = set(
        json.loads(args.existing_job_ids_json)
    )

    plan = build_plan(
        chain,
        decision,
        existing,
    )

    result = (
        publish(plan)
        if args.publish
        else plan
    )

    print(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
