"""M8: Reconciliación fail-closed de HANDOFF_RESOLUTION_DOMAIN_MISMATCH para jobs umbrella EDARSAHUB
vinculados explícitamente a un handoff certificado (p.ej. HO-UX-WORKERCONTROLP-B6C668C1D4FFB5BB),
preservando rechazo estricto ante dominios foráneos o jobs no vinculados.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod


def _canonical_actor() -> dict:
    return {
        "usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "role": "SUPERADMIN",
        "roles": ["SUPERADMIN"],
        "permissions": ["*"],
        "es_super_admin": True,
    }


def _seed_handoff(qroot: Path, handoff_id: str, *, target_domain: str = "WORKER_CONTROL_PLANE") -> Path:
    hdir = qroot / "maintenance" / "handoffs"
    hdir.mkdir(parents=True, exist_ok=True)
    record = {
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": handoff_id,
        "dependency_id": f"DEP-{handoff_id}",
        "request_key": "UX-M5-FAVORITES-RECONCILE",
        "source_domain": "UX",
        "target_domain": target_domain,
        "owner_domain": target_domain,
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "ESCALATED_HUMAN_REQUIRED",
        "classification": "TARGET_BOUNDED_CONTEXT_REQUIRED",
        "acceptance_criteria": [
            "reuse_PREP-UX-C996BEBEE01B",
            "preserve_P0_pool_and_nonblocking",
            "verify_multitab_favorites",
            "production_touched_false",
        ],
        "dependency_satisfied": False,
        "certification": "NOT_CERTIFIED",
        "production_allowed": False,
        "production_touched": False,
        "history": [],
        "payload_fingerprint": "a" * 64,
        "initial_payload_fingerprint": "a" * 64,
        "core_fingerprint": "b" * 64,
    }
    p = hdir / f"{handoff_id}.json"
    p.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return p


def _seed_certified_worker_job(
    qroot: Path,
    job_id: str,
    *,
    bounded_context: str,
    objective: str,
    commit_sha: str = "c4b405feab8e1b3ecac8e4a6e85536e0c7cf82e4",
    published_commit: str = "915695f103b1649af2d142b4566bd969741a2cc6",
) -> None:
    (qroot / "done").mkdir(parents=True, exist_ok=True)
    (qroot / "results").mkdir(parents=True, exist_ok=True)
    (qroot / "published").mkdir(parents=True, exist_ok=True)

    done_doc = {
        "job": {
            "schema": "edarsahub.worker-job.v2",
            "job_id": job_id,
            "mode": "MUTATION",
            "objective": objective,
            "production_allowed": False,
            "scheduling": {"bounded_context": bounded_context},
        }
    }
    (qroot / "done" / f"{job_id}.json").write_text(json.dumps(done_doc), encoding="utf-8")

    result_doc = {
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
        "files_changed": ["backend/modules/sistema/menu_service.py"],
        "commit_created": True,
        "push_attempted": True,
        "push_result": "PASS",
        "base_sha": "32297ccd655062f2ab27cd94b2e0607191cac7f4",
        "candidate_sha": commit_sha,
        "development_sha": commit_sha,
        "remote_after_push": commit_sha,
        "production_touched": False,
        "blockers": [],
        "started_at_utc": "2026-12-18T06:10:50Z",
        "completed_at_utc": "2026-12-18T06:11:25Z",
        "summary_es": "M5 reconciliado y certificado",
    }
    (qroot / "results" / f"{job_id}.json").write_text(json.dumps(result_doc), encoding="utf-8")

    (qroot / "published" / f"{job_id}.json").write_text(
        f"published=2026-12-18T06:14:27Z\ncommit={published_commit}\ncertification=CERTIFIED\n",
        encoding="utf-8",
    )

    att_dir = qroot.parent / "mirror-sync" / "reporting" / "test_attestations"
    att_dir.mkdir(parents=True, exist_ok=True)
    att_doc = {
        "schema": "edarsahub.test-attestation.v1",
        "job_id": job_id,
        "source_sha": commit_sha,
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
        "files_changed": ["backend/modules/sistema/menu_service.py"],
        "generated_at_utc": "2026-12-18T06:14:27Z",
        "summary_es": "M5 reconciliado y certificado",
    }
    (att_dir / f"{commit_sha}.json").write_text(json.dumps(att_doc), encoding="utf-8")


def test_umbrella_edarsahub_job_explicitly_bound_to_handoff_reconciles_cleanly(tmp_path):
    qroot = tmp_path / "queue"
    hid = "HO-UX-WORKERCONTROLP-B6C668C1D4FFB5BB"
    jid = "EDARSAHUB-UX-M05-FAVORITES-RECONCILED-R1-20261218"
    _seed_handoff(qroot, hid, target_domain="WORKER_CONTROL_PLANE")
    _seed_certified_worker_job(
        qroot,
        jid,
        bounded_context="EDARSAHUB",
        objective=f"M5 Favoritos reconciliado sobre HEAD vigente ({hid} / PREP-UX-C996BEBEE01B)",
    )

    out = handoff_mod.link_certified_resolution_to_handoff(
        hid,
        jid,
        current_user=_canonical_actor(),
        state_root=qroot,
    )
    assert out["handoff_updated"] is True
    assert out["handoff_id"] == hid
    assert out["job_id"] == jid
    assert out["production_touched"] is False
    saved = handoff_mod.load_handoff(hid, state_root=qroot)
    assert saved is not None
    assert saved["resolution_job_id"] == jid


def test_unrelated_umbrella_edarsahub_job_without_handoff_binding_fails_closed(tmp_path):
    qroot = tmp_path / "queue"
    hid = "HO-UX-WORKERCONTROLP-B6C668C1D4FFB5BB"
    jid = "EDARSAHUB-UNRELATED-JOB-R1-20261218"
    _seed_handoff(qroot, hid, target_domain="WORKER_CONTROL_PLANE")
    _seed_certified_worker_job(
        qroot,
        jid,
        bounded_context="EDARSAHUB",
        objective="Unrelated refactor with no reference to any handoff",
    )

    with pytest.raises(handoff_mod.HandoffSecurityError, match="HANDOFF_RESOLUTION_DOMAIN_MISMATCH"):
        handoff_mod.link_certified_resolution_to_handoff(
            hid,
            jid,
            current_user=_canonical_actor(),
            state_root=qroot,
        )


def test_foreign_specific_domain_always_fails_closed_even_if_mentioning_handoff_id(tmp_path):
    qroot = tmp_path / "queue"
    hid = "HO-UX-WORKERCONTROLP-B6C668C1D4FFB5BB"
    jid = "SEM-FOREIGN-FINANZAS-001"
    _seed_handoff(qroot, hid, target_domain="WORKER_CONTROL_PLANE")
    _seed_certified_worker_job(
        qroot,
        jid,
        bounded_context="FINANZAS_CXP",
        objective=f"Foreign domain attempt mentioning {hid}",
    )

    with pytest.raises(handoff_mod.HandoffSecurityError, match="HANDOFF_RESOLUTION_DOMAIN_MISMATCH"):
        handoff_mod.link_certified_resolution_to_handoff(
            hid,
            jid,
            current_user=_canonical_actor(),
            state_root=qroot,
        )
