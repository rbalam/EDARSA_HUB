"""Hermetic contract & regression tests for Worker 14.0 — Toast Multidomain Recovery.

Validates:
1. Elimination of HANDOFF_SUCCESSOR_ID_FIELDS_INVALID (HTTP 422) on governed ID-based
   pending continuation for HO-INTEGRATIONSTO-CONEXIONESCOMU-38589DB3FD0A25A6, reusing
   its identity, certified evidence, and assigned executor without duplication.
2. Fail-closed preservation of successor_spec, semantic_assessment, RBAC, domain-match,
   READ_ONLY, and production_touched=False invariants.
3. Revision-bound dispatch request_key in _build_dispatch_job_for_handoff() to prevent
   draft fingerprint collisions (RECOVERY_REQUIRED / circuit breaker storms) after
   authorized reassignment while preserving initial backward compatibility.
4. Preservation of partial semantic_assessment (met_criteria/unmet_criteria/blockers)
   through update_pending_handoff() -> link_certified_resolution_to_handoff().
5. Parallel multi-domain dispatch of governed-assigned (EXECUTOR_ASSIGNED_GOVERNED)
   INTEGRATIONS_TOAST handoffs when dependencies allow.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from modules.worker_ingress import service as ingress_service  # noqa: E402
from tools.mirror_sync import worker_cross_domain_handoff as wch  # noqa: E402


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def _actor() -> dict:
    return {
        "email": "ricardo@edarsa.com.mx",
        "rol": "SuperAdministrador",
        "usuario_id": 8,
        "roles": ["SUPERADMIN", "RBAC_ADMIN"],
        "permissions": ["CENTRO_CONTROL_VER", "WORKER_SUBMIT", "WORKER_STATUS"],
        "auth_source": "VERIFIED_CALLER",
    }


def _write_certified_result(qroot: Path, job_id: str, *, bounded_context: str) -> None:
    _write_json(
        qroot / "results" / f"{job_id}.json",
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": job_id,
            "bounded_context": bounded_context,
            "scheduling": {"bounded_context": bounded_context},
            "status": "READ_ONLY_COMPLETE",
            "certification": "CERTIFIED_READ_ONLY",
            "quality_gate": "PASS",
            "tests": "PASS",
            "work_completion": "COMPLETE",
            "percent_complete": 100,
            "production_touched": False,
            "files_changed": [],
            "blockers": [],
            "completed_at_utc": "2026-12-14T15:37:25Z",
            "summary_es": "Evidencia certificada READ_ONLY reutilizada sin repetir auditorias.",
        },
    )


def _seed_toast_sftp_handoff(qroot: Path) -> dict:
    hid = "HO-INTEGRATIONSTO-CONEXIONESCOMU-38589DB3FD0A25A6"
    record = {
        "schema": wch.SCHEMA_HANDOFF,
        "handoff_id": hid,
        "dependency_id": f"DEP-{hid}",
        "request_key": "toast-m2-concrete-sftp-transport-preparation-r1-20261210",
        "source_domain": "INTEGRATIONS_TOAST",
        "target_domain": "CONEXIONES_COMUNICACIONES",
        "owner_domain": "CONEXIONES_COMUNICACIONES",
        "source_job_id": "SEM-REQUEST-D440804E24F642AD3FB1C080",
        "source_objective": "TOAST M2 preparacion transporte SFTP autorizado sin duplicar OAuth.",
        "acceptance_criteria": [
            "concrete_sftp_client_reuse_or_verified_dependency_gap",
            "canonical_connection_scope_and_server_identity_verification",
            "consume_existing_credential_handoff_without_duplication",
            "production_touched_false",
        ],
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "QUEUED_IN_TARGET_DOMAIN",
        "classification": "TARGET_BOUNDED_CONTEXT_REQUIRED",
        "assigned_capability": "WORKER_RESULT_DETAIL_READ",
        "assigned_executor": "universal-worker-v4:CONEXIONES_COMUNICACIONES:WORKER_RESULT_DETAIL_READ",
        "executor_status": "EXECUTOR_ASSIGNED_GOVERNED",
        "has_executor": True,
        "requested_capability": None,
        "requested_constraints": {},
        "auto_dispatch": False,
        "resolution_job_id": None,
        "dependency_satisfied": False,
        "certification": "NOT_CERTIFIED",
        "requester_email": "ricardo@edarsa.com.mx",
        "priority_class": "NORMAL",
        "risk_level": "LOW",
        "grants_target_permissions": False,
        "initial_payload_fingerprint": "073ce995c60c08ad2f2485b313e9eb8e94579a3b1c45181fbc26e939e9858032",
        "payload_fingerprint": "073ce995c60c08ad2f2485b313e9eb8e94579a3b1c45181fbc26e939e9858032",
        "core_fingerprint": "3578e373ade31010b51e294dc005cf596ff5fbc3287b79b94e58d549729d31dc",
        "production_allowed": False,
        "production_touched": False,
        "history": [],
    }
    wch.save_handoff(record, state_root=qroot)
    return record


def test_resolve_422_id_continuation_reuses_toast_sftp_handoff_identity_and_executor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qroot = tmp_path / "queue_toast_422"
    seeded = _seed_toast_sftp_handoff(qroot)
    hid = seeded["handoff_id"]
    _write_certified_result(qroot, "SEM-REQUEST-38D273F1606661884491FA5D", bounded_context="CONEXIONES_COMUNICACIONES")

    monkeypatch.setattr(ingress_service, "STATE_ROOT", qroot)
    monkeypatch.setattr(wch, "_verify_caller_rbac_and_scope", lambda **kwargs: "ricardo@edarsa.com.mx")
    monkeypatch.setattr(wch, "_resolve_canonical_dispatch_identity", lambda handoff, **kwargs: _actor())

    actor = _actor()

    # 1. Preflight activating auto_dispatch by existing_handoff_id MUST NOT fail with HTTP 422
    #    HANDOFF_SUCCESSOR_ID_FIELDS_INVALID, and must reuse assigned_capability + source_job_id!
    req_dispatch = {
        "objective": "Activar despacho READ_ONLY reutilizando identidad y ejecutor asignado de HO-INTEGRATIONSTO-CONEXIONESCOMU-38589DB3FD0A25A6.",
        "bounded_context": "INTEGRATIONS_TOAST",
        "mode": "READ_ONLY",
        "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
        "request_key": "toast-m2-concrete-sftp-transport-preparation-r1-20261210",
        "constraints": {
            "existing_handoff_id": hid,
            "target_domain": "CONEXIONES_COMUNICACIONES",
            "dependency_id": seeded["dependency_id"],
            "source_job_id": seeded["source_job_id"],
            "auto_dispatch": True,
        },
    }
    pf = ingress_service.preflight_semantic_objective(req_dispatch, current_user=actor)
    assert pf["ok"] is True, pf
    assert pf["handoff_update"] is True
    assert pf["handoff_id"] == hid
    assert pf["target_domain"] == "CONEXIONES_COMUNICACIONES"
    assert pf["production_touched"] is False

    # 2. Execute ID-based dispatch through fake canonical submit_fn -> zero duplicate handoffs
    submitted_jobs: list[dict] = []

    def fake_submit(job: dict, **kwargs) -> dict:
        submitted_jobs.append(job)
        return {"status": "SUBMITTED", "job_id": job["job_id"]}

    reg = wch.register_cross_domain_handoff(
        req_dispatch,
        current_user=actor,
        state_root=qroot,
        submit_fn=fake_submit,
    )
    assert reg["handoff_id"] == hid
    assert reg["handoff_updated"] is True
    assert reg["duplicate_prevented"] is True
    assert reg["dispatched"] is True
    assert reg["production_touched"] is False
    assert len(submitted_jobs) == 1
    assert len(wch.list_handoffs(state_root=qroot)) == 1
    saved = wch.load_handoff(hid, state_root=qroot)
    assert saved is not None
    assert saved["requested_capability"] == "WORKER_RESULT_DETAIL_READ"
    assert saved["requested_constraints"] == {"source_job_id": "SEM-REQUEST-D440804E24F642AD3FB1C080"}
    assert saved["request_key"] == seeded["request_key"]
    assert saved["dependency_id"] == seeded["dependency_id"]


def test_id_continuation_preserves_fail_closed_security_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qroot = tmp_path / "queue_toast_neg"
    seeded = _seed_toast_sftp_handoff(qroot)
    hid = seeded["handoff_id"]
    _write_certified_result(qroot, "SEM-REQUEST-38D273F1606661884491FA5D", bounded_context="CONEXIONES_COMUNICACIONES")
    _write_certified_result(qroot, "SEM-REQUEST-FOREIGN-999", bounded_context="FINANZAS_CXP")

    monkeypatch.setattr(ingress_service, "STATE_ROOT", qroot)
    monkeypatch.setattr(wch, "_verify_caller_rbac_and_scope", lambda **kwargs: "ricardo@edarsa.com.mx")
    actor = _actor()

    base = {
        "objective": "Continuacion gobernada por existing_handoff_id",
        "bounded_context": "INTEGRATIONS_TOAST",
        "mode": "READ_ONLY",
        "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
        "request_key": "toast-neg-test-r1",
    }

    # Only existing_handoff_id (no actionable field) -> HANDOFF_SUCCESSOR_ID_FIELDS_INVALID
    pf_empty = ingress_service.preflight_semantic_objective(
        {**base, "constraints": {"existing_handoff_id": hid}},
        current_user=actor,
    )
    assert pf_empty["ok"] is False
    assert pf_empty["error_code"] == "HANDOFF_SUCCESSOR_ID_FIELDS_INVALID"

    # Unsupported extra field (priority_class) -> HANDOFF_SUCCESSOR_ID_FIELDS_INVALID
    pf_extra = ingress_service.preflight_semantic_objective(
        {**base, "constraints": {"existing_handoff_id": hid, "auto_dispatch": True, "priority_class": "HIGH"}},
        current_user=actor,
    )
    assert pf_extra["ok"] is False
    assert pf_extra["error_code"] == "HANDOFF_SUCCESSOR_ID_FIELDS_INVALID"

    # Mismatched target_domain -> HANDOFF_SUCCESSOR_DOMAIN_MISMATCH
    pf_bad_tgt = ingress_service.preflight_semantic_objective(
        {**base, "constraints": {"existing_handoff_id": hid, "target_domain": "COMPRAS", "auto_dispatch": True}},
        current_user=actor,
    )
    assert pf_bad_tgt["ok"] is False
    assert pf_bad_tgt["error_code"] == "HANDOFF_SUCCESSOR_DOMAIN_MISMATCH"

    # Foreign caller bounded_context -> HANDOFF_SUCCESSOR_DOMAIN_MISMATCH
    pf_bad_caller = ingress_service.preflight_semantic_objective(
        {**base, "bounded_context": "COMPRAS", "constraints": {"existing_handoff_id": hid, "auto_dispatch": True}},
        current_user=actor,
    )
    assert pf_bad_caller["ok"] is False
    assert pf_bad_caller["error_code"] == "HANDOFF_SUCCESSOR_DOMAIN_MISMATCH"

    # Mismatched dependency_id / source_job_id -> HANDOFF_SUCCESSOR_ID_FIELDS_INVALID
    pf_bad_dep = ingress_service.preflight_semantic_objective(
        {**base, "constraints": {"existing_handoff_id": hid, "dependency_id": "DEP-WRONG", "auto_dispatch": True}},
        current_user=actor,
    )
    assert pf_bad_dep["ok"] is False
    assert pf_bad_dep["error_code"] == "HANDOFF_SUCCESSOR_ID_FIELDS_INVALID"

    pf_bad_src = ingress_service.preflight_semantic_objective(
        {**base, "constraints": {"existing_handoff_id": hid, "source_job_id": "SEM-REQUEST-WRONG", "auto_dispatch": True}},
        current_user=actor,
    )
    assert pf_bad_src["ok"] is False
    assert pf_bad_src["error_code"] == "HANDOFF_SUCCESSOR_ID_FIELDS_INVALID"

    # MUTATION mode rejected fail-closed
    pf_mut = ingress_service.preflight_semantic_objective(
        {**base, "mode": "MUTATION", "constraints": {"existing_handoff_id": hid, "auto_dispatch": True}},
        current_user=actor,
    )
    assert pf_mut["ok"] is False
    assert pf_mut["error_code"] == "HANDOFF_SUCCESSOR_ID_READ_ONLY_REQUIRED"

    # Linking a foreign-domain certified result rejected fail-closed
    pf_foreign_res = ingress_service.preflight_semantic_objective(
        {**base, "constraints": {"existing_handoff_id": hid, "resolution_job_id": "SEM-REQUEST-FOREIGN-999"}},
        current_user=actor,
    )
    assert pf_foreign_res["ok"] is False
    assert "HANDOFF_RESOLUTION_DOMAIN_MISMATCH" in pf_foreign_res["error_code"]

    # Linking a certified result of CONEXIONES_COMUNICACIONES passes preflight WITHOUT target_domain required
    pf_link = ingress_service.preflight_semantic_objective(
        {**base, "constraints": {"existing_handoff_id": hid, "resolution_job_id": "SEM-REQUEST-38D273F1606661884491FA5D"}},
        current_user=actor,
    )
    assert pf_link["ok"] is True, pf_link
    assert pf_link["handoff_id"] == hid
    assert pf_link["target_domain"] == "CONEXIONES_COMUNICACIONES"


def test_build_dispatch_job_uses_revision_bound_request_key_after_reassignment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wch, "_resolve_canonical_dispatch_identity", lambda handoff, **kwargs: _actor())

    base_handoff = {
        "handoff_id": "HO-INTEGRATIONSTO-SCHEDULER-CEF0499FF09AAC19",
        "source_domain": "INTEGRATIONS_TOAST",
        "target_domain": "SCHEDULER",
        "source_objective": "Validar contrato de cuotas distribuidas Scheduler.",
        "handoff_mode": "READ_ONLY",
        "requested_capability": "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
        "requested_constraints": {
            "paths": ["backend/core/scheduler/config.py"],
            "search_terms": ["DistributedLock"],
            "max_results": 20,
        },
        "requester_email": "ricardo@edarsa.com.mx",
        "priority_class": "NORMAL",
        "initial_payload_fingerprint": "aaaa1111bbbb2222cccc3333dddd4444",
        "payload_fingerprint": "aaaa1111bbbb2222cccc3333dddd4444",
    }

    # Initial unmodified handoff keeps legacy deterministic job_id / request_key
    job_initial = wch._build_dispatch_job_for_handoff(base_handoff, current_user=_actor())
    assert job_initial is not None

    # After authorized reassignment (fingerprint changed), job_id changes deterministically -> zero 409 draft collision!
    reassigned = {
        **base_handoff,
        "payload_fingerprint": "99998888777766665555444433332222",
    }
    job_rev1 = wch._build_dispatch_job_for_handoff(reassigned, current_user=_actor())
    job_rev2 = wch._build_dispatch_job_for_handoff(reassigned, current_user=_actor())
    assert job_rev1 is not None and job_rev2 is not None
    assert job_rev1["job_id"] != job_initial["job_id"]
    assert job_rev1["job_id"] == job_rev2["job_id"]


def test_update_pending_handoff_preserves_partial_semantic_assessment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qroot = tmp_path / "queue_sem_persist"
    seeded = _seed_toast_sftp_handoff(qroot)
    hid = seeded["handoff_id"]
    _write_certified_result(qroot, "SEM-REQUEST-38D273F1606661884491FA5D", bounded_context="CONEXIONES_COMUNICACIONES")
    monkeypatch.setattr(wch, "_verify_caller_rbac_and_scope", lambda **kwargs: "ricardo@edarsa.com.mx")

    assessment = {
        "satisfied": False,
        "resolution_stage": "BLOCKER_IDENTIFIED_EVIDENCE_CERTIFIED",
        "met_criteria": ["production_touched_false"],
        "unmet_criteria": [
            "concrete_sftp_client_reuse_or_verified_dependency_gap",
            "canonical_connection_scope_and_server_identity_verification",
            "consume_existing_credential_handoff_without_duplication",
        ],
        "blockers": ["DEPENDENCY_41A5410D_OPEN", "NO_SFTP_CLIENT_LIBRARY_INSTALLED"],
        "summary": "Evidencia certificada SEM-REQUEST-38D273F1606661884491FA5D vinculada; brecha de cliente SFTP y dependencia OAuth pendientes.",
    }
    out = wch.update_pending_handoff(
        hid,
        resolution_job_id="SEM-REQUEST-38D273F1606661884491FA5D",
        semantic_assessment=assessment,
        current_user=_actor(),
        state_root=qroot,
    )
    assert out["dependency_satisfied"] is False
    saved = wch.load_handoff(hid, state_root=qroot)
    assert saved is not None
    sem = saved["semantic_validation"]
    assert sem["satisfied"] is False
    assert sem["met_criteria"] == ["production_touched_false"]
    assert sem["blockers"] == ["DEPENDENCY_41A5410D_OPEN", "NO_SFTP_CLIENT_LIBRARY_INSTALLED"]
    assert "SEM-REQUEST-38D273F1606661884491FA5D" in sem["summary"]


def test_reconcile_dispatches_multiple_governed_toast_handoffs_in_parallel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qroot = tmp_path / "queue_parallel_toast"
    monkeypatch.setattr(wch, "_resolve_canonical_dispatch_identity", lambda handoff, **kwargs: _actor())
    monkeypatch.setattr(wch, "_revalidate_dispatch_authorization", lambda handoff, **kwargs: {"status": "NOT_REQUIRED_READ_ONLY", "verified": True})

    # Seed 4 independent GOVERNED READ_ONLY handoffs with auto_dispatch=True + 1 gated (auto_dispatch=False)
    specs = [
        ("HO-TOAST-PAR-1", "CONEXIONES_COMUNICACIONES", True, "WORKER_RESULT_DETAIL_READ", {"source_job_id": "SEM-SRC-1"}),
        ("HO-TOAST-PAR-2", "COMERCIAL_ANALYTICS", True, "REPOSITORY_CONTRACT_AUDIT_BOUNDED", {"paths": ["backend/modules/comercial_v2/schemas.py"], "search_terms": ["Sync_Sales"], "max_results": 10}),
        ("HO-TOAST-PAR-3", "SCHEDULER", True, "REPOSITORY_CONTRACT_AUDIT_BOUNDED", {"paths": ["backend/core/scheduler/config.py"], "search_terms": ["SchedulerConfig"], "max_results": 10}),
        ("HO-TOAST-PAR-4", "WORKER_CONTROL_PLANE", True, "REPOSITORY_CONTRACT_AUDIT_BOUNDED", {"paths": ["backend/modules/worker_ingress/semantic_capabilities.py"], "search_terms": ["INTEGRATIONS_TOAST"], "max_results": 10}),
        ("HO-TOAST-PAR-5", "WORKER_CONTROL_PLANE", False, None, {}),
    ]
    for hid, tgt, auto_d, cap, cons in specs:
        wch.save_handoff(
            {
                "schema": wch.SCHEMA_HANDOFF,
                "handoff_id": hid,
                "dependency_id": f"DEP-{hid}",
                "request_key": f"rk-{hid.lower()}",
                "source_domain": "INTEGRATIONS_TOAST",
                "target_domain": tgt,
                "owner_domain": tgt,
                "source_job_id": "SEM-SRC-1" if cap == "WORKER_RESULT_DETAIL_READ" else None,
                "source_objective": f"Paralelo Toast -> {tgt}",
                "acceptance_criteria": ["production_touched_false"],
                "handoff_mode": "READ_ONLY",
                "lifecycle_state": "QUEUED_IN_TARGET_DOMAIN",
                "classification": "REUSABLE_CAPABILITY_AVAILABLE" if cap else "TARGET_BOUNDED_CONTEXT_REQUIRED",
                "requested_capability": cap,
                "assigned_capability": cap or "WORKER_RESULT_DETAIL_READ",
                "requested_constraints": cons,
                "assigned_executor": f"universal-worker-v4:{tgt}:{cap or 'WORKER_RESULT_DETAIL_READ'}",
                "executor_status": "EXECUTOR_ASSIGNED_GOVERNED",
                "has_executor": True,
                "auto_dispatch": auto_d,
                "resolution_job_id": None,
                "dependency_satisfied": False,
                "certification": "NOT_CERTIFIED",
                "requester_email": "ricardo@edarsa.com.mx",
                "priority_class": "NORMAL",
                "risk_level": "LOW",
                "grants_target_permissions": False,
                "initial_payload_fingerprint": f"fp-{hid}",
                "payload_fingerprint": f"fp-{hid}",
                "production_allowed": False,
                "production_touched": False,
                "history": [],
            },
            state_root=qroot,
        )

    dispatched_jobs: list[str] = []

    def fake_submit(job: dict, **kwargs) -> dict:
        dispatched_jobs.append(job["job_id"])
        return {"status": "SUBMITTED", "job_id": job["job_id"]}

    rec = wch.reconcile_cross_domain_handoffs(state_root=qroot, submit_fn=fake_submit)
    assert rec["production_touched"] is False
    assert set(rec["dispatched_this_cycle"]) == {"HO-TOAST-PAR-1", "HO-TOAST-PAR-2", "HO-TOAST-PAR-3", "HO-TOAST-PAR-4"}
    assert len(dispatched_jobs) == 4
    # Handoff 5 (auto_dispatch=False) stays safely queued with its governed executor preserved
    h5 = wch.load_handoff("HO-TOAST-PAR-5", state_root=qroot)
    assert h5 is not None
    assert h5["lifecycle_state"] == "QUEUED_IN_TARGET_DOMAIN"
    assert h5["executor_status"] == "EXECUTOR_ASSIGNED_GOVERNED"
    assert h5["resolution_job_id"] is None
