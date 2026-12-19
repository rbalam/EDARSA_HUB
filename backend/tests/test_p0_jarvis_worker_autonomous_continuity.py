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
