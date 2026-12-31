"""Contract & behavioral tests for BOS-QA-STRESS-G2-EXECUTOR-ENABLEMENT-R1.

Validates:
1. Fail-closed Production & SQL DEV/PROD isolation before any synthetic generation or load.
2. Strictly synthetic companies/tenants (`SYNTH-CORP-xxxx`, `is_synthetic=True`).
3. Canonical progressive user tiers (100 -> 1,000,000) planning and bounded execution.
4. Real measured telemetry (latency percentiles, ops/sec, RSS memory, error rate).
5. Deterministic automatic emergency stop, saturation diagnosis, and post-stop recovery probe.
6. Full governance integration into Universal Worker V4 (Capability Registry, semantic ingress,
   universal_job_bridge, gate_chain_publisher, universal_job_dispatcher).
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

from modules.agent_harness import transversal_capability_registry as tcr
from modules.qa_stress import isolated_load_executor as qa_exec
from modules.worker_ingress import semantic_capabilities as sc
from tools.mirror_sync import gate_chain_publisher as gcp
from tools.mirror_sync import universal_job_bridge as ujb
from tools.mirror_sync import universal_job_dispatcher as ujd


@pytest.mark.parametrize(
    "bad_override,expected_err",
    [
        ({"production_allowed": True}, "PRODUCTION_LOAD_FORBIDDEN"),
        ({"target_env": "PRODUCTION"}, "TARGET_ENV_NOT_ISOLATED_LAB"),
        ({"target_env": "LIVE_CLUSTER"}, "TARGET_ENV_NOT_ISOLATED_LAB"),
        ({"git_branch": "Edarsahub_Produccion"}, "PRODUCTION_BRANCH_FORBIDDEN"),
        ({"git_branch": "main"}, "PRODUCTION_BRANCH_FORBIDDEN"),
        ({"sql_target_mode": "DIRECT_SQL_WRITE"}, "SQL_ISOLATION_MODE_FORBIDDEN"),
        ({"sql_database_name": "EDARSAHUB_PROD"}, "PRODUCTION_SQL_DATABASE_FORBIDDEN"),
        (
            {"sql_target_mode": "ISOLATED_LAB_SQL_READONLY_VERIFIED", "sql_database_name": "EDARSAHUB"},
            "SQL_LAB_DATABASE_MARKER_REQUIRED",
        ),
        ({"external_integrations_mode": "LIVE_NETPAY_TWILIO"}, "LIVE_INTEGRATIONS_FORBIDDEN"),
        ({"synthetic_tenant_prefix": "REAL-"}, "SYNTHETIC_TENANT_PREFIX_INVALID"),
        ({"synthetic_tenant_ids": ["130MID"]}, "REAL_TENANT_FORBIDDEN_IN_STRESS_LAB"),
        ({"synthetic_tenant_ids": ["SYNTH-CORP-0001", "CIENFUEGOS"]}, "REAL_TENANT_FORBIDDEN_IN_STRESS_LAB"),
    ],
)
def test_production_and_sql_isolation_fails_closed(
    bad_override: dict, expected_err: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EDARSAHUB_ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    cfg = {
        "action": "VERIFY_ISOLATION",
        "production_allowed": False,
        "target_env": "SYNTHETIC_IN_MEMORY_LAB",
        "git_branch": "Edarsahub_Desarrollo",
        "sql_target_mode": "SYNTHETIC_IN_MEMORY",
        "sql_database_name": "SYNTHETIC_LAB_MEMORY",
        "external_integrations_mode": "SYNTHETIC_MOCK_ONLY",
        "synthetic_tenant_prefix": "SYNTH-CORP-",
    }
    cfg.update(bad_override)
    with pytest.raises(qa_exec.IsolatedLoadError, match=expected_err):
        qa_exec.verify_production_isolation(cfg)


def test_runtime_production_env_blocks_load_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDARSAHUB_ENV", "production")
    with pytest.raises(qa_exec.IsolatedLoadError, match="RUNTIME_ENVIRONMENT_IS_PRODUCTION"):
        qa_exec.verify_production_isolation({"action": "VERIFY_ISOLATION"})


def test_synthetic_tenant_generator_and_all_eight_progressive_tiers_plan() -> None:
    tenants = qa_exec.generate_synthetic_tenants(company_count=1_000, units_per_company=2)
    assert len(tenants) == 1_000
    assert tenants[0]["tenant_id"] == "SYNTH-CORP-0001"
    assert tenants[-1]["tenant_id"] == "SYNTH-CORP-1000"
    assert all(t["is_synthetic"] is True for t in tenants)

    plan = qa_exec.execute_isolated_load_scenario({
        "action": "DRY_RUN_PLAN",
        "synthetic_company_count": 1_000,
        "scenarios": [100, 1_000, 10_000, 50_000, 100_000, 250_000, 500_000, 1_000_000],
        "handoff_id": "HO-BOSQASTRESS-WORKERCONTROLP-6454E51504EE614F",
    })
    assert plan["status"] == "DRY_RUN_PLAN_READY"
    assert plan["certification_verdict"] == "CERTIFIED_PLAN_READY"
    assert plan["production_touched"] is False
    assert plan["sql_writes_attempted"] == 0
    assert plan["isolation_attestation"]["isolated_verified"] is True
    assert [t["virtual_users_target"] for t in plan["planned_tiers"]] == [
        100,
        1_000,
        10_000,
        50_000,
        100_000,
        250_000,
        500_000,
        1_000_000,
    ]


def test_real_measured_execution_and_recovery_probe() -> None:
    res = qa_exec.execute_isolated_load_scenario({
        "action": "EXECUTE_SCENARIO",
        "synthetic_company_count": 50,
        "scenarios": [100, 1_000],
        "budgets": {
            "max_error_rate": 0.01,
            "max_p95_latency_ms": 500.0,
            "max_memory_mb": 4096.0,
            "max_duration_seconds": 30.0,
            "wave_concurrency": 8,
            "operations_per_tier_cap": 1_000,
        },
        "handoff_id": "HO-BOSQASTRESS-WORKERCONTROLP-6454E51504EE614F",
    })
    assert res["status"] == "PASS"
    assert res["certification_verdict"] == "CERTIFIED_ISOLATED_LOAD_PASS"
    assert res["production_touched"] is False
    assert res["sql_writes_attempted"] == 0
    assert res["emergency_stop_triggered"] is False
    assert res["recovery_probe"]["recovery_verified"] is True
    assert len(res["tier_results"]) == 2
    assert res["tier_results"][0]["actual_measured_operations"] == 100
    assert res["tier_results"][1]["actual_measured_operations"] == 1_000
    assert res["tier_results"][1]["throughput_ops_per_sec"] > 0
    assert res["tier_results"][1]["latency_ms"]["p95"] >= 0.0
    assert res["summary_metrics"]["highest_tier_completed"] == 1_000
    assert res["summary_metrics"]["total_measured_operations"] == 1_100


def test_automatic_emergency_stop_saturation_diagnosis_and_recovery() -> None:
    res = qa_exec.execute_isolated_load_scenario({
        "action": "EXECUTE_SCENARIO",
        "synthetic_company_count": 25,
        "scenarios": [100, 1_000, 10_000],
        "budgets": {
            "max_error_rate": 0.05,
            "max_p95_latency_ms": 500.0,
            "max_memory_mb": 4096.0,
            "max_duration_seconds": 30.0,
            "wave_concurrency": 4,
            "operations_per_tier_cap": 500,
        },
        "saturation_test_injection": {
            "trigger_at_tier": 1_000,
            "fault_rate": 0.30,
        },
    })
    assert res["status"] == "EMERGENCY_STOP_CERTIFIED"
    assert res["certification_verdict"] == "CERTIFIED_SATURATION_BOUNDARY_DETECTED"
    assert res["emergency_stop_triggered"] is True
    assert res["saturation_diagnosis"] is not None
    assert res["saturation_diagnosis"]["stop_reason"] == "SATURATION_ERROR_RATE_EXCEEDED"
    assert res["saturation_diagnosis"]["triggered_at_tier"] == 1_000
    assert res["saturation_diagnosis"]["observed"]["error_rate"] > 0.05
    # 10,000 tier must NOT have started after emergency stop on 1,000
    assert [t["virtual_users_target"] for t in res["tier_results"]] == [100, 1_000]
    assert res["tier_results"][0]["stopped_early"] is False
    assert res["tier_results"][1]["stopped_early"] is True
    assert res["recovery_probe"]["recovery_verified"] is True


def test_universal_worker_v4_governance_ingress_and_dispatcher_contract() -> None:
    # 1. Registered in transversal capability registry under BOS_QA_STRESS
    cap_spec = tcr.get_domain_capability("QA_STRESS_ISOLATED_LOAD_EXECUTE")
    assert cap_spec.domain == "BOS_QA_STRESS"
    assert cap_spec.required_permission == "RBAC_ADMIN"

    # 2. Registered in semantic_capabilities + catalog + allow-lists
    assert "qa_stress_isolated_load" in gcp.ALLOWED_CHECKS
    assert "qa_stress_isolated_load" in ujb.ALLOWED_CHECKS
    assert "qa_stress_isolated_load" in ujb.READ_ONLY_CHECKS
    assert "qa_stress_isolated_load" in ujd.ALLOWED_CHECKS
    assert "qa_stress_isolated_load" in ujd.READ_ONLY_CHECKS

    catalog_codes = {item["code"] for item in sc.capability_catalog()}
    assert "QA_STRESS_ISOLATED_LOAD_EXECUTE" in catalog_codes

    # 3. Semantic builder produces valid worker job passing universal_job_bridge validation
    cap = sc.resolve_capability("QA_STRESS_ISOLATED_LOAD_EXECUTE")
    assert cap.builder is not None
    built = cap.builder({
        "objective": "Ejecutar prueba de estres aislada G2 en laboratorio sintetico",
        "bounded_context": "BOS_QA_STRESS",
        "mode": "READ_ONLY",
        "capability": "QA_STRESS_ISOLATED_LOAD_EXECUTE",
        "constraints": {
            "action": "EXECUTE_SCENARIO",
            "scenarios": [100],
            "synthetic_company_count": 10,
            "handoff_id": "HO-BOSQASTRESS-WORKERCONTROLP-6454E51504EE614F",
        },
    })
    assert built["actions"] == []
    assert len(built["checks"]) == 1
    assert built["checks"][0]["type"] == "qa_stress_isolated_load"

    worker_job = {
        "schema": "edarsahub.worker-job.v2",
        "job_id": "BOS-QA-STRESS-G2-CONTRACT-TEST",
        "target_repo": "rbalam/EDARSA_HUB",
        "target_branch": "Edarsahub_Desarrollo",
        "production_allowed": False,
        "mode": "READ_ONLY",
        "objective": "Validar contrato ejecutor QA Stress en Universal Worker V4",
        "human_summary_language": "es",
        "requester": {
            "email": "ricardo@edarsa.com.mx",
            "project": "EDARSAHUB",
            "chat": "qa-stress-g2",
            "source": "edarsahub-worker-ingress",
        },
        "actions": [],
        "checks": built["checks"],
        "scheduling": built["scheduling"],
    }
    assert ujb.validate(worker_job) == []

    # 4. Rejects unauthorized bounded context fail-closed
    with pytest.raises(sc.SemanticCapabilityError, match="SEMANTIC_BOUNDED_CONTEXT_UNSUPPORTED"):
        cap.builder({
            "objective": "Invalid domain",
            "bounded_context": "COMERCIAL",
            "mode": "READ_ONLY",
            "capability": "QA_STRESS_ISOLATED_LOAD_EXECUTE",
            "constraints": {"action": "VERIFY_ISOLATION"},
        })

    # 5. Dispatcher run_check captures structured qa_stress_evidence end-to-end
    check_res = ujd.run_check(REPO_ROOT, built["checks"][0], readonly=True)
    assert check_res["status"] == "PASS", check_res
    assert check_res["returncode"] == 0
    ev = check_res.get("qa_stress_evidence")
    assert isinstance(ev, dict)
    assert ev["certification_verdict"] == "CERTIFIED_ISOLATED_LOAD_PASS"
    assert ev["production_touched"] is False
    assert ev["sql_writes_attempted"] == 0


def test_g7_separated_telemetry_and_integrity_or_telemetry_loss_emergency_stops() -> None:
    # 1. Verify all separated Section 10 telemetry dimensions are emitted on real run
    clean = qa_exec.execute_isolated_load_scenario({
        "action": "EXECUTE_SCENARIO",
        "synthetic_company_count": 20,
        "scenarios": [100, 1_000],
        "budgets": {"operations_per_tier_cap": 200, "wave_concurrency": 4},
    })
    assert clean["status"] == "PASS"
    assert clean["summary_metrics"]["max_sustainable_capacity"] == 1_000
    assert clean["summary_metrics"]["breaking_point_tier"] is None
    assert clean["summary_metrics"]["total_sql_queries_real_db"] == 0
    sep = clean["tier_results"][1]["separated_metrics"]
    for key in (
        "registered_users",
        "authenticated_users",
        "concurrent_users",
        "attempted_transactions",
        "confirmed_transactions",
        "http_queries",
        "sql_queries_synthetic",
        "sql_queries_real_db",
        "e2e_processes",
        "cpu_user_seconds",
        "cpu_system_seconds",
        "cpu_utilization_pct",
        "ram_rss_mb",
        "network_bytes_simulated",
        "sql_saturation_pct",
    ):
        assert key in sep
    assert sep["registered_users"] == 1_000
    assert sep["sql_queries_real_db"] == 0
    assert sep["network_bytes_simulated"] > 0

    # 2. Integrity error triggers immediate emergency stop
    integ = qa_exec.execute_isolated_load_scenario({
        "action": "EXECUTE_SCENARIO",
        "synthetic_company_count": 10,
        "scenarios": [100, 1_000],
        "saturation_test_injection": {"trigger_at_tier": 1_000, "integrity_error": True},
    })
    assert integ["emergency_stop_triggered"] is True
    assert integ["saturation_diagnosis"]["stop_reason"] == "INTEGRITY_ERROR_DETECTED"
    assert integ["summary_metrics"]["breaking_point_tier"] == 1_000
    assert integ["recovery_probe"]["recovery_verified"] is True

    # 3. Telemetry loss triggers immediate emergency stop
    tloss = qa_exec.execute_isolated_load_scenario({
        "action": "EXECUTE_SCENARIO",
        "synthetic_company_count": 10,
        "scenarios": [100, 1_000],
        "saturation_test_injection": {"trigger_at_tier": 1_000, "telemetry_loss": True},
    })
    assert tloss["emergency_stop_triggered"] is True
    assert tloss["saturation_diagnosis"]["stop_reason"] == "TELEMETRY_LOSS_DETECTED"
    assert tloss["summary_metrics"]["breaking_point_tier"] == 1_000
    assert tloss["recovery_probe"]["recovery_verified"] is True
