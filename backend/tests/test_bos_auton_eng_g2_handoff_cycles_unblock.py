"""Hermetic tests for BOS-AUTON-ENG-G2-HANDOFF-CYCLES-UNBLOCK-R1.

Verifies governed cross-domain handoff backlog reconciliation, circular dependency
prevention & deterministic cycle-breaking, proven-duplicate consolidation, transient
SQL identity lookup recovery, compatible READ_ONLY executor binding, strict human
consent preservation for MUTATION / HIGH-risk handoffs, and autonomous domain recovery
in get_go_context (summarize_handoffs_for_domain).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from backend.modules.agent_harness import autonomous_engineering as ae
from tools.mirror_sync import worker_cross_domain_handoff as wch


def _write_handoff(state_root: Path, payload: dict[str, Any]) -> Path:
    hdir = state_root / "maintenance" / "handoffs"
    hdir.mkdir(parents=True, exist_ok=True)
    hid = payload["handoff_id"]
    p = hdir / f"{hid}.json"
    p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return p


def _base_handoff(
    handoff_id: str,
    source_domain: str,
    target_domain: str,
    *,
    objective: str = "Auditar contrato de dominio acotado.",
    lifecycle_state: str = "ESCALATED_HUMAN_REQUIRED",
    handoff_mode: str = "READ_ONLY",
    risk_level: str = "LOW",
    requested_capability: str | None = None,
    executor_status: str = "UNASSIGNED_NO_EXECUTOR",
    has_executor: bool = False,
    exception_code: str | None = "HANDOFF_NO_EXECUTOR_STALLED",
    source_job_id: str | None = None,
    resolution_job_id: str | None = None,
    created_at_utc: str = "2026-12-01T10:00:00Z",
    compatible_capabilities: list[dict[str, Any]] | None = None,
    semantic_validation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if compatible_capabilities is None:
        compatible_capabilities = [
            {"code": "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "modes": ["READ_ONLY"], "auto_dispatch_safe": True},
            {"code": "WORKER_RESULT_DETAIL_READ", "modes": ["READ_ONLY"], "auto_dispatch_safe": True},
            {"code": "SQL_READONLY_PROFILE_AUDIT", "modes": ["READ_ONLY"], "auto_dispatch_safe": True},
        ]
    return {
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": handoff_id,
        "dependency_id": f"DEP-{handoff_id}",
        "request_key": f"rk-{handoff_id.lower()}",
        "source_domain": source_domain,
        "target_domain": target_domain,
        "owner_domain": target_domain,
        "source_objective": objective,
        "source_job_id": source_job_id,
        "incident_id": None,
        "handoff_mode": handoff_mode,
        "risk_level": risk_level,
        "requested_capability": requested_capability,
        "auto_dispatch": False,
        "lifecycle_state": lifecycle_state,
        "classification": "TARGET_BOUNDED_CONTEXT_REQUIRED",
        "classification_reason": f"BOUNDED_CONTEXT_OWNER_REQUIRED:{target_domain}",
        "executor_status": executor_status,
        "has_executor": has_executor,
        "compatible_capabilities": compatible_capabilities,
        "exception_code": exception_code,
        "exception_reason": "Stalled test fixture" if exception_code else None,
        "requires_human_intervention": lifecycle_state == "ESCALATED_HUMAN_REQUIRED",
        "human_intervention_reason": "Stalled" if lifecycle_state == "ESCALATED_HUMAN_REQUIRED" else None,
        "resolution_job_id": resolution_job_id,
        "semantic_validation": semantic_validation,
        "dependency_satisfied": False,
        "certification": "NOT_CERTIFIED",
        "acceptance_criteria": [
            "terminal_certification_valid",
            "tests_pass",
            "quality_gate_pass",
            "production_touched_false",
        ],
        "created_at_utc": created_at_utc,
        "updated_at_utc": created_at_utc,
        "production_allowed": False,
        "production_touched": False,
        "history": [
            {
                "event": "REGISTERED_INITIAL",
                "at_utc": created_at_utc,
                "lifecycle_state": lifecycle_state,
            }
        ],
    }


def test_cycle_prevention_blocks_reverse_edge_when_prior_handoff_is_escalated() -> None:
    existing = [
        _base_handoff(
            "HO-A-B-1",
            "COMPRAS",
            "BOS_CERTIFICATION",
            lifecycle_state="ESCALATED_HUMAN_REQUIRED",
        )
    ]
    with pytest.raises(wch.HandoffSecurityError, match="HANDOFF_CIRCULAR_DEPENDENCY"):
        wch._check_circular_and_recursive_delegation(
            source_domain="BOS_CERTIFICATION",
            target_domain="COMPRAS",
            delegation_chain=["BOS_CERTIFICATION"],
            existing_handoffs=existing,
        )


def test_reconcile_breaks_broadcast_and_bilateral_cycles_and_preserves_history(tmp_path: Path) -> None:
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-BOS-COMPRAS-NOTICE",
            "BOS_CERTIFICATION",
            "COMPRAS",
            objective="Mandato universal M4 solicitado por usuario, complementa coordinacion previa.",
            created_at_utc="2026-12-01T10:00:00Z",
        ),
    )
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-COMPRAS-BOS-TECH",
            "COMPRAS",
            "BOS_CERTIFICATION",
            objective="Auditar evidencia documental de cobertura M4 para dominio Compras.",
            created_at_utc="2026-12-01T10:05:00Z",
        ),
    )
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-WCON-WCP-FWD",
            "WORKER_CONSOLE",
            "WORKER_CONTROL_PLANE",
            objective="Recuperar borrador existente en Worker Control Plane.",
            resolution_job_id="SEM-REQUEST-6E43F3AA950F0E51B5927771",
            executor_status="SEMANTIC_BLOCKER",
            semantic_validation={"satisfied": False, "summary": "Pending domain criteria"},
            created_at_utc="2026-12-01T09:00:00Z",
        ),
    )
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-WCP-WCON-BACK",
            "WORKER_CONTROL_PLANE",
            "WORKER_CONSOLE",
            objective="Resolver vinculo del incidente Git en Worker Console.",
            created_at_utc="2026-12-01T11:00:00Z",
        ),
    )

    before_graph = ae.analyze_handoff_graph_and_root_causes(tmp_path)
    assert before_graph["cycle_count"] == 2

    out = wch.reconcile_handoff_backlog_and_unblock_cycles(state_root=tmp_path, dry_run=False)
    assert out["cycles_before_count"] == 2
    assert out["cycles_after_count"] == 0
    assert out["acknowledged_notices_count"] == 1
    assert out["broken_cycle_edges_count"] == 1
    assert out["remaining_unassigned_readonly_count"] == 0
    assert out["production_touched"] is False

    notice = wch.load_handoff("HO-BOS-COMPRAS-NOTICE", state_root=tmp_path)
    assert notice is not None
    assert notice["lifecycle_state"] == "ACKNOWLEDGED_NON_BLOCKING"
    assert notice["certification"] == "NOT_CERTIFIED"
    assert notice["dependency_satisfied"] is False
    assert notice["source_domain"] == "BOS_CERTIFICATION"
    assert notice["target_domain"] == "COMPRAS"
    assert len(notice["history"]) >= 2

    back = wch.load_handoff("HO-WCP-WCON-BACK", state_root=tmp_path)
    assert back is not None
    assert back["lifecycle_state"] == "BLOCKED_CYCLE"
    assert back["cycle_broken_reference"] == "HO-WCON-WCP-FWD"

    fwd = wch.load_handoff("HO-WCON-WCP-FWD", state_root=tmp_path)
    assert fwd is not None
    assert fwd["dependency_satisfied"] is False
    assert fwd["has_executor"] is True
    assert fwd["executor_status"] == "ASSIGNED_PENDING_TARGET_DELIVERY"

    after_graph = ae.analyze_handoff_graph_and_root_causes(tmp_path)
    assert after_graph["cycle_count"] == 0
    after_triage = ae.triage_unassigned_handoffs(tmp_path)
    assert after_triage["unassigned_no_executor_count"] == 0


def test_proven_duplicate_consolidation_never_merges_distinct_objectives(tmp_path: Path) -> None:
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-BOSQASTRESS-WCP-CANON",
            "BOS_QA_STRESS",
            "WORKER_CONTROL_PLANE",
            source_job_id=None,
            objective="Continuar SEM-REQUEST-15E93ACEE181BD623CF36F7D: habilitar capacidad de pruebas de estres E2E en laboratorio privado aislado con SQL sintetico 100 a 1000000 usuarios.",
            created_at_utc="2026-12-04T19:45:00Z",
        ),
    )
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-QASTRESS-WCP-DUP",
            "QA_STRESS",
            "WORKER_CONTROL_PLANE",
            source_job_id="SEM-REQUEST-15E93ACEE181BD623CF36F7D",
            objective="Registrar bloqueo QA_STRESS: habilitar capacidad de pruebas E2E en laboratorio privado aislado con SQL sintetico 100 a 1000000 usuarios.",
            created_at_utc="2026-12-04T19:40:00Z",
        ),
    )
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-CAVA-WCP-SQL",
            "CAVA_SOCIOS",
            "WORKER_CONTROL_PLANE",
            objective="Habilitar perfil SQL READ_ONLY de metadatos para tablas de Cava Socios.",
            created_at_utc="2026-12-01T10:00:00Z",
        ),
    )
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-CAVA-WCP-DRAFT",
            "CAVA_SOCIOS",
            "WORKER_CONTROL_PLANE",
            objective="Recuperar borrador existente de contrato preparado para migracion de Cava Socios.",
            created_at_utc="2026-12-01T10:05:00Z",
        ),
    )

    out = wch.reconcile_handoff_backlog_and_unblock_cycles(state_root=tmp_path, dry_run=False)
    assert out["consolidated_duplicates_count"] == 1
    dup = wch.load_handoff("HO-QASTRESS-WCP-DUP", state_root=tmp_path)
    assert dup is not None
    assert dup["lifecycle_state"] == "SUPERSEDED"
    assert dup["superseded_by_handoff_id"] == "HO-BOSQASTRESS-WCP-CANON"
    assert dup["certification"] == "NOT_CERTIFIED"

    sql_h = wch.load_handoff("HO-CAVA-WCP-SQL", state_root=tmp_path)
    draft_h = wch.load_handoff("HO-CAVA-WCP-DRAFT", state_root=tmp_path)
    assert sql_h is not None and sql_h["lifecycle_state"] == "QUEUED_IN_TARGET_DOMAIN"
    assert sql_h["assigned_capability"] == "SQL_READONLY_PROFILE_AUDIT"
    assert draft_h is not None and draft_h["lifecycle_state"] == "QUEUED_IN_TARGET_DOMAIN"
    assert draft_h["assigned_capability"] == "WORKER_RESULT_DETAIL_READ"


def test_transient_sql_recovery_and_strict_mutation_human_gate(tmp_path: Path) -> None:
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-TOAST-SCHED-SQLERR",
            "INTEGRATIONS_TOAST",
            "SCHEDULER",
            lifecycle_state="BLOCKED_POLICY",
            requested_capability="REPOSITORY_CONTRACT_AUDIT_BOUNDED",
            executor_status="BLOCKED",
            exception_code="HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:SQL_LOOKUP_FAILED:OperationalError",
        ),
    )
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-RH-WCP-MUTATION",
            "RH",
            "WORKER_CONTROL_PLANE",
            lifecycle_state="ESCALATED_HUMAN_REQUIRED",
            handoff_mode="MUTATION",
            risk_level="HIGH",
            requested_capability="DEVELOPMENT_MUTATION_BOUNDED",
            executor_status="TARGET_OWNER_EXECUTION_REQUIRED",
            objective="Solicitar mutacion gobernada de perfil SQL compartido con autorizacion explicita.",
        ),
    )

    out = wch.reconcile_handoff_backlog_and_unblock_cycles(state_root=tmp_path, dry_run=False)
    assert out["recovered_transient_sql_count"] == 1
    assert out["human_gated_mutations_count"] == 1
    assert out["remaining_unassigned_readonly_count"] == 0

    toast = wch.load_handoff("HO-TOAST-SCHED-SQLERR", state_root=tmp_path)
    assert toast is not None
    assert toast["lifecycle_state"] == "QUEUED_IN_TARGET_DOMAIN"
    assert toast["has_executor"] is True
    assert toast["assigned_capability"] == "REPOSITORY_CONTRACT_AUDIT_BOUNDED"

    mut = wch.load_handoff("HO-RH-WCP-MUTATION", state_root=tmp_path)
    assert mut is not None
    assert mut["has_executor"] is False
    assert mut["requires_human_intervention"] is True
    assert mut["executor_status"] == "TARGET_OWNER_AUTHORIZATION_REQUIRED"
    assert mut["next_allowed_action"] == "HUMAN_APPROVAL_REQUIRED"

    triage = ae.triage_unassigned_handoffs(tmp_path)
    assert triage["unassigned_no_executor_count"] == 0
    assert triage["awaiting_human_authorization_count"] == 1


def test_periodic_reconcile_preserves_governed_assignments_and_unblocks_go_context(tmp_path: Path) -> None:
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-BOS-MD-NOTICE",
            "BOS_CERTIFICATION",
            "MASTER_DATA",
            objective="Mandato universal M4 solicitado por usuario, complementa coordinacion previa.",
        ),
    )
    _write_handoff(
        tmp_path,
        _base_handoff(
            "HO-MD-WCP-ASSIGN",
            "MASTER_DATA",
            "WORKER_CONTROL_PLANE",
            objective="Auditar contrato de aislamiento de filtros corporativos en repositorio.",
        ),
    )

    wch.reconcile_handoff_backlog_and_unblock_cycles(state_root=tmp_path, dry_run=False)

    periodic = wch.reconcile_cross_domain_handoffs(state_root=tmp_path, max_dispatches=0)
    assert periodic["without_executor_count"] == 0
    assert periodic["production_touched"] is False

    notice = wch.load_handoff("HO-BOS-MD-NOTICE", state_root=tmp_path)
    assigned = wch.load_handoff("HO-MD-WCP-ASSIGN", state_root=tmp_path)
    assert notice is not None and notice["lifecycle_state"] == "ACKNOWLEDGED_NON_BLOCKING"
    assert assigned is not None and assigned["has_executor"] is True
    assert assigned["executor_status"] == "EXECUTOR_ASSIGNED_GOVERNED"

    bos_ctx = wch.summarize_handoffs_for_domain("BOS_CERTIFICATION", state_root=tmp_path)
    assert bos_ctx["counts"]["outgoing"] == 1
    assert bos_ctx["counts"]["unsatisfied_dependencies"] == 0
