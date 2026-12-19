"""MB41 Adaptive BOS M5A-M5E: Fail-closed semantic verifier tests for reuse_existing_capabilities & no_duplicate_work."""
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


def _seed_handoff(
    qroot: Path,
    handoff_id: str,
    *,
    target_domain: str,
    request_key: str,
    requested_capability: str = "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
) -> None:
    hdir = qroot / "maintenance" / "handoffs"
    hdir.mkdir(parents=True, exist_ok=True)
    record = {
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": handoff_id,
        "dependency_id": f"DEP-{handoff_id}",
        "request_key": request_key,
        "source_domain": "ARCHITECTURE",
        "target_domain": target_domain,
        "owner_domain": target_domain,
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "ESCALATED_HUMAN_REQUIRED",
        "classification": "TARGET_BOUNDED_CONTEXT_REQUIRED",
        "requested_capability": requested_capability,
        "acceptance_criteria": [
            "reuse_existing_capabilities",
            "no_duplicate_work",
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
    (hdir / f"{handoff_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


def _seed_readonly_result(
    qroot: Path,
    *,
    job_id: str,
    target_domain: str,
    evidence_paths: list[str],
    published: bool = True,
    capability: str = "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
) -> None:
    (qroot / "done").mkdir(parents=True, exist_ok=True)
    (qroot / "results").mkdir(parents=True, exist_ok=True)
    (qroot / "published").mkdir(parents=True, exist_ok=True)
    (qroot / "done" / f"{job_id}.json").write_text(
        json.dumps({
            "job": {
                "schema": "edarsahub.worker-job.v2",
                "job_id": job_id,
                "mode": "READ_ONLY",
                "capability": capability,
                "production_allowed": False,
                "scheduling": {"bounded_context": target_domain},
            }
        }),
        encoding="utf-8",
    )
    (qroot / "results" / f"{job_id}.json").write_text(
        json.dumps({
            "schema": "edarsahub.worker-result.v2",
            "job_id": job_id,
            "status": "READ_ONLY_COMPLETE",
            "capability": capability,
            "executor": "universal-job-dispatcher",
            "tests": "PASS",
            "quality_gate": "PASS",
            "certification": "CERTIFIED_READ_ONLY",
            "work_completion": "COMPLETE",
            "percent_complete": 100,
            "checks": [
                {
                    "type": "repository_contract_audit",
                    "status": "PASS",
                    "repository_evidence": {
                        "status": "PASS",
                        "head_sha": "d37bc7b07e96f8760a4320136d5841487a75e80e",
                        "evidence": [{"path": p, "matched_terms": ["pricing"]} for p in evidence_paths],
                    },
                }
            ],
            "files_changed": [],
            "production_touched": False,
            "blockers": [],
            "started_at_utc": "2026-12-18T22:10:00Z",
            "completed_at_utc": "2026-12-18T22:11:00Z",
            "summary_es": "Auditoria READ_ONLY certificada",
        }),
        encoding="utf-8",
    )
    if published:
        (qroot / "published" / f"{job_id}.json").write_text(
            f"published=2026-12-18T22:12:00Z\ncommit={'c' * 40}\ncertification=CERTIFIED_READ_ONLY\n",
            encoding="utf-8",
        )


def test_mb41_semantic_verifier_passes_with_real_readonly_evidence_and_no_duplicates(tmp_path):
    qroot = tmp_path / "queue"
    hid = "HO-ARCHITECTURE-BILLING-DEC2659999C8FEEA"
    jid = "SEM-REQUEST-37E8C336FC9F91D802ACE0A7"
    _seed_handoff(qroot, hid, target_domain="BILLING", request_key="MB41-ADAPTIVE-BOS-BILLING-R1")
    _seed_readonly_result(
        qroot,
        job_id=jid,
        target_domain="BILLING",
        evidence_paths=[
            "backend/modules/agent_harness/ai_inference_authority.py",
            "backend/modules/comercial/services/pricing_ai_service.py",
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
    assert out["lifecycle_state"] == "RETURNED_TO_SOURCE"
    sem = out["handoff"]["semantic_validation"]
    assert sem["satisfied"] is True
    assert set(sem["met_criteria"]) == {
        "reuse_existing_capabilities",
        "no_duplicate_work",
        "production_touched_false",
    }


def test_mb41_semantic_verifier_fails_closed_on_empty_evidence_or_canary(tmp_path):
    qroot = tmp_path / "queue"
    hid = "HO-ARCHITECTURE-IAASSISTANT-EEEBFBA729C30952"
    jid = "SEM-REQUEST-EMPTY-EVIDENCE-TEST"
    _seed_handoff(qroot, hid, target_domain="IA_ASSISTANT", request_key="MB41-ADAPTIVE-BOS-IA_ASSISTANT-R1")
    _seed_readonly_result(qroot, job_id=jid, target_domain="IA_ASSISTANT", evidence_paths=[])
    out = handoff_mod.link_certified_resolution_to_handoff(
        hid,
        jid,
        current_user=_actor(),
        state_root=qroot,
        repo_root=REPO_ROOT,
    )
    assert out["dependency_satisfied"] is False
    assert "reuse_existing_capabilities" in out["handoff"]["semantic_validation"]["unmet_criteria"]


def test_mb41_semantic_verifier_fails_closed_when_duplicate_handoff_exists(tmp_path):
    qroot = tmp_path / "queue"
    hid1 = "HO-ARCHITECTURE-COMMERCIALSTRA-860C1F6C770A1653"
    hid2 = "HO-ARCHITECTURE-COMMERCIALSTRA-9999999999999999"
    jid = "SEM-REQUEST-COMMERCIAL-TEST"
    _seed_handoff(qroot, hid1, target_domain="COMMERCIAL_STRATEGY", request_key="MB41-ADAPTIVE-BOS-COMMERCIAL_STRATEGY-R1")
    _seed_handoff(qroot, hid2, target_domain="COMMERCIAL_STRATEGY", request_key="MB41-ADAPTIVE-BOS-COMMERCIAL_STRATEGY-R1")
    _seed_readonly_result(
        qroot,
        job_id=jid,
        target_domain="COMMERCIAL_STRATEGY",
        evidence_paths=["backend/modules/comercial/services/benchmark_service.py"],
    )
    out = handoff_mod.link_certified_resolution_to_handoff(
        hid1,
        jid,
        current_user=_actor(),
        state_root=qroot,
        repo_root=REPO_ROOT,
    )
    assert out["dependency_satisfied"] is False
    assert "no_duplicate_work" in out["handoff"]["semantic_validation"]["unmet_criteria"]


def _seed_semantic_extract_result(
    qroot: Path,
    *,
    job_id: str,
    source_job_id: str,
    target_domain: str = "COMMERCIAL_STRATEGY",
    published: bool = True,
    source_production_touched: bool = False,
) -> None:
    (qroot / "done").mkdir(parents=True, exist_ok=True)
    (qroot / "results").mkdir(parents=True, exist_ok=True)
    (qroot / "published").mkdir(parents=True, exist_ok=True)
    (qroot / "done" / f"{job_id}.json").write_text(
        json.dumps({
            "job": {
                "schema": "edarsahub.worker-job.v2",
                "job_id": job_id,
                "mode": "READ_ONLY",
                "production_allowed": False,
                "scheduling": {"bounded_context": target_domain},
            }
        }),
        encoding="utf-8",
    )
    (qroot / "results" / f"{job_id}.json").write_text(
        json.dumps({
            "schema": "edarsahub.worker-result.v2",
            "job_id": job_id,
            "status": "READ_ONLY_COMPLETE",
            "executor": "universal-job-dispatcher",
            "tests": "PASS",
            "quality_gate": "PASS",
            "certification": "CERTIFIED_READ_ONLY",
            "work_completion": "COMPLETE",
            "percent_complete": 100,
            "checks": [
                {
                    "type": "worker_result_semantic_extract",
                    "status": "PASS",
                    "semantic_evidence": {
                        "status": "PASS",
                        "source_result_read_status": "RESULT_READ_OK",
                        "source_certification": "CERTIFIED_READ_ONLY",
                        "source_status": "READ_ONLY_COMPLETE",
                        "source_quality_gate": "PASS",
                        "source_production_touched": source_production_touched,
                        "source_result_commit": "9" * 40,
                        "source_result_blob_sha": "f" * 40,
                        "source_result_path": f"worker_queue/results/{source_job_id}.json",
                        "semantic_fields": {"last_gate_executed": source_job_id},
                    },
                }
            ],
            "files_changed": [],
            "production_touched": False,
            "blockers": [],
            "started_at_utc": "2026-12-19T05:28:49Z",
            "completed_at_utc": "2026-12-19T05:28:50Z",
            "summary_es": "Extraccion semantica READ_ONLY certificada",
        }),
        encoding="utf-8",
    )
    if published:
        (qroot / "published" / f"{job_id}.json").write_text(
            f"published=2026-12-19T05:30:10Z\ncommit={'8' * 40}\ncertification=CERTIFIED_READ_ONLY\n",
            encoding="utf-8",
        )


def test_mb41_mmb05_semantic_extract_reuses_certified_source_and_handoffs(tmp_path):
    qroot = tmp_path / "queue"
    src_job = "SEM-REQUEST-1C48B91000889422C6C78746"
    extract_job = "SEM-REQUEST-4CA3CAFD4BCD5CFA55DA82C7"
    ref_h1 = "HO-ARCHITECTURE-COMMERCIALSTRA-860C1F6C770A1653"
    ref_h2 = "HO-ARCHITECTURE-COMMERCIALSTRA-C87358BAEE1E5DAF"
    mmb05_hid = "HO-ARCHITECTURE-COMMERCIALSTRA-09D4D94740C19A35"

    # Seed certified source job with real repository evidence files
    _seed_readonly_result(
        qroot,
        job_id=src_job,
        target_domain="COMMERCIAL_STRATEGY",
        evidence_paths=[
            "docs/ARCHITECTURE/MB41_ADAPTIVE_BOS_HYBRID_MODEL_V1.md",
            "backend/modules/comercial_benchmark/collective_consent.py",
        ],
        published=True,
    )
    # Seed the two referenced certified handoffs
    for rh in (ref_h1, ref_h2):
        _seed_handoff(qroot, rh, target_domain="COMMERCIAL_STRATEGY", request_key=f"KEY-{rh}")
        p = qroot / "maintenance" / "handoffs" / f"{rh}.json"
        rec = json.loads(p.read_text(encoding="utf-8"))
        rec["lifecycle_state"] = "RETURNED_TO_SOURCE"
        rec["dependency_satisfied"] = True
        rec["certification"] = "CERTIFIED_READ_ONLY"
        p.write_text(json.dumps(rec, indent=2), encoding="utf-8")

    # Seed MMB05 handoff referencing both certified handoffs
    _seed_handoff(
        qroot,
        mmb05_hid,
        target_domain="COMMERCIAL_STRATEGY",
        request_key="MMB05-ADAPTIVE-BOS-LAUNCH-COORD-R1",
        requested_capability="WORKER_RESULT_SEMANTIC_EXTRACT",
    )
    mmb05_p = qroot / "maintenance" / "handoffs" / f"{mmb05_hid}.json"
    mmb05_rec = json.loads(mmb05_p.read_text(encoding="utf-8"))
    mmb05_rec["source_objective"] = (
        f"Coordinar plan de lanzamiento progresivo Adaptive BOS reutilizando {ref_h1} y {ref_h2} certificados."
    )
    mmb05_p.write_text(json.dumps(mmb05_rec, indent=2), encoding="utf-8")

    _seed_semantic_extract_result(qroot, job_id=extract_job, source_job_id=src_job, published=True)

    out = handoff_mod.link_certified_resolution_to_handoff(
        mmb05_hid,
        extract_job,
        current_user=_actor(),
        state_root=qroot,
        repo_root=REPO_ROOT,
    )
    assert out["dependency_satisfied"] is True
    assert out["lifecycle_state"] == "RETURNED_TO_SOURCE"
    sem = out["handoff"]["semantic_validation"]
    assert sem["satisfied"] is True
    assert sem["details"]["verifier"] == "TRUSTED_CANONICAL_DOMAIN_EVIDENCE_VERIFIER_MB14"
    assert set(sem["met_criteria"]) == {
        "reuse_existing_capabilities",
        "no_duplicate_work",
        "production_touched_false",
    }
    assert "referenced_certified_handoffs=2/2" in sem["details"]["criteria_proof"]["reuse_existing_capabilities"]


def test_mb41_mmb05_semantic_extract_fails_closed_if_referenced_handoff_unsatisfied(tmp_path):
    qroot = tmp_path / "queue"
    src_job = "SEM-REQUEST-1C48B91000889422C6C78746"
    extract_job = "SEM-REQUEST-4CA3CAFD4BCD5CFA55DA82C7"
    ref_h1 = "HO-ARCHITECTURE-COMMERCIALSTRA-860C1F6C770A1653"
    mmb05_hid = "HO-ARCHITECTURE-COMMERCIALSTRA-09D4D94740C19A35"

    _seed_readonly_result(
        qroot,
        job_id=src_job,
        target_domain="COMMERCIAL_STRATEGY",
        evidence_paths=["docs/ARCHITECTURE/MB41_ADAPTIVE_BOS_HYBRID_MODEL_V1.md"],
        published=True,
    )
    # Referenced handoff is NOT satisfied -> MUST fail closed
    _seed_handoff(qroot, ref_h1, target_domain="COMMERCIAL_STRATEGY", request_key="UNSAT-KEY")
    _seed_handoff(
        qroot,
        mmb05_hid,
        target_domain="COMMERCIAL_STRATEGY",
        request_key="MMB05-ADAPTIVE-BOS-LAUNCH-COORD-R1",
        requested_capability="WORKER_RESULT_SEMANTIC_EXTRACT",
    )
    mmb05_p = qroot / "maintenance" / "handoffs" / f"{mmb05_hid}.json"
    mmb05_rec = json.loads(mmb05_p.read_text(encoding="utf-8"))
    mmb05_rec["source_objective"] = f"Reutilizando {ref_h1}."
    mmb05_p.write_text(json.dumps(mmb05_rec, indent=2), encoding="utf-8")

    _seed_semantic_extract_result(qroot, job_id=extract_job, source_job_id=src_job, published=True)

    out = handoff_mod.link_certified_resolution_to_handoff(
        mmb05_hid,
        extract_job,
        current_user=_actor(),
        state_root=qroot,
        repo_root=REPO_ROOT,
    )
    assert out["dependency_satisfied"] is False
    assert "reuse_existing_capabilities" in out["handoff"]["semantic_validation"]["unmet_criteria"]
    assert "referenced_handoff_not_certified_satisfied" in out["handoff"]["semantic_validation"]["details"]["criteria_proof"]["reuse_existing_capabilities"]
