"""ML-05 / M4 ACID Transactional Stress Suite tests (zero Production touch, strictly synthetic).

Validates:
- Fail-closed Production & non-isolated shared DB rejection
- Strictly synthetic tenant enforcement (`SYNTH-CORP-*`)
- Physical SQL Server `EDARSAHUB_QA` fail-closed `BLOCKED_EXTERNAL_DBA_PROVISIONING` contract
- Transversal capability registry compatibility (`QA_STRESS` + `BOS_QA_STRESS`)
- All 8 deterministic ACID transactional stress scenarios:
  1. Transactional integrity (balanced double-entry ledger under concurrent threads)
  2. Concurrency & lock contention (zero lost updates on hot account/SKU)
  3. Idempotency (1 commit + replays; conflicting payload rejected)
  4. Duplicate & partial payments (50+50 allowed, concurrent 50+60 oversubscription rejected, duplicate blocked)
  5. Rollback on mid-transaction fault (zero orphan rows)
  6. Interrupted operation recovery (crash mid-workflow -> clean idempotent resume)
  7. Inventory consistency (exact stock conservation, zero unauthorized negative stock)
  8. Contractual compatibility & Emergency Stop mid-stress + post-stop recovery probe
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from modules.agent_harness import transversal_capability_registry as tcr
from modules.qa_stress import transactional_stress_suite as tss


@pytest.mark.parametrize(
    "bad_cfg,expected_match",
    [
        ({"production_allowed": True}, "PRODUCTION_LOAD_FORBIDDEN"),
        ({"git_branch": "Edarsahub_Produccion"}, "PRODUCTION_BRANCH_FORBIDDEN"),
        ({"target_env": "PRODUCTION"}, "TARGET_ENV_NOT_ISOLATED_LAB"),
        ({"sql_database_name": "EDARSAHUB_PROD"}, "PRODUCTION_SQL_DATABASE_FORBIDDEN"),
        ({"sql_database_name": "EDARSAHUB"}, "NON_ISOLATED_SHARED_DB_FORBIDDEN"),
        ({"sql_host": "sql-prod-01.edarsa.local"}, "SQL_DEV_PROD_ISOLATION_DENIED"),
        ({"external_integrations_mode": "LIVE_NETPAY"}, "LIVE_INTEGRATIONS_FORBIDDEN"),
        ({"synthetic_tenant_ids": ["130MID"]}, "NON_SYNTHETIC_TENANT_FORBIDDEN"),
        ({"synthetic_tenant_ids": ["SYNTH-CORP-0001", "CIENFUEGOS"]}, "NON_SYNTHETIC_TENANT_FORBIDDEN"),
        ({"synthetic_tenant_ids": ["CORP-0001"]}, "NON_SYNTHETIC_TENANT_FORBIDDEN"),
        ({"synthetic_tenant_ids": []}, "SYNTHETIC_TENANT_IDS_REQUIRED"),
        ({"target_mode": "DIRECT_PROD_SQL"}, "TARGET_MODE_UNSUPPORTED"),
    ],
)
def test_fail_closed_production_shared_db_and_non_synthetic_tenant_rejection(
    bad_cfg: dict,
    expected_match: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EDARSAHUB_ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    with pytest.raises(tss.TransactionalStressIsolationError, match=expected_match):
        tss.run_transactional_stress_suite(bad_cfg)


def test_runtime_production_env_blocks_transactional_stress_suite(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDARSAHUB_ENV", "production")
    with pytest.raises(tss.TransactionalStressIsolationError, match="RUNTIME_ENVIRONMENT_IS_PRODUCTION"):
        tss.run_transactional_stress_suite({})


def test_physical_sqlserver_qa_mode_is_blocked_until_dba_accreditation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EDARSAHUB_ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    result = tss.run_transactional_stress_suite({
        "target_mode": tss.TARGET_MODE_SQLSERVER_QA,
        "synthetic_tenant_ids": ["SYNTH-CORP-0001"],
    })
    assert result["status"] == "BLOCKED_EXTERNAL_DBA_PROVISIONING"
    assert result["certification_verdict"] == "BLOCKED_EXTERNAL_DBA_PROVISIONING"
    assert result["allowed"] is False
    assert result["production_touched"] is False
    assert result["sql_writes_real_db"] == 0


def test_transversal_capability_registry_recognizes_qa_stress_and_bos_qa_stress() -> None:
    spec = tcr.get_domain_capability("QA_STRESS_ISOLATED_LOAD_EXECUTE")
    assert spec.domain == "BOS_QA_STRESS"
    assert "BOS_QA_STRESS" in spec.accepted_domains
    assert "QA_STRESS" in spec.accepted_domains

    qa_list = tcr.list_domain_capabilities("QA_STRESS")
    bos_list = tcr.list_domain_capabilities("BOS_QA_STRESS")
    assert [c.code for c in qa_list] == ["QA_STRESS_ISOLATED_LOAD_EXECUTE"]
    assert [c.code for c in bos_list] == ["QA_STRESS_ISOLATED_LOAD_EXECUTE"]


def test_all_eight_ml05_acid_transactional_stress_scenarios_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EDARSAHUB_ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)

    report = tss.run_transactional_stress_suite({
        "target_mode": tss.TARGET_MODE_ISOLATED_SQLITE_WAL,
        "synthetic_tenant_ids": ["SYNTH-CORP-0001", "SYNTH-CORP-0002"],
        "budget": {
            "max_duration_seconds": 30.0,
            "max_memory_mb": 4096.0,
            "max_workers": 6,
            "max_operations_per_scenario": 100,
        },
    })

    assert report["status"] == "PASS", report
    assert report["certification_verdict"] == "CERTIFIED_TRANSACTIONAL_ACID_PASS"
    assert report["production_touched"] is False
    assert report["sql_writes_real_db"] == 0
    assert report["scenarios_executed"] == 8
    assert report["recovery_probe"]["recovery_verified"] is True

    sc = report["scenarios"]
    # 1. Transactional integrity
    s1 = sc["transactional_integrity"]
    assert s1["passed"] is True
    assert s1["observed_total_cents"] == s1["expected_total_cents"]
    assert s1["integrity_check"] == "ok"

    # 2. Concurrency & lock contention
    s2 = sc["concurrency_lock_contention"]
    assert s2["passed"] is True
    assert s2["zero_lost_updates"] is True

    # 3. Idempotency
    s3 = sc["idempotency"]
    assert s3["passed"] is True
    assert s3["commits"] == 1
    assert s3["replays"] == 11
    assert s3["conflict_outcome"] == "IDEMPOTENCY_PAYLOAD_CONFLICT"
    assert s3["journal_rows_for_key"] == 1

    # 4. Duplicate & partial payments (50+50 allowed, concurrent 50+60 oversubscription rejected)
    s4 = sc["duplicate_and_partial_payments"]
    assert s4["passed"] is True
    assert s4["partial_invoice_paid_cents"] == 10_000
    assert s4["partial_invoice_status"] == "PAID"
    assert s4["oversubscription_prevented"] is True
    assert s4["concurrent_50_vs_60_results"].count("ACCEPTED") == 1
    assert s4["concurrent_50_vs_60_results"].count("PAYMENT_OVERSUBSCRIPTION_REJECTED") == 1

    # 5. Rollback on mid-transaction fault
    s5 = sc["rollback_mid_transaction_fault"]
    assert s5["passed"] is True
    assert s5["orphan_rows"] == 0
    assert s5["src_balance_unchanged"] is True

    # 6. Interrupted operation recovery
    s6 = sc["interrupted_operation_recovery"]
    assert s6["passed"] is True
    assert s6["crash_simulated"] is True
    assert s6["resume_status"] == "RESUMED_AND_COMPLETED"
    assert s6["idempotent_second_resume"] == "ALREADY_COMPLETED"
    assert s6["balances_cents"] == {"src": 22_500, "escrow": 0, "dst": 7_500}

    # 7. Inventory consistency
    s7 = sc["inventory_consistency"]
    assert s7["passed"] is True
    assert s7["exact_stock_conservation"] is True
    assert s7["final_on_hand_qty"] >= 0
    assert s7["negative_stock_attempts_rejected"] >= 8

    # 8. Contractual compatibility & Emergency Stop mid-stress
    s8 = sc["contractual_compatibility_and_emergency_stop"]
    assert s8["passed"] is True
    assert s8["contract_compatible"] is True
    assert s8["emergency_stop"]["triggered"] is True
    assert s8["aborted_or_rolled_back"] > 0
    assert s8["ledger_sum_conserved"] is True
    assert s8["recovery_probe"]["recovery_verified"] is True
    assert s8["production_touched"] is False
