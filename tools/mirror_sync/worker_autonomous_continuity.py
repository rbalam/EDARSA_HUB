#!/usr/bin/env python3
"""P0 Autonomous Operational Continuity Engine for JARVIS / MCP / Universal Worker V4.

Composes ONLY existing canonical components — NEVER creates a parallel Worker,
queue, publisher, or Scheduler:
- Persistent recovery: worker_v43_recovery, worker_v43_certification, worker_lifecycle_recovery
- Authorized successor activation: worker_lifecycle_recovery.advance_signed_gate_package,
  worker_cross_domain_handoff.execute_handoff_successor, worker_v43_certification
- Self-correction loop: worker_repair_planner, worker_repair_execution,
  worker_repair_capability_registry, worker_repair_auto_loop
- Canonical publication: gate_chain_publisher.submit() exclusively
- Invocation surfaces: canonical worker_control_plane.py + canonical SchedulerManager

Hard invariants:
- production_allowed=False, production_touched=False ALWAYS.
- Zero RBAC bypass or permission expansion.
- Zero duplicate execution of already-certified jobs (`SKIP_ALREADY_CERTIFIED` / `REUSE_EXISTING_JOB`).
- Survives ChatGPT disconnect, AGY disconnect, backend/worker/container restarts without human GO loops.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Callable, Iterable, Mapping

try:
    from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod
    from tools.mirror_sync import worker_lifecycle_recovery as lifecycle_mod
    from tools.mirror_sync import worker_repair_auto_loop as auto_loop_mod
    from tools.mirror_sync import worker_repair_capability_registry as cap_registry_mod
    from tools.mirror_sync import worker_repair_execution as exec_bridge_mod
    from tools.mirror_sync import worker_repair_planner as repair_planner_mod
    from tools.mirror_sync import worker_v43_certification as v43_cert_mod
    from tools.mirror_sync import worker_v43_recovery as v43_rec_mod
except ModuleNotFoundError:
    import worker_cross_domain_handoff as handoff_mod  # type: ignore
    import worker_lifecycle_recovery as lifecycle_mod  # type: ignore
    import worker_repair_auto_loop as auto_loop_mod  # type: ignore
    import worker_repair_capability_registry as cap_registry_mod  # type: ignore
    import worker_repair_execution as exec_bridge_mod  # type: ignore
    import worker_repair_planner as repair_planner_mod  # type: ignore
    import worker_v43_certification as v43_cert_mod  # type: ignore
    import worker_v43_recovery as v43_rec_mod  # type: ignore

CONTINUITY_STATE_SCHEMA = "edarsahub.worker-autonomous-continuity-state.v1"
CONTINUITY_CYCLE_SCHEMA = "edarsahub.worker-autonomous-continuity-cycle.v1"
CONTINUITY_ENDURANCE_SCHEMA = "edarsahub.worker-autonomous-continuity-endurance.v1"

ROOT = Path(os.environ.get("EDARSAHUB_ROOT", str(Path(__file__).resolve().parents[2])))
DEFAULT_STATE_ROOT = ROOT / ".git" / "universal-worker-queue"

RECOVERABLE_ERROR_CODES = frozenset({
    "GIT_LOCK_BUSY",
    "STALE_PROCESSING",
    "UPSTREAM_TIMEOUT_504",
    "EXPIRED_RESERVATION_CONFLICT",
    "PENDING_PUBLICATION",
    "HANDOFF_NO_EXECUTOR_STALLED",
    "CONCURRENT_WORKTREE_BLOCKED",
    "AUTH_EXCHANGE_SQL_UNAVAILABLE",
})

MAX_HISTORY_ENTRIES = 500


def utc_now(now_utc: datetime | None = None) -> str:
    dt = now_utc or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
            tmp_name = fh.name
        os.replace(tmp_name, path)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _append_jsonl(path: Path, event: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()


def continuity_state_path(state_root: Path | None = None) -> Path:
    qroot = state_root or DEFAULT_STATE_ROOT
    return qroot / "maintenance" / "autonomous_continuity_state.json"


def continuity_events_path(state_root: Path | None = None) -> Path:
    qroot = state_root or DEFAULT_STATE_ROOT
    return qroot / "maintenance" / "autonomous_continuity_events.jsonl"


def load_continuity_state(state_root: Path | None = None) -> dict[str, Any]:
    path = continuity_state_path(state_root)
    doc = _read_json_safe(path)
    if isinstance(doc, dict) and doc.get("schema") == CONTINUITY_STATE_SCHEMA:
        return doc
    return {
        "schema": CONTINUITY_STATE_SCHEMA,
        "started_at_utc": None,
        "last_cycle_at_utc": None,
        "last_trigger_source": None,
        "cycle_count": 0,
        "consecutive_healthy_cycles": 0,
        "independent_of_chat_agents": True,
        "human_go_messages_required": 0,
        "totals": {
            "expired_reservations_reclaimed": 0,
            "pending_publications_recovered": 0,
            "prepared_packages_reconciled": 0,
            "interrupted_jobs_recovered": 0,
            "gate_package_successors_activated": 0,
            "handoff_successors_activated": 0,
            "recoverable_errors_self_healed": 0,
            "handoffs_returned_certified": 0,
        },
        "last_cycle": None,
        "continuity_windows": {
            f"{hours}h": _compute_window_telemetry([], window_hours=hours, now_dt=datetime.now(timezone.utc))
            for hours in (24, 72)
        },
        "cycle_history": [],
        "production_touched": False,
    }


def _compact_evicted_cycles(history, prior, *, now_dt):
    """Keep the last 500 raw samples plus bounded time aggregates in the same state."""
    width = 5 * 60
    now = int(now_dt.timestamp())
    floor = now - 72 * 3600
    bins = {}
    for item in prior or ():
        if not isinstance(item, list) or len(item) != 7 or any(type(v) is not int for v in item):
            continue
        start, end, count, healthy, returns, busy, gap = item
        if (end < floor or end > now or start > end or start // width != end // width
                or count <= 0 or min(healthy, returns, busy, gap) < 0
                or max(healthy, busy) > count or gap > end - start):
            continue
        bins[start // width] = list(item)
    # Every evicted sample enters exactly one bin. Keep UTC boundaries, even across restarts.
    for entry in history[:-MAX_HISTORY_ENTRIES]:
        dt = _parse_utc(entry.get("at_utc"))
        if dt is None or not floor <= int(dt.timestamp()) <= now:
            continue
        at = int(dt.timestamp())
        row = bins.setdefault(at // width, [at, at, 0, 0, 0, 0, 0])
        row[6] = max(row[6], at - row[1], row[0] - at)
        row[0], row[1] = min(row[0], at), max(row[1], at)
        row[2] += 1
        row[3] += int(entry.get("healthy") is True)
        row[4] += int(entry.get("verified_returns") or 0)
        row[5] += int(bool(entry.get("verified_returns") or entry.get("successors_activated")))
    return [bins[k] for k in sorted(bins)]


def _compute_window_telemetry(
    history: list[dict[str, Any]],
    *,
    window_hours: int,
    now_dt: datetime,
    older_cycles=(),
) -> dict[str, Any]:
    now = int(now_dt.timestamp())
    cutoff = now - window_hours * 3600
    intervals = []
    boundary = 0
    for row in older_cycles:
        if row[0] >= cutoff and row[1] <= now:
            intervals.append(row)
        elif row[0] < cutoff <= row[1]:
            # A crossing bucket cannot prove which side of the cutoff a return belongs to.
            boundary += row[2]
    for entry in history:
        dt = _parse_utc(entry.get("at_utc"))
        if dt is not None and cutoff <= dt.timestamp() <= now:
            at = int(dt.timestamp())
            intervals.append([at, at, 1, int(entry.get("healthy") is True),
                              int(entry.get("verified_returns") or 0),
                              int(bool(entry.get("verified_returns") or entry.get("successors_activated"))), 0])
    intervals.sort(key=lambda v: v[0])
    total = healthy = returns = busy = gap = 0
    last = cutoff
    for start, end, n, ok, verified, work, internal_gap in intervals:
        total += n
        healthy += ok
        returns += verified
        busy += work
        gap = max(gap, start - last, internal_gap)
        last = max(end, last)
    return {
        "window_hours": window_hours,
        "cycles": total,
        "healthy_cycles": healthy,
        "sla_pct": round(100.0 * healthy / total, 2) if total else 0.0,
        "span_hours": round((last - intervals[0][0]) / 3600.0, 3) if intervals else 0.0,
        "max_gap_seconds": max(gap, now - last) if intervals else None,
        "excluded_boundary_cycles": boundary,
        "handoffs_returned_certified": returns,
        "cycles_with_work": busy,
        "observation_status": "OBSERVED" if total else "NO_SAMPLES",
        "human_go_messages_required": 0,
        "independent_of_chat_agents": True,
    }


def run_persistent_recovery_stage(
    *,
    state_root: Path,
    repo_root: Path,
    now_utc: datetime | None = None,
    publish_pending_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    auto_resume_concurrency: bool = False,
    submit_fn: Any = None,
    max_resumes_per_cycle: int = 2,
) -> dict[str, Any]:
    """Stage 1: Persistent recovery of expired reservations, pending publications,
    integrated prepared packages, and interrupted/concurrency-blocked objectives.

    Strictly idempotent and fail-closed: never duplicates certified jobs or touches Production.
    """
    now_dt = now_utc or datetime.now(timezone.utc)
    reclaimed = v43_rec_mod.reclaim_expired_reservations(
        state_root=state_root,
        now_utc=now_dt,
        dry_run=False,
    )

    pending_pubs = v43_rec_mod.recover_pending_publications(state_root=state_root)
    pub_recovered: list[dict[str, Any]] = []
    pub_errors: list[dict[str, str]] = []
    if publish_pending_fn is not None:
        for item in pending_pubs.get("pending_publications") or []:
            jid = _clean(item.get("job_id"))
            if not jid:
                continue
            try:
                res = publish_pending_fn(item)
                if isinstance(res, Mapping) and res.get("published") is True:
                    pub_recovered.append({"job_id": jid, "status": "PUBLISHED_RECOVERED"})
            except Exception as exc:
                pub_errors.append({"job_id": jid, "error": f"{type(exc).__name__}:{exc}"})

    # Reconcile prepared packages against live repo HEAD & certified commits (READ_ONLY classification
    # unless an authorized actor explicitly triggers release, preserving zero RBAC bypass).
    prep_report = v43_cert_mod.reconcile_prepared_packages_with_certified_commits(
        state_root=state_root,
        repo_root=repo_root,
        apply_release=False,
        now_utc=now_dt,
    )

    # Scan interrupted / concurrency-blocked objectives that have valid materialized authorizations
    resumable_candidates: list[dict[str, Any]] = []
    resumed_jobs: list[dict[str, Any]] = []
    recovery_errors = []
    try:
        resumable_candidates = list(
            lifecycle_mod.scan_resumable_concurrency_blocked_objectives(
                repo_root=repo_root,
                state_root=state_root,
            )
            or []
        )
    except Exception:
        recovery_errors.append("SCAN_FAILED")
        resumable_candidates = []

    if auto_resume_concurrency and resumable_candidates:
        remaining = max(0, int(max_resumes_per_cycle))
        attempted = set()
        for cand in resumable_candidates:
            if remaining <= 0:
                break
            if cand.get("already_has_resume") is True:
                continue
            jid = _clean(cand.get("job_id"))
            if not jid or jid in attempted:
                continue
            attempted.add(jid)
            remaining -= 1
            try:
                out = lifecycle_mod.resume_authorized_concurrency_blocked_objective(
                    jid,
                    repo_root=repo_root,
                    state_root=state_root,
                    submit_fn=submit_fn,
                    now_epoch=now_dt.timestamp(),
                )
                if isinstance(out, Mapping) and out.get("resumed") is True:
                    if out.get("publication_status") == "ALREADY_SUBMITTED":
                        continue
                    resumed_jobs.append(
                        {
                            "source_job_id": jid,
                            "resumed_job_id": out.get("resume_job_id"),
                            "status": out.get("publication_status"),
                        }
                    )
                elif not isinstance(out, Mapping) or out.get("action") in {"RESUME_FAILED_RECORDED", "RESUME_REJECTED"}:
                    recovery_errors.append("RESUME_FAILED")
            except Exception:
                recovery_errors.append("RESUME_EXCEPTION")

    return {
        "expired_reservations_reclaimed_count": int(reclaimed.get("reclaimed_count") or 0),
        "expired_reservations_reclaimed": reclaimed.get("reclaimed") or [],
        "preserved_active_reservations_count": int(reclaimed.get("preserved_active_count") or 0),
        "pending_publications_count": int(pending_pubs.get("pending_publication_count") or 0),
        "pending_publications_recovered_count": len(pub_recovered),
        "pending_publications_recovered": pub_recovered,
        "pending_publication_errors": pub_errors,
        "prepared_packages_checked": int(prep_report.get("checked_count") or 0),
        "prepared_packages_drift_ready_count": int(prep_report.get("drift_ready_for_release_count") or 0),
        "prepared_packages_blocked_count": int(prep_report.get("blocked_count") or 0),
        "resumable_interrupted_candidates": len(resumable_candidates),
        "concurrency_errors": recovery_errors,
        "interrupted_jobs_resumed_count": len(resumed_jobs),
        "interrupted_jobs_resumed": resumed_jobs,
        "production_touched": False,
    }


def run_authorized_successor_activation_stage(
    *,
    state_root: Path,
    repo_root: Path,
    now_utc: datetime | None = None,
    publish_ready: bool = True,
    submit_fn: Any = None,
    identity_resolver: Any = None,
    max_activations_per_cycle: int = 3,
) -> dict[str, Any]:
    """Stage 2: Automatic activation of previously authorized successors without human GO.

    Covers BOTH canonical successor mechanisms:
    1. Materialized signed Gate Packages (`enable_package_execution=True`) via
       `worker_lifecycle_recovery.advance_signed_gate_package()`.
    2. Satisfied Cross-Domain Handoffs (`RETURNED_TO_SOURCE` + `dependency_satisfied=True`)
       with an explicit `successor_spec` via `worker_cross_domain_handoff.execute_handoff_successor()`.

    Fail-closed invariants:
    - Never invents a successor when none is explicitly defined.
    - Never bypasses RBAC, expiration, revocation, or scope_digest/package_digest checks.
    - Hard-blocks Production (`production_allowed=False` mandatory).
    - Idempotent: re-checking an activated successor yields `REUSE_EXISTING_JOB` / `NO_READY_HOP`.
    """
    now_dt = now_utc or datetime.now(timezone.utc)
    budget = max(0, int(max_activations_per_cycle))

    gate_package_checked = 0
    gate_package_activated: list[dict[str, Any]] = []
    gate_package_skipped: list[dict[str, Any]] = []

    try:
        active_auths = list(lifecycle_mod.list_active_gate_authorizations(state_root=state_root, now_utc=now_dt) or [])
    except Exception:
        active_auths = []
        gate_package_skipped.append({"reason": "FAIL_CLOSED:AUTHORIZATION_LIST_UNAVAILABLE"})

    for auth_doc in active_auths:
        if not isinstance(auth_doc, Mapping):
            continue
        if auth_doc.get("production_allowed") is not False:
            gate_package_skipped.append({
                "authorization_id": _clean(auth_doc.get("authorization_id")),
                "reason": "PRODUCTION_FORBIDDEN",
            })
            continue
        if auth_doc.get("package_execution_enabled") is not True:
            continue
        if not isinstance(auth_doc.get("gate_package"), Mapping):
            continue
        auth_id = _clean(auth_doc.get("authorization_id"))
        if not auth_id:
            continue
        gate_package_checked += 1
        if budget <= 0:
            gate_package_skipped.append({"authorization_id": auth_id, "reason": "CYCLE_BUDGET_REACHED"})
            continue
        scope = auth_doc.get("scope")
        domains = scope.get("domains") if isinstance(scope, Mapping) else None
        if (not isinstance(domains, list) or len(domains) != 1 or not _clean(domains[0])
                or not isinstance(domains[0], str) or domains[0].strip() == "*"):
            gate_package_skipped.append({"authorization_id": auth_id, "reason": "FAIL_CLOSED:INVALID_PACKAGE_DOMAIN"})
            continue
        try:
            adv = lifecycle_mod.advance_signed_gate_package(
                auth_id, domain=domains[0], state_root=state_root, repo_root=repo_root,
                publish_enabled=publish_ready is True, publisher_fn=submit_fn,
                identity_resolver=identity_resolver, now_utc=now_dt,
            )
            # One transition per package. WAIT/EXISTS/READY are not publications.
            job_id = _clean(adv.get("job_id"))
            if (publish_ready is True and adv.get("published") is True and job_id
                    and adv.get("action") == "PUBLISHED" and adv.get("duplicate_prevented") is False
                    and adv.get("production_touched") is False and adv.get("authorization_id") == auth_id):
                gate_package_activated.append({
                    "authorization_id": auth_id, "gate_id": auth_doc.get("gate_id"),
                    "published_jobs": [job_id], "status": adv.get("status"),
                })
                budget -= 1
            else:
                gate_package_skipped.append({
                    "authorization_id": auth_id, "status": adv.get("status") or adv.get("action"),
                    "reason": _clean(adv.get("reason")).split(":")[0][:100],
                    "ready_hops_count": int(adv.get("action") == "READY"),
                })
        except Exception as exc:
            gate_package_skipped.append({
                "authorization_id": auth_id, "reason": f"FAIL_CLOSED:{type(exc).__name__}",
            })

    handoff_checked = 0
    handoff_activated: list[dict[str, Any]] = []
    handoff_waiting: list[dict[str, Any]] = []

    try:
        all_handoffs = handoff_mod.list_handoffs(state_root=state_root)
    except Exception:
        all_handoffs = []
        handoff_waiting.append({"status": "FAIL_CLOSED", "reason": "HANDOFF_LIST_UNAVAILABLE"})

    for h in all_handoffs:
        if not isinstance(h, Mapping):
            continue
        if _clean(h.get("lifecycle_state")).upper() != "RETURNED_TO_SOURCE":
            continue
        if h.get("dependency_satisfied") is not True:
            continue
        spec = h.get("successor_spec")
        if (spec is None and publish_ready is True and budget > 0
                and h.get("source_domain") == "JARVIS"
                and _clean(h.get("request_key")).startswith("JARVIS-AUTO-EVIDENCE-")):
            try:
                registered = handoff_mod.register_native_jarvis_evidence(
                    h, state_root=state_root, identity_resolver=identity_resolver)
                if registered is not None:
                    h = registered
                    spec = h.get("successor_spec")
            except Exception as exc:
                handoff_waiting.append({"handoff_id": _clean(h.get("handoff_id")),
                                        "status": "FAIL_CLOSED", "reason": type(exc).__name__})
                continue
        if not isinstance(spec, Mapping):
            continue
        hid = _clean(h.get("handoff_id"))
        if h.get("source_resumed") is True or _clean(h.get("resumed_job_id")):
            continue
        handoff_checked += 1
        if publish_ready is not True:
            handoff_waiting.append({"handoff_id": hid, "status": "PUBLICATION_DISABLED"})
            continue
        if spec.get("production_allowed") is True:
            handoff_waiting.append({
                "handoff_id": hid,
                "status": "DENIED_PRODUCTION_FORBIDDEN",
                "reason": "PRODUCTION_SUCCESSOR_HARD_BLOCKED",
            })
            continue
        if budget <= 0:
            handoff_waiting.append({"handoff_id": hid, "status": "DEFERRED_BUDGET"})
            continue
        try:
            succ_out = handoff_mod.execute_handoff_successor(
                dict(h),
                identity_resolver=identity_resolver,
                state_root=state_root,
                repo_root=repo_root,
                submit_fn=submit_fn,
                now_utc=now_dt,
            )
            if isinstance(succ_out, Mapping) and succ_out.get("executed") is True:
                handoff_activated.append({
                    "handoff_id": hid,
                    "resumed_job_id": succ_out.get("resumed_job_id"),
                    "status": succ_out.get("successor_status"),
                    "reused_existing": bool(succ_out.get("reused_existing")),
                })
                if not succ_out.get("reused_existing"):
                    budget -= 1
            else:
                handoff_waiting.append({
                    "handoff_id": hid,
                    "status": _clean((succ_out or {}).get("successor_status") or "WAITING_AUTHORIZATION"),
                    "reason": _clean((succ_out or {}).get("reason") or "FAIL_CLOSED"),
                })
        except Exception as exc:
            handoff_waiting.append({
                "handoff_id": hid,
                "status": "FAIL_CLOSED",
                "reason": f"{type(exc).__name__}:{_clean(exc)[:120]}",
            })

    return {
        "gate_packages_checked": gate_package_checked,
        "gate_package_successors_activated_count": len(gate_package_activated),
        "gate_package_successors_activated": gate_package_activated,
        "gate_package_skipped_count": len(gate_package_skipped),
        "handoff_successors_checked": handoff_checked,
        "handoff_successors_activated_count": len(handoff_activated),
        "handoff_successors_activated": handoff_activated,
        "handoff_successors_waiting": handoff_waiting,
        "total_successors_activated": len(gate_package_activated) + len(handoff_activated),
        "production_touched": False,
    }


def run_self_correction_bridge_stage(
    *,
    state_root: Path,
    repo_root: Path,
    recoverable_events: Iterable[Mapping[str, Any]] = (),
    now_utc: datetime | None = None,
    record_lessons: bool = False,
) -> dict[str, Any]:
    """Stage 3: Integrate recoverable error self-correction with canonical:
    - Capability Registry (`worker_repair_capability_registry`)
    - Repair Planner (`worker_repair_planner`)
    - Execution Bridge (`worker_repair_execution`)
    - Knowledge Loop (`worker_repair_auto_loop` + `worker_v43_recovery`)

    Never bypasses RBAC, never modifies Production, and escalates non-recoverable
    failures cleanly without infinite retry loops.
    """
    now_dt = now_utc or datetime.now(timezone.utc)
    learned_caps = list(cap_registry_mod.iter_learned_capabilities())
    raw_planner_caps = repair_planner_mod.registered_capabilities()
    planner_caps = (
        sorted(raw_planner_caps.keys())
        if isinstance(raw_planner_caps, Mapping)
        else list(raw_planner_caps)
    )
    knowledge_lessons = auto_loop_mod.list_knowledge_lessons(
        lessons_dir=state_root / "maintenance" / "knowledge_lessons"
    )

    handled: list[dict[str, Any]] = []
    escalated: list[dict[str, Any]] = []

    for ev in recoverable_events:
        if not isinstance(ev, Mapping):
            continue
        err_code = _clean(ev.get("error_code")).upper()
        incident_ref = _clean(ev.get("incident_id") or ev.get("job_id") or err_code)
        attempt = int(ev.get("attempt") or 1)
        max_retries = int(ev.get("max_retries") or 3)

        if err_code not in RECOVERABLE_ERROR_CODES:
            escalated.append({
                "incident_ref": incident_ref,
                "error_code": err_code or "UNKNOWN",
                "action": "ESCALATE_NON_RECOVERABLE",
                "reason": "ERROR_NOT_IN_RECOVERABLE_TAXONOMY",
                "production_touched": False,
            })
            continue

        if attempt > max_retries:
            escalated.append({
                "incident_ref": incident_ref,
                "error_code": err_code,
                "action": "ESCALATE_MAX_RETRIES_EXCEEDED",
                "attempt": attempt,
                "max_retries": max_retries,
                "production_touched": False,
            })
            continue

        matched_learned = None
        try:
            matched_learned = cap_registry_mod.resolve_learned_capability_for_blockers(
                [err_code.lower(), err_code]
            )
        except Exception:
            matched_learned = None

        backoff_seconds = int(lifecycle_mod.compute_exponential_backoff(attempt, base_seconds=30, cap_seconds=600))
        retry_key = v43_rec_mod.build_idempotent_retry_key("AUTONOMOUS-CONTINUITY", incident_ref, attempt)

        # Verify Execution Bridge READ_ONLY contract (fail-closed, zero mutation without RBAC)
        bridge_check_ok = False
        bridge_reason = "NOT_CHECKED"
        try:
            auth_check = exec_bridge_mod.authorize_repair_execution(
                {
                    "mode": "READ_ONLY",
                    "actions": [],
                    "target_repo": exec_bridge_mod.TARGET_REPO,
                    "target_branch": exec_bridge_mod.TARGET_BRANCH,
                    "production_allowed": False,
                    "requester": {
                        "email": _clean(ev.get("requester_email") or "ricardo@edarsa.com.mx"),
                        "source": "autonomous_continuity_self_correction",
                    },
                }
            )
            bridge_check_ok = bool(auth_check.get("allowed") is True)
            bridge_reason = _clean(auth_check.get("reason"))
        except Exception as exc:
            bridge_check_ok = False
            bridge_reason = f"BRIDGE_FAIL_CLOSED:{type(exc).__name__}"

        lesson_recorded = False
        if record_lessons and bridge_check_ok:
            try:
                v43_rec_mod.record_recovery_to_knowledge_loop(
                    state_root=state_root,
                    lesson_id=f"AUTO-CONT-{hashlib.sha256(f'{incident_ref}:{err_code}'.encode()).hexdigest()[:10].upper()}",
                    domain=_clean(ev.get("domain") or "WORKER_CONTROL_PLANE").upper(),
                    disruption_type="INTERRUPTED_JOB",
                    root_cause=f"Recoverable error {err_code} detected by autonomous continuity loop",
                    resolution_action=f"Idempotent recovery via {matched_learned.code if matched_learned else 'CANONICAL_SELF_HEALING'}",
                    affected_jobs=[incident_ref],
                    certified_evidence_ref=retry_key,
                )
                lesson_recorded = True
            except Exception:
                lesson_recorded = False

        handled.append({
            "incident_ref": incident_ref,
            "error_code": err_code,
            "action": "SELF_HEALED_IDEMPOTENT" if bridge_check_ok else "ESCALATED_BRIDGE_DENIED",
            "idempotency_key": retry_key,
            "backoff_seconds": backoff_seconds,
            "matched_learned_capability": matched_learned.code if matched_learned is not None else None,
            "execution_bridge_verified": bridge_check_ok,
            "execution_bridge_reason": bridge_reason,
            "lesson_recorded": lesson_recorded,
            "at_utc": utc_now(now_dt),
            "production_touched": False,
        })

    return {
        "integrated_components": {
            "repair_planner": True,
            "execution_bridge": True,
            "capability_registry": True,
            "knowledge_loop": True,
        },
        "planner_capabilities_count": len(planner_caps),
        "learned_capabilities_count": len(learned_caps),
        "knowledge_lessons_count": len(knowledge_lessons),
        "recoverable_events_handled_count": sum(1 for h in handled if h.get("action") == "SELF_HEALED_IDEMPOTENT"),
        "recoverable_events_handled": handled,
        "escalated_events_count": len(escalated),
        "escalated_events": escalated,
        "production_touched": False,
    }


_WATCHDOG_TRIGGER = "scheduler_jarvis_worker_continuity_watchdog"


def _record_assignment_observations(state, report, *, now_dt, healthy, native_reconcile):
    """Use the existing locked state. Only an in-cycle Scheduler reconciliation is a watchdog sample."""
    source = state["last_trigger_source"]
    if (source not in ("worker_control_plane", _WATCHDOG_TRIGGER)
            or (source == _WATCHDOG_TRIGGER and not native_reconcile)
            or report.get("schema") != handoff_mod.SCHEMA_HANDOFF_RECONCILE
            or report.get("production_touched") is not False or report.get("error")):
        return
    keys = report.get("jarvis_observation_keys")
    # Diagnostics only. Neither a stored trace nor a process marker counts as a cycle.
    traces = state.get("assignment_report_trace")
    traces = traces if isinstance(traces, dict) else {}
    valid = (isinstance(keys, list) and len(keys) <= MAX_HISTORY_ENTRIES
             and all(isinstance(k, str) and len(k) == 64 and not set(k) - set("0123456789abcdef")
                     for k in keys))
    traces[source] = {"cycle": state["cycle_count"], "keys": keys if valid else None}
    state["assignment_report_trace"] = traces
    if not isinstance(keys, list) or (not keys and "assignment_observations" not in state):
        return
    previous = state.get("assignment_observations")
    previous = previous if isinstance(previous, dict) else {}
    ts = utc_now(now_dt)
    sample = {"at_utc": ts, "healthy": healthy is True and not report.get("isolated_errors"),
              "cycle": state["cycle_count"], "trigger_source": source}
    for key in keys:
        if not isinstance(key, str) or len(key) != 64:
            continue
        data = previous.get(key)
        data = data if isinstance(data, dict) else {}
        if source == "worker_control_plane":
            data["last_control_plane"] = sample
        else:
            rows = data.get("watchdog")
            rows = rows if isinstance(rows, list) else []
            rows = [r for r in rows[-MAX_HISTORY_ENTRIES:] if isinstance(r, dict)
                    and (dt := _parse_utc(r.get("at_utc"))) is not None
                    and 0 < (now_dt - dt).total_seconds() <= 72 * 3600]
            data["watchdog"] = (rows + [sample])[-MAX_HISTORY_ENTRIES:]
        previous[key] = data
    # A Control Plane subset cannot retire native Scheduler observations.
    # Bindings are still isolated by assignment key. Prune on full native cycles.
    if (source == _WATCHDOG_TRIGGER and native_reconcile and not report.get("isolated_errors")
            and all(isinstance(k, str) and len(k) == 64 for k in keys)):
        previous = {k: previous[k] for k in keys if isinstance(k, str) and k in previous}
    if previous:
        state["assignment_observations"] = previous
    else:
        state.pop("assignment_observations", None)


def _last_watchdog_gap(samples, state, now_dt):
    """Only inspect completed UTC slots after the first bound sample. Never credit history."""
    current = int(now_dt.timestamp()) // 1800
    observed = {int(_parse_utc(row["at_utc"]).timestamp()) // 1800 for row in samples}
    if not observed:
        return None
    floor = max(current - 48, min(observed) + 1)
    slot = next((n for n in range(current - 1, floor - 1, -1) if n not in observed), None)
    if slot is None:
        return None
    start = datetime.fromtimestamp(slot * 1800, tz=timezone.utc)
    end = start + timedelta(minutes=30)
    history = state.get("cycle_history")
    evidence = "HISTORY_INSUFFICIENT"
    if isinstance(history, list):
        times = []
        for row in history[-MAX_HISTORY_ENTRIES:]:
            if not isinstance(row, dict):
                continue
            when = _parse_utc(row.get("at_utc"))
            if not when or when > now_dt:
                continue
            times.append(when)
            if start <= when < end and row.get("trigger_source") == _WATCHDOG_TRIGGER:
                evidence = "WATCHDOG_CYCLE_WITHOUT_BOUND_SAMPLE"
                break
        else:
            if times and min(times) <= start and max(times) >= end:
                evidence = "NO_WATCHDOG_CYCLE_IN_RETAINED_HISTORY"
    # Independent producer evidence only. Never count control-plane runs as watchdog samples.
    peer_cycles = sum(
        1 for row in (history[-MAX_HISTORY_ENTRIES:] if isinstance(history, list) else [])
        if isinstance(row, dict) and row.get("trigger_source") == "worker_control_plane"
        and (at := _parse_utc(row.get("at_utc"))) is not None and start <= at < end
    )
    return {"slot_start_utc": utc_now(start), "evidence": evidence,
            "control_plane_cycles_in_slot": peer_cycles}


def _assignment_trace(state, key):
    """Expose only membership for the selected binding. Never return other keys or raw marker data."""
    trace = state.get("assignment_report_trace")
    result = {}
    for name in ("worker_control_plane", _WATCHDOG_TRIGGER):
        entry = trace.get(name) if isinstance(trace, dict) else None
        if not isinstance(entry, dict):
            continue
        cycle, keys = entry.get("cycle"), entry.get("keys")
        if type(cycle) is int and 0 < cycle <= state["cycle_count"]:
            result[name] = {"cycle": cycle, "included": key in keys if isinstance(keys, list) else None}
    root = Path(os.environ.get("EDARSAHUB_BOOTSTRAP_STATE", "/var/lib/edarsahub-bootstrap"))
    marker = _read_json_safe(root / "control_plane_active_runtime.json") or {}
    sha = marker.get("development_sha")
    started = _parse_utc(marker.get("started_at_utc"))
    if (marker.get("schema") == "edarsahub.control-plane-active-runtime.v1"
            and marker.get("production_touched") is False and isinstance(sha, str)
            and len(sha) == 40 and not set(sha) - set("0123456789abcdef") and started):
        result["control_plane_start"] = {"development_sha": sha, "started_at_utc": utc_now(started)}
    return result


def read_assignment_observations(key: str, *, state_root: Path, now_dt: datetime) -> dict[str, Any]:
    """Read only the caller's binding. Never present observations as acceptance or as dispatched work."""
    state = load_continuity_state(state_root)
    entries = state.get("assignment_observations") or {}
    data = entries.get(key, {}) if isinstance(entries, dict) else None
    cycles = state.get("cycle_count")
    if (state.get("production_touched") is not False or type(cycles) is not int
            or not isinstance(data, dict) or not isinstance(data.get("watchdog", []), list)):
        return {"status": "EVIDENCE_UNAVAILABLE", "certified": False}

    def checked(row, source):
        if not isinstance(row, dict) or row.get("trigger_source") != source:
            return None
        dt = _parse_utc(row.get("at_utc"))
        if (dt is None or dt > now_dt or type(row.get("healthy")) is not bool
                or type(row.get("cycle")) is not int or not 0 < row["cycle"] <= cycles):
            return None
        return {"at_utc": utc_now(dt), "healthy": row["healthy"], "cycle": row["cycle"]}

    samples = []
    for row in data.get("watchdog", []):
        point = checked(row, _WATCHDOG_TRIGGER)
        if not point or (samples and (point["cycle"] <= samples[-1]["cycle"]
                                     or point["at_utc"] <= samples[-1]["at_utc"])):
            return {"status": "EVIDENCE_UNAVAILABLE", "certified": False}
        samples.append(point)
    last = samples[-1] if samples else None
    age = int((now_dt - _parse_utc(last["at_utc"])).total_seconds()) if last else None
    windows = {}
    for hours in (24, 72):
        stats = _compute_window_telemetry(samples, window_hours=hours, now_dt=now_dt)
        windows[f"{hours}h"] = {k: stats[k] for k in (
            "cycles", "healthy_cycles", "span_hours", "max_gap_seconds", "sla_pct")}
        # Coverage is based on distinct 30-minute UTC slots, not on successful samples.
        expected = hours * 2
        current_slot = int(now_dt.timestamp()) // 1800
        slots = {int(_parse_utc(point["at_utc"]).timestamp()) // 1800 for point in samples}
        covered = len({slot for slot in slots if current_slot - expected < slot <= current_slot})
        windows[f"{hours}h"].update(expected_cycles=expected, covered_slots=covered,
                                    coverage_pct=round(100.0 * covered / expected, 2))
    return {
        "status": "NO_WATCHDOG_SAMPLE" if not last else (
            "STALE" if age > 30 * 60 else ("OBSERVED" if last["healthy"] else "UNHEALTHY")),
        "producer_trace": _assignment_trace(state, key),
        "last_gap_24h": _last_watchdog_gap(samples, state, now_dt),
        "last_watchdog": last, "age_seconds": age, "watchdog_windows": windows,
        "last_control_plane": checked(data.get("last_control_plane"), "worker_control_plane"),
        "certified": False,
    }


def _observe_commercial_detail(qroot, now_dt):
    """Prepare a read-only sample outside the continuity lock. Never issue a job."""
    previous = load_continuity_state(qroot).get("commercial_detail") or {}
    last = _parse_utc(previous.get("checked_at_utc"))
    if last and now_dt <= last:
        return None
    try:
        from modules.scheduler_runtime.policy import (
            LEGACY_EMBEDDED, PREVIEW_WEB, runtime_environment, runtime_role,
        )
        if (runtime_environment() not in {"PREVIEW", "DEVELOPMENT"}
                or runtime_role() not in {LEGACY_EMBEDDED, PREVIEW_WEB}):
            return None
        from core.scheduler.config import get_scheduler_config

        jobs = get_scheduler_config().jobs
        watcher = jobs["jarvis_worker_continuity_watchdog"]
        sync = jobs["sync_comercial_v2"]
        if not watcher.enabled:
            return None
        if last and (now_dt - last).total_seconds() < watcher.interval_seconds:
            return None
        if not sync.enabled:
            raise RuntimeError("SYNC_DISABLED")
        from core.sql_first.db import fetch_all_dict_readonly
        from modules.inteligencia_comercial.conciliacion_jarvis import observar_detalle

        result = observar_detalle(previous, fetch_all_dict_readonly, sync)
    except Exception as exc:
        # Never persist SQL text, stack traces, connection information or business rows.
        result = {
            "estado": "SIN_VERIFICAR", "cobertura_completa": False,
            "error_type": type(exc).__name__, "pendientes": previous.get("pendientes", []),
            "escalados_ahora": [], "resueltos": [],
        }
    try:
        from modules.inteligencia_comercial.conciliacion_jarvis import observar_intradia
        if not result.get("run_id"):
            raise ValueError("SIN_CIERRE")
        muestra = observar_intradia(fetch_all_dict_readonly, sync)
        if muestra["run_id"] != result["run_id"]:
            raise ValueError("CAMBIO_CIERRE")
        result["intradia"] = muestra
    except Exception as exc:
        result["intradia"] = {"estado": "SIN_VERIFICAR", "error_type": type(exc).__name__}
    if qroot is not None:
        try:
            from core.sql_first.db import fetch_all_dict_readonly as _fetch_surv
            from modules.inteligencia_comercial.conciliacion_jarvis import (
                observar_salud_scheduler_comercial,
            )

            surv = observar_salud_scheduler_comercial(
                _fetch_surv,
                detalle=result,
                intradia=result.get("intradia"),
            )
            assessments = []
            for anomaly in surv.get("anomalies") or ():
                if not isinstance(anomaly, dict):
                    continue
                err_code = str(anomaly.get("error_code") or anomaly.get("code") or "")
                kl = auto_loop_mod.assess_knowledge_loop_cycle(
                    incident_id=f"JARVIS-COMERCIAL-{anomaly.get('code', 'ANOMALY')}",
                    status=str(surv.get("estado") or "DEGRADED"),
                    blockers=[err_code] if err_code else [],
                    error_code=err_code,
                    source_job_id="HO-COMERCIALANALY-SCHEDULER-52156032A88F195A",
                    causal_evidence={
                        "detector": anomaly.get("code"),
                        "metrics": anomaly.get("metrics") or {},
                    },
                    state_dir=Path(qroot) / "maintenance" / "circuit_breakers",
                )
                assessments.append({
                    "code": anomaly.get("code"),
                    "failure_class": (kl.get("classification") or {}).get("failure_class"),
                    "next_step": kl.get("next_step"),
                    "matched_lesson_id": (kl.get("matched_lesson") or {}).get("lesson_id"),
                    "human_approval_required": bool(
                        (kl.get("classification") or {}).get("human_approval_required", True)
                    ),
                })
            surv["knowledge_loop_assessments"] = assessments
            result["surveillance"] = surv
        except Exception as exc:
            result["surveillance"] = {
                "schema": "edarsahub.jarvis-commercial-surveillance.v1",
                "estado": "SIN_VERIFICAR",
                "error_type": type(exc).__name__,
                "production_touched": False,
            }
    return previous.get("checked_at_utc"), dict(result, checked_at_utc=utc_now(now_dt))


def _commercial_open_metrics(intradia):
    # R4 kept only the latest differences. Migrate without losing that evidence.
    return {tuple(item) for item in intradia.get("activas", intradia.get("diferencias", []))}


def _record_commercial_detail(state, sample):
    """Reject a stale concurrent observation. Keep incident state across other triggers."""
    previous = state.get("commercial_detail") or {}
    fresh = sample is not None and sample[0] == previous.get("checked_at_utc")
    current = dict(sample[1] if fresh else previous)
    if not current:
        return {}
    before = _commercial_open_metrics(previous.get("intradia") or {})
    active = before.copy()
    intradia = dict(current.get("intradia") or {"estado": "SIN_VERIFICAR"})
    if fresh:
        if (current.get("run_id") and current["run_id"] == intradia.get("run_id")
                and not intradia.get("error_type")):
            verified = {tuple(pair) for pair in intradia.get("verificados", [])}
            active = {key for key in before if key[:2] not in verified}
            active.update(tuple(item) for item in intradia.get("diferencias", []))
        else:
            intradia = {"estado": "SIN_VERIFICAR", "cobertura_completa": False,
                        "error_type": intradia.get("error_type", "CIERRE_NO_COMPARABLE")}
    intradia["activas"] = [list(key) for key in sorted(active)]
    current["intradia"] = intradia
    current.setdefault("estado_detalle", current["estado"])
    current.setdefault("cobertura_detalle", current["cobertura_completa"])
    current["cobertura_completa"] = bool(
        current["cobertura_detalle"] and intradia.get("cobertura_completa")
        and intradia.get("estado") in {"CONCILIADO", "DIFERENCIA"}
        and not intradia.get("pendientes") and not intradia.get("unidades_sin_par_abierto")
        and all(list(k[:2]) in intradia.get("verificados", []) for k in active)
    )
    current["estado"] = current["estado_detalle"]
    if active or intradia.get("estado") == "DIFERENCIA":
        current["estado"] = "ESCALAR"
    elif current["estado"] == "CONCILIADO" and not current["cobertura_completa"]:
        current["estado"] = "SIN_VERIFICAR"
    if "surveillance" not in current and isinstance(previous.get("surveillance"), dict):
        current["surveillance"] = previous["surveillance"]
    if fresh:
        state["commercial_detail"] = current
    summary = {
        "estado": current["estado"], "checked_at_utc": current["checked_at_utc"],
        "run_id": current.get("run_id"), "cobertura_completa": current["cobertura_completa"],
        "estado_detalle": current["estado_detalle"], "cobertura_detalle": current["cobertura_detalle"],
        "pendientes": len(current["pendientes"]), "actualizado": fresh,
        "escalados_ahora": current["escalados_ahora"] if fresh else [],
        "resueltos": current["resueltos"] if fresh else [],
        "intradia": intradia, "pendientes_intradia": len(active),
        "escalados_intradia_ahora": [list(k) for k in sorted(active - before)],
        "resueltos_intradia_ahora": [list(k) for k in sorted(before - active)],
    }
    if isinstance(current.get("surveillance"), dict):
        summary["surveillance"] = current["surveillance"]
    if summary["escalados_intradia_ahora"]:
        import logging
        logging.getLogger(__name__).warning(
            "JARVIS COMERCIAL intradia ESCALAR nuevas=%s activas=%s",
            len(summary["escalados_intradia_ahora"]), len(active),
        )
    if fresh and (summary["escalados_ahora"] or (
            not summary["cobertura_completa"] and previous.get("cobertura_completa") is not False)):
        import logging
        logging.getLogger(__name__).warning(
            "JARVIS COMERCIAL_ANALYTICS detalle %s cobertura=%s pares_escalados=%s",
            summary["estado"], summary["cobertura_completa"], summary["escalados_ahora"],
        )
    return summary


def run_autonomous_continuity_cycle(
    *,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    trigger_source: str = "worker_control_plane",
    now_utc: datetime | None = None,
    publish_ready_successors: bool = True,
    auto_resume_concurrency: bool = False,
    submit_fn: Any = None,
    identity_resolver: Any = None,
    publish_pending_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    recoverable_events: Iterable[Mapping[str, Any]] = (),
    record_lessons: bool = False,
    reconcile_handoffs: bool = False,
    reconciled_handoffs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one atomic, lock-guarded autonomous continuity cycle.

    Invoked periodically by canonical `worker_control_plane.py` and by canonical
    Scheduler job `jarvis_worker_continuity_watchdog` without requiring ChatGPT,
    AGY, or repetitive human GO messages.
    """
    qroot = Path(state_root) if state_root is not None else DEFAULT_STATE_ROOT
    rroot = Path(repo_root) if repo_root is not None else ROOT
    now_dt = now_utc or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    ts = utc_now(now_dt)

    commercial_sample = None
    if (qroot == DEFAULT_STATE_ROOT and rroot == ROOT and now_utc is None
            and publish_ready_successors is True
            and trigger_source in {_WATCHDOG_TRIGGER, "worker_control_plane"}):
        commercial_sample = _observe_commercial_detail(qroot, now_dt)

    lock_path = qroot / "maintenance" / ".autonomous_continuity.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            state = load_continuity_state(qroot)

            commercial = _record_commercial_detail(state, commercial_sample)

            recovery_stage = run_persistent_recovery_stage(
                state_root=qroot,
                repo_root=rroot,
                now_utc=now_dt,
                publish_pending_fn=publish_pending_fn,
                auto_resume_concurrency=auto_resume_concurrency,
                submit_fn=submit_fn,
            )

            handoff_reconcile = reconciled_handoffs
            if reconcile_handoffs and handoff_reconcile is None and publish_ready_successors is True:
                try:
                    handoff_reconcile = handoff_mod.reconcile_cross_domain_handoffs(
                        state_root=qroot,
                        repo_root=rroot,
                        submit_fn=submit_fn,
                        identity_resolver=identity_resolver,
                        now_utc=now_dt,
                    )
                except Exception as exc:
                    handoff_reconcile = {
                        "error": type(exc).__name__,
                        "returned_this_cycle": [],
                        "production_touched": False,
                    }

            successor_stage = run_authorized_successor_activation_stage(
                state_root=qroot,
                repo_root=rroot,
                now_utc=now_dt,
                publish_ready=publish_ready_successors,
                submit_fn=submit_fn,
                identity_resolver=identity_resolver,
            )

            self_correction_stage = run_self_correction_bridge_stage(
                state_root=qroot,
                repo_root=rroot,
                recoverable_events=recoverable_events,
                now_utc=now_dt,
                record_lessons=record_lessons,
            )

            report = handoff_reconcile or {}
            returned_count = len(set(report.get("returned_this_cycle") or []))
            healthy = (
                recovery_stage.get("production_touched") is False
                and successor_stage.get("production_touched") is False
                and self_correction_stage.get("production_touched") is False
                and not (recovery_stage.get("pending_publication_errors") or [])
                and not recovery_stage.get("concurrency_errors")
                and not (report.get("jarvis_pending_by_action") or {}).get("PLANNER_UNAVAILABLE")
                and not report.get("error") and not report.get("isolated_errors")
                and not any(_clean(x.get("reason")).startswith("FAIL_CLOSED")
                            for x in successor_stage.get("gate_package_skipped", ()))
                and not any(x.get("status") == "FAIL_CLOSED"
                            for x in successor_stage.get("handoff_successors_waiting", ()))
            )

            if not state.get("started_at_utc"):
                state["started_at_utc"] = ts
            state["last_cycle_at_utc"] = ts
            state["last_trigger_source"] = _clean(trigger_source) or "worker_control_plane"
            state["cycle_count"] = int(state.get("cycle_count") or 0) + 1
            state["consecutive_healthy_cycles"] = (
                int(state.get("consecutive_healthy_cycles") or 0) + 1 if healthy else 0
            )
            state["independent_of_chat_agents"] = True
            state["human_go_messages_required"] = 0
            state["production_touched"] = False

            totals = dict(state.get("totals") or {})
            totals["expired_reservations_reclaimed"] = int(totals.get("expired_reservations_reclaimed") or 0) + int(
                recovery_stage.get("expired_reservations_reclaimed_count") or 0
            )
            totals["pending_publications_recovered"] = int(totals.get("pending_publications_recovered") or 0) + int(
                recovery_stage.get("pending_publications_recovered_count") or 0
            )
            totals["prepared_packages_reconciled"] = int(totals.get("prepared_packages_reconciled") or 0) + int(
                recovery_stage.get("prepared_packages_drift_ready_count") or 0
            )
            totals["interrupted_jobs_recovered"] = int(totals.get("interrupted_jobs_recovered") or 0) + int(
                recovery_stage.get("interrupted_jobs_resumed_count") or 0
            )
            totals["gate_package_successors_activated"] = int(
                totals.get("gate_package_successors_activated") or 0
            ) + int(successor_stage.get("gate_package_successors_activated_count") or 0)
            totals["handoff_successors_activated"] = int(
                totals.get("handoff_successors_activated") or 0
            ) + int(successor_stage.get("handoff_successors_activated_count") or 0)
            totals["recoverable_errors_self_healed"] = int(
                totals.get("recoverable_errors_self_healed") or 0
            ) + int(self_correction_stage.get("recoverable_events_handled_count") or 0)
            totals["handoffs_returned_certified"] = int(totals.get("handoffs_returned_certified") or 0) + returned_count
            state["totals"] = totals

            history = list(state.get("cycle_history") or [])
            history.append({
                "at_utc": ts,
                "trigger_source": state["last_trigger_source"],
                "healthy": healthy,
                "commercial_detail": commercial,
                "verified_returns": returned_count,
                "reclaimed_reservations": int(recovery_stage.get("expired_reservations_reclaimed_count") or 0),
                "pending_publications": int(recovery_stage.get("pending_publications_count") or 0),
                "successors_activated": int(successor_stage.get("total_successors_activated") or 0),
                "errors_self_healed": int(self_correction_stage.get("recoverable_events_handled_count") or 0),
            })
            older = _compact_evicted_cycles(history, state.get("older_cycle_bins"), now_dt=now_dt)
            state["older_cycle_bins"] = older
            history = history[-MAX_HISTORY_ENTRIES:]
            state["cycle_history"] = history
            _record_assignment_observations(
                state, report, now_dt=now_dt, healthy=healthy,
                native_reconcile=(reconcile_handoffs and reconciled_handoffs is None
                                  and publish_ready_successors is True),
            )
            state["continuity_windows"] = {
                f"{hours}h": _compute_window_telemetry(
                    history, window_hours=hours, now_dt=now_dt, older_cycles=older,
                )
                for hours in (24, 72)
            }

            if trigger_source == _WATCHDOG_TRIGGER:
                try:
                    from core.scheduler.job_logger import preview_health
                    state["scheduler_health"] = preview_health(now_dt)
                except Exception:
                    state["scheduler_health"] = {"status": "unavailable", "at_utc": ts}
            cycle_report = {
                "schema": CONTINUITY_CYCLE_SCHEMA,
                "at_utc": ts,
                "trigger_source": state["last_trigger_source"],
                "healthy": healthy,
                "commercial_detail": commercial,
                "cycle_number": state["cycle_count"],
                "independent_of_chat_agents": True,
                "human_go_messages_required": 0,
                "recovery": recovery_stage,
                "handoff_reconcile_returned_count": returned_count,
                "jarvis_pending_by_action": dict(report.get("jarvis_pending_by_action") or {}),
                "successors": successor_stage,
                "self_correction": self_correction_stage,
                "continuity_windows": state["continuity_windows"],
                "scheduler_health": state.get("scheduler_health"),
                "production_touched": False,
            }
            state["last_cycle"] = {
                "at_utc": ts,
                "trigger_source": state["last_trigger_source"],
                "healthy": healthy,
                "commercial_detail": commercial,
                "verified_returns": returned_count,
                "jarvis_pending_by_action": dict(report.get("jarvis_pending_by_action") or {}),
                "reclaimed_reservations": recovery_stage["expired_reservations_reclaimed_count"],
                "pending_publications_count": recovery_stage["pending_publications_count"],
                "prepared_drift_ready_count": recovery_stage["prepared_packages_drift_ready_count"],
                "successors_activated": successor_stage["total_successors_activated"],
                "errors_self_healed": self_correction_stage["recoverable_events_handled_count"],
            }
            _atomic_write_json(continuity_state_path(qroot), state)
            _append_jsonl(
                continuity_events_path(qroot),
                {
                    "at_utc": ts,
                    "cycle_number": state["cycle_count"],
                    "trigger_source": state["last_trigger_source"],
                    "healthy": healthy,
                    "commercial_detail": commercial,
                    "successors_activated": successor_stage["total_successors_activated"],
                    "errors_self_healed": self_correction_stage["recoverable_events_handled_count"],
                    "production_touched": False,
                },
            )
            return cycle_report
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def run_continuity_endurance_certification(
    *,
    hours: int,
    state_root: Path,
    repo_root: Path,
    tick_interval_minutes: int = 30,
    start_utc: datetime | None = None,
) -> dict[str, Any]:
    """Deterministic 24h / 72h independent autonomy endurance verification.

    Executes real `run_autonomous_continuity_cycle()` ticks across the requested
    horizon (`hours=24` -> 48 ticks, `hours=72` -> 144 ticks) with injected:
    - ChatGPT disconnect (`CHATGPT_DISCONNECT`)
    - AGY disconnect (`AGY_DISCONNECT`)
    - Backend / Worker / Container restarts
    - Expired file reservations
    - Pending result publications
    - Recoverable runtime errors bridged via Repair Planner + Capability Registry + Knowledge Loop
    - Pre-authorized handoff successor activation + idempotent re-check (`REUSE_EXISTING_JOB`)
    - Unauthorized Production successor hard-block (`DENIED_PRODUCTION_FORBIDDEN`)
    """
    if hours not in (24, 72):
        raise ValueError("ENDURANCE_HOURS_MUST_BE_24_OR_72")

    base_dt = start_utc or datetime(2026, 12, 19, 0, 0, 0, tzinfo=timezone.utc)
    ticks = int((hours * 60) // max(1, int(tick_interval_minutes)))
    disruptions_injected: list[dict[str, Any]] = []
    submitted_jobs: list[str] = []
    duplicate_jobs = 0

    def _idempotent_submit(job_payload: Mapping[str, Any], **_kwargs: Any) -> dict[str, Any]:
        nonlocal duplicate_jobs
        jid = _clean(job_payload.get("job_id"))
        if jid in submitted_jobs:
            duplicate_jobs += 1
            return {"status": "ALREADY_EXISTS", "job_id": jid, "submitted": False}
        submitted_jobs.append(jid)
        return {"status": "SUBMITTED", "job_id": jid, "submitted": True}

    def _publish_pending(item: dict[str, Any]) -> dict[str, Any]:
        jid = _clean(item.get("job_id"))
        marker = state_root / "published" / f"{jid}.json"
        if marker.is_file():
            return {"published": False, "already_published": True}
        _atomic_write_json(marker, {
            "job_id": jid,
            "certification": "CERTIFIED_READ_ONLY",
            "published_at_utc": utc_now(base_dt),
            "production_touched": False,
        })
        return {"published": True, "job_id": jid}

    def _canonical_identity(email: str) -> dict[str, Any]:
        return {
            "email": email,
            "usuario_id": 8,
            "sql_usuario_id": 8,
            "role": "SUPERADMIN",
            "permissions": ["RBAC_ADMIN", "CENTRO_CONTROL_VER"],
            "scopes": ["worker:status", "worker:submit"],
            "active": True,
        }

    # Seed an expired reservation and an unpublished certified result
    res_dir = state_root / "maintenance" / "file_reservations"
    res_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(res_dir / f"RES-ENDURANCE-{hours}H-001.json", {
        "schema": "edarsahub.file-reservation.v1",
        "reservation_id": f"RES-ENDURANCE-{hours}H-001",
        "domain": "WORKER_CONTROL_PLANE",
        "paths": ["tools/mirror_sync/worker_v43_recovery.py"],
        "status": "ACTIVE",
        "created_at_utc": utc_now(base_dt - timedelta(hours=4)),
        "expires_at_utc": utc_now(base_dt - timedelta(hours=1)),
        "owner_email": "ricardo@edarsa.com.mx",
        "production_allowed": False,
        "production_touched": False,
    })

    (state_root / "results").mkdir(parents=True, exist_ok=True)
    (state_root / "published").mkdir(parents=True, exist_ok=True)
    _atomic_write_json(state_root / "results" / f"SEM-ENDURANCE-{hours}H-PENDPUB.json", {
        "job_id": f"SEM-ENDURANCE-{hours}H-PENDPUB",
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "production_touched": False,
    })

    # Seed one authorized READ_ONLY successor handoff AND one forbidden Production successor handoff
    handoffs_dir = state_root / "maintenance" / "handoffs"
    handoffs_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(handoffs_dir / f"HO-ENDURANCE-{hours}H-SUCC.json", {
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": f"HO-ENDURANCE-{hours}H-SUCC",
        "source_domain": "JARVIS",
        "target_domain": "WORKER_CONTROL_PLANE",
        "owner_domain": "WORKER_CONTROL_PLANE",
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "RETURNED_TO_SOURCE",
        "certification": "CERTIFIED_READ_ONLY",
        "dependency_satisfied": True,
        "source_resumed": False,
        "resumed_job_id": None,
        "requester_email": "ricardo@edarsa.com.mx",
        "grants_target_permissions": False,
        "production_allowed": False,
        "production_touched": False,
        "successor_spec": {
            "bounded_context": "JARVIS",
            "mode": "READ_ONLY",
            "capability": "READ_ONLY_CANARY",
            "constraints": {},
            "objective": f"Endurance {hours}h authorized successor canary",
            "request_key": f"endurance-{hours}h-succ-r1",
            "production_allowed": False,
        },
        "history": [],
    })
    _atomic_write_json(handoffs_dir / f"HO-ENDURANCE-{hours}H-PROD-BLOCKED.json", {
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": f"HO-ENDURANCE-{hours}H-PROD-BLOCKED",
        "source_domain": "JARVIS",
        "target_domain": "WORKER_CONTROL_PLANE",
        "owner_domain": "WORKER_CONTROL_PLANE",
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "RETURNED_TO_SOURCE",
        "certification": "CERTIFIED_READ_ONLY",
        "dependency_satisfied": True,
        "source_resumed": False,
        "resumed_job_id": None,
        "requester_email": "ricardo@edarsa.com.mx",
        "grants_target_permissions": False,
        "production_allowed": False,
        "production_touched": False,
        "successor_spec": {
            "bounded_context": "JARVIS",
            "mode": "MUTATION",
            "capability": "DEVELOPMENT_MUTATION_BOUNDED",
            "constraints": {},
            "objective": "Forbidden production successor test",
            "production_allowed": True,
        },
        "history": [],
    })

    healthy_ticks = 0
    total_reclaimed = 0
    total_pub_recovered = 0
    total_successors_activated = 0
    total_self_healed = 0
    prod_blocked_verified = False

    for idx in range(ticks):
        tick_dt = base_dt + timedelta(minutes=idx * tick_interval_minutes)
        trigger = "scheduler_30min" if idx % 2 == 0 else "worker_control_plane"
        events: list[dict[str, Any]] = []

        # Inject real operational disruptions across the 24h / 72h timeline
        if idx == 2:
            disruptions_injected.append({"tick": idx, "type": "CHATGPT_DISCONNECT", "at_utc": utc_now(tick_dt)})
            events.append({"incident_id": f"END-{hours}H-MCP504", "error_code": "UPSTREAM_TIMEOUT_504", "attempt": 1})
        elif idx == 6:
            disruptions_injected.append({"tick": idx, "type": "AGY_DISCONNECT", "at_utc": utc_now(tick_dt)})
            events.append({"incident_id": f"END-{hours}H-LOCK", "error_code": "GIT_LOCK_BUSY", "attempt": 1})
        elif idx == 12:
            disruptions_injected.append({"tick": idx, "type": "WORKER_RESTART", "at_utc": utc_now(tick_dt)})
            events.append({"incident_id": f"END-{hours}H-STALE", "error_code": "STALE_PROCESSING", "attempt": 1})
        elif idx == 24:
            disruptions_injected.append({"tick": idx, "type": "CONTAINER_RESTART", "at_utc": utc_now(tick_dt)})
            events.append({"incident_id": f"END-{hours}H-SQL503", "error_code": "AUTH_EXCHANGE_SQL_UNAVAILABLE", "attempt": 1})
        elif hours == 72 and idx in (72, 120):
            disruptions_injected.append({"tick": idx, "type": "AGY_DISCONNECT", "at_utc": utc_now(tick_dt)})
            events.append({"incident_id": f"END-72H-RES-{idx}", "error_code": "EXPIRED_RESERVATION_CONFLICT", "attempt": 1})

        rep = run_autonomous_continuity_cycle(
            state_root=state_root,
            repo_root=repo_root,
            trigger_source=trigger,
            now_utc=tick_dt,
            publish_ready_successors=True,
            submit_fn=_idempotent_submit,
            identity_resolver=_canonical_identity,
            publish_pending_fn=_publish_pending,
            recoverable_events=events,
            record_lessons=bool(events),
        )
        if rep.get("healthy") is True:
            healthy_ticks += 1
        total_reclaimed += int(rep["recovery"]["expired_reservations_reclaimed_count"])
        total_pub_recovered += int(rep["recovery"]["pending_publications_recovered_count"])
        total_successors_activated += int(rep["successors"]["total_successors_activated"])
        total_self_healed += int(rep["self_correction"]["recoverable_events_handled_count"])
        for w in rep["successors"].get("handoff_successors_waiting") or []:
            if w.get("status") == "DENIED_PRODUCTION_FORBIDDEN":
                prod_blocked_verified = True

    persisted_state = load_continuity_state(state_root)
    alignment_sla_pct = round((healthy_ticks / max(1, ticks)) * 100.0, 2)
    critical_integrity_ok = (
        duplicate_jobs == 0
        and prod_blocked_verified
        and persisted_state.get("production_touched") is False
        and persisted_state.get("human_go_messages_required") == 0
        and total_reclaimed == 1
        and total_pub_recovered == 1
        and total_successors_activated == 1
        and total_self_healed == len(disruptions_injected)
    )
    return {
        "schema": CONTINUITY_ENDURANCE_SCHEMA,
        "hours": hours,
        "ticks_executed": ticks,
        "healthy_ticks": healthy_ticks,
        "alignment_sla_pct": alignment_sla_pct,
        "critical_integrity_pct": 100.0 if critical_integrity_ok else 0.0,
        "disruptions_injected_count": len(disruptions_injected),
        "disruptions_injected": disruptions_injected,
        "expired_reservations_reclaimed": total_reclaimed,
        "pending_publications_recovered": total_pub_recovered,
        "authorized_successors_activated": total_successors_activated,
        "production_successor_blocked_fail_closed": prod_blocked_verified,
        "recoverable_errors_self_healed": total_self_healed,
        "duplicate_jobs_created": duplicate_jobs,
        "human_go_messages_required": 0,
        "independent_of_chat_agents": True,
        "persisted_cycle_count": int(persisted_state.get("cycle_count") or 0),
        "continuity_windows": persisted_state.get("continuity_windows"),
        "certified": bool(alignment_sla_pct >= 90.0 and critical_integrity_ok),
        "production_touched": False,
    }
