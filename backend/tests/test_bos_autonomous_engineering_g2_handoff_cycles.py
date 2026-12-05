"""G2-R2 consolidation phase 1: isolated infrastructure regression, not functional certification."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT, REPO_ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod
from tools.mirror_sync import worker_lifecycle_recovery as wlr
from tools.mirror_sync import worker_result_semantic_extract as sem_ext


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _make_readonly_repo_audit_result(
    job_id: str,
    *,
    symbol_count: int = 120,
    entry_count: int = 2,
    tamper_prod: bool = False,
    poison_symbol_at_tail: str | None = None,
    poison_entry_at_tail: dict | None = None,
) -> dict:
    entries = []
    for idx in range(entry_count):
        syms = [f"fn_{i}" for i in range(symbol_count)]
        if poison_symbol_at_tail and idx == 0 and syms:
            syms[-1] = poison_symbol_at_tail
        entries.append({
            "path": f"tools/mirror_sync/mod_{idx}.py",
            "candidate_ownership": "tools.mirror_sync",
            "symbols": syms,
            "imports": ["json", "pathlib"],
            "matched_terms": ["prepared_change_lifecycle"],
        })
    if poison_entry_at_tail is not None:
        entries.append(poison_entry_at_tail)
    return {
        "schema": "edarsahub.worker-result.v2",
        "job_id": job_id,
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "quality_gate": "PASS",
        "tests": "PASS",
        "work_completion": "COMPLETE",
        "percent_complete": 100,
        "production_touched": tamper_prod,
        "files_changed": [],
        "blockers": [],
        "started_at_utc": "2026-11-29T21:57:36Z",
        "completed_at_utc": "2026-11-29T21:57:37Z",
        "summary_es": "Auditoria de contrato solo lectura completada.",
        "checks": [
            {
                "type": "repository_contract_audit",
                "status": "PASS",
                "returncode": 0,
                "repository_evidence": {
                    "mode": "READ_ONLY_REPOSITORY",
                    "status": "PASS",
                    "truncated": False,
                    "summary": {"matched_files": len(entries), "scanned_files": 50, "skipped_sensitive": 0},
                    "evidence": entries,
                },
            }
        ],
    }


def test_truncated_evidence_validates_all_items_before_truncation_and_preserves_provenance(tmp_path: Path) -> None:
    # 1. Strict default mode MUST keep rejecting >100 symbols (no regression on canonical limits)
    res_log = _make_readonly_repo_audit_result("SEM-REQUEST-7CFFBA68D957FE406B80322D", symbol_count=106, entry_count=1)
    rev_log = res_log["checks"][0]["repository_evidence"]
    strict_diags: list[str] = []
    assert sem_ext.sanitize_repository_contract_payload(rev_log, diagnostics=strict_diags) is None
    assert strict_diags == ["INVALID_FIELD_LIST"]

    # 2. Explicit bounded truncation validates ALL 106 symbols before truncating to 100 & records provenance
    bounded_diags: list[str] = []
    san_bounded = sem_ext.sanitize_repository_contract_payload(
        rev_log, diagnostics=bounded_diags, allow_bounded_truncation=True,
    )
    assert san_bounded is not None and bounded_diags == []
    chk0 = san_bounded["checks"][0]
    assert chk0["truncated"] is True
    assert len(chk0["evidence"][0]["symbols"]) == sem_ext.MAX_CONTAINER_ITEMS
    prov = chk0["truncation_provenance"]
    assert prov["all_items_validated_before_truncation"] is True
    assert prov["original_evidence_count"] == 1
    assert prov["retained_evidence_count"] == 1
    assert prov["truncated_list_fields"]["tools/mirror_sync/mod_0.py:symbols"] == {
        "original_count": 106,
        "retained_count": 100,
    }
    assert len(prov["validated_source_sha256"]) == 64

    # 3. CRITICAL SECURITY INVARIANT: invalid/sensitive item AFTER index 100 MUST fail closed, never be hidden!
    res_poison_sym = _make_readonly_repo_audit_result(
        "SEM-POISON-TAIL-SYM", symbol_count=106, entry_count=1, poison_symbol_at_tail="password=LEAKED_SECRET",
    )
    poison_diags: list[str] = []
    assert sem_ext.sanitize_repository_contract_payload(
        res_poison_sym["checks"][0]["repository_evidence"],
        diagnostics=poison_diags,
        allow_bounded_truncation=True,
    ) is None
    assert poison_diags == ["INVALID_FIELD_VALUE"]

    res_poison_entry = _make_readonly_repo_audit_result(
        "SEM-POISON-TAIL-ENTRY",
        symbol_count=3,
        entry_count=102,
        poison_entry_at_tail={"path": "tools/mirror_sync/bad.py", "sha256": "not-a-valid-sha"},
    )
    poison_entry_diags: list[str] = []
    assert sem_ext.sanitize_repository_contract_payload(
        res_poison_entry["checks"][0]["repository_evidence"],
        diagnostics=poison_entry_diags,
        allow_bounded_truncation=True,
    ) is None
    assert poison_entry_diags == ["INVALID_SHA256"]



def test_real_acceptance_ho_ventascomercia_comercialpos_semantic_assessment_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hermetic contract regression using the existing ID HO-VENTASCOMERCIA-COMERCIALPOS-2B3168D9D57D2F6E.

    Proves the exact incompatibility between SEMANTIC_REQUIRED_CONSTRAINTS_MISSING (service.py)
    and HANDOFF_SUCCESSOR_ID_FIELDS_INVALID (worker_cross_domain_handoff.py) is eliminated
    WITHOUT creating any parallel transversal POS Gate and with production_touched=False.
    """
    from modules.worker_ingress import service as ingress_service

    qroot = tmp_path / "queue_pos_acceptance"
    hid = "HO-VENTASCOMERCIA-COMERCIALPOS-2B3168D9D57D2F6E"
    res_jid = "SEM-REQUEST-AA495A7E181143F1875F40CA"
    dep_id = f"DEP-{hid}"

    # Mirror the real live handoff & certified terminal resolution in isolated tmp queue
    _write_json(qroot / "maintenance" / "handoffs" / f"{hid}.json", {
        "schema": handoff_mod.SCHEMA_HANDOFF,
        "handoff_id": hid,
        "dependency_id": dep_id,
        "source_domain": "VENTAS_COMERCIAL_POS",
        "target_domain": "COMERCIAL_POS",
        "owner_domain": "COMERCIAL_POS",
        "request_key": "POS3-TO-COMERCIALPOS-GATE-CONTINUITY-RECONCILE-R1-20261205",
        "source_job_id": "SEM-REQUEST-0F3CD7B6FF0DB4FC0A507ACB",
        "resolution_job_id": res_jid,
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "ESCALATED_HUMAN_REQUIRED",
        "executor_status": "SEMANTIC_BLOCKER",
        "exception_code": "HANDOFF_SEMANTIC_CRITERIA_UNMET",
        "dependency_satisfied": False,
        "payload_fingerprint": "a1766f1a5ecc74aa865db9cd0bd4508a292c5151fbba0278113a534fc7b4028b",
        "core_fingerprint": "15440719394d3556a44b5537e419fcb23e4ef3ba999cd8b9f43ad0da6fd3fa03",
        "requested_capability": "WORKER_RESULT_DETAIL_READ",
        "acceptance_criteria": [
            "reuse_existing_certified_POS_and_COMERCIAL_POS_results_without_rerunning_audits",
            "separate_GENERIC_Gate3_semantic_hold_from_POS_functional_gate_numbering",
            "identify_proven_functional_gate_and_next_allowed_gate_or_fail_closed",
            "identify_exact_remaining_authorization_or_source_semantics_blocker",
            "no_parallel_architecture_no_code_or_SQL_writes",
            "production_touched_false",
        ],
        "production_allowed": False,
        "production_touched": False,
    })
    _write_json(qroot / "results" / f"{res_jid}.json", {
        "schema": "edarsahub.worker-result.v2",
        "job_id": res_jid,
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "quality_gate": "PASS",
        "tests": "PASS",
        "work_completion": "COMPLETE",
        "percent_complete": 100,
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
        "completed_at_utc": "2026-12-05T13:32:01Z",
        "summary_es": "Resultado certificado de solo lectura reutilizado sin repetir auditorias.",
    })

    monkeypatch.setattr(ingress_service, "STATE_ROOT", qroot)
    monkeypatch.setattr(
        handoff_mod,
        "_verify_caller_rbac_and_scope",
        lambda **kwargs: "ricardo@edarsa.com.mx",
    )

    user = {"email": "ricardo@edarsa.com.mx", "rol": "SuperAdministrador", "usuario_id": 8}
    criteria = [
        "reuse_existing_certified_POS_and_COMERCIAL_POS_results_without_rerunning_audits",
        "separate_GENERIC_Gate3_semantic_hold_from_POS_functional_gate_numbering",
        "identify_proven_functional_gate_and_next_allowed_gate_or_fail_closed",
        "identify_exact_remaining_authorization_or_source_semantics_blocker",
        "no_parallel_architecture_no_code_or_SQL_writes",
    ]
    assessment = {
        "satisfied": False,
        "resolution_stage": "BLOCKER_IDENTIFIED_EVIDENCE_CERTIFIED",
        "met_criteria": ["production_touched_false"],
        "unmet_criteria": criteria,
        "blockers": ["DOMAIN_CRITERION_EVIDENCE_REQUIRED"],
        "summary": "Synthetic contract fixture: source evidence does not prove functional gates.",
    }

    # Case 1: WITHOUT target_domain -> MUST NOT fail with SEMANTIC_REQUIRED_CONSTRAINTS_MISSING!
    req_without_target = {
        "objective": "Registrar evaluacion semantica certificada para HO-VENTASCOMERCIA-COMERCIALPOS-2B3168D9D57D2F6E.",
        "bounded_context": "COMERCIAL_POS",
        "mode": "READ_ONLY",
        "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
        "request_key": "POS3-SEM-ASSESS-NO-TARGET-R1",
        "constraints": {
            "existing_handoff_id": hid,
            "resolution_job_id": res_jid,
            "semantic_assessment": assessment,
        },
    }
    pf1 = ingress_service.preflight_semantic_objective(req_without_target, current_user=user)
    assert pf1["ok"] is True, pf1
    assert pf1["semantic_assessment_update"] is True
    assert pf1["handoff_id"] == hid
    assert pf1["target_domain"] == "COMERCIAL_POS"
    assert pf1["production_touched"] is False

    # Case 2: WITH matching target_domain + dependency_id -> MUST NOT fail with HANDOFF_SUCCESSOR_ID_FIELDS_INVALID!
    req_with_target = {
        **req_without_target,
        "request_key": "POS3-SEM-ASSESS-WITH-TARGET-R1",
        "constraints": {
            "existing_handoff_id": hid,
            "target_domain": "COMERCIAL_POS",
            "dependency_id": dep_id,
            "resolution_job_id": res_jid,
            "semantic_assessment": assessment,
        },
    }
    pf2 = ingress_service.preflight_semantic_objective(req_with_target, current_user=user)
    assert pf2["ok"] is True, pf2
    assert pf2["semantic_assessment_update"] is True
    assert pf2["handoff_id"] == hid
    assert pf2["target_domain"] == "COMERCIAL_POS"
    assert pf2["production_touched"] is False

    # Case 3: Negative fail-closed — mismatched target_domain MUST reject with HANDOFF_SUCCESSOR_DOMAIN_MISMATCH
    req_wrong_target = {
        **req_without_target,
        "constraints": {
            "existing_handoff_id": hid,
            "target_domain": "COMPRAS",
            "resolution_job_id": res_jid,
            "semantic_assessment": assessment,
        },
    }
    pf_bad_dom = ingress_service.preflight_semantic_objective(req_wrong_target, current_user=user)
    assert pf_bad_dom["ok"] is False
    assert pf_bad_dom["error_code"] == "HANDOFF_SUCCESSOR_DOMAIN_MISMATCH"

    # Case 4: Negative fail-closed — unsupported extra field MUST reject with HANDOFF_SUCCESSOR_ID_FIELDS_INVALID
    req_extra_field = {
        **req_without_target,
        "constraints": {
            "existing_handoff_id": hid,
            "target_domain": "COMERCIAL_POS",
            "auto_dispatch": True,
            "resolution_job_id": res_jid,
            "semantic_assessment": assessment,
        },
    }
    pf_extra = ingress_service.preflight_semantic_objective(req_extra_field, current_user=user)
    assert pf_extra["ok"] is False
    assert pf_extra["error_code"] == "HANDOFF_SUCCESSOR_ID_FIELDS_INVALID"

    # Generic terminal certification and caller assertions cannot close a functional dependency.
    forged = {
        **req_with_target,
        "constraints": {
            **req_with_target["constraints"],
            "semantic_assessment": {
                **assessment,
                "satisfied": True,
                "met_criteria": criteria + ["production_touched_false"],
                "unmet_criteria": [],
                "blockers": [],
                "resolution_stage": "RESULT_CERTIFIED",
            },
        },
    }
    denied = ingress_service.preflight_semantic_objective(forged, current_user=user)
    assert denied["ok"] is False
    assert denied["error_code"] == "DOMAIN_CRITERION_EVIDENCE_REQUIRED"

    # Historical cross-domain evidence must fail consistently in both entry points.
    result_path = qroot / "results" / f"{res_jid}.json"
    original_result = result_path.read_bytes()
    handoff_path = qroot / "maintenance" / "handoffs" / f"{hid}.json"
    original_handoff = handoff_path.read_bytes()
    foreign_result = json.loads(original_result)
    foreign_result["scheduling"] = {"bounded_context": "FINANZAS_CXP"}
    _write_json(result_path, foreign_result)
    foreign_pf = ingress_service.preflight_semantic_objective(req_with_target, current_user=user)
    assert foreign_pf["ok"] is False
    assert foreign_pf["error_code"] == "HANDOFF_RESOLUTION_DOMAIN_MISMATCH"
    with pytest.raises(handoff_mod.HandoffSecurityError, match="HANDOFF_RESOLUTION_DOMAIN_MISMATCH"):
        handoff_mod.register_cross_domain_handoff(req_with_target, current_user=user, state_root=qroot)
    assert handoff_path.read_bytes() == original_handoff
    assert len(handoff_mod.list_handoffs(state_root=qroot)) == 1
    result_path.write_bytes(original_result)

    # Case 5: Full registration on isolated copy updates the existing handoff cleanly (no duplicate, no POS gate created)
    reg = handoff_mod.register_cross_domain_handoff(
        req_with_target,
        current_user=user,
        requester={"email": "ricardo@edarsa.com.mx", "source": "test", "project": "EDARSAHUB"},
        state_root=qroot,
    )
    assert reg["handoff_id"] == hid
    assert reg["dependency_satisfied"] is False
    assert reg["production_touched"] is False




def test_rh_readonly_request_cannot_invoke_mutating_recovery() -> None:
    from modules.worker_ingress import service as ingress_service
    pf = ingress_service.preflight_semantic_objective({
        "objective": "RH Gate 3 recovery mode regression; no mutation",
        "bounded_context": "WORKER_RUNTIME_CONVERGENCE",
        "mode": "READ_ONLY",
        "capability": "WORKER_REPAIR_BOUNDED",
        "request_key": "RH-GATE3-MODE-REGRESSION",
        "constraints": {"incident_id": "INC-RH-TEST-ONLY", "capability_code": "RUNTIME_CONVERGENCE_RECOVERY"},
    }, current_user={"email": "test@example.invalid", "usuario_id": 1})
    assert pf["ok"] is False
    assert pf.get("production_touched", False) is False
