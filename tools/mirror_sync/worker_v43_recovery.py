#!/usr/bin/env python3
"""Universal Worker V4.3 — Autonomous Selective Recovery & Knowledge Loop (Megamultibloque E).

Provides selective fault recovery across AGY disconnects, container restarts,
Worker restarts, interrupted jobs, expired reservations, pending result publications,
verifiable selective rollback, and Knowledge Loop persistence.

Invariants:
- NEVER restarts an entire Megamultibloque when only a single component fails.
- NEVER repeats already-certified work upon resume (`SKIP_ALREADY_CERTIFIED`).
- Every retry is strictly idempotent with deterministic `idempotency_key` and exponential backoff.
- Selective rollback is deterministic, SHA-bound, and never touches Production.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Iterable, Mapping

try:
    from tools.mirror_sync.worker_lifecycle_recovery import compute_exponential_backoff
    from tools.mirror_sync.worker_v43_planner import (
        MegamultibloquePlan,
        identify_certified_work,
        load_plan_state,
        save_plan_state,
    )
except ModuleNotFoundError:
    from worker_lifecycle_recovery import compute_exponential_backoff  # type: ignore
    from worker_v43_planner import (  # type: ignore
        MegamultibloquePlan,
        identify_certified_work,
        load_plan_state,
        save_plan_state,
    )

RECOVERY_SCHEMA = "edarsahub.worker-v43-recovery.v1"
KNOWLEDGE_LESSON_SCHEMA = "edarsahub.knowledge-lesson.v1"

VALID_DISRUPTION_TYPES = (
    "AGY_DISCONNECT",
    "CONTAINER_RESTART",
    "WORKER_RESTART",
    "INTERRUPTED_JOB",
    "SELECTIVE_PACKAGE_FAILURE",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
            tmp_name = fh.name
        os.replace(tmp_name, path)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)


def build_idempotent_retry_key(plan_id: str, job_id: str, attempt: int) -> str:
    raw = f"{plan_id}|{job_id}|attempt={int(attempt)}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16].upper()
    return f"RETRY-{job_id}-A{int(attempt)}-{digest}"


def reclaim_expired_reservations(
    *,
    state_root: Path,
    now_utc: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Identify and reclaim expired file reservations fail-closed without touching active ones."""
    now = now_utc or datetime.now(timezone.utc)
    res_dir = state_root / "maintenance" / "file_reservations"
    reclaimed: list[dict[str, Any]] = []
    preserved_active: list[str] = []

    if res_dir.is_dir():
        for rf in sorted(res_dir.glob("*.json")):
            try:
                doc = json.loads(rf.read_text(encoding="utf-8"))
            except Exception:
                continue
            status = str(doc.get("status") or "").upper()
            res_id = str(doc.get("reservation_id") or rf.stem)
            if status != "ACTIVE":
                continue
            exp_dt = _parse_utc(doc.get("expires_at_utc"))
            if exp_dt is not None and exp_dt <= now:
                if not dry_run:
                    doc["status"] = "EXPIRED_RECLAIMED"
                    doc["released_at_utc"] = utc_now()
                    doc["release_reason"] = "TTL_EXPIRED_AUTONOMOUS_RECLAIM_V43"
                    _atomic_write_json(rf, doc)
                reclaimed.append(
                    {
                        "reservation_id": res_id,
                        "domain": doc.get("domain"),
                        "paths": doc.get("paths") or [],
                        "expired_at_utc": doc.get("expires_at_utc"),
                        "action": "WOULD_RECLAIM" if dry_run else "RECLAIMED",
                    }
                )
            else:
                preserved_active.append(res_id)

    return {
        "schema": RECOVERY_SCHEMA,
        "checked_at_utc": utc_now(),
        "dry_run": dry_run,
        "reclaimed_count": len(reclaimed),
        "reclaimed": reclaimed,
        "preserved_active_count": len(preserved_active),
        "production_touched": False,
    }


def recover_pending_publications(
    *,
    state_root: Path,
    job_ids: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Detect completed worker results lacking published markers so publication can resume idempotently."""
    results_dir = state_root / "results"
    published_dir = state_root / "published"
    filter_ids = {str(j).strip() for j in job_ids} if job_ids is not None else None
    pending_pub: list[dict[str, Any]] = []

    if results_dir.is_dir():
        for rf in sorted(results_dir.glob("*.json")):
            jid = rf.stem
            if filter_ids is not None and jid not in filter_ids:
                continue
            if (published_dir / f"{jid}.json").is_file():
                continue
            try:
                doc = json.loads(rf.read_text(encoding="utf-8"))
            except Exception:
                continue
            status = str(doc.get("status") or "").upper()
            if status in {"INTEGRATED", "READ_ONLY_COMPLETE", "OPERATIONAL_COMPLETE", "FRONTEND_BUILD_CERTIFIED"}:
                pending_pub.append(
                    {
                        "job_id": jid,
                        "status": status,
                        "certification": doc.get("certification"),
                        "commit_sha": doc.get("development_sha") or doc.get("commit_created"),
                        "recovery_action": "PUBLISH_RESULT_ATTESTATION_IDEMPOTENT",
                    }
                )

    return {
        "schema": RECOVERY_SCHEMA,
        "checked_at_utc": utc_now(),
        "pending_publication_count": len(pending_pub),
        "pending_publications": pending_pub,
        "production_touched": False,
    }


def plan_selective_recovery(
    plan: MegamultibloquePlan,
    node_states: Mapping[str, str],
    failed_job_id: str,
    *,
    retry_counts: Mapping[str, int] | None = None,
    max_retries: int = 3,
    failure_reason: str = "TRANSIENT_FAILURE",
) -> dict[str, Any]:
    """Recover ONLY the failed job/package idempotently without restarting certified siblings."""
    if failed_job_id not in plan.jobs_by_id:
        raise ValueError(f"UNKNOWN_JOB_ID:{failed_job_id}")

    retries = dict(retry_counts or {})
    prev_attempts = int(retries.get(failed_job_id, 0))
    next_attempt = prev_attempts + 1

    preserved_certified = [
        jid for jid in plan.topological_order
        if str(node_states.get(jid, "PENDING")).upper() in {"CERTIFIED", "SKIP_ALREADY_CERTIFIED"}
    ]
    independent_ready = [
        jid for jid in plan.independent_fronts(node_states)
        if jid != failed_job_id
    ]

    if next_attempt > max_retries:
        return {
            "schema": RECOVERY_SCHEMA,
            "plan_id": plan.plan_id,
            "failed_job_id": failed_job_id,
            "action": "ESCALATE_MAX_RETRIES_EXCEEDED",
            "attempt": prev_attempts,
            "max_retries": max_retries,
            "failure_reason": failure_reason,
            "restarted_entire_megamultibloque": False,
            "preserved_certified_jobs": preserved_certified,
            "independent_ready_jobs_preserved": independent_ready,
            "production_touched": False,
        }

    backoff_seconds = int(compute_exponential_backoff(next_attempt, base_seconds=30, cap_seconds=600))
    idempotency_key = build_idempotent_retry_key(plan.plan_id, failed_job_id, next_attempt)
    updated_states = {jid: str(node_states.get(jid, "PENDING")).upper() for jid in plan.topological_order}
    updated_states[failed_job_id] = "READY"
    retries[failed_job_id] = next_attempt

    return {
        "schema": RECOVERY_SCHEMA,
        "plan_id": plan.plan_id,
        "failed_job_id": failed_job_id,
        "action": "SELECTIVE_IDEMPOTENT_RETRY",
        "attempt": next_attempt,
        "max_retries": max_retries,
        "backoff_seconds": backoff_seconds,
        "idempotency_key": idempotency_key,
        "failure_reason": failure_reason,
        "restarted_entire_megamultibloque": False,
        "preserved_certified_jobs": preserved_certified,
        "independent_ready_jobs_preserved": independent_ready,
        "updated_node_states": updated_states,
        "updated_retry_counts": retries,
        "production_touched": False,
    }


def recover_orchestration_after_disruption(
    plan: MegamultibloquePlan,
    *,
    disruption_type: str,
    state_root: Path,
    now_utc: datetime | None = None,
    known_certified_commits: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Recover a V4.3 Megamultibloque after AGY disconnect, container restart, or Worker restart.

    Reloads persisted checkpoint, skips already-certified jobs, requeues ONLY interrupted
    in-flight jobs, reclaims expired reservations, and surfaces pending publications.
    """
    dtype = str(disruption_type or "").strip().upper()
    if dtype not in VALID_DISRUPTION_TYPES:
        raise ValueError(f"INVALID_DISRUPTION_TYPE:{dtype}")

    loaded = load_plan_state(plan, state_root=state_root)
    states = dict(loaded["node_states"])
    evidence = dict(loaded["evidence_by_job"])
    retries = dict(loaded["retry_counts"])

    # Reconcile certified terminal results from queue/commits so certified work is NEVER repeated
    cert_scan = identify_certified_work(
        plan,
        state_root=state_root,
        known_certified_commits=known_certified_commits,
    )
    skipped_certified: list[str] = []
    for jid, cert_info in cert_scan["certified_jobs"].items():
        states[jid] = "SKIP_ALREADY_CERTIFIED"
        evidence[jid] = cert_info
        skipped_certified.append(jid)

    # Requeue ONLY jobs that were interrupted mid-flight (RUNNING) and lack certified results
    recovered_interrupted: list[dict[str, Any]] = []
    for jid in plan.topological_order:
        if str(states.get(jid, "PENDING")).upper() == "RUNNING":
            attempt = int(retries.get(jid, 0)) + 1
            retries[jid] = attempt
            states[jid] = "READY"
            recovered_interrupted.append(
                {
                    "job_id": jid,
                    "attempt": attempt,
                    "idempotency_key": build_idempotent_retry_key(plan.plan_id, jid, attempt),
                    "reason": f"INTERRUPTED_BY_{dtype}",
                }
            )

    res_reclaim = reclaim_expired_reservations(state_root=state_root, now_utc=now_utc, dry_run=False)
    pub_recovery = recover_pending_publications(state_root=state_root, job_ids=plan.topological_order)
    next_ready = plan.independent_fronts(states)

    # Persist recovered checkpoint atomically
    saved_path = save_plan_state(
        plan,
        states,
        state_root=state_root,
        evidence_by_job=evidence,
        retry_counts=retries,
        checkpoint_reason=f"RECOVERED_FROM_{dtype}",
    )

    return {
        "schema": RECOVERY_SCHEMA,
        "recovered_at_utc": utc_now(),
        "disruption_type": dtype,
        "plan_id": plan.plan_id,
        "resumed_from_checkpoint": loaded["resumed"],
        "checkpoint_path": str(saved_path),
        "skipped_already_certified": sorted(skipped_certified),
        "recovered_interrupted_jobs": recovered_interrupted,
        "expired_reservations_reclaimed": res_reclaim["reclaimed_count"],
        "pending_publications_detected": pub_recovery["pending_publication_count"],
        "next_ready_fronts": next_ready,
        "restarted_entire_megamultibloque": False,
        "zero_state_loss": True,
        "production_touched": False,
    }


def build_selective_rollback_plan(
    *,
    plan_id: str,
    target_package_id: str,
    commits_to_revert: Iterable[str],
    certified_commits_to_preserve: Iterable[str],
    verification_tests: Iterable[str],
) -> dict[str, Any]:
    """Generate a verifiable, selective rollback plan reverting ONLY target commits."""
    revert_list = [str(c).strip() for c in commits_to_revert if str(c).strip()]
    preserve_set = {str(c).strip() for c in certified_commits_to_preserve if str(c).strip()}
    overlap = sorted(set(revert_list).intersection(preserve_set))
    if overlap:
        raise ValueError(f"SELECTIVE_ROLLBACK_OVERLAPS_PRESERVED_CERTIFIED:{','.join(overlap)}")
    if not revert_list:
        raise ValueError("SELECTIVE_ROLLBACK_REQUIRES_COMMITS")

    steps = [
        {
            "order": idx + 1,
            "action": "git_revert_no_edit",
            "commit_sha": sha,
            "command": f"git revert --no-edit {sha}",
            "destructive": False,
        }
        for idx, sha in enumerate(reversed(revert_list))
    ]
    payload = {
        "schema": "edarsahub.worker-v43-selective-rollback.v1",
        "plan_id": str(plan_id).strip(),
        "target_package_id": str(target_package_id).strip(),
        "target_branch": "Edarsahub_Desarrollo",
        "commits_to_revert": revert_list,
        "certified_commits_preserved": sorted(preserve_set),
        "steps": steps,
        "post_rollback_verification_tests": [str(t).strip() for t in verification_tests if str(t).strip()],
        "production_touched": False,
    }
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    payload["rollback_plan_sha256"] = digest
    return payload


def record_recovery_to_knowledge_loop(
    *,
    state_root: Path,
    incident_code: str,
    domain: str,
    root_cause: str,
    verified_solution: str,
    evidence_refs: Iterable[str],
    prevention_rule: str,
) -> dict[str, Any]:
    """Persist an incident and its verified solution into the canonical Knowledge Loop."""
    clean_code = str(incident_code or "").strip().upper()
    if not clean_code or not str(root_cause or "").strip() or not str(verified_solution or "").strip():
        raise ValueError("KNOWLEDGE_LESSON_FIELDS_REQUIRED")

    digest = hashlib.sha256(
        f"{clean_code}|{domain}|{root_cause}|{verified_solution}".encode("utf-8")
    ).hexdigest()[:12].upper()
    lesson_id = f"KL-V43-{digest}"
    lessons_dir = state_root / "maintenance" / "knowledge_lessons"
    lesson_path = lessons_dir / f"{lesson_id}.json"
    record = {
        "schema": KNOWLEDGE_LESSON_SCHEMA,
        "lesson_id": lesson_id,
        "incident_code": clean_code,
        "domain": str(domain or "WORKER_CONTROL_PLANE").strip().upper(),
        "root_cause": str(root_cause).strip(),
        "verified_solution": str(verified_solution).strip(),
        "prevention_rule": str(prevention_rule or "").strip(),
        "evidence_refs": [str(e).strip() for e in evidence_refs if str(e).strip()],
        "recorded_at_utc": utc_now(),
        "production_touched": False,
    }
    _atomic_write_json(lesson_path, record)
    return {
        "lesson_id": lesson_id,
        "path": str(lesson_path),
        "recorded": True,
        "record": record,
        "production_touched": False,
    }
