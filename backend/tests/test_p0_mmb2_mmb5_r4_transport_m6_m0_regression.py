"""Regression and contract tests for MMB2-MMB5 R4:
- Control Plane MCP Transport closed fix (bounded prioritized handoff summary, objective_hint pinning, MCP budget guard)
- M6 lineage-aware cycle guard unblocking the 3 M0 DBA_INFRA / SEC_RBAC review requests without weakening controls
- Mandatory non-regression checks accreditation (static_lint, impact_analysis, consumer_regression_tests)
- Knowledge Loop lesson registration
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

if importlib.util.find_spec("mcp") is None:
    for _cand in sorted(Path("/app/.runtime/worker_mcp/venv/lib").glob("python*/site-packages")):
        if str(_cand) not in sys.path:
            sys.path.append(str(_cand))

from modules.worker_console import governance_review as G
from modules.worker_mcp import server as mcp_server
from tools.mirror_sync import regression_gate as RG
from tools.mirror_sync import worker_cross_domain_handoff as H
from tools.mirror_sync import worker_repair_auto_loop as AL


def _make_handoff(
    hid: str,
    src: str,
    tgt: str,
    *,
    state: str = "ESCALATED_HUMAN_REQUIRED",
    incident_id: str | None = None,
    dependency_id: str | None = None,
    updated: str = "2026-12-20T01:00:00Z",
    objective: str = "Objetivo de prueba " * 40,
) -> dict:
    return {
        "schema": H.SCHEMA_HANDOFF,
        "handoff_id": hid,
        "source_domain": src,
        "target_domain": tgt,
        "lifecycle_state": state,
        "dependency_satisfied": state == "RETURNED_TO_SOURCE",
        "incident_id": incident_id,
        "dependency_id": dependency_id or f"DEP-{hid}",
        "request_key": f"RK-{hid}",
        "source_objective": objective,
        "exception_reason": "Motivo extenso " * 30,
        "human_intervention_reason": "Intervencion extensa " * 30,
        "updated_at_utc": updated,
        "created_at_utc": updated,
        "compatible_capabilities": [{"code": f"CAP_{i}", "mode": "READ_ONLY", "extra": "x" * 200} for i in range(12)],
        "semantic_validation": {
            "satisfied": False,
            "resolution_stage": "PENDING",
            "summary": "Resumen largo " * 60,
            "met_criteria": [],
            "unmet_criteria": [f"crit_{i}" for i in range(20)],
            "blockers": ["b1", "b2", "b3", "b4"],
        },
    }


def test_mmb8_escalated_review_visibility_is_readonly(monkeypatch):
    pending = _make_handoff("HO-MMB8-PENDING", "WORKER_CONTROL_PLANE", "SEC_RBAC")
    pending.update(owner_domain="SEC_RBAC", executor_status="UNASSIGNED_NO_EXECUTOR", acceptance_criteria=["Dictamen humano"], resolution_job_id=None)
    bound = _make_handoff("HO-MMB8-BOUND", "WORKER_CONTROL_PLANE", "DBA_INFRA")
    bound.update(executor_status="UNASSIGNED_NO_EXECUTOR", resolution_job_id="EXISTING-JOB")
    closed = _make_handoff("HO-MMB8-CLOSED", "WORKER_CONTROL_PLANE", "SEC_RBAC", state="RETURNED_TO_SOURCE")
    records = [pending, bound, closed]
    before = json.dumps(records, sort_keys=True)
    monkeypatch.setattr(G, "_load_handoffs", lambda: records)
    monkeypatch.setattr(G, "list_review_requests", lambda: {"items": []})
    monkeypatch.setattr(G, "recommendation_for", lambda _hid: None)
    result = G.list_escalated()
    items = {item["handoff_id"]: item for item in result["items"]}
    assert items["HO-MMB8-PENDING"]["review_pending_without_executor"] is True
    assert items["HO-MMB8-PENDING"]["blocks_requests"] == []
    assert items["HO-MMB8-PENDING"]["acceptance_criteria"] == ["Dictamen humano"]
    assert items["HO-MMB8-BOUND"]["review_pending_without_executor"] is False
    assert "HO-MMB8-CLOSED" not in items
    assert json.dumps(records, sort_keys=True) == before
    assert result["production_touched"] is False


def test_bounded_handoff_summary_prevents_transport_closed_and_pins_objective_hint(tmp_path):
    handoffs_dir = tmp_path / "maintenance" / "handoffs"
    handoffs_dir.mkdir(parents=True, exist_ok=True)

    # Simulate 260 incoming/outgoing handoffs (~2+ MB uncompressed) including a specific pinned closed/escalated item
    pinned_id = "HO-DBAINFRA-WORKERCONTROLP-C158D88EF0D10332"
    items = [
        _make_handoff(
            pinned_id,
            "DBA_INFRA",
            "WORKER_CONTROL_PLANE",
            state="ESCALATED_HUMAN_REQUIRED",
            updated="2026-12-01T00:00:00Z",
        )
    ]
    for i in range(130):
        items.append(
            _make_handoff(
                f"HO-OUT-{i:04d}",
                "WORKER_CONTROL_PLANE",
                "COMERCIAL_POS",
                state="ACKNOWLEDGED_NON_BLOCKING" if i < 120 else "IN_PROGRESS",
                updated=f"2026-12-28T01:{i % 60:02d}:00Z",
            )
        )
    for i in range(130):
        items.append(
            _make_handoff(
                f"HO-IN-{i:04d}",
                "SEC_RBAC",
                "WORKER_CONTROL_PLANE",
                state="ACKNOWLEDGED_NON_BLOCKING" if i < 110 else "ESCALATED_HUMAN_REQUIRED",
                updated=f"2026-12-28T02:{i % 60:02d}:00Z",
            )
        )
    for h in items:
        (handoffs_dir / f"{h['handoff_id']}.json").write_text(json.dumps(h), encoding="utf-8")

    summary = H.summarize_handoffs_for_domain(
        "WORKER_CONTROL_PLANE",
        state_root=tmp_path,
        objective_hint=f"Continuidad {pinned_id}",
        max_outgoing=20,
        max_incoming=20,
        max_payload_bytes=120_000,
        compact_closed=True,
        max_dependencies=20,
    )
    raw_bytes = len(json.dumps(summary, ensure_ascii=False).encode("utf-8"))
    assert raw_bytes <= 125_000, f"Summary exceeded transport budget: {raw_bytes}"
    counts = summary["counts"]
    assert counts["outgoing"] == 130
    assert counts["incoming"] == 131
    assert counts["payload_bounded"] is True
    assert counts["outgoing_returned_in_payload"] <= 20
    assert counts["incoming_returned_in_payload"] <= 20
    incoming_ids = {h["handoff_id"] for h in summary["incoming_handoffs"]}
    assert pinned_id in incoming_ids


def test_mcp_transport_budget_guard_defense_in_depth_and_6_tools_preserved():
    oversized = {
        "domain": "WORKER_CONTROL_PLANE",
        "cross_domain_handoffs": {
            "incoming_handoffs": [{"handoff_id": f"HO-IN-{i}", "blob": "X" * 5000} for i in range(60)],
            "outgoing_handoffs": [{"handoff_id": f"HO-OUT-{i}", "blob": "Y" * 5000} for i in range(60)],
            "counts": {"incoming": 60, "outgoing": 60},
        },
        "actionable_blockers": [{"id": i, "detail": "Z" * 1000} for i in range(20)],
    }
    guarded = mcp_server._enforce_mcp_context_transport_budget(oversized, max_bytes=40_000)
    encoded_bytes = len(json.dumps(guarded, ensure_ascii=False).encode("utf-8"))
    assert encoded_bytes <= 40_000
    assert guarded["mcp_transport_budget_applied"] is True
    assert guarded["mcp_transport_budget_bytes"] == 40_000
    # Full domain counts are preserved even after trimming transport lists
    assert guarded["cross_domain_handoffs"]["counts"]["incoming"] == 60
    assert guarded["cross_domain_handoffs"]["counts"]["outgoing"] == 60
    # Canonical 6 MCP tools remain unchanged
    assert set(mcp_server.TOOL_REQUIRED_SCOPES) == {
        "submit_objective",
        "get_job_status",
        "get_go_context",
        "list_capabilities",
        "preflight_objective",
        "get_runtime_convergence",
    }


def test_m6_cycle_guard_unblocks_3_m0_requests_while_preserving_fail_closed_controls():
    escalated_unrelated = [
        _make_handoff(
            "HO-DBAINFRA-WORKERCONTROLP-C158D88EF0D10332",
            "DBA_INFRA",
            "WORKER_CONTROL_PLANE",
            state="ESCALATED_HUMAN_REQUIRED",
            incident_id=None,
        ),
        _make_handoff(
            "HO-SECRBAC-WORKERCONTROLP-016DD376CA8A93DC",
            "SEC_RBAC",
            "WORKER_CONTROL_PLANE",
            state="ESCALATED_HUMAN_REQUIRED",
            incident_id="INC-OTHER-UNRELATED-20261216",
        ),
    ]

    # All 3 M0 pure READ_ONLY review requests (auto_dispatch=False + explicit incident_id) are unblocked (LISTA)
    for target in ("DBA_INFRA", "SEC_RBAC"):
        blockers = G.blockers_for(
            "WORKER_CONTROL_PLANE",
            target,
            escalated_unrelated,
            handoff_mode="READ_ONLY",
            auto_dispatch=False,
            requested_capability=None,
            incident_id="INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
        )
        assert blockers == []
        H._check_circular_and_recursive_delegation(
            source_domain="WORKER_CONTROL_PLANE",
            target_domain=target,
            delegation_chain=[],
            existing_handoffs=escalated_unrelated,
            handoff_mode="READ_ONLY",
            auto_dispatch=False,
            incident_id="INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
        )

    # Negative 1: MUTATION remains strictly BLOCKED
    with pytest.raises(H.HandoffSecurityError, match="HANDOFF_CIRCULAR_DEPENDENCY"):
        H._check_circular_and_recursive_delegation(
            source_domain="WORKER_CONTROL_PLANE",
            target_domain="SEC_RBAC",
            delegation_chain=[],
            existing_handoffs=escalated_unrelated,
            handoff_mode="MUTATION",
            auto_dispatch=False,
            incident_id="INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
        )

    # Negative 2: auto_dispatch=True remains strictly BLOCKED
    with pytest.raises(H.HandoffSecurityError, match="HANDOFF_CIRCULAR_DEPENDENCY"):
        H._check_circular_and_recursive_delegation(
            source_domain="WORKER_CONTROL_PLANE",
            target_domain="SEC_RBAC",
            delegation_chain=[],
            existing_handoffs=escalated_unrelated,
            handoff_mode="READ_ONLY",
            auto_dispatch=True,
            incident_id="INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
        )

    # Negative 3: Missing incident_id remains strictly BLOCKED
    with pytest.raises(H.HandoffSecurityError, match="HANDOFF_CIRCULAR_DEPENDENCY"):
        H._check_circular_and_recursive_delegation(
            source_domain="WORKER_CONTROL_PLANE",
            target_domain="SEC_RBAC",
            delegation_chain=[],
            existing_handoffs=escalated_unrelated,
            handoff_mode="READ_ONLY",
            auto_dispatch=False,
            incident_id=None,
        )

    # Negative 4: Mutation-like capability remains strictly BLOCKED
    with pytest.raises(H.HandoffSecurityError, match="HANDOFF_CIRCULAR_DEPENDENCY"):
        H._check_circular_and_recursive_delegation(
            source_domain="WORKER_CONTROL_PLANE",
            target_domain="SEC_RBAC",
            delegation_chain=[],
            existing_handoffs=escalated_unrelated,
            handoff_mode="READ_ONLY",
            auto_dispatch=False,
            requested_capability="WORKER_REPAIR_BOUNDED",
            incident_id="INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
        )

    # Negative 5: Shared incident_id or dependency_id lineage remains strictly BLOCKED
    with pytest.raises(H.HandoffSecurityError, match="HANDOFF_CIRCULAR_DEPENDENCY"):
        H._check_circular_and_recursive_delegation(
            source_domain="WORKER_CONTROL_PLANE",
            target_domain="SEC_RBAC",
            delegation_chain=[],
            existing_handoffs=escalated_unrelated,
            handoff_mode="READ_ONLY",
            auto_dispatch=False,
            incident_id="INC-OTHER-UNRELATED-20261216",
        )

    with pytest.raises(H.HandoffSecurityError, match="HANDOFF_CIRCULAR_DEPENDENCY"):
        H._check_circular_and_recursive_delegation(
            source_domain="WORKER_CONTROL_PLANE",
            target_domain="DBA_INFRA",
            delegation_chain=[],
            existing_handoffs=escalated_unrelated,
            handoff_mode="READ_ONLY",
            auto_dispatch=False,
            incident_id="INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
            dependency_id="DEP-HO-DBAINFRA-WORKERCONTROLP-C158D88EF0D10332",
        )

    # Negative 6: Active non-escalated handoff (e.g. IN_PROGRESS) still blocks even without shared lineage
    active_in_progress = [
        _make_handoff(
            "HO-SECRBAC-ACTIVE-1",
            "SEC_RBAC",
            "WORKER_CONTROL_PLANE",
            state="IN_PROGRESS",
            incident_id="INC-ACTIVE-OTHER",
        )
    ]
    with pytest.raises(H.HandoffSecurityError, match="HANDOFF_CIRCULAR_DEPENDENCY"):
        H._check_circular_and_recursive_delegation(
            source_domain="WORKER_CONTROL_PLANE",
            target_domain="SEC_RBAC",
            delegation_chain=[],
            existing_handoffs=active_in_progress,
            handoff_mode="READ_ONLY",
            auto_dispatch=False,
            incident_id="INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
        )


def test_mandatory_non_regression_controls_and_knowledge_loop_accredited():
    # Mandatory code checks auto-added for code files, never removing requested checks
    augmented = RG.augment_mandatory_checks(
        [{"type": "pytest", "paths": ["backend/tests/test_x.py"]}, {"type": "git_diff_check"}],
        ["backend/modules/worker_mcp/server.py"],
    )
    types = [c["type"] for c in augmented]
    assert types[:1] == ["pytest"]
    for mandatory in ("static_lint", "impact_analysis", "consumer_regression_tests"):
        assert mandatory in types
    assert types[-1] == "git_diff_check"

    # Regression gate never permits positive functional certification without M3 QA functional checks
    gate = RG.build_regression_gate(
        [
            {"type": "static_lint", "status": "PASS", "lint_evidence": {"summary": {"new": 0, "preexisting": 0}}},
            {"type": "impact_analysis", "status": "PASS", "impact_evidence": {"functional_validation_required": ["WORKER_MCP"]}},
            {"type": "consumer_regression_tests", "status": "PASS", "consumer_tests_evidence": {"executed": [], "new_failures": [], "preexisting_failures": []}},
        ],
        ["static_lint", "impact_analysis", "consumer_regression_tests"],
    )
    assert gate["functional_certification"] == "FUNCIONALIDAD_NO_VALIDADA"
    assert gate["positive_functional_certification_allowed"] is False

    # Knowledge Loop contains the certified R4 lesson and updated M6 lesson
    lessons = {l["lesson_id"]: l for l in AL.CANONICAL_KNOWLEDGE_LESSONS}
    assert "LESSON-P0-MCP-CONTROL-PLANE-TRANSPORT-BUDGET-AND-M6-CYCLE-GUARD-20261229" in lessons
    r4_lesson = lessons["LESSON-P0-MCP-CONTROL-PLANE-TRANSPORT-BUDGET-AND-M6-CYCLE-GUARD-20261229"]
    assert r4_lesson["production_touched"] is False
    assert r4_lesson["doghaus_8018_touched"] is False
    m6_lesson = lessons["LESSON-P0-HANDOFF-CYCLE-GUARD-DOMAIN-GRANULARITY-20261223"]
    assert m6_lesson["resolution_status"] == "CERTIFIED_CODE_PENDING_QA_M0"
