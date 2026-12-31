"""Regression tests for Domain 8 fail-closed verifier (HO-UX-WORKERCONTROLP-EDA37041DEDCE60C) & V4.3 plan readiness."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "backend", ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tools.mirror_sync import worker_cross_domain_handoff as wch


def _seed_domain8_state(tmp_path: Path) -> tuple[Path, Path, dict, dict]:
    repo = tmp_path / "repo"
    repo.mkdir()
    qroot = repo / ".git" / "universal-worker-queue"
    for sub in ("results", "maintenance/forensics", "orchestrator/v43_plans"):
        (qroot / sub).mkdir(parents=True, exist_ok=True)

    rca_file = qroot / "maintenance" / "forensics" / "RCA_87f7c057-f5fe-4c5f-82a7-baff47a3b67f.MD"
    rca_file.write_text("# RCA 87f7c057\n", encoding="utf-8")
    rca_sha = hashlib.sha256(rca_file.read_bytes()).hexdigest()

    plan_file = qroot / "orchestrator" / "v43_plans" / "P0-STABILITY-RCA-RELEASE-V43-PLAN-20261219.json"
    plan_file.write_text(json.dumps({"plan_id": "P0-STABILITY-RCA-RELEASE-V43-PLAN-20261219"}), encoding="utf-8")

    iso_file = qroot / "maintenance" / "forensics" / "P0-STABILITY-MB01-07-WORKTREE-ISOLATION.json"
    iso_file.write_text(json.dumps({"isolated_commit_sha": "a" * 40, "production_touched": False}), encoding="utf-8")

    (qroot / "results" / "SEM-REQUEST-62D522C770DA0F87838A0820.json").write_text(json.dumps({
        "job_id": "SEM-REQUEST-62D522C770DA0F87838A0820",
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "production_touched": False,
    }), encoding="utf-8")

    coord = {
        "schema": "edarsahub.p0-stability-rca-v43-coordination.v1",
        "handoff_id": "HO-UX-WORKERCONTROLP-EDA37041DEDCE60C",
        "evidence_sha256": "b" * 64,
        "production_touched": False,
        "existing_rca": {
            "reused": True,
            "forensic_path": str(rca_file),
            "rca_sha256": rca_sha,
            "active_run_id": "87f7c057-f5fe-4c5f-82a7-baff47a3b67f",
            "preserved_branch": "recovery/preserved-platform-0d580673acfe",
        },
        "auth_sql_timeout_root_cause": {
            "verified": True,
            "root_cause": "create_session timeout=5.0 on tier_0 50m CPU",
            "code_locations": ["backend/modules/auth/routes.py:177-196"],
            "integrated_commit_sha": "dbe21cde6b",
        },
        "scheduler_health_correlation": {
            "verified": True,
            "restricted_sync_modified": False,
        },
        "commercial_schema_profile": {
            "identified": True,
            "primary_profile_code": "COMERCIAL_POS_COMANDA_SCHEMA_METADATA",
            "reused_certified_job_id": "SEM-REQUEST-62D522C770DA0F87838A0820",
            "restricted_sync_modified": False,
        },
        "existing_lab": {
            "reused": True,
            "sealed_lab_profiles": ["LAB_SOFTRESTAURANT_SCHEMA_METADATA_V1", "LAB_MANAGEMENTPRO_SCHEMA_METADATA_V1"],
            "non_production_only": True,
        },
        "release_candidate_freeze_plan": {
            "ready": True,
            "v43_plan_id": "P0-STABILITY-RCA-RELEASE-V43-PLAN-20261219",
            "v43_plan_state_path": str(plan_file),
            "isolated_manifest_path": str(iso_file),
            "integrated_stability_commit_sha": "dbe21cde6b",
            "production_freeze_required_before_publish": True,
        },
    }
    (qroot / "maintenance" / "p0_stability_rca_v43_coordination.json").write_text(json.dumps(coord), encoding="utf-8")

    handoff = {
        "handoff_id": "HO-UX-WORKERCONTROLP-EDA37041DEDCE60C",
        "source_domain": "UX",
        "target_domain": "WORKER_CONTROL_PLANE",
        "acceptance_criteria": [
            "existing_rca_reused",
            "auth_sql_timeout_root_cause_verified",
            "scheduler_health_correlation_verified",
            "commercial_schema_profile_identified",
            "existing_lab_reused",
            "release_candidate_freeze_plan",
            "production_touched_false",
        ],
    }
    cert_ev = {
        "job_id": "EDARSAHUB-P0-V43-UX-STABILITY-RCA-HANDOFF-CLOSURE-R2-20261219",
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "published_result_commit": "d" * 40,
        "production_touched": False,
    }
    return repo, qroot, handoff, cert_ev


def test_domain8_p0_stability_rca_verifier_positive_and_fail_closed(tmp_path: Path):
    repo, qroot, handoff, cert_ev = _seed_domain8_state(tmp_path)
    ok_res = wch.verify_domain_acceptance_criteria_from_evidence(handoff, cert_ev, repo_root=repo, state_root=qroot)
    assert ok_res is not None
    assert ok_res["satisfied"] is True
    assert len(ok_res["met_criteria"]) == 7
    assert ok_res["unmet_criteria"] == []

    cp = qroot / "maintenance" / "p0_stability_rca_v43_coordination.json"
    doc = json.loads(cp.read_text(encoding="utf-8"))
    doc["scheduler_health_correlation"]["restricted_sync_modified"] = True
    cp.write_text(json.dumps(doc), encoding="utf-8")
    bad = wch.verify_domain_acceptance_criteria_from_evidence(handoff, cert_ev, repo_root=repo, state_root=qroot)
    assert bad is not None and bad["satisfied"] is False
    assert "scheduler_health_correlation_verified" in bad["unmet_criteria"]

    doc["scheduler_health_correlation"]["restricted_sync_modified"] = False
    doc["existing_rca"]["rca_sha256"] = "0" * 64
    cp.write_text(json.dumps(doc), encoding="utf-8")
    bad2 = wch.verify_domain_acceptance_criteria_from_evidence(handoff, cert_ev, repo_root=repo, state_root=qroot)
    assert bad2 is not None and bad2["satisfied"] is False
    assert "existing_rca_reused" in bad2["unmet_criteria"]
