"""Contract & behavioral tests for WORKER-M4-AUTONOMOUS-ENGINEERING-GOVERNANCE-R1.

Validates:
1. Fail-closed SQL DEV/PROD isolation guard (never exposes secrets, blocks PROD targets/branches/writes).
2. Provider-agnostic AI Gateway routing & automatic failover across AGY/ChatGPT/Copilot/Claude.
3. Unassigned handoff triage without duplicating or mutating canonical handoffs.
4. Non-compensatory M4 maturity scorecard (fail-closed: never declares M4_EFFECTIVE while P0 gaps remain).
5. Full Universal Worker V4 governance integration (AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE, bridge, dispatcher).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT, REPO_ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from modules.agent_harness import sql_environment_isolation as sql_iso
from modules.agent_harness import autonomous_engineering as ae
from modules.agent_harness import transversal_capability_registry as tcr
from modules.worker_ingress import semantic_capabilities as sc
from tools.mirror_sync import gate_chain_publisher as gcp
from tools.mirror_sync import universal_job_bridge as ujb
from tools.mirror_sync import universal_job_dispatcher as ujd


def test_sql_dev_prod_isolation_guard_fail_closed_matrix() -> None:
    # 1. Valid Development READ_ONLY with HRLectura passes
    ok = sql_iso.evaluate_sql_dev_prod_isolation(
        target_branch="Edarsahub_Desarrollo",
        operation_mode="READ_ONLY",
        production_allowed=False,
        sql_host="sql-dev.internal",
        sql_database="EDARSAHUB",
        sql_login="HRLectura",
        runtime_env="development",
    )
    assert ok.allowed is True
    assert ok.environment_class == "DEVELOPMENT"
    assert ok.production_touched is False

    # 2. Production branch blocked
    b_prod = sql_iso.evaluate_sql_dev_prod_isolation(
        target_branch="Edarsahub_Produccion",
        operation_mode="READ_ONLY",
        sql_host="sql-dev.internal",
        sql_database="EDARSAHUB",
        sql_login="HRLectura",
    )
    assert b_prod.allowed is False
    assert "SQL_PRODUCTION_BRANCH_FORBIDDEN" in b_prod.reasons

    # 3. Production SQL host/database blocked even on Development branch
    h_prod = sql_iso.evaluate_sql_dev_prod_isolation(
        target_branch="Edarsahub_Desarrollo",
        operation_mode="READ_ONLY",
        sql_host="edarsa-prod-sql.database.windows.net",
        sql_database="EDARSAHUB_PROD",
        sql_login="HRLectura",
    )
    assert h_prod.allowed is False
    assert "SQL_PRODUCTION_TARGET_FORBIDDEN_IN_DEVELOPMENT" in h_prod.reasons

    # 4. Non-HRLectura login blocked for READ_ONLY audit
    bad_login = sql_iso.evaluate_sql_dev_prod_isolation(
        target_branch="Edarsahub_Desarrollo",
        operation_mode="READ_ONLY",
        sql_host="sql-dev.internal",
        sql_database="EDARSAHUB",
        sql_login="sa",
    )
    assert bad_login.allowed is False
    assert "SQL_READONLY_REQUIRES_HRLECTURA_LOGIN" in bad_login.reasons

    # 5. SQL WRITE without scoped authorization blocked fail-closed
    with pytest.raises(sql_iso.SqlIsolationError, match="SQL_WRITE_REQUIRES_SCOPED_AUTHORIZATION"):
        sql_iso.assert_sql_dev_prod_isolated(
            target_branch="Edarsahub_Desarrollo",
            operation_mode="WRITE",
            has_scoped_sql_authorization=False,
            sql_host="sql-dev.internal",
            sql_database="EDARSAHUB",
        )


def test_provider_interchangeability_and_failover_without_vendor_lock_in() -> None:
    p1 = ae.select_interchangeable_ai_provider(
        required_capabilities={"code_audit", "code_patch", "self_diagnosis"},
        authorized_providers={"antigravity", "openai", "anthropic"},
    )
    assert p1["allowed"] is True
    assert p1["vendor_lock_in"] is False
    assert p1["selected_provider"] == "antigravity"

    # Excluding primary provider automatically fails over to another authorized provider
    p2 = ae.select_interchangeable_ai_provider(
        required_capabilities={"code_audit", "code_patch", "self_diagnosis"},
        authorized_providers={"antigravity", "openai", "anthropic"},
        preferred_excluded_providers={"antigravity"},
    )
    assert p2["allowed"] is True
    assert p2["selected_provider"] in {"openai", "anthropic"}
    assert p2["selected_provider"] != p1["selected_provider"]

    # Unauthorized provider pool fails closed
    denied = ae.select_interchangeable_ai_provider(
        required_capabilities={"code_audit"},
        authorized_providers=set(),
    )
    assert denied["allowed"] is False
    assert "AI_GATEWAY_NO_AUTHORIZED_ROUTE" in denied["reasons"]


def test_unassigned_handoff_triage_and_non_compensatory_m4_scorecard(tmp_path: Path) -> None:
    qroot = tmp_path / "queue"
    hdir = qroot / "maintenance" / "handoffs"
    hdir.mkdir(parents=True)
    (hdir / "HO-TEST-SATISFIED-01.json").write_text(
        json.dumps({
            "handoff_id": "HO-TEST-SATISFIED-01",
            "source_domain": "COMPRAS",
            "target_domain": "WORKER_CONTROL_PLANE",
            "lifecycle_state": "RETURNED_TO_SOURCE",
            "dependency_satisfied": True,
        }),
        encoding="utf-8",
    )
    (hdir / "HO-TEST-UNASSIGNED-02.json").write_text(
        json.dumps({
            "handoff_id": "HO-TEST-UNASSIGNED-02",
            "source_domain": "BOS_QA_STRESS",
            "target_domain": "WORKER_CONTROL_PLANE",
            "lifecycle_state": "QUEUED_IN_TARGET_DOMAIN",
            "dependency_satisfied": False,
            "history": [{"details": {"executor_status": "UNASSIGNED_NO_EXECUTOR"}}],
        }),
        encoding="utf-8",
    )

    triage = ae.triage_unassigned_handoffs(qroot)
    assert triage["total_handoffs"] == 2
    assert triage["satisfied_count"] == 1
    assert triage["unsatisfied_count"] == 1
    assert triage["unassigned_no_executor_count"] == 1

    report = ae.evaluate_autonomous_engineering_readiness(repo_root=REPO_ROOT, state_root=qroot)
    assert report["production_touched"] is False
    assert report["provider_interchangeability"]["verified"] is True
    assert report["provider_interchangeability"]["verification_scope"] == "POLICY_ROUTING_SIMULATION_ONLY"
    assert report["provider_interchangeability"]["runtime_execution_evidence"]["verified"] is False
    assert report["autonomy_level"]["current_level"] == "A2"
    assert report["autonomy_level"]["blocking_next_level"] == "GOVERNED_PROVIDER_RUNTIME_EVIDENCE_REQUIRED"
    assert set(report["autonomous_pillars"]) == set(ae.AUTONOMOUS_PILLARS)
    pillars = report["autonomous_pillars"]
    assert pillars["APRENDIZAJE_CONTINUO"]["status"] == "PARTIAL"
    assert pillars["APRENDIZAJE_CONTINUO"]["verification_scope"] == "CERTIFIED_REPAIR_PROVENANCE_ONLY"
    assert pillars["APRENDIZAJE_CONTINUO"]["knowledge_lessons_count"] == 0
    assert all(p["status"] == "ACCREDITED" for name, p in pillars.items() if name != "APRENDIZAJE_CONTINUO")

    # Non-compensatory M4 rule: MUST NOT declare M4_EFFECTIVE when unassigned handoffs or UX cert are unmet
    scorecard = report["m4_non_compensatory_scorecard"]
    assert scorecard["m4_effective"] is False
    assert scorecard["verdict"] == "M4_PARTIAL_GAPS_REMAINING"
    assert "unassigned_handoffs_zero_backlog" in scorecard["p0_unmet"]
    assert "autonomous_engineering_governed_provider_agnostic" in scorecard["p0_unmet"]
    assert "ux_usability_accessibility_certified" in scorecard["p0_unmet"]
    assert 0.0 < scorecard["real_maturity_percent"] < 100.0


def test_autonomous_engineering_capability_wired_into_universal_worker_v4() -> None:
    spec = tcr.get_domain_capability("AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE")
    assert spec.domain == "WORKER_CONTROL_PLANE"
    assert spec.required_permission == "RBAC_ADMIN"

    assert "autonomous_engineering_audit" in gcp.ALLOWED_CHECKS
    assert "autonomous_engineering_audit" in ujb.ALLOWED_CHECKS
    assert "autonomous_engineering_audit" in ujb.READ_ONLY_CHECKS
    assert "autonomous_engineering_audit" in ujd.ALLOWED_CHECKS
    assert "autonomous_engineering_audit" in ujd.READ_ONLY_CHECKS

    cap = sc.resolve_capability("AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE")
    assert cap.builder is not None
    built = cap.builder({
        "objective": "Autodiagnostico integral de ingenieria autonoma M4",
        "bounded_context": "WORKER_CONTROL_PLANE",
        "mode": "READ_ONLY",
        "capability": "AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE",
        "constraints": {"include_handoff_triage": True},
    })
    assert built["actions"] == []
    assert built["checks"] == [{"type": "autonomous_engineering_audit", "request": {"include_handoff_triage": True}}]

    worker_job = {
        "schema": "edarsahub.worker-job.v2",
        "job_id": "WORKER-M4-AUTON-ENG-CONTRACT-TEST",
        "target_repo": "rbalam/EDARSA_HUB",
        "target_branch": "Edarsahub_Desarrollo",
        "production_allowed": False,
        "mode": "READ_ONLY",
        "objective": "Validar capacidad AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE en Universal Worker V4",
        "human_summary_language": "es",
        "requester": {
            "email": "ricardo@edarsa.com.mx",
            "project": "EDARSAHUB",
            "chat": "m4-autonomous-engineering",
            "source": "edarsahub-worker-ingress",
        },
        "actions": [],
        "checks": built["checks"],
        "scheduling": built["scheduling"],
    }
    assert ujb.validate(worker_job) == []

    # Dispatcher executes check and captures structured autonomous_engineering_evidence
    res = ujd.run_check(REPO_ROOT, built["checks"][0], readonly=True)
    assert res["status"] == "PASS", res
    ev = res.get("autonomous_engineering_evidence")
    assert isinstance(ev, dict)
    assert ev["schema"] == ae.SCHEMA_AUTONOMOUS_ENGINEERING_AUDIT
    assert ev["production_touched"] is False
    assert ev["provider_interchangeability"]["verified"] is True
    assert ev["provider_interchangeability"]["runtime_execution_evidence"]["verified"] is False
    assert ev["m4_non_compensatory_scorecard"]["p0_criteria"]["autonomous_engineering_governed_provider_agnostic"] is False
