"""P0 Autonomous Operational Continuity Certification Suite (JARVIS / MCP / Universal Worker V4).

Verifies all 10 P0 acceptance criteria end-to-end without mocks as production behavior,
without parallel Workers/queues/Schedulers, and with zero Production mutations:
1. Root cause elimination (no repetitive human GO loop).
2. Recovery of HO-JARVIS-FINMARGENES-DC4DE9EA2C3C5291 & HO-JARVIS-WORKERCONTROLP-D425FD76CD0FCB53.
3. PC01 contract/ownership/RBAC fix (AUTHORIZATION_TEST_PATH_FORBIDDEN) without permission expansion.
4. Persistent recovery of results, drafts, expired reservations, and interrupted jobs.
5. Automatic activation of previously authorized successors (gate_package & handoff successor_spec)
   with fail-closed RBAC and hard Production block.
6. Self-correction integration with Repair Planner, Execution Bridge, Capability Registry, Knowledge Loop.
7. Canonical Control Plane & Scheduler reuse (jarvis_worker_continuity_watchdog).
8. Centro de Control visibility of advances, blockers, and pending authorizations under RBAC.
9. Disconnection (ChatGPT & AGY), restart, concurrency, idempotency, and recovery tests.
10. Independent operational continuity certification over 24h and 72h timelines.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "backend", ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core.scheduler.config import SchedulerConfig
from modules.worker_console import contract as worker_console_contract
from modules.worker_ingress import semantic_capabilities as sem_caps
from tools.mirror_sync import worker_autonomous_continuity as wac
from tools.mirror_sync import worker_control_plane as wcp
from tools.mirror_sync import worker_cross_domain_handoff as wch
from tools.mirror_sync import worker_lifecycle_recovery as wlr
from tools.mirror_sync import worker_repair_auto_loop as wral
from tools.mirror_sync import worker_v43_certification as v43c


def _init_mini_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "HOME": "/root",
        "GIT_AUTHOR_NAME": "EDARSAHUB Test",
        "GIT_AUTHOR_EMAIL": "test@edarsa.local",
        "GIT_COMMITTER_NAME": "EDARSAHUB Test",
        "GIT_COMMITTER_EMAIL": "test@edarsa.local",
    }

    def git(*args: str) -> str:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env)
        return proc.stdout.strip()

    git("init", "-b", "Edarsahub_Desarrollo")
    (repo / "backend" / "modules").mkdir(parents=True, exist_ok=True)
    (repo / "backend" / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "backend" / "modules" / "demo_target.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "backend" / "tests" / "test_demo_target.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "initial")
    head = git("rev-parse", "HEAD")

    qroot = repo / ".git" / "universal-worker-queue"
    for sub in (
        "drafts",
        "results",
        "done",
        "published",
        "preview_validations",
        "maintenance/handoffs",
        "maintenance/file_reservations",
        "maintenance/prepared_changes",
        "maintenance/authorizations",
        "maintenance/consent_requests",
        "maintenance/knowledge_lessons",
    ):
        (qroot / sub).mkdir(parents=True, exist_ok=True)
    return repo, qroot, head


def _canonical_superadmin_resolver(email: str) -> dict:
    return {
        "email": email,
        "usuario_id": 8,
        "sql_usuario_id": 8,
        "role": "SUPERADMIN",
        "permissions": ["RBAC_ADMIN", "CENTRO_CONTROL_VER"],
        "scopes": ["worker:status", "worker:submit"],
        "active": True,
    }


def test_pc01_verification_test_path_allows_legitimate_tests_without_expanding_write_permissions():
    """PC01: resolves AUTHORIZATION_TEST_PATH_FORBIDDEN for legitimate read-only pytest suites
    while preserving strict write isolation and RBAC fail-closed rules."""
    allowed_tests = [
        "backend/tests/test_scheduler_production_wake_contract.py",
        "backend/tests/test_worker_service_credential_exchange_gate2e.py",
        "backend/tests/test_audit_relay_canonical_credentials_contract.py",
        "backend/tests/test_p0_jarvis_worker_autonomous_continuity.py",
        "backend/tests_guardrails/test_no_hardcode_unidades.py",
        "tools/mirror_sync/tests/test_universal_worker_runtime.py",
        "tools/tests/test_worker_mcp_gate2b.py",
    ]
    for tpath in allowed_tests:
        assert sem_caps._dev_validate_verification_test_path(tpath) == tpath

    # Fail-closed: non-test files, migrations, secrets, traversal, or Production scripts remain forbidden
    forbidden_tests = [
        "backend/core/scheduler/scheduler_manager.py",
        "backend/database/migrations/20261201_001_sec_rbac_remote_access_catalog.sql",
        "backend/routes/portal_proveedores.py",
        "backend/.env",
        "backend/tests/.env.py",
        "backend/tests/helper_not_a_test.py",
        "backend/tests/../core/security.py",
        "tools/mirror_sync/worker_control_plane.py",
    ]
    for bad in forbidden_tests:
        with pytest.raises(sem_caps.SemanticCapabilityError):
            sem_caps._dev_validate_verification_test_path(bad)

    # Zero permission expansion: JARVIS does NOT own scheduler files; FIN_MARGENES preserves exact ownership
    assert "backend/core/scheduler/scheduler_manager.py" in sem_caps._dev_context_owned_paths("FIN_MARGENES")
    assert "backend/core/scheduler/config.py" in sem_caps._dev_context_owned_paths("FIN_MARGENES")
    assert "backend/core/scheduler/scheduler_manager.py" not in sem_caps._dev_context_owned_paths("JARVIS")
    with pytest.raises(sem_caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        sem_caps._dev_validate_path("backend/core/scheduler/scheduler_manager.py", context="JARVIS")


def test_readonly_prepared_change_inspection_handoff_is_compatible_and_does_not_stall():
    """PREPARED_CHANGE_LIFECYCLE READ_ONLY inspection actions must resolve as executable, not stall."""
    cases = [
        {"action": "INSPECT_SOURCE_HASHES", "paths": ["backend/core/scheduler/config.py"]},
        {"action": "INSPECT_RESERVATIONS"},
        {"action": "GET"},
    ]
    for constraints in cases:
        res = wch.resolve_compatible_capabilities(
            target_domain="FIN_MARGENES",
            handoff_mode="READ_ONLY",
            requested_capability="PREPARED_CHANGE_LIFECYCLE",
            requested_constraints=constraints,
        )
        assert res["compatible"] is True, constraints
        assert res["executable"] is True, constraints
        assert res["selected_capability"] == "PREPARED_CHANGE_LIFECYCLE"

    # Non-inspection actions (PREPARE/SUBMIT/RELEASE) must NOT be auto-executable in READ_ONLY handoff
    res_mut = wch.resolve_compatible_capabilities(
        target_domain="FIN_MARGENES",
        handoff_mode="READ_ONLY",
        requested_capability="PREPARED_CHANGE_LIFECYCLE",
        requested_constraints={"action": "SUBMIT"},
    )
    assert res_mut["executable"] is False


def _resolve_live_queue_root() -> Path:
    try:
        proc = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, check=False, timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            common = Path(proc.stdout.strip())
            if not common.is_absolute():
                common = (ROOT / common).resolve()
            cand = common / "universal-worker-queue"
            if cand.is_dir():
                return cand
    except Exception:
        pass
    return ROOT / ".git" / "universal-worker-queue"


def test_target_jarvis_handoffs_recovered_and_verified_in_live_state(tmp_path):
    """Hermetic + live verification of HO-JARVIS-FINMARGENES-DC4DE9EA2C3C5291 and HO-JARVIS-WORKERCONTROLP-D425FD76CD0FCB53."""
    # 1. Hermetic Domain 9 verifier test (runs identically in CI, isolated worktrees, and live Preview)
    iso_q = tmp_path / "q"
    (iso_q / "maintenance" / "file_reservations").mkdir(parents=True)
    (iso_q / "maintenance" / "prepared_changes").mkdir(parents=True)
    (iso_q / "published").mkdir(parents=True)
    (iso_q / "published" / "SEM-ISO-1.json").write_text(json.dumps({"job_id": "SEM-ISO-1"}), encoding="utf-8")
    (iso_q / "maintenance" / "file_reservations" / "RES-WORKER_CONTROL-097B20C915F7.json").write_text(json.dumps({
        "schema": "edarsahub.file-reservation.v1",
        "reservation_id": "RES-WORKER_CONTROL-097B20C915F7",
        "domain": "WORKER_CONTROL_PLANE",
        "owner_email": "ricardo@edarsa.com.mx",
        "owner_role": "SUPERADMIN",
        "prepared_id": "PREP-WORKER_CONTROL-7D2B9E7FB45F",
        "created_at_utc": "2026-12-10T04:38:05Z",
        "expires_at_utc": "2026-12-10T08:38:05Z",
        "status": "EXPIRED",
        "paths": ["backend/modules/worker_ingress/semantic_capabilities.py"],
    }), encoding="utf-8")
    (iso_q / "maintenance" / "prepared_changes" / "PREP-WORKER_CONTROL-7D2B9E7FB45F.json").write_text(json.dumps({
        "prepared_id": "PREP-WORKER_CONTROL-7D2B9E7FB45F",
        "status": "EXPIRED",
        "domain": "WORKER_CONTROL_PLANE",
    }), encoding="utf-8")

    iso_ev = {
        "job_id": "SEM-ISO-1",
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "production_touched": False,
    }
    sem_h1 = wch.verify_domain_acceptance_criteria_from_evidence(
        {
            "handoff_id": "HO-JARVIS-FINMARGENES-DC4DE9EA2C3C5291",
            "grants_target_permissions": False,
            "acceptance_criteria": [
                "scheduler_ownership_verified",
                "source_hashes_verified",
                "no_permission_expansion",
                "production_touched_false",
            ],
        },
        iso_ev,
        repo_root=ROOT,
        state_root=iso_q,
    )
    assert sem_h1 is not None and sem_h1["satisfied"] is True

    sem_h2 = wch.verify_domain_acceptance_criteria_from_evidence(
        {
            "handoff_id": "HO-JARVIS-WORKERCONTROLP-D425FD76CD0FCB53",
            "grants_target_permissions": False,
            "requested_constraints": {"reservation_id": "RES-WORKER_CONTROL-097B20C915F7"},
            "acceptance_criteria": [
                "Confirm exact reservation owner, expiry and current lifecycle",
                "Recover existing JARVIS R3 prepared package, no duplicate publication",
                "Resolve reservation exclusively via owner-approved canonical flow",
                "Return verifiable evidence and next safe action",
                "No reserved file modifications, Production changes or premature release",
            ],
        },
        iso_ev,
        repo_root=ROOT,
        state_root=iso_q,
    )
    assert sem_h2 is not None and sem_h2["satisfied"] is True

    res_iso = wlr.inspect_file_reservations(
        reservation_id="RES-WORKER_CONTROL-097B20C915F7",
        state_root=iso_q,
    )
    assert res_iso["found"] is True
    assert res_iso["reservation"]["status"] == "EXPIRED"
    assert res_iso["reservation"]["prepared_package_lifecycle"]["prepared_id"] == "PREP-WORKER_CONTROL-7D2B9E7FB45F"

    # 2. Live Preview queue state check (uses git-common-dir so it works inside worktrees too)
    live_q = _resolve_live_queue_root()
    h1 = wch.load_handoff("HO-JARVIS-FINMARGENES-DC4DE9EA2C3C5291", state_root=live_q)
    h2 = wch.load_handoff("HO-JARVIS-WORKERCONTROLP-D425FD76CD0FCB53", state_root=live_q)
    if h1 is not None and h2 is not None:
        assert h1["lifecycle_state"] == "RETURNED_TO_SOURCE"
        assert h1["dependency_satisfied"] is True
        assert h1["grants_target_permissions"] is False
        assert h1["production_touched"] is False

        assert h2["lifecycle_state"] == "RETURNED_TO_SOURCE"
        assert h2["dependency_satisfied"] is True
        assert h2["grants_target_permissions"] is False
        assert h2["production_touched"] is False


def test_recovery_native_contract_and_unique_attempts(tmp_path, monkeypatch):
    from unittest.mock import create_autospec
    repo, queue, _ = _init_mini_repo(tmp_path)
    at = datetime(2026, 12, 30, 15, tzinfo=timezone.utc)
    args = dict(state_root=queue, repo_root=repo, now_utc=at)
    candidates = [{"job_id": j} for j in ("A", "A", "B", "C")]
    monkeypatch.setattr(wlr, "scan_resumable_concurrency_blocked_objectives", lambda **kw: candidates)
    resume = create_autospec(wlr.resume_authorized_concurrency_blocked_objective)
    monkeypatch.setattr(wlr, "resume_authorized_concurrency_blocked_objective", resume)
    wac.run_persistent_recovery_stage(**args)
    resume.assert_not_called()
    resume.side_effect = [dict(resumed=True, resume_job_id="A-RESUME-1", publication_status="SUBMITTED"),
                          dict(resumed=True, resume_job_id="B-RESUME-1", publication_status="ALREADY_SUBMITTED")]
    result = wac.run_persistent_recovery_stage(**args, auto_resume_concurrency=True)
    assert [c.args[0] for c in resume.call_args_list] == ["A", "B"]
    assert resume.call_args.kwargs["now_epoch"] == at.timestamp()
    assert result["interrupted_jobs_resumed"] == [
        dict(source_job_id="A", resumed_job_id="A-RESUME-1", status="SUBMITTED")]
    resume.side_effect = RuntimeError("private detail")
    result = wac.run_persistent_recovery_stage(**args, auto_resume_concurrency=True, max_resumes_per_cycle=1)
    assert result["concurrency_errors"] == ["RESUME_EXCEPTION"]
    assert result["interrupted_jobs_resumed_count"] == 0


def test_watchdog_gap_peer_is_not_a_watchdog_cycle():
    now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
    rows = [dict(at_utc=wac.utc_now(now - timedelta(minutes=m)), trigger_source="worker_control_plane")
            for m in (65, 15, 0)]
    gap = wac._last_watchdog_gap(rows[:1], {"cycle_history": rows}, now)
    assert gap["control_plane_cycles_in_slot"] == 1
    assert gap["evidence"] == "NO_WATCHDOG_CYCLE_IN_RETAINED_HISTORY"


def test_persistent_recovery_restart_disconnection_and_idempotency(tmp_path):
    """Simulates ChatGPT + AGY disconnection and Worker/Backend restart with persistent state recovery."""
    repo, qroot, _head = _init_mini_repo(tmp_path)
    t0 = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)

    # Seed expired reservation + active reservation + pending publication
    (qroot / "maintenance" / "file_reservations" / "RES-EXP-001.json").write_text(json.dumps({
        "schema": "edarsahub.file-reservation.v1",
        "reservation_id": "RES-EXP-001",
        "domain": "JARVIS",
        "paths": ["backend/modules/demo_target.py"],
        "status": "ACTIVE",
        "created_at_utc": "2026-12-19T08:00:00Z",
        "expires_at_utc": "2026-12-19T11:00:00Z",
        "owner_email": "ricardo@edarsa.com.mx",
        "production_allowed": False,
        "production_touched": False,
    }), encoding="utf-8")
    (qroot / "maintenance" / "file_reservations" / "RES-ACT-001.json").write_text(json.dumps({
        "schema": "edarsahub.file-reservation.v1",
        "reservation_id": "RES-ACT-001",
        "domain": "FIN_MARGENES",
        "paths": ["backend/core/scheduler/config.py"],
        "status": "ACTIVE",
        "created_at_utc": "2026-12-19T11:30:00Z",
        "expires_at_utc": "2026-12-19T15:30:00Z",
        "owner_email": "ricardo@edarsa.com.mx",
        "production_allowed": False,
        "production_touched": False,
    }), encoding="utf-8")
    (qroot / "results" / "SEM-PEND-001.json").write_text(json.dumps({
        "job_id": "SEM-PEND-001",
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "production_touched": False,
    }), encoding="utf-8")

    published_calls: list[str] = []

    def _pub(item):
        jid = item["job_id"]
        published_calls.append(jid)
        (qroot / "published" / f"{jid}.json").write_text(json.dumps({
            "job_id": jid,
            "certification": "CERTIFIED_READ_ONLY",
            "production_touched": False,
        }), encoding="utf-8")
        return {"published": True, "job_id": jid}

    # Cycle 1: before disconnect
    r1 = wac.run_autonomous_continuity_cycle(
        state_root=qroot,
        repo_root=repo,
        trigger_source="worker_control_plane",
        now_utc=t0,
        publish_pending_fn=_pub,
    )
    assert r1["healthy"] is True
    assert r1["recovery"]["expired_reservations_reclaimed_count"] == 1
    assert r1["recovery"]["preserved_active_reservations_count"] == 1
    assert r1["recovery"]["pending_publications_recovered_count"] == 1
    assert published_calls == ["SEM-PEND-001"]

    # Simulate restart / AGY + ChatGPT disconnect -> Cycle 2 reloads from disk and is strictly idempotent
    r2 = wac.run_autonomous_continuity_cycle(
        state_root=qroot,
        repo_root=repo,
        trigger_source="scheduler_jarvis_worker_continuity_watchdog",
        now_utc=t0 + timedelta(minutes=30),
        publish_pending_fn=_pub,
    )
    assert r2["healthy"] is True
    assert r2["cycle_number"] == 2
    assert r2["recovery"]["expired_reservations_reclaimed_count"] == 0
    assert r2["recovery"]["preserved_active_reservations_count"] == 1
    assert r2["recovery"]["pending_publications_recovered_count"] == 0
    assert published_calls == ["SEM-PEND-001"]

    persisted = wac.load_continuity_state(qroot)
    assert persisted["cycle_count"] == 2
    assert persisted["independent_of_chat_agents"] is True
    assert persisted["human_go_messages_required"] == 0
    assert persisted["production_touched"] is False


def test_automatic_authorized_successor_activation_and_fail_closed_guards(tmp_path):
    """Authorized handoff successor activates automatically without human GO; repeat is idempotent;
    Production or unauthorized mutation successors are hard-blocked."""
    repo, qroot, _head = _init_mini_repo(tmp_path)
    t0 = datetime(2026, 12, 19, 14, 0, 0, tzinfo=timezone.utc)

    # 1. Valid pre-authorized READ_ONLY successor
    (qroot / "maintenance" / "handoffs" / "HO-SUCC-OK.json").write_text(json.dumps({
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": "HO-SUCC-OK",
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
            "objective": "Authorized automatic successor",
            "request_key": "auto-succ-ok-r1",
            "production_allowed": False,
        },
        "history": [],
    }), encoding="utf-8")

    # 2. Forbidden Production successor
    (qroot / "maintenance" / "handoffs" / "HO-SUCC-PROD.json").write_text(json.dumps({
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": "HO-SUCC-PROD",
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
            "objective": "Forbidden prod successor",
            "production_allowed": True,
        },
        "history": [],
    }), encoding="utf-8")

    submitted: list[str] = []

    def _submit(job, **_kw):
        submitted.append(job["job_id"])
        return {"status": "SUBMITTED", "job_id": job["job_id"], "submitted": True}

    c1 = wac.run_autonomous_continuity_cycle(
        state_root=qroot,
        repo_root=repo,
        now_utc=t0,
        submit_fn=_submit,
        identity_resolver=_canonical_superadmin_resolver,
    )
    assert c1["successors"]["handoff_successors_activated_count"] == 1
    assert len(submitted) == 1
    waiting_statuses = {w["handoff_id"]: w["status"] for w in c1["successors"]["handoff_successors_waiting"]}
    assert waiting_statuses.get("HO-SUCC-PROD") == "DENIED_PRODUCTION_FORBIDDEN"

    # Idempotency check: second cycle MUST NOT duplicate the already-activated successor
    c2 = wac.run_autonomous_continuity_cycle(
        state_root=qroot,
        repo_root=repo,
        now_utc=t0 + timedelta(minutes=5),
        submit_fn=_submit,
        identity_resolver=_canonical_superadmin_resolver,
    )
    assert c2["successors"]["handoff_successors_activated_count"] == 0
    assert len(submitted) == 1


def test_self_correction_integrates_planner_bridge_registry_and_knowledge_loop(tmp_path):
    """Recoverable errors are self-healed idempotently; non-recoverable or max-retry errors escalate fail-closed."""
    repo, qroot, _head = _init_mini_repo(tmp_path)
    out = wac.run_self_correction_bridge_stage(
        state_root=qroot,
        repo_root=repo,
        recoverable_events=[
            {"incident_id": "INC-LOCK-1", "error_code": "GIT_LOCK_BUSY", "attempt": 1, "domain": "WORKER_CONTROL_PLANE"},
            {"incident_id": "INC-504-1", "error_code": "UPSTREAM_TIMEOUT_504", "attempt": 2, "domain": "JARVIS"},
            {"incident_id": "INC-MAX-1", "error_code": "GIT_LOCK_BUSY", "attempt": 4, "max_retries": 3},
            {"incident_id": "INC-NONREC-1", "error_code": "RBAC_PERMISSION_DENIED", "attempt": 1},
        ],
        record_lessons=True,
    )
    assert out["integrated_components"] == {
        "repair_planner": True,
        "execution_bridge": True,
        "capability_registry": True,
        "knowledge_loop": True,
    }
    assert out["recoverable_events_handled_count"] == 2
    assert out["escalated_events_count"] == 2
    assert out["production_touched"] is False
    # Verify canonical Knowledge Loop includes P0 continuity lesson
    lesson_ids = {l.get("lesson_id") for l in wral.CANONICAL_KNOWLEDGE_LESSONS}
    assert "LESSON-P0-JARVIS-WORKER-AUTONOMOUS-CONTINUITY-NO-GO-LOOP" in lesson_ids


def test_concurrent_continuity_cycles_are_lock_serialized_and_corrupt_free(tmp_path):
    """Concurrent Control Plane + Scheduler invocations serialize cleanly via file lock."""
    repo, qroot, _head = _init_mini_repo(tmp_path)
    results: list[dict] = []
    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        try:
            rep = wac.run_autonomous_continuity_cycle(
                state_root=qroot,
                repo_root=repo,
                trigger_source=f"concurrent_thread_{idx}",
            )
            results.append(rep)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert len(results) == 6
    assert sorted(r["cycle_number"] for r in results) == [1, 2, 3, 4, 5, 6]
    assert wac.load_continuity_state(qroot)["cycle_count"] == 6


def test_canonical_scheduler_control_plane_and_centro_control_visibility():
    """Verifies canonical Scheduler job, Control Plane parity, and Centro de Control READ_ONLY payload."""
    cfg = SchedulerConfig.from_env()
    assert "jarvis_worker_continuity_watchdog" in cfg.jobs
    job_cfg = cfg.jobs["jarvis_worker_continuity_watchdog"]
    assert job_cfg.interval_seconds >= 300
    assert job_cfg.max_instances == 1
    assert job_cfg.coalesce is True

    # Parity between worker_control_plane and bootstrap watchdog identity paths
    assert "tools/mirror_sync/worker_autonomous_continuity.py" in wcp.CONTROL_PLANE_IDENTITY_PATHS
    watchdog_src = (ROOT / "tools" / "bootstrap" / "edarsahub_bootstrap_watchdog.py").read_text(encoding="utf-8")
    assert "tools/mirror_sync/worker_autonomous_continuity.py" in watchdog_src

    # Centro de Control READ_ONLY snapshot exposes autonomous_continuity, pending_authorizations,
    # active_blockers, and recent_advances without touching Production
    snap = worker_console_contract.get_worker_self_healing_snapshot()
    assert "autonomous_continuity" in snap
    assert snap["autonomous_continuity"]["independent_of_chat_agents"] is True
    assert snap["autonomous_continuity"]["scheduler_watchdog_job_id"] == "jarvis_worker_continuity_watchdog"
    assert "pending_authorizations" in snap and isinstance(snap["pending_authorizations"]["items"], list)
    assert "active_blockers" in snap and isinstance(snap["active_blockers"]["items"], list)
    assert "recent_advances" in snap and isinstance(snap["recent_advances"]["recent_certified_handoffs"], list)
    assert snap["production_touched"] is False


@pytest.mark.parametrize("hours", [24, 72])
def test_independent_continuity_endurance_24h_and_72h(tmp_path, hours):
    """Demonstrates independent operational continuity over 24h (48 ticks) and 72h (144 ticks)
    across ChatGPT/AGY disconnects, restarts, faults, and successor chains with zero human GO."""
    repo, qroot, _head = _init_mini_repo(tmp_path)
    cert = wac.run_continuity_endurance_certification(
        hours=hours,
        state_root=qroot,
        repo_root=repo,
    )
    assert cert["certified"] is True
    assert cert["hours"] == hours
    assert cert["ticks_executed"] == (48 if hours == 24 else 144)
    assert cert["alignment_sla_pct"] == 100.0
    assert cert["critical_integrity_pct"] == 100.0
    assert cert["human_go_messages_required"] == 0
    assert cert["independent_of_chat_agents"] is True
    assert cert["duplicate_jobs_created"] == 0
    assert cert["expired_reservations_reclaimed"] == 1
    assert cert["pending_publications_recovered"] == 1
    assert cert["authorized_successors_activated"] == 1
    assert cert["production_successor_blocked_fail_closed"] is True
    assert cert["recoverable_errors_self_healed"] == cert["disruptions_injected_count"]
    assert cert["production_touched"] is False


def _jarvis_v1_request(source="JARVIS"):
    return {
        "objective": "Comprobar el contrato de continuidad con lectura de alcance definido.",
        "bounded_context": source, "mode": "READ_ONLY",
        "capability": "CROSS_DOMAIN_HANDOFF_REGISTER", "request_key": "jarvis-v1-demo-" + source,
        "constraints": {
            "target_domain": "WORKER_CONTROL_PLANE", "auto_dispatch": True,
            "requested_constraints": {
                "paths": ["tools/mirror_sync/worker_autonomous_continuity.py"],
                "search_terms": ["run_autonomous_continuity_cycle"],
            },
        },
    }


@pytest.mark.parametrize("source", ["JARVIS", "COMERCIAL_ANALYTICS", "INVENTARIOS_FISICOS"])
def test_jarvis_v1_native_binding_and_reentry(tmp_path, source):
    repo, root, _ = _init_mini_repo(tmp_path)
    published = []

    def publish(job, **kwargs):
        assert job["mode"] == "READ_ONLY" and job["actions"] == []
        assert job["production_allowed"] is False
        assert job["checks"][0]["type"] == "repository_contract_audit"
        published.append(job["job_id"])
        return {"status": "SUBMITTED", "job_id": job["job_id"]}

    kwargs = dict(state_root=root, repo_root=repo, submit_fn=publish,
                  identity_resolver=_canonical_superadmin_resolver)
    item = wch.register_cross_domain_handoff(
        _jarvis_v1_request(source), current_user=_canonical_superadmin_resolver("tester@example.org"), **kwargs,
    )
    hid = item["handoff_id"]
    assert not published
    assert not wch.reconcile_cross_domain_handoffs(**kwargs, max_dispatches=0)["dispatched_this_cycle"]
    first = wch.reconcile_cross_domain_handoffs(**kwargs)
    assert not first["isolated_errors"]
    assert first["dispatched_this_cycle"] == [hid]
    assert not wch.reconcile_cross_domain_handoffs(**kwargs)["dispatched_this_cycle"]
    record = wch.load_handoff(hid, state_root=root)
    assert published == [record["resolution_job_id"]]
    assert record["requested_capability"] == "REPOSITORY_CONTRACT_AUDIT_BOUNDED"
    assert record["dependency_satisfied"] is False
    assert wch._compact_handoff_view(record)["jarvis_plan"]["action"] == "FOLLOW_EXISTING_RESULT"
    adoption = wch.summarize_handoffs_for_domain(source, state_root=root)["jarvis_adoption"]
    assert adoption["native_dispatches"] == 1
    assert adoption["native_certified_returns"] == 0
    assert adoption["native_source_resumptions"] == 0


def test_jarvis_v1_does_not_infer_permission_from_text_or_audit(tmp_path, monkeypatch):
    from tools.mirror_sync import worker_v43_coordination as coordination

    repo, root, _ = _init_mini_repo(tmp_path)
    record = {
        "target_domain": "JARVIS", "owner_domain": "JARVIS",
        "source_objective": "Auditoría SQL y coordinación transversal",
        "handoff_mode": "READ_ONLY", "lifecycle_state": "QUEUED_IN_TARGET_DOMAIN",
        "production_touched": False, "production_allowed": False, "grants_target_permissions": False,
        "auto_dispatch": True, "acceptance_criteria": wch._normalize_acceptance_criteria(None),
        "compatible_capabilities": wch.resolve_compatible_capabilities(
            target_domain="JARVIS")["compatible_capabilities"],
        "requested_constraints": _jarvis_v1_request()["constraints"]["requested_constraints"],
    }
    assert wch._jarvis_plan(record)["action"] == "VALIDATE_READONLY_BINDING"
    for override in (
        {"auto_dispatch": False}, {"production_allowed": True}, {"handoff_mode": "MUTATION"},
        {"grants_target_permissions": True}, {"requested_constraints": {}},
        {"lifecycle_state": "SUPERSEDED"}, {"lifecycle_state": "BLOCKED_CYCLE"},
        {"requires_human_intervention": True}, {"resolution_job_id": "ALREADY-ACTIVE"},
        {"requested_constraints": {"profile_code": "ANY"}}, {"successor_spec": {"mode": "MUTATION"}},
        {"semantic_validation": {"satisfied": False}}, {"acceptance_criteria": ["three_menu_parity_verified"]},
    ):
        assert wch._jarvis_plan({**record, **override})["action"] != "VALIDATE_READONLY_BINDING"
    def unavailable(*args):
        raise RuntimeError("unavailable")
    monkeypatch.setattr(coordination, "plan_jarvis_handoff", unavailable)
    assert wch._jarvis_plan(record)["action"] == "PLANNER_UNAVAILABLE"
    assert wac.run_autonomous_continuity_cycle(
        state_root=root, repo_root=repo, publish_ready_successors=False,
    )["production_touched"] is False


def test_jarvis_v1_denies_revoked_dispatch_identity(tmp_path):
    repo, root, _ = _init_mini_repo(tmp_path)
    def never(*args, **kwargs):
        pytest.fail("no publication with invalid authority")
    item = wch.register_cross_domain_handoff(
        _jarvis_v1_request(), current_user=_canonical_superadmin_resolver("tester@example.org"),
        state_root=root, repo_root=repo, submit_fn=never,
    )
    out = wch.reconcile_cross_domain_handoffs(
        state_root=root, repo_root=repo, submit_fn=never,
        identity_resolver=lambda email: {"active": False, "email": email},
    )
    assert out["isolated_errors"] and not out["dispatched_this_cycle"]
    assert not wch.load_handoff(item["handoff_id"], state_root=root).get("resolution_job_id")


def test_jarvis_v1_signed_package_signature_and_exact_count(tmp_path, monkeypatch):
    from unittest.mock import create_autospec

    repo, root, _ = _init_mini_repo(tmp_path)
    auth = {"authorization_id": "GO-SIGNED-DEMO", "production_allowed": False,
            "package_execution_enabled": True, "gate_package": {"chain_id": "DEMO"},
            "scope": {"domains": ["JARVIS"]}}
    monkeypatch.setattr(wlr, "list_active_gate_authorizations", lambda **kwargs: [auth])
    advance = create_autospec(wlr.advance_signed_gate_package)
    monkeypatch.setattr(wlr, "advance_signed_gate_package", advance)
    kwargs = dict(state_root=root, repo_root=repo, submit_fn=pytest.fail)
    advance.return_value = {"action": "READY", "published": False}
    probe = wac.run_authorized_successor_activation_stage(**kwargs, publish_ready=False)
    assert not probe["total_successors_activated"]
    assert advance.call_args.kwargs["domain"] == "JARVIS"
    assert advance.call_args.kwargs["publish_enabled"] is False
    assert advance.call_args.kwargs["publisher_fn"] is pytest.fail
    advance.return_value = {"action": "PUBLISHED", "status": "SUBMITTED", "job_id": "ONLY-ONE",
                            "authorization_id": auth["authorization_id"], "published": True,
                            "duplicate_prevented": False, "production_touched": False}
    real = wac.run_authorized_successor_activation_stage(**kwargs)
    assert real["gate_package_successors_activated"][0]["published_jobs"] == ["ONLY-ONE"]
    advance.return_value = {"action": "WAIT", "status": "EXISTS", "published": False}
    assert not wac.run_authorized_successor_activation_stage(**kwargs)["total_successors_activated"]
    auth["scope"]["domains"].append("ANOTHER")
    assert not wac.run_authorized_successor_activation_stage(**kwargs)["total_successors_activated"]
    assert advance.call_count == 3


def test_jarvis_v1_reuses_control_plane_report_without_resubmission(tmp_path, monkeypatch):
    repo, root, _ = _init_mini_repo(tmp_path)
    def never(*args, **kwargs):
        pytest.fail("second reconciliation is forbidden")
    monkeypatch.setattr(wch, "reconcile_cross_domain_handoffs", never)
    result = wac.run_autonomous_continuity_cycle(
        state_root=root, repo_root=repo, reconcile_handoffs=True,
        reconciled_handoffs={"returned_this_cycle": ["HO-A", "HO-A"], "isolated_errors": [{"error": "failed"}]},
    )
    assert result["handoff_reconcile_returned_count"] == 1
    assert result["healthy"] is False
    assert wac.load_continuity_state(root)["totals"]["handoffs_returned_certified"] == 1
    assert result["continuity_windows"]["24h"]["cycles_with_work"] == 1


def test_jarvis_v1_empty_window_does_not_prove_work():
    window = wac._compute_window_telemetry([], window_hours=72, now_dt=datetime.now(timezone.utc))
    assert window["observation_status"] == "NO_SAMPLES" and window["sla_pct"] == 0.0
    assert window["cycles_with_work"] == 0
    assert window["handoffs_returned_certified"] == 0


def test_jarvis_v1_generic_pass_cannot_count_as_domain_return(tmp_path, monkeypatch):
    repo, root, _ = _init_mini_repo(tmp_path)
    record = {
        "schema": wch.SCHEMA_HANDOFF, "handoff_id": "HO-SEMANTIC-GAP",
        "resolution_job_id": "DEMO-RESULT", "source_domain": "COMERCIAL_ANALYTICS",
        "target_domain": "JARVIS", "owner_domain": "JARVIS", "handoff_mode": "READ_ONLY",
        "acceptance_criteria": ["three_menu_parity_verified", "production_touched_false"],
        "lifecycle_state": "IN_PROGRESS", "grants_target_permissions": False,
        "production_allowed": False, "production_touched": False, "history": [],
    }
    wch.save_handoff(record, state_root=root)
    evidence = {"job_id": "DEMO-RESULT", "certification": "CERTIFIED_READ_ONLY",
                "status": "READ_ONLY_COMPLETE", "tests": "PASS", "quality_gate": "PASS",
                "production_touched": False}
    monkeypatch.setattr(wch, "_verify_terminal_result_certification", lambda *a, **kw: evidence)
    monkeypatch.setattr(wch, "verify_domain_acceptance_criteria_from_evidence", lambda *a, **kw: None)
    out = wch.reconcile_cross_domain_handoffs(state_root=root, repo_root=repo, submit_fn=pytest.fail)
    assert out["isolated_errors"] == [] and out["returned_this_cycle"] == []
    assert out["jarvis_pending_by_action"] == {"REQUIRE_DOMAIN_EVIDENCE": 1}
    assert wch.load_handoff("HO-SEMANTIC-GAP", state_root=root)["dependency_satisfied"] is False


def test_jarvis_retains_72h_beyond_raw_limit_without_double_counting():
    end = datetime(2026, 1, 5, tzinfo=timezone.utc)
    history = []
    for n in range(72 * 240 + 1):
        dt = end - timedelta(seconds=n * 15)
        history.append({"at_utc": wac.utc_now(dt), "healthy": n != 4000,
                        "verified_returns": int(n in (200, 4000, 13000)),
                        "successors_activated": int(n in (200, 3000))})
    history.reverse()
    older = wac._compact_evicted_cycles(history, [], now_dt=end)
    raw = history[-wac.MAX_HISTORY_ENTRIES:]
    assert len(older) <= 72 * 12 + 1
    reloaded = wac._compact_evicted_cycles(raw, json.loads(json.dumps(older)), now_dt=end)
    assert older == reloaded
    for hours, returns in ((24, 2), (72, 3)):
        window = wac._compute_window_telemetry(raw, window_hours=hours, now_dt=end, older_cycles=reloaded)
        assert window["span_hours"] == hours and window["cycles"] == hours * 240 + 1
        assert window["healthy_cycles"] == window["cycles"] - 1
        assert window["handoffs_returned_certified"] == returns
        assert window["cycles_with_work"] == returns + 1
        assert window["max_gap_seconds"] == 15 and not window["excluded_boundary_cycles"]


def test_jarvis_conservative_boundary_and_missing_history():
    end = datetime(2026, 1, 5, 0, 1, tzinfo=timezone.utc)
    cutoff = int((end - timedelta(hours=72)).timestamp())
    older = [[cutoff - 60, cutoff + 10, 2, 2, 1, 1, 70],
             [cutoff - 200, cutoff - 200, 1, 1, 1, 1, 0],
             ["corrupt"], [cutoff, cutoff, 1, 2, 0, 0, 0]]
    kept = wac._compact_evicted_cycles([], older, now_dt=end)
    assert kept == older[:1]
    window = wac._compute_window_telemetry([], window_hours=72, now_dt=end, older_cycles=kept)
    assert window["excluded_boundary_cycles"] == 2
    assert window["observation_status"] == "NO_SAMPLES"
    assert window["cycles_with_work"] == window["handoffs_returned_certified"] == 0
    assert wac._compact_evicted_cycles([], kept, now_dt=end + timedelta(minutes=5)) == []


def test_jarvis_native_attribution_checks_domain_job_and_evidence():
    end = datetime(2026, 1, 5, tzinfo=timezone.utc)
    jid = "TEST-ONLY-1"
    cert = "CERTIFIED_READ_ONLY"
    dispatch = {"event": "DISPATCHED", "at_utc": wac.utc_now(end - timedelta(hours=30)),
                "resolution_job_id": jid, "auto_dispatch": True,
                "details": {"job_id": jid, "jarvis_binding": True, "publication_status": "SUBMITTED"}}
    result = {"event": "RETURNED_CERTIFIED_TO_SOURCE", "at_utc": wac.utc_now(end - timedelta(hours=2)),
              "resolution_job_id": jid, "details": {"resolution_job_id": jid, "certification": cert}}
    h = {"source_domain": "JARVIS", "target_domain": "WORKER_CONTROL_PLANE", "handoff_id": "HO-ONE",
         "production_allowed": False, "production_touched": False, "grants_target_permissions": False,
         "dependency_satisfied": True, "lifecycle_state": "RETURNED_TO_SOURCE", "resolution_job_id": jid,
         "history": [dispatch, result], "certification": cert,
         "evidence_link": {"resolution_job_id": jid, "acceptance_criteria_verified": True,
                           "production_touched": False, "certification": cert}}
    def observe(records, domain="JARVIS"):
        return wch._jarvis_domain_adoption(records, domain, now_dt=end)
    out = observe([h, h])
    assert out["handoffs"] == out["native_dispatches"] == out["native_certified_returns"] == 1
    assert out["native_source_resumptions"] == 0
    assert out["windows"]["24h"] == {"native_dispatches": 0, "native_certified_returns": 1}
    assert out["windows"]["72h"] == {"native_dispatches": 1, "native_certified_returns": 1}
    assert observe([h], "COMERCIAL_ANALYTICS")["handoffs"] == 0
    for bad in ({"resolution_job_id": "OTHER"}, {"history": [result]}, {"history": [result, dispatch]},
                {"production_touched": True}, {"dependency_satisfied": False},
                {"evidence_link": {**h["evidence_link"], "acceptance_criteria_verified": False}},
                {"history": [{**dispatch, "details": {**dispatch["details"], "publication_status": "EXISTS"}}, result]},
                {"history": [{**dispatch, "details": {**dispatch["details"], "jarvis_binding": False}}, result]}):
        assert observe([{**h, **bad}])["native_certified_returns"] == 0
    assert observe([{**h, "history": []}])["verified_returns"] == 1


def test_jarvis_passive_notice_receipt_does_not_execute_or_certify(tmp_path):
    repo, root, _ = _init_mini_repo(tmp_path)
    req = _jarvis_v1_request()
    req["objective"] = "Notificación de coordinación transversal para adoptar el contrato vigente."
    req["constraints"] = {"target_domain": "WORKER_CONTROL_PLANE", "auto_dispatch": False,
                          "acceptance_criteria": ["production_touched_false"]}
    kwargs = dict(state_root=root, repo_root=repo, submit_fn=pytest.fail,
                  identity_resolver=_canonical_superadmin_resolver)
    item = wch.register_cross_domain_handoff(
        req, current_user=_canonical_superadmin_resolver("tester@example.org"), **kwargs)
    hid = item["handoff_id"]
    initial = wch.load_handoff(hid, state_root=root)
    assert wch._is_passive_notice(initial)
    for override in ({"auto_dispatch": True}, {"source_job_id": "ACTIVE-JOB"},
                     {"requested_capability": "WORKER_RESULT_DETAIL_READ"}, {"successor_spec": {"ready": True}},
                     {"acceptance_criteria": ["parity"]}, {"authorization_ref": "PENDING"},
                     {"production_allowed": True}, {"lifecycle_state": "BLOCKED_POLICY"},
                     {"source_objective": "Completar el trabajo funcional pendiente."}):
        assert not wch._is_passive_notice({**initial, **override})
    first = wch.reconcile_cross_domain_handoffs(**kwargs)
    assert first["returned_this_cycle"] == first["dispatched_this_cycle"] == first["isolated_errors"] == []
    notice = wch.load_handoff(hid, state_root=root)
    assert notice["lifecycle_state"] == "ACKNOWLEDGED_NON_BLOCKING"
    assert notice["certification"] == "NOT_CERTIFIED" and notice["dependency_satisfied"] is False
    assert notice["resolution_job_id"] is None and notice["production_touched"] is False
    wch.reconcile_cross_domain_handoffs(**kwargs)
    assert wch.load_handoff(hid, state_root=root) == notice


@pytest.mark.parametrize("target", ["JARVIS", "WORKER_CONTROL_PLANE"])
def test_scoped_semantic_owner_claim_does_not_redispatch_or_close(tmp_path, monkeypatch, target):
    from concurrent.futures import ThreadPoolExecutor

    assert "assign_semantic_owner" in sem_caps._CROSS_DOMAIN_HANDOFF_ALLOWED_CONSTRAINTS
    actor = {"email": "reviewer@example.invalid", "active": True, "role": "admin"}
    hid, jid, dep = "HO-OWNER-CASE", "JOB-OWNER-CASE", "DEP-OWNER-CASE"
    cap = "REPOSITORY_CONTRACT_AUDIT_BOUNDED"
    proof = dict(job_id=jid, status="READ_ONLY_COMPLETE", certification="CERTIFIED_READ_ONLY",
                 tests="PASS", quality_gate="PASS", production_touched=False)
    (tmp_path / "results").mkdir()
    result_file = tmp_path / "results" / f"{jid}.json"
    result_file.write_text(json.dumps({"scheduling": {"bounded_context": target}}), encoding="utf-8")
    monkeypatch.setattr(wch, "_verify_terminal_result_certification",
                        lambda job_id, **kw: dict(proof) if job_id == jid else None)
    rec = dict(schema=wch.SCHEMA_HANDOFF, source_domain="ARQ_COMMITS", owner_domain=target,
               target_domain=target, dependency_id=dep, handoff_id=hid, resolution_job_id=jid,
               request_key="OWNER-REUSE-R1", payload_fingerprint="1" * 64, handoff_mode="READ_ONLY",
               risk_level="LOW", lifecycle_state="ESCALATED_HUMAN_REQUIRED", has_executor=False,
               executor_status="SEMANTIC_BLOCKER", exception_code="HANDOFF_SEMANTIC_CRITERIA_UNMET",
               requested_capability=cap, requested_constraints={
                   "paths": ["tools/mirror_sync/worker_cross_domain_handoff.py"],
                   "search_terms": ["validate_handoff_constraints"]},
               compatible_capabilities=[dict(code=cap, modes=["READ_ONLY"])],
               source_resumed=False, dependency_satisfied=False, production_allowed=False,
               production_touched=False, grants_target_permissions=False, auto_dispatch=True,
               requires_human_intervention=True, acceptance_criteria=["domain_proof"],
               evidence_link=dict(proof, resolution_job_id=jid, acceptance_criteria_verified=False),
               semantic_validation=dict(satisfied=False, unmet_criteria=["domain_proof"]))
    wch.save_handoff(rec, state_root=tmp_path)
    other = dict(rec, handoff_id="HO-UNRELATED", request_key="OTHER-REUSE-R1")
    wch.save_handoff(other, state_root=tmp_path)
    c = dict(target_domain=target, existing_handoff_id=hid, resolution_job_id=jid,
             dependency_id=dep, assign_semantic_owner=True)
    req = dict(objective="Claim a single pending domain resolution without dispatch.",
               mode="READ_ONLY", bounded_context=target, capability="CROSS_DOMAIN_HANDOFF_REGISTER",
               request_key=rec["request_key"], constraints=c)

    def claim(request=req, user=actor):
        return wch.register_cross_domain_handoff(
            request, current_user=user, state_root=tmp_path, submit_fn=pytest.fail,
        )

    checked = wch.validate_handoff_constraints(req, current_user=actor, state_root=tmp_path, dry_run=True)
    assert checked["pending_update"] and not checked["duplicate"]
    # A matching publication can arrive after the initial canonical evidence.
    ts = "2026-01-01T00:00:00Z"
    late = dict(proof, completed_at_utc=ts, certification_source="PUBLISHED_MARKER",
                published_result_commit="a" * 40)
    saved = dict(rec["evidence_link"], completed_at_utc=ts,
                 certification_source="CANONICAL_RESULT", published_result_commit=None)
    with monkeypatch.context() as patch:
        patch.setattr(wch, "_verify_terminal_result_certification", lambda *args, **kw: late)
        wch.save_handoff(dict(rec, evidence_link=saved), state_root=tmp_path)
        assert wch.validate_handoff_constraints(req, current_user=actor, state_root=tmp_path, dry_run=True)["pending_update"]
        for delta in (dict(published_result_commit="b"*40), dict(completed_at_utc=None),
                      dict(certification_source="PUBLISHED_MARKER"), dict(commit_sha="c"*40)):
            wch.save_handoff(dict(rec, evidence_link={**saved, **delta}), state_root=tmp_path)
            with pytest.raises(wch.HandoffSecurityError, match="HANDOFF_TERMINAL_CERTIFICATION_INVALID"):
                wch.validate_handoff_constraints(req, current_user=actor, state_root=tmp_path, dry_run=True)
        wch.save_handoff(rec, state_root=tmp_path)
    assert wch.load_handoff(hid, state_root=tmp_path) == rec
    for field, value in (("assign_semantic_owner", 1), ("resolution_job_id", "JOB-OTHER"),
                         ("dependency_id", "DEP-OTHER"), ("auto_dispatch", True),
                         ("target_domain", "OTHER_DOMAIN"), ("semantic_assessment", {"satisfied": True})):
        with pytest.raises(wch.HandoffError):
            claim(dict(req, constraints={**c, field: value}))
    with pytest.raises(wch.HandoffError):
        claim(user={"email": actor["email"], "permissions": ["worker:status"]})
    with pytest.raises(wch.HandoffError):
        claim(dict(req, mode="MUTATION"))
    with pytest.raises(wch.HandoffError):
        claim(dict(req, request_key="OWNER-NEW-KEY"))
    result_file.write_text(json.dumps({"scheduling": {"bounded_context": "OTHER_DOMAIN"}}), encoding="utf-8")
    with pytest.raises(wch.HandoffError):
        claim()
    result_file.write_text(json.dumps({"scheduling": {"bounded_context": target}}), encoding="utf-8")
    for changes in (dict(risk_level="HIGH"), dict(grants_target_permissions=True),
                    dict(dependency_satisfied=True), dict(assigned_executor="other"),
                    dict(semantic_validation={"satisfied": True}), dict(successor_spec={"id": "other"})):
        wch.save_handoff({**rec, **changes}, state_root=tmp_path)
        with pytest.raises(wch.HandoffError):
            claim()
    if target == "WORKER_CONTROL_PLANE":
        legacy_cap = "PREPARED_CHANGE_LIFECYCLE"
        proof["published_result_commit"] = "a" * 40
        legacy = dict(rec, auto_dispatch=False, requested_capability=None, requested_constraints={},
                      assigned_capability=legacy_cap, evidence_link=dict(rec["evidence_link"], **proof),
                      assigned_executor=f"universal-worker-v4:{target}:SEMANTIC_RESOLUTION_OWNER",
                      history=[dict(event="SEMANTIC_BLOCKER_OWNER_ASSIGNED", at_utc=wch.utc_now(),
                                    resolution_job_id=jid, details=dict(target_domain=target,
                                    assigned_capability=legacy_cap, dependency_satisfied_preserved=False))])
        for invalid in (dict(history=[]), dict(auto_dispatch=True), dict(assigned_executor="foreign"),
                        dict(requested_constraints={"action": "SUBMIT"}), dict(assigned_capability=cap)):
            wch.save_handoff({**legacy, **invalid}, state_root=tmp_path)
            with pytest.raises(wch.HandoffError):
                claim()
        wch.save_handoff(legacy, state_root=tmp_path)
        assert claim()["status"] == "ASSIGNED_PENDING_TARGET_DELIVERY"
        assert claim()["status"] == "EXISTS"
        restored = wch.load_handoff(hid, state_root=tmp_path)
        assert restored["assigned_capability"] == legacy_cap and restored["requested_capability"] is None
        assert restored["requires_human_intervention"] and not restored["dependency_satisfied"]
        assert not restored["source_resumed"] and not restored["auto_dispatch"]
        proof.pop("published_result_commit")
    wch.save_handoff(dict(rec, history=[{"event": "CONCURRENT_EDIT"}]), state_root=tmp_path)
    with pytest.raises(wch.HandoffConflictError):
        wch._commit_semantic_owner_request(req, checked, current_user=actor, state_root=tmp_path, now_utc=None)
    wch.save_handoff(rec, state_root=tmp_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: claim()["status"], range(2)))
    assert sorted(outcomes) == ["ASSIGNED_PENDING_TARGET_DELIVERY", "EXISTS"]
    saved = wch.load_handoff(hid, state_root=tmp_path)
    assert saved["assigned_executor"] == f"universal-worker-v4:{target}:SEMANTIC_RESOLUTION_OWNER"
    assert saved["has_executor"] and saved["assigned_capability"] == cap
    assert sum(x["event"] == "SEMANTIC_BLOCKER_OWNER_ASSIGNED" for x in saved["history"]) == 1
    assert claim()["status"] == "EXISTS" and wch.load_handoff(hid, state_root=tmp_path) == saved
    for k, v in rec.items():
        if k not in {"has_executor", "executor_status"}:
            assert saved[k] == v
    assert wch.load_handoff(other["handoff_id"], state_root=tmp_path) == other
    # Domain delivery can preserve the identical owner after a fresh unsatisfied assessment.
    retained = dict(rec, assigned_executor=saved["assigned_executor"], assigned_capability=cap,
                    semantic_validation=dict(rec["semantic_validation"], capability_used=cap))
    wch.save_handoff(retained, state_root=tmp_path)
    assert claim()["status"] == "ASSIGNED_PENDING_TARGET_DELIVERY"
    assert claim()["status"] == "EXISTS"
    missing = dict(retained, assigned_capability=None, requires_human_intervention=True)
    for delta in (dict(assigned_executor="foreign"), dict(requires_human_intervention=False),
                  dict(semantic_validation=rec["semantic_validation"])):
        wch.save_handoff({**missing, **delta}, state_root=tmp_path)
        with pytest.raises(wch.HandoffConflictError, match="HANDOFF_OWNER_CONFLICT"):
            claim()
    wch.save_handoff(missing, state_root=tmp_path)
    assert claim()["status"] == "ASSIGNED_PENDING_TARGET_DELIVERY"
    assert claim()["status"] == "EXISTS"
    restored_null = wch.load_handoff(hid, state_root=tmp_path)
    assert restored_null["assigned_capability"] == cap and restored_null["has_executor"]
    assert restored_null["resolution_job_id"] == jid and not restored_null["dependency_satisfied"]
    assert restored_null["requires_human_intervention"] and not restored_null["source_resumed"]
    old_cap = "WORKER_RESULT_SEMANTIC_EXTRACT"
    prior = dict(resolution_job_id="JOB-OLD", previous_capability=old_cap,
                 exception_code="HANDOFF_SEMANTIC_CRITERIA_UNMET",
                 evidence_link=dict(resolution_job_id="JOB-OLD", acceptance_criteria_verified=False,
                                    production_touched=False))
    changed = dict(retained, assigned_capability=old_cap, prior_insufficient_resolutions=[prior])
    for altered in (dict(assigned_executor="other"), dict(assigned_capability="UNRELATED"),
                    dict(prior_insufficient_resolutions=[]), dict(semantic_validation=rec["semantic_validation"]),
                    dict(prior_insufficient_resolutions=[dict(prior, resolution_job_id=jid)]),
                    dict(prior_insufficient_resolutions=[dict(prior, evidence_link={})])):
        wch.save_handoff({**changed, **altered}, state_root=tmp_path)
        with pytest.raises(wch.HandoffConflictError, match="HANDOFF_OWNER_CONFLICT"):
            claim()
    wch.save_handoff(changed, state_root=tmp_path)
    assert claim()["status"] == "ASSIGNED_PENDING_TARGET_DELIVERY"
    result = wch.load_handoff(hid, state_root=tmp_path)
    assert result["has_executor"] and result["assigned_capability"] == cap
    assert result["resolution_job_id"] == jid and result["assigned_executor"] == saved["assigned_executor"]
    assert result["semantic_validation"] == changed["semantic_validation"] and not result["dependency_satisfied"]
    assert result["prior_insufficient_resolutions"] == [prior] and result["requires_human_intervention"]
    assert wch.load_handoff(other["handoff_id"], state_root=tmp_path) == other


@pytest.mark.parametrize("target", ["JARVIS", "WORKER_CONTROL_PLANE"])
def test_native_assignment_watchdog_is_bound_and_read_only(tmp_path, target):
    repo, root, _ = _init_mini_repo(tmp_path)
    at = datetime.now(timezone.utc).replace(microsecond=0)
    jid, hid = "JOB-WATCH-01", "HO-WATCH-01"
    cap = "REPOSITORY_CONTRACT_AUDIT_BOUNDED"
    criteria = (["event_and_30min_checks_planned", "critical_integrity_fail_closed"]
                if target == "JARVIS" else ["sovereignty_owner_verified", "existing_handoffs_reconciled",
                                           "autonomous_continuity_plan_prepared"])
    record = dict(schema=wch.SCHEMA_HANDOFF, source_domain="ARQ_COMMITS", target_domain=target,
                  owner_domain=target, handoff_id=hid, dependency_id="DEP-WATCH-01", resolution_job_id=jid,
                  request_key="REQ-WATCH-01", payload_fingerprint="1" * 64, handoff_mode="READ_ONLY",
                  risk_level="LOW", production_allowed=False, production_touched=False,
                  grants_target_permissions=False, dependency_satisfied=False, source_resumed=False,
                  has_executor=True, assigned_executor=f"universal-worker-v4:{target}:SEMANTIC_RESOLUTION_OWNER",
                  assigned_capability=cap, requested_capability=cap, acceptance_criteria=criteria,
                  lifecycle_state="ESCALATED_HUMAN_REQUIRED", executor_status="ASSIGNED_PENDING_TARGET_DELIVERY",
                  exception_code="HANDOFF_SEMANTIC_CRITERIA_UNMET", requires_human_intervention=True,
                  semantic_validation=dict(satisfied=False, unmet_criteria=criteria[:1]),
                  evidence_link=dict(resolution_job_id=jid, status="READ_ONLY_COMPLETE",
                                     certification="CERTIFIED_READ_ONLY", published_result_commit="2" * 40,
                                     quality_gate="PASS", tests="PASS", production_touched=False,
                                     acceptance_criteria_verified=False),
                  history=[dict(event="SEMANTIC_BLOCKER_OWNER_ASSIGNED", resolution_job_id=jid,
                                at_utc=wch.utc_now())])
    wch.save_handoff(record, state_root=root)
    key = wch._jarvis_monitor_key(record)
    assert key and len(key) == 64
    from copy import deepcopy
    from unittest.mock import patch

    for marker, retained in (("2" * 40, True), ("3" * 40, False)):
        sample = deepcopy(record)
        proof = dict(record["evidence_link"], job_id=jid, published_result_commit=marker)
        assessment = dict(record["semantic_validation"], resolution_stage="BLOCKER_IDENTIFIED_EVIDENCE_CERTIFIED")
        with patch.object(wch, "evaluate_handoff_semantic_satisfaction", return_value=assessment), \
                patch.object(wch, "save_handoff"):
            result = wch.return_certified_handoff_to_source(
                sample, certified_evidence=proof, semantic_assessment=assessment, capability_used=cap, state_root=root)
        assert result["has_executor"] is retained
        assert not result["dependency_satisfied"] and result["requires_human_intervention"]
        assert wch._jarvis_monitor_key(result) == (key if retained else None)
    ambiguous = deepcopy(record)
    ambiguous["history"].append(dict(record["history"][0]))
    assert wch._jarvis_monitor_key(ambiguous) is None
    if target == "JARVIS":
        owner = dict(record["history"][0], lifecycle_state=record["lifecycle_state"], requested_capability=cap,
                     details=dict(target_domain=target, assigned_capability=cap, dependency_satisfied_preserved=False))
        blocked = dict(owner, event="SEMANTIC_VALIDATION_UNSATISFIED", at_utc="2025-01-01T01:00:00Z",
                       details=dict(resolution_job_id=jid, exception_code="HANDOFF_SEMANTIC_CRITERIA_UNMET"))
        first = dict(owner, at_utc="2025-01-01T00:00:00Z")
        fresh = dict(owner, at_utc="2025-01-01T02:00:00Z")
        epoch = dict(record, history=[first, blocked, fresh])
        current_key = wch._jarvis_monitor_key(epoch)
        assert current_key and current_key != wch._jarvis_monitor_key(dict(record, history=[first]))
        assert current_key == wch._jarvis_monitor_key(dict(record, history=[fresh]))
        for bad in ([first, fresh], [first, blocked, first], [first, blocked, fresh, blocked],
                    [first, dict(blocked, resolution_job_id="OTHER"), fresh],
                    [first, dict(blocked, details=dict(blocked["details"], assignment_preserved=True)), fresh],
                    [first, blocked, dict(fresh, details={})]):
            assert wch._jarvis_monitor_key(dict(record, history=bad)) is None
    for change in (dict(grants_target_permissions=True), dict(production_touched=True),
                   dict(source_resumed=True), dict(assigned_executor="other"), dict(history=[]),
                   dict(resolution_job_id="JOB-OTHER"), dict(dependency_satisfied=True)):
        assert wch._jarvis_monitor_key({**record, **change}) is None
    report = wch.reconcile_cross_domain_handoffs(state_root=root, repo_root=repo, submit_fn=pytest.fail)
    assert report["jarvis_observation_keys"] == [key] and report["returned_this_cycle"] == []
    assert not report["dispatched_this_cycle"] and not report["isolated_errors"]
    args = dict(state_root=root, repo_root=repo, submit_fn=pytest.fail, now_utc=at)
    wac.run_autonomous_continuity_cycle(**args, reconciled_handoffs=report)
    watch = "scheduler_jarvis_worker_continuity_watchdog"
    # A supplied report cannot stand in for a live scheduler reconciliation.
    wac.run_autonomous_continuity_cycle(**args, trigger_source=watch, reconciled_handoffs=report)
    prior = wac.read_assignment_observations(key, state_root=root, now_dt=at)
    assert prior["status"] == "NO_WATCHDOG_SAMPLE" and prior["last_control_plane"]
    for _ in range(2):
        wac.run_autonomous_continuity_cycle(**args, trigger_source=watch, reconcile_handoffs=True)
    after = wac.read_assignment_observations(key, state_root=root, now_dt=at)
    assert after["status"] == "OBSERVED" and not after["certified"]
    partial = dict(report, jarvis_observation_keys=[])
    state = wac.load_continuity_state(root)
    state["last_trigger_source"] = "worker_control_plane"
    wac._record_assignment_observations(state, partial, now_dt=at, healthy=True, native_reconcile=False)
    assert state["assignment_observations"][key]["watchdog"][-1]["cycle"] == 4
    state["last_trigger_source"] = watch
    wac._record_assignment_observations(state, partial, now_dt=at, healthy=True, native_reconcile=True)
    assert key not in state.get("assignment_observations", {})
    assert [v["cycles"] for v in after["watchdog_windows"].values()] == [1, 1]
    assert after["watchdog_windows"]["24h"]["max_gap_seconds"] == 86400
    assert wac.read_assignment_observations(key, state_root=root, now_dt=at + timedelta(minutes=31))["status"] == "STALE"
    changed = wch._jarvis_monitor_key(dict(record, dependency_id="DEP-OTHER"))
    assert changed != key and wac.read_assignment_observations(changed, state_root=root, now_dt=at)["last_watchdog"] is None
    view = wch.summarize_handoffs_for_domain(target, state_root=root)
    assert view["incoming_handoffs"][0]["jarvis_monitoring"]["last_watchdog"]["cycle"] == 4
    assert view["jarvis_adoption"]["native_certified_returns"] == 0
    assert wch.load_handoff(hid, state_root=root) == record
    state = wac.load_continuity_state(root)
    state["assignment_observations"][key]["watchdog"][0]["healthy"] = "true"
    wac._atomic_write_json(wac.continuity_state_path(root), state)
    assert wac.read_assignment_observations(key, state_root=root, now_dt=at)["status"] == "EVIDENCE_UNAVAILABLE"


def test_jarvis_watchdog_keeps_utc_slots_across_backend_restarts(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from core.scheduler import scheduler_manager as sm

    job = "jarvis_worker_continuity_watchdog"
    monkeypatch.setattr(sm, "get_sync_compras_job_config", lambda: {})

    def register(seconds, enabled=True):
        # Isolate registration. Never initialize the singleton, connect to SQL or run a job.
        manager = object.__new__(sm.SchedulerManager)
        cfg = SimpleNamespace(enabled=enabled, interval_seconds=seconds, job_name=job,
                              max_instances=1, coalesce=True, misfire_grace_time=300)
        manager.config = SimpleNamespace(jobs={job: cfg})
        manager._jobs = {}
        manager._scheduler = Mock()
        manager.register_jobs()
        scheduled = manager._scheduler.add_job
        manager._scheduler.start.assert_not_called()
        if not enabled:
            scheduled.assert_not_called()
            assert not manager._jobs
            return None
        scheduled.assert_called_once()
        args, options = scheduled.call_args
        assert args[0] == manager._run_jarvis_worker_continuity_watchdog_job
        assert options["id"] == job and options["replace_existing"] is True
        assert options["max_instances"] == 1 and options["coalesce"] is True
        assert options["misfire_grace_time"] == cfg.misfire_grace_time
        assert manager._jobs == {job: cfg}
        return options["trigger"]

    at = datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc)
    due = at + timedelta(minutes=30)
    for minute in (3, 12, 28, 30):
        trigger = register(1800)
        assert trigger.get_next_fire_time(None, at + timedelta(minutes=minute)) == due
    # A restart after a boundary must not replay the earlier slot.
    assert register(1800).get_next_fire_time(None, due + timedelta(seconds=1)) == at + timedelta(hours=1)
    assert register(1800).get_next_fire_time(due, due) == at + timedelta(hours=1)
    assert register(900).get_next_fire_time(None, at + timedelta(minutes=4)) == at + timedelta(minutes=15)
    assert register(1800, enabled=False) is None


def test_jarvis_alignment_verifier_rejects_sparse_stale_and_unhealthy_watchdog():
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    sample = {"at_utc": stamp, "healthy": True, "cycle": 1}
    view = {"status": "OBSERVED", "certified": False, "last_watchdog": sample,
            "last_control_plane": sample, "watchdog_windows": {
                "24h": {"expected_cycles": 48, "covered_slots": 48, "cycles": 48, "healthy_cycles": 48},
                "72h": {"expected_cycles": 144, "covered_slots": 144, "cycles": 144, "healthy_cycles": 144},
            }}
    assert wch._jarvis_alignment_windows_verified(view, now)
    for field in ("24h", "72h"):
        for bad in ({"covered_slots": 1}, {"healthy_cycles": 0}, {"covered_slots": True},
                    {"expected_cycles": 1}, {"cycles": 0}):
            windows = dict(view["watchdog_windows"])
            windows[field] = {**windows[field], **bad}
            assert not wch._jarvis_alignment_windows_verified({**view, "watchdog_windows": windows}, now)
    for field in ("last_watchdog", "last_control_plane"):
        assert not wch._jarvis_alignment_windows_verified(
            {**view, field: {**sample, "at_utc": (now - timedelta(minutes=31)).isoformat()}}, now)
    assert not wch._jarvis_alignment_windows_verified({**view, "status": "STALE"}, now)
    assert not wch._jarvis_alignment_windows_verified({**view, "certified": True}, now)


def test_watchdog_gap_distinguishes_history_from_assignment(tmp_path):
    now = datetime(2026, 12, 30, 1, 30, 10, tzinfo=timezone.utc)
    key = "b" * 64
    point = {"cycle": 1, "trigger_source": wac._WATCHDOG_TRIGGER,
             "at_utc": "2026-12-30T00:30:00Z", "healthy": True}
    state = {"schema": wac.CONTINUITY_STATE_SCHEMA, "cycle_count": 4, "production_touched": False,
             "assignment_observations": {key: {"watchdog": [point]}}}

    def read():
        wac._atomic_write_json(wac.continuity_state_path(tmp_path), state)
        view = wac.read_assignment_observations(key, state_root=tmp_path, now_dt=now)
        assert view["status"] == "STALE" and not view["certified"]
        assert view["watchdog_windows"]["24h"]["covered_slots"] == 1
        assert view["last_gap_24h"]["slot_start_utc"] == "2026-12-30T01:00:00Z"
        return view["last_gap_24h"]["evidence"]

    assert read() == "HISTORY_INSUFFICIENT"
    state["cycle_history"] = [point, {"at_utc": "2026-12-30T01:10:00Z", "trigger_source": "worker_control_plane"},
                              {"at_utc": "2026-12-30T01:30:00Z", "trigger_source": "worker_control_plane"}]
    assert read() == "NO_WATCHDOG_CYCLE_IN_RETAINED_HISTORY"
    state["cycle_history"][1]["trigger_source"] = wac._WATCHDOG_TRIGGER
    assert read() == "WATCHDOG_CYCLE_WITHOUT_BOUND_SAMPLE"
    assert wac._last_watchdog_gap([], state, now) is None
    assert wac._last_watchdog_gap([point], state, now - timedelta(minutes=30)) is None


def test_assignment_trace_does_not_credit_a_missing_watchdog(tmp_path, monkeypatch):
    monkeypatch.setenv("EDARSAHUB_BOOTSTRAP_STATE", str(tmp_path))
    at = datetime.now(timezone.utc).replace(microsecond=0)
    key, foreign = "a" * 64, "b" * 64
    watch = "scheduler_jarvis_worker_continuity_watchdog"
    state = wac.load_continuity_state(tmp_path)
    state.update(cycle_count=1, production_touched=False, last_trigger_source=watch)
    report = dict(schema=wch.SCHEMA_HANDOFF_RECONCILE, production_touched=False,
                  jarvis_observation_keys=[key, foreign])
    wac._record_assignment_observations(state, report, now_dt=at, healthy=True, native_reconcile=True)
    state.update(cycle_count=2, last_trigger_source="worker_control_plane")
    report["jarvis_observation_keys"] = [foreign]
    wac._record_assignment_observations(state, report, now_dt=at, healthy=True, native_reconcile=False)
    del state["assignment_observations"][key]
    wac._atomic_write_json(wac.continuity_state_path(tmp_path), state)
    marker = dict(schema="edarsahub.control-plane-active-runtime.v1", production_touched=False,
                  development_sha="e" * 40, started_at_utc=wch.utc_now(), private_field="hidden")
    wac._atomic_write_json(tmp_path / "control_plane_active_runtime.json", marker)
    view = wac.read_assignment_observations(key, state_root=tmp_path, now_dt=at)
    assert view["status"] == "NO_WATCHDOG_SAMPLE" and not view["certified"]
    trace = view["producer_trace"]
    assert trace[watch] == {"cycle": 1, "included": True}
    assert trace["worker_control_plane"] == {"cycle": 2, "included": False}
    assert trace["control_plane_start"]["development_sha"] == "e" * 40
    assert foreign not in json.dumps(view) and "hidden" not in json.dumps(view)


def test_jarvis_watchdog_coverage_counts_unique_slots(tmp_path):
    now = datetime.now(timezone.utc).replace(minute=30, second=20, microsecond=0)
    key = "b" * 64
    points = [{"at_utc": (now - timedelta(seconds=delta)).isoformat(), "healthy": True,
               "cycle": i, "trigger_source": "scheduler_jarvis_worker_continuity_watchdog"}
              for i, delta in enumerate((15, 10, 5), 1)]
    state = {"schema": wac.CONTINUITY_STATE_SCHEMA, "cycle_count": 3, "production_touched": False,
             "assignment_observations": {key: {"watchdog": points}}}
    wac._atomic_write_json(wac.continuity_state_path(tmp_path), state)
    view = wac.read_assignment_observations(key, state_root=tmp_path, now_dt=now)
    assert view["watchdog_windows"]["24h"]["cycles"] == 3
    assert view["watchdog_windows"]["24h"]["covered_slots"] == 1
    assert view["watchdog_windows"]["24h"]["coverage_pct"] == 2.08
    assert view["watchdog_windows"]["72h"]["covered_slots"] == 1
    assert not wch._jarvis_alignment_windows_verified(view, now)
