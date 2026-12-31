"""M12/MB13: Pruebas estrictas fail-closed del evaluador endurecido de disponibilidad
para pruebas humanas (sin falsos positivos ni valores saludables por defecto).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (str(REPO_ROOT), str(BACKEND_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from modules.reporte_fallos.readiness import (
    DEFAULT_REQUIRED_CERTIFIED_JOBS,
    REQUIRED_KNOWLEDGE_LESSONS,
    SCHEMA_BROWSER_RUNTIME_CERT,
    SCHEMA_HUMAN_TEST_READINESS,
    evaluate_human_testing_readiness,
    verify_fault_reporting_subsystem,
)


NOW_DT = datetime(2026, 12, 18, 8, 0, 0, tzinfo=timezone.utc)
HEAD_SHA = "a" * 40
PUB_SHA = "b" * 40
DIGEST64 = "c" * 64


def _seed_full_certified_job(
    state_root: Path,
    job_id: str,
    *,
    commit_sha: str = HEAD_SHA,
    include_attestation: bool = True,
    include_preview_validation: bool = True,
) -> None:
    (state_root / "results").mkdir(parents=True, exist_ok=True)
    (state_root / "published").mkdir(parents=True, exist_ok=True)
    (state_root / "preview_validations").mkdir(parents=True, exist_ok=True)
    att_dir = state_root.parent / "mirror-sync" / "reporting" / "test_attestations"
    att_dir.mkdir(parents=True, exist_ok=True)

    (state_root / "results" / f"{job_id}.json").write_text(
        json.dumps({
            "schema": "edarsahub.worker-result.v2",
            "job_id": job_id,
            "status": "INTEGRATED",
            "branch": "Edarsahub_Desarrollo",
            "executor": "universal-job-dispatcher",
            "tests": "PASS",
            "quality_gate": "PASS",
            "certification": "PENDING_AUDIT_EVIDENCE",
            "percent_complete": 95,
            "checks": [{"type": "git_diff_check", "status": "PASS"}],
            "files_changed": ["backend/modules/reporte_fallos/readiness.py"],
            "commit_created": True,
            "push_attempted": True,
            "push_result": "PASS",
            "base_sha": "1" * 40,
            "candidate_sha": commit_sha,
            "development_sha": commit_sha,
            "remote_after_push": commit_sha,
            "production_touched": False,
            "blockers": [],
            "started_at_utc": "2026-12-18T07:50:00Z",
            "completed_at_utc": "2026-12-18T07:51:00Z",
            "summary_es": "Integrado y certificado",
        }),
        encoding="utf-8",
    )
    (state_root / "published" / f"{job_id}.json").write_text(
        f"published=2026-12-18T07:52:00Z\ncommit={PUB_SHA}\ncertification=CERTIFIED\n",
        encoding="utf-8",
    )
    if include_attestation:
        (att_dir / f"{commit_sha}.json").write_text(
            json.dumps({
                "schema": "edarsahub.test-attestation.v1",
                "job_id": job_id,
                "source_sha": commit_sha,
                "tests": "PASS",
                "quality_gate": "PASS",
                "production_touched": False,
                "files_changed": ["backend/modules/reporte_fallos/readiness.py"],
                "generated_at_utc": "2026-12-18T07:52:00Z",
                "summary_es": "Atestacion certificada",
            }),
            encoding="utf-8",
        )
    if include_preview_validation:
        (state_root / "preview_validations" / f"{job_id}.json").write_text(
            json.dumps({
                "schema": "edarsahub.preview-operational-validation.v1",
                "job_id": job_id,
                "commit_sha": commit_sha,
                "preview_activated": True,
                "operational_tests": "PASS",
                "functional_result": "PASS",
                "checks_passed": 10,
                "checks_total": 10,
                "evidence_sha256": DIGEST64,
                "validated_at_utc": "2026-12-18T07:58:00Z",
                "production_touched": False,
            }),
            encoding="utf-8",
        )


def _healthy_snapshots():
    return {
        "storage_snapshot": {
            "used_percent": 74.0,
            "warn_threshold_percent": 80.0,
            "block_threshold_percent": 90.0,
            "status": "OK",
        },
        "git_convergence_snapshot": {
            "branch": "Edarsahub_Desarrollo",
            "head": HEAD_SHA,
            "origin_dev": HEAD_SHA,
            "origin_mirror": HEAD_SHA,
        },
        "control_plane_snapshot": {
            "at_utc": "2026-12-18T07:59:30Z",
            "production_touched": False,
            "runtime": {"pid_alive": True},
            "agent_guard_supervision": {"health": "HEALTHY"},
            "storage_policy_hygiene": {
                "policy_code": "AGENT_STORAGE_POLICY_V1",
                "action": "NOOP_BELOW_TRIGGER",
                "production_touched": False,
            },
        },
        "browser_evidence_snapshot": {
            "schema": SCHEMA_BROWSER_RUNTIME_CERT,
            "commit_sha": HEAD_SHA,
            "validated_at_utc": "2026-12-18T07:58:00Z",
            "evidence_sha256": DIGEST64,
            "engines": {"chromium": {"status": "PASS"}, "webkit": {"status": "PASS"}},
            "zero_pageerrors": True,
            "desktop_mobile_pass": True,
            "production_touched": False,
        },
    }


def test_fault_reporting_subsystem_privacy_rbac_and_credential_guards():
    res = verify_fault_reporting_subsystem(REPO_ROOT)
    assert res["status"] == "PASS"
    assert res["valid_intake_ok"] is True
    assert res["credential_guard_ok"] is True
    assert res["rbac_guard_ok"] is True
    assert res["ui_privacy_ok"] is True
    assert res["issues"] == []


def test_hardened_readiness_passes_only_with_full_verified_evidence(tmp_path):
    qroot = tmp_path / "queue"
    jid = "EDARSAHUB-UX-TEST-HARDENED-R1-20261218"
    _seed_full_certified_job(qroot, jid)

    report = evaluate_human_testing_readiness(
        repo_root=REPO_ROOT,
        state_root=qroot,
        required_certified_jobs=[jid],
        now_utc=NOW_DT,
        **_healthy_snapshots(),
    )
    assert report["schema"] == SCHEMA_HUMAN_TEST_READINESS
    assert report["verdict"] == "READY_FOR_HUMAN_TESTING"
    assert report["ready"] is True
    assert report["production_touched"] is False
    assert report["blockers"] == []
    assert report["checks"]["storage_policy_v1"]["warn_threshold_percent"] == 80.0
    assert report["checks"]["storage_policy_v1"]["block_threshold_percent"] == 90.0
    assert report["checks"]["certified_jobs"]["details"][jid]["attestation_verified"] is True
    assert report["checks"]["certified_jobs"]["details"][jid]["operational_validation_status"] == "ACTIVE_IN_PREVIEW"
    assert report["checks"]["git_convergence"]["status"] == "PASS"
    assert report["checks"]["control_plane_telemetry"]["status"] == "PASS"
    assert report["checks"]["browser_certification"]["status"] == "PASS"


def test_hardened_readiness_rejects_missing_defaults_pending_preview_stale_telemetry_and_divergence(tmp_path):
    qroot = tmp_path / "queue"
    jid = "EDARSAHUB-UX-TEST-HARDENED-R1-20261218"
    # Seed job WITHOUT operational preview validation (PENDING_PREVIEW_VALIDATION)
    _seed_full_certified_job(qroot, jid, include_preview_validation=False)

    snaps = _healthy_snapshots()
    # Missing storage fields must NOT default to 0.0 / healthy
    snaps["storage_snapshot"] = {"used_percent": None, "status": ""}
    # Diverged mirror branch
    snaps["git_convergence_snapshot"]["origin_mirror"] = "9" * 40
    # Stale Control Plane telemetry (> 300s)
    snaps["control_plane_snapshot"]["at_utc"] = "2026-12-18T07:00:00Z"
    # Missing webkit PASS
    snaps["browser_evidence_snapshot"]["engines"]["webkit"]["status"] = "FAIL"

    report = evaluate_human_testing_readiness(
        repo_root=REPO_ROOT,
        state_root=qroot,
        required_certified_jobs=[jid],
        now_utc=NOW_DT,
        **snaps,
    )
    assert report["verdict"] == "NOT_READY"
    assert report["ready"] is False
    assert any("STORAGE_TELEMETRY_USED_PERCENT_INVALID" in b for b in report["blockers"])
    assert any("STORAGE_TELEMETRY_THRESHOLDS_MISSING_OR_INVALID" in b for b in report["blockers"])
    assert any("GIT_BRANCH_DIVERGED" in b for b in report["blockers"])
    assert any("CONTROL_PLANE_TELEMETRY_STALE" in b for b in report["blockers"])
    assert any("PENDING_PREVIEW_VALIDATION_JOBS" in b for b in report["blockers"])
    assert any("BROWSER_ENGINE_NOT_PASS:webkit" in b for b in report["blockers"])


def test_required_defaults_include_m08_to_m12_p0_storage_r2_and_knowledge_lessons():
    required_jobs = set(DEFAULT_REQUIRED_CERTIFIED_JOBS)
    for jid in (
        "EDARSAHUB-UX-M08-HANDOFF-DOMAIN-RECONCILIATION-R1-20261218",
        "EDARSAHUB-UX-M09-STORAGE-POLICY-HYGIENE-R1-20261218",
        "EDARSAHUB-UX-M10-GOLD-MAXIMS-NORMATIVE-R1-20261218",
        "EDARSAHUB-UX-M11-DESKTOP-MOBILE-VISUAL-A11Y-R1-20261218",
        "EDARSAHUB-UX-M12-HUMAN-TESTING-READINESS-R1-20261218",
        "EDARSAHUB-P0-STORAGE-POLICY-V1-PREVENTION-R2-20261218",
    ):
        assert jid in required_jobs

    required_lessons = set(REQUIRED_KNOWLEDGE_LESSONS)
    for lid in (
        "LESSON-M3-PREVIEW-HMR-ISTRANSIENTERROR-SAFARI-REDIRECT",
        "LESSON-AUDIT-RELAY-DEAD-CREDENTIAL-SOCKET-AND-WEBPACK-DISK-PRESSURE",
        "LESSON-P0-STORAGE-NVME0N6-SHARED-VOLUME-PREVENTION",
        "LESSON-M12-READINESS-EVALUATOR-FAIL-CLOSED-AND-REPORTE-FALLOS-E2E",
        "LESSON-MB14-MB16-SEMANTIC-VERIFIER-AND-PREVIEW-OPERATIONAL-PARITY",
    ):
        assert lid in required_lessons
