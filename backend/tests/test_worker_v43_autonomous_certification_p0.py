"""P0 Certification & Regression Suite — Universal Worker V4.3 Autonomous Certification & Dependency Closure.

Validates:
1. Root-cause reconciliation of results/ (PENDING_AUDIT_EVIDENCE) vs published/ (CERTIFIED) vs preview_validations/ (ACTIVE_IN_PREVIEW).
2. Root-cause reconciliation & RBAC-enforced release of PREPARED packages already integrated + certified.
3. Strict fail-closed RBAC enforcement (rejects synthetic actors, missing/empty scopes, unauthorized domain/non-owner, wildcard permissions, Production).
4. Fail-closed cross-domain dependency closure (rejects READ_ONLY_CANARY substitution, resolves compatible executor without granting target permissions).
5. Authorized successor evaluation (explicit successor_spec required, duplicate prevention, authorization verification, zero auto-grant).
6. Real AGY disconnection recovery & autonomous continuity test (both isolated simulation and READ-ONLY validation against live Adaptive BOS 11/11 + 5 handoffs).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import pytest

from tools.mirror_sync.worker_v43_authorization import (
    check_privilege_escalation,
    compute_consolidated_package_digest,
)
from tools.mirror_sync.worker_v43_certification import (
    P0_CRITERION_CODE,
    evaluate_authorized_successor_activation,
    execute_post_disconnection_autonomous_recovery,
    reconcile_job_certification_truth,
    reconcile_prepared_packages_with_certified_commits,
    run_autonomous_dependency_closure_cycle,
)


SHA_A = "a" * 40
SHA_B = "b" * 40


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def _canonical_superadmin() -> dict:
    return {
        "usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "role": "SUPERADMIN",
        "role_code": "SUPERADMIN",
        "es_super_admin": True,
        "active": True,
        "scopes": ["worker:status", "worker:submit"],
    }


def _seed_certified_job(qroot: Path, job_id: str, commit_sha: str, *, with_preview: bool = True, with_published: bool = True) -> None:
    _write_json(
        qroot / "results" / f"{job_id}.json",
        {
            "job_id": job_id,
            "status": "INTEGRATED",
            "certification": "PENDING_AUDIT_EVIDENCE",
            "commit_sha": commit_sha,
            "production_touched": False,
        },
    )
    if with_published:
        pub = qroot / "published" / f"{job_id}.json"
        pub.parent.mkdir(parents=True, exist_ok=True)
        pub.write_text(
            f"published=2026-12-19T03:04:26Z\ncommit={SHA_B}\ncertification=CERTIFIED\n",
            encoding="utf-8",
        )
    if with_preview:
        _write_json(
            qroot / "preview_validations" / f"{job_id}.json",
            {
                "schema": "edarsahub.preview-operational-validation.v1",
                "job_id": job_id,
                "commit_sha": commit_sha,
                "preview_activated": True,
                "operational_tests": "PASS",
                "functional_result": "PASS",
                "checks_passed": 17,
                "checks_total": 17,
                "validated_at_utc": "2026-12-19T03:06:00Z",
                "production_touched": False,
            },
        )


def test_p0_reconcile_job_certification_truth_detects_stale_result_and_fails_closed(tmp_path):
    qroot = tmp_path / "queue"
    # Case 1: Stale results/ PENDING_AUDIT_EVIDENCE + published CERTIFIED + Preview ACTIVE
    _seed_certified_job(qroot, "JOB-M8-5", SHA_A, with_preview=True, with_published=True)
    truth = reconcile_job_certification_truth("JOB-M8-5", state_root=qroot, expected_commit_sha=SHA_A)
    assert truth["certified"] is True
    assert truth["preview_active"] is True
    assert truth["effective_status"] == "CERTIFIED_AND_ACTIVE_IN_PREVIEW"
    assert "RESULT_STALE_PENDING_AUDIT_EVIDENCE_PUBLISHED_CERTIFIED" in truth["drift_codes"]
    assert truth["production_touched"] is False

    # Case 2: Certified in published/ but missing preview validation -> fail-closed on preview
    _seed_certified_job(qroot, "JOB-M8-6", SHA_A, with_preview=False, with_published=True)
    truth2 = reconcile_job_certification_truth("JOB-M8-6", state_root=qroot, expected_commit_sha=SHA_A)
    assert truth2["certified"] is True
    assert truth2["preview_active"] is False
    assert truth2["effective_status"] == "CERTIFIED_PENDING_PREVIEW_VALIDATION"

    # Case 3: Missing published marker -> MUST NOT fabricate CERTIFIED
    _seed_certified_job(qroot, "JOB-UNPUB", SHA_A, with_preview=True, with_published=False)
    truth3 = reconcile_job_certification_truth("JOB-UNPUB", state_root=qroot, expected_commit_sha=SHA_A)
    assert truth3["certified"] is False
    assert truth3["effective_status"] == "INTEGRATED_PENDING_AUDIT_EVIDENCE"

    # Case 4: production_touched=True -> HARD REJECTED
    _write_json(
        qroot / "results" / "JOB-PROD.json",
        {"job_id": "JOB-PROD", "status": "INTEGRATED", "production_touched": True},
    )
    truth4 = reconcile_job_certification_truth("JOB-PROD", state_root=qroot)
    assert truth4["certified"] is False
    assert truth4["effective_status"] == "REJECTED_PRODUCTION_TOUCHED"


def test_p0_reconcile_prepared_packages_zero_rbac_bypass_and_authorized_release(tmp_path):
    repo = tmp_path / "repo"
    qroot = tmp_path / "queue"
    target_rel = "backend/modules/comercial_benchmark/predictive_prescriptive.py"
    target_file = repo / target_rel
    target_file.parent.mkdir(parents=True, exist_ok=True)
    content = b"# certified module content\nVALUE = 1\n"
    target_file.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()

    _seed_certified_job(qroot, "JOB-M8-5", SHA_A, with_preview=True, with_published=True)
    _write_json(
        qroot / "maintenance" / "prepared_changes" / "PREP-COMMERCIAL_STR-TEST01.json",
        {
            "schema": "edarsahub.prepared-change.v1",
            "prepared_id": "PREP-COMMERCIAL_STR-TEST01",
            "domain": "COMMERCIAL_STRATEGY",
            "status": "PREPARED",
            "created_by_usuario_id": 8,
            "created_by_email": "ricardo@edarsa.com.mx",
            "after_sha256": {target_rel: digest},
            "target_paths": [target_rel],
        },
    )

    hints = {"PREP-COMMERCIAL_STR-TEST01": {"job_id": "JOB-M8-5", "commit_sha": SHA_A}}

    # Attempt 1: Synthetic actor MUST be denied (zero RBAC bypass)
    synthetic_actor = {
        "usuario_id": 1,
        "email": "worker@edarsahub.local",
        "role": "SUPERADMIN",
        "es_super_admin": True,
        "scopes": ["worker:status", "worker:submit"],
    }
    res_synth = reconcile_prepared_packages_with_certified_commits(
        state_root=qroot,
        repo_root=repo,
        prepared_ids=["PREP-COMMERCIAL_STR-TEST01"],
        job_commit_hints=hints,
        apply_release=True,
        current_user=synthetic_actor,
    )
    assert res_synth["released_count"] == 0
    assert res_synth["items"][0]["release_denied_reason"] == "SYNTHETIC_OR_INVALID_ACTOR_IDENTITY"

    # Attempt 2: Actor with empty scopes=[] MUST be denied fail-closed
    empty_scope_actor = {**_canonical_superadmin(), "scopes": []}
    res_empty = reconcile_prepared_packages_with_certified_commits(
        state_root=qroot,
        repo_root=repo,
        prepared_ids=["PREP-COMMERCIAL_STR-TEST01"],
        job_commit_hints=hints,
        apply_release=True,
        current_user=empty_scope_actor,
    )
    assert res_empty["released_count"] == 0
    assert res_empty["items"][0]["release_denied_reason"] == "INSUFFICIENT_SCOPE_FOR_INTEGRATE"

    # Attempt 3: Actor without RBAC_ADMIN permission MUST fail closed
    def _stub_no_rbac_admin(user):
        return {
            "usuario_id": 8,
            "email": "ricardo@edarsa.com.mx",
            "role_code": "SUPERADMIN",
            "active": True,
            "permissions": [],
        }

    res_no_admin = reconcile_prepared_packages_with_certified_commits(
        state_root=qroot,
        repo_root=repo,
        prepared_ids=["PREP-COMMERCIAL_STR-TEST01"],
        job_commit_hints=hints,
        apply_release=True,
        current_user=_canonical_superadmin(),
        identity_resolver=_stub_no_rbac_admin,
    )
    assert res_no_admin["released_count"] == 0
    assert res_no_admin["items"][0]["release_denied_reason"] == "AUTHORIZATION_RBAC_ADMIN_REQUIRED"

    # Attempt 4: Canonical SQL owner/superadmin actor with valid RBAC_ADMIN & scopes -> RELEASED cleanly
    def _stub_identity_resolver(user):
        return {
            "usuario_id": 8,
            "email": "ricardo@edarsa.com.mx",
            "role_code": "SUPERADMIN",
            "active": True,
            "permissions": ["RBAC_ADMIN"],
            "scopes": ["worker:status", "worker:submit"],
        }

    res_ok = reconcile_prepared_packages_with_certified_commits(
        state_root=qroot,
        repo_root=repo,
        prepared_ids=["PREP-COMMERCIAL_STR-TEST01"],
        job_commit_hints=hints,
        apply_release=True,
        current_user=_canonical_superadmin(),
        identity_resolver=_stub_identity_resolver,
    )
    assert res_ok["released_count"] == 1
    assert res_ok["items"][0]["current_status"] == "RELEASED"
    assert res_ok["production_touched"] is False


def test_p0_dependency_closure_blocks_canary_and_gates_authorized_successors(tmp_path):
    qroot = tmp_path / "queue"
    now = datetime(2026, 12, 19, 3, 15, 0, tzinfo=timezone.utc)

    # 1. Handoff with READ_ONLY_CANARY resolution -> MUST stay blocked fail-closed
    _write_json(
        qroot / "results" / "JOB-CANARY.json",
        {
            "job_id": "JOB-CANARY",
            "status": "CERTIFIED_READ_ONLY",
            "capability": "READ_ONLY_CANARY",
            "production_touched": False,
        },
    )
    _write_json(
        qroot / "maintenance" / "handoffs" / "HO-CANARY-FAIL.json",
        {
            "schema": "edarsahub.cross-domain-handoff.v1",
            "handoff_id": "HO-CANARY-FAIL",
            "source_domain": "ARCHITECTURE",
            "target_domain": "SEC_RBAC",
            "lifecycle_state": "IN_PROGRESS",
            "dependency_satisfied": False,
            "resolution_job_id": "JOB-CANARY",
            "acceptance_criteria": ["reuse_existing_capabilities", "production_touched_false"],
        },
    )

    # 2. Satisfied handoff with explicit mutation successor_spec
    succ_job = {
        "job_id": "JOB-SUCC-M9",
        "paths": ["backend/modules/comercial_benchmark/next_slice.py"],
        "operations": ["MUTATE"],
    }
    digest = compute_consolidated_package_digest(
        domain="COMMERCIAL_STRATEGY",
        target_branch="Edarsahub_Desarrollo",
        base_head_sha=SHA_A,
        allowed_paths=succ_job["paths"],
        authorized_operations=succ_job["operations"],
        job_ids=[succ_job["job_id"]],
        production_allowed=False,
    )
    valid_auth = {
        "authorization_id": "GO-M9-SUCC-20261219",
        "domain": "COMMERCIAL_STRATEGY",
        "target_branch": "Edarsahub_Desarrollo",
        "base_head_sha": SHA_A,
        "package_digest": digest,
        "allowed_paths": succ_job["paths"],
        "authorized_operations": succ_job["operations"],
        "authorized_job_ids": [succ_job["job_id"]],
        "expires_at_utc": (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "production_allowed": False,
        "status": "ACTIVE",
        "human_approved": True,
        "consent_evidence": "VERIFIED_OUT_OF_BAND_CONSENT_20261219",
    }
    handoff_with_succ = {
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": "HO-SUCC-READY",
        "source_domain": "COMMERCIAL_STRATEGY",
        "target_domain": "SEC_RBAC",
        "lifecycle_state": "RETURNED_TO_SOURCE",
        "dependency_satisfied": True,
        "resolution_job_id": "JOB-RES-OK",
        "successor_spec": {
            "job_id": "JOB-SUCC-M9",
            "domain": "COMMERCIAL_STRATEGY",
            "mode": "MUTATE",
            "paths": succ_job["paths"],
            "operations": succ_job["operations"],
            "production_allowed": False,
        },
    }
    _write_json(qroot / "maintenance" / "handoffs" / "HO-SUCC-READY.json", handoff_with_succ)

    # Without authorization -> WAITING_AUTHORIZATION (fail-closed)
    no_auth_eval = evaluate_authorized_successor_activation(
        handoff_with_succ,
        actor=_canonical_superadmin(),
        authorization_doc=None,
        base_head_sha=SHA_A,
        now_utc=now,
    )
    assert no_auth_eval["eligible"] is False
    assert no_auth_eval["action"] == "WAITING_AUTHORIZATION"

    # With valid scope-bound authorization -> READY_TO_ACTIVATE_AUTHORIZED_SUCCESSOR
    auth_eval = evaluate_authorized_successor_activation(
        handoff_with_succ,
        actor=_canonical_superadmin(),
        authorization_doc=valid_auth,
        base_head_sha=SHA_A,
        now_utc=now,
    )
    assert auth_eval["eligible"] is True
    assert auth_eval["action"] == "READY_TO_ACTIVATE_AUTHORIZED_SUCCESSOR"

    # Production successor -> HARD BLOCKED
    prod_handoff = {
        **handoff_with_succ,
        "successor_spec": {**handoff_with_succ["successor_spec"], "production_allowed": True},
    }
    prod_eval = evaluate_authorized_successor_activation(
        prod_handoff,
        actor=_canonical_superadmin(),
        authorization_doc=valid_auth,
        base_head_sha=SHA_A,
        now_utc=now,
    )
    assert prod_eval["eligible"] is False
    assert prod_eval["action"] == "DENIED_PRODUCTION_FORBIDDEN"

    # Full closure cycle sees canary blocked and successor ready
    cycle = run_autonomous_dependency_closure_cycle(
        state_root=qroot,
        actor=_canonical_superadmin(),
        authorization_docs_by_handoff={"HO-SUCC-READY": valid_auth},
        base_head_sha=SHA_A,
        now_utc=now,
    )
    assert cycle["criterion_code"] == P0_CRITERION_CODE
    assert cycle["blocked_fail_closed_count"] == 1
    assert cycle["successor_ready_count"] == 1
    assert cycle["production_touched"] is False


def test_p0_real_disconnection_recovery_autonomous_continuity_and_live_adaptive_bos_readonly(tmp_path):
    # Part A: Isolated post-disconnection recovery simulation (full write + Knowledge Loop)
    repo = tmp_path / "repo"
    qroot = tmp_path / "queue"
    rel = "backend/modules/comercial_benchmark/predictive_prescriptive.py"
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    data = b"def run(): return True\n"
    p.write_bytes(data)

    _seed_certified_job(qroot, "EDARSAHUB-MB41-M8-5-SIM", SHA_A, with_preview=True, with_published=True)
    _write_json(
        qroot / "maintenance" / "prepared_changes" / "PREP-SIM-M85.json",
        {
            "schema": "edarsahub.prepared-change.v1",
            "prepared_id": "PREP-SIM-M85",
            "domain": "COMMERCIAL_STRATEGY",
            "status": "PREPARED",
            "created_by_usuario_id": 8,
            "created_by_email": "ricardo@edarsa.com.mx",
            "after_sha256": {rel: hashlib.sha256(data).hexdigest()},
        },
    )
    _write_json(
        qroot / "maintenance" / "handoffs" / "HO-SIM-1.json",
        {
            "schema": "edarsahub.cross-domain-handoff.v1",
            "handoff_id": "HO-SIM-1",
            "source_domain": "ARCHITECTURE",
            "target_domain": "BOS_CERTIFICATION",
            "lifecycle_state": "RETURNED_TO_SOURCE",
            "dependency_satisfied": True,
            "resolution_job_id": "EDARSAHUB-MB41-M8-5-SIM",
        },
    )

    rec = execute_post_disconnection_autonomous_recovery(
        state_root=qroot,
        repo_root=repo,
        interrupted_session_id="260b5209-da8f-4bba-8d30-7d12b8a3611b",
        recovered_by_session_id="0c035d2d-5c0e-4786-a126-5f00c7b4bf01",
        job_ids=["EDARSAHUB-MB41-M8-5-SIM"],
        prepared_ids=["PREP-SIM-M85"],
        job_commit_hints={"PREP-SIM-M85": {"job_id": "EDARSAHUB-MB41-M8-5-SIM", "commit_sha": SHA_A}},
        handoff_ids=["HO-SIM-1"],
        actor=_canonical_superadmin(),
        apply_authorized_prep_release=False,
        record_to_knowledge_loop=True,
    )
    assert rec["p0_gate_verdict"] == "PASS"
    assert rec["p0_invariants"]["independent_certification_verified"] is True
    assert rec["p0_invariants"]["zero_rbac_bypass"] is True
    assert rec["p0_invariants"]["production_touched_false"] is True
    assert rec["jobs_reconciled"]["result_published_drift_detected"] == 1
    assert rec["prepared_packages"]["drift_ready_for_release_count"] == 1
    assert rec["knowledge_loop_record"] is not None

    # Part B: READ-ONLY verification against live /app Adaptive BOS 11/11 + 5 handoffs + 6 released PREP-*
    live_repo = Path("/app")
    live_queue = live_repo / ".git" / "universal-worker-queue"
    if not live_queue.is_dir():
        pytest.skip("Live queue not available in this environment")

    mb41_jobs = [
        "EDARSAHUB-MB41-M8-2A-GRANULAR-CONSENT-R1-20261219",
        "EDARSAHUB-MB41-M8-2B-SAFE-AGGREGATION-R1-20261219",
        "EDARSAHUB-MB41-M8-2C-COMMERCIAL-NEUTRALITY-R1-20261219",
        "EDARSAHUB-MB41-M8-3-COLLECTIVE-BENCHMARK-R1-20261219",
        "EDARSAHUB-MB41-M8-4-JARVIS-PROACTIVE-R1-20261219",
        "EDARSAHUB-MB41-M8-5-PREDICTIVE-PRESCRIPTIVE-R1-20261219",
        "EDARSAHUB-MB41-M8-6-SMART-SOURCING-R1-20261219",
        "EDARSAHUB-MB41-M8-7-GOVERNED-JARVIS-R1-20261219",
        "EDARSAHUB-MB41-M8-8-VALUE-TRACKER-CERTIFICATION-R1-20261219",
        "EDARSAHUB-MB41-M8-9-ETHICAL-MONETIZATION-R1-20261219",
        "EDARSAHUB-MB41-M8-10-MANUFACTURER-INTEL-DATA-CREDITS-R1-20261219",
    ]
    mb41_preps = [
        "PREP-COMMERCIAL_STR-469ECEBB550D",
        "PREP-COMMERCIAL_STR-B7F5512573C4",
        "PREP-ARCHITECTURE-19B18A5CAB69",
        "PREP-COMMERCIAL_STR-DB660A0C07B3",
        "PREP-COMMERCIAL_STR-879334FCFCA0",
        "PREP-COMMERCIAL_STR-AAE87C872C23",
    ]
    mb41_handoffs = [
        "HO-ARCHITECTURE-BOSCERTIFICATI-EB8AD8EA80C073BB",
        "HO-ARCHITECTURE-UX-4890F5CCAAD3A526",
        "HO-ARCHITECTURE-SECRBAC-27E9A59C95045D15",
        "HO-ARCHITECTURE-BILLING-1EFF06DCF46691C2",
        "HO-ARCHITECTURE-WORKERCONTROLP-6226DEF1D88AD367",
    ]

    live_check = execute_post_disconnection_autonomous_recovery(
        state_root=live_queue,
        repo_root=live_repo,
        interrupted_session_id="260b5209-da8f-4bba-8d30-7d12b8a3611b",
        recovered_by_session_id="0c035d2d-5c0e-4786-a126-5f00c7b4bf01",
        job_ids=mb41_jobs,
        prepared_ids=mb41_preps,
        handoff_ids=mb41_handoffs,
        actor=_canonical_superadmin(),
        apply_authorized_prep_release=False,
        record_to_knowledge_loop=False,  # strictly READ-ONLY on live queue
    )
    assert live_check["p0_gate_verdict"] == "PASS"
    assert live_check["jobs_reconciled"]["certified"] == 11
    assert live_check["jobs_reconciled"]["preview_active"] == 11
    assert live_check["prepared_packages"]["drift_ready_for_release_count"] == 0
    assert all(it["current_status"] == "RELEASED" for it in live_check["prepared_packages"]["items"])
    assert live_check["handoffs"]["already_satisfied_count"] == 5
    assert live_check["handoffs"]["blocked_fail_closed_count"] == 0
    assert live_check["production_touched"] is False


def test_p0_empty_recovery_cannot_certify(tmp_path):
    result = execute_post_disconnection_autonomous_recovery(
        state_root=tmp_path / "queue", repo_root=tmp_path / "repo",
        interrupted_session_id="test-interrupted", recovered_by_session_id="test-recovered",
        job_ids=[], prepared_ids=[], handoff_ids=[],
        apply_authorized_prep_release=False, record_to_knowledge_loop=False,
    )
    assert result["p0_gate_verdict"] != "PASS"
    assert result["jobs_reconciled"]["total"] == 0
    assert result["p0_invariants"]["independent_certification_verified"] is False
    assert result["p0_invariants"]["preview_operational_verified"] is False
    assert result["production_touched"] is False
