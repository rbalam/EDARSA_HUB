"""MB14: Pruebas positivas y negativas del verificador semántico de evidencia de dominio
para HO-UX-WORKERCONTROLP-B6C668C1D4FFB5BB y HO-UX-ARCHITECTURE-87844855D29B8DA1.

Garantiza que `dependency_satisfied=True` NUNCA se fuerza: solo se otorga cuando cada
criterio de aceptación está probado en el commit/repo real y su atestación SHA-bound.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod


def _actor() -> dict:
    return {
        "usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "role": "SUPERADMIN",
        "roles": ["SUPERADMIN"],
        "permissions": ["*"],
        "es_super_admin": True,
    }


def _seed_handoff(qroot: Path, handoff_id: str, *, target_domain: str, criteria: list[str]) -> None:
    hdir = qroot / "maintenance" / "handoffs"
    hdir.mkdir(parents=True, exist_ok=True)
    record = {
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": handoff_id,
        "dependency_id": f"DEP-{handoff_id}",
        "request_key": f"REQ-{handoff_id}",
        "source_domain": "UX",
        "target_domain": target_domain,
        "owner_domain": target_domain,
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "ESCALATED_HUMAN_REQUIRED",
        "classification": "TARGET_BOUNDED_CONTEXT_REQUIRED",
        "acceptance_criteria": criteria,
        "dependency_satisfied": False,
        "certification": "NOT_CERTIFIED",
        "production_allowed": False,
        "production_touched": False,
        "history": [],
        "payload_fingerprint": "a" * 64,
        "initial_payload_fingerprint": "a" * 64,
        "core_fingerprint": "b" * 64,
    }
    (hdir / f"{handoff_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


def _seed_job_evidence(
    qroot: Path,
    *,
    job_id: str,
    commit_sha: str,
    objective: str,
    files_changed: list[str],
    include_attestation: bool = True,
) -> None:
    (qroot / "done").mkdir(parents=True, exist_ok=True)
    (qroot / "results").mkdir(parents=True, exist_ok=True)
    (qroot / "published").mkdir(parents=True, exist_ok=True)
    att_dir = qroot.parent / "mirror-sync" / "reporting" / "test_attestations"
    att_dir.mkdir(parents=True, exist_ok=True)

    (qroot / "done" / f"{job_id}.json").write_text(
        json.dumps({
            "job": {
                "schema": "edarsahub.worker-job.v2",
                "job_id": job_id,
                "mode": "MUTATION",
                "objective": objective,
                "production_allowed": False,
                "scheduling": {"bounded_context": "EDARSAHUB"},
            }
        }),
        encoding="utf-8",
    )
    (qroot / "results" / f"{job_id}.json").write_text(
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
            "files_changed": files_changed,
            "commit_created": True,
            "push_attempted": True,
            "push_result": "PASS",
            "base_sha": "1" * 40,
            "candidate_sha": commit_sha,
            "development_sha": commit_sha,
            "remote_after_push": commit_sha,
            "production_touched": False,
            "blockers": [],
            "started_at_utc": "2026-12-18T06:10:00Z",
            "completed_at_utc": "2026-12-18T06:11:00Z",
            "summary_es": "Integrado y certificado",
        }),
        encoding="utf-8",
    )
    (qroot / "published" / f"{job_id}.json").write_text(
        f"published=2026-12-18T06:14:00Z\ncommit={'e' * 40}\ncertification=CERTIFIED\n",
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
                "files_changed": files_changed,
                "generated_at_utc": "2026-12-18T06:14:00Z",
                "summary_es": "Atestacion certificada",
            }),
            encoding="utf-8",
        )


def test_mb14_m5_handoff_semantic_verification_passes_with_real_certified_commit(tmp_path):
    qroot = tmp_path / "queue"
    hid = "HO-UX-WORKERCONTROLP-B6C668C1D4FFB5BB"
    jid = "EDARSAHUB-UX-M05-FAVORITES-RECONCILED-R1-20261218"
    sha = "c4b405feab8e1b3ecac8e4a6e85536e0c7cf82e4"
    _seed_handoff(
        qroot,
        hid,
        target_domain="WORKER_CONTROL_PLANE",
        criteria=[
            "reuse_PREP-UX-C996BEBEE01B",
            "preserve_P0_pool_and_nonblocking",
            "verify_multitab_favorites",
            "prepare_current_head_package",
            "production_touched_false",
        ],
    )
    _seed_job_evidence(
        qroot,
        job_id=jid,
        commit_sha=sha,
        objective=f"M5 Favoritos reconciliado ({hid} / PREP-UX-C996BEBEE01B)",
        files_changed=[
            "backend/modules/sistema/menu_service.py",
            "backend/modules/sistema/menu_routes.py",
            "frontend/src/hooks/useMenuFavorites.js",
            "frontend/src/services/menuContextService.js",
            "backend/tests/test_ux_m05_navigation_favorites_contract.py",
        ],
    )

    out = handoff_mod.link_certified_resolution_to_handoff(
        hid,
        jid,
        current_user=_actor(),
        state_root=qroot,
        repo_root=REPO_ROOT,
    )
    assert out["dependency_satisfied"] is True
    assert out["certification"] == "CERTIFIED"
    assert out["production_touched"] is False
    saved = handoff_mod.load_handoff(hid, state_root=qroot)
    assert saved is not None
    assert saved["semantic_validation"]["satisfied"] is True
    assert saved["semantic_validation"]["unmet_criteria"] == []
    assert saved["semantic_validation"]["details"]["verifier"] == "TRUSTED_CANONICAL_DOMAIN_EVIDENCE_VERIFIER_MB14"


def test_mb14_m10_handoff_semantic_verification_passes_with_real_certified_commit(tmp_path):
    qroot = tmp_path / "queue"
    hid = "HO-UX-ARCHITECTURE-87844855D29B8DA1"
    jid = "EDARSAHUB-UX-M10-GOLD-MAXIMS-NORMATIVE-R1-20261218"
    sha = "dc98d18e7600c5b2eb6648d1bf19d4f54b9d9618"
    _seed_handoff(
        qroot,
        hid,
        target_domain="ARCHITECTURE",
        criteria=[
            "reuse_existing_gold_maxims",
            "avoid_duplicate_rules",
            "preserve_security_and_financial_integrity",
            "prepare_normative_diff",
            "production_touched_false",
        ],
    )
    _seed_job_evidence(
        qroot,
        job_id=jid,
        commit_sha=sha,
        objective=f"M10 Máximas de Oro ({hid})",
        files_changed=[
            "docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md",
            "backend/tests/test_ux_m10_gold_maxims_normative_contract.py",
        ],
    )

    out = handoff_mod.link_certified_resolution_to_handoff(
        hid,
        jid,
        current_user=_actor(),
        state_root=qroot,
        repo_root=REPO_ROOT,
    )
    assert out["dependency_satisfied"] is True
    assert out["certification"] == "CERTIFIED"
    assert out["production_touched"] is False
    saved = handoff_mod.load_handoff(hid, state_root=qroot)
    assert saved["semantic_validation"]["satisfied"] is True
    assert saved["semantic_validation"]["unmet_criteria"] == []


def test_mb14_fails_closed_when_domain_evidence_is_incomplete(tmp_path):
    qroot = tmp_path / "queue"
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "docs").mkdir(parents=True)
    # Tampered doc missing MÁXIMA 12 and containing duplicate MÁXIMA 1
    (fake_repo / "docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md").write_text(
        "### MÁXIMA 1: A\n### MÁXIMA 1: DUPLICADA\n",
        encoding="utf-8",
    )
    hid = "HO-UX-ARCHITECTURE-87844855D29B8DA1"
    jid = "EDARSAHUB-UX-M10-INCOMPLETE-R1-20261218"
    sha = "f" * 40
    _seed_handoff(
        qroot,
        hid,
        target_domain="ARCHITECTURE",
        criteria=[
            "reuse_existing_gold_maxims",
            "avoid_duplicate_rules",
            "preserve_security_and_financial_integrity",
            "prepare_normative_diff",
            "production_touched_false",
        ],
    )
    _seed_job_evidence(
        qroot,
        job_id=jid,
        commit_sha=sha,
        objective=f"Incomplete attempt ({hid})",
        files_changed=["docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md"],
    )

    out = handoff_mod.link_certified_resolution_to_handoff(
        hid,
        jid,
        current_user=_actor(),
        state_root=qroot,
        repo_root=fake_repo,
    )
    assert out["dependency_satisfied"] is False
    saved = handoff_mod.load_handoff(hid, state_root=qroot)
    assert saved["semantic_validation"]["satisfied"] is False
    assert "avoid_duplicate_rules" in saved["semantic_validation"]["unmet_criteria"]
    assert "prepare_normative_diff" in saved["semantic_validation"]["unmet_criteria"]
