"""MMB14 contract tests — RaaS Pilot Factory (5 Lab Pilots)."""
from __future__ import annotations

from modules.comercial_benchmark.raas_pilot_factory import (
    PRIORITY_RAAS_PILOTS,
    RaasPilotSpecification,
    evaluate_raas_pilot_readiness,
)


def test_mmb14_defines_all_five_priority_pilots_and_blocks_real_transactions():
    assert len(PRIORITY_RAAS_PILOTS) == 5
    codes = [p["pilot_code"] for p in PRIORITY_RAAS_PILOTS]
    assert codes == [
        "VALIDACION_DOCUMENTAL",
        "CONCILIACION_FINANCIERA",
        "FACTURACION_ELECTRONICA",
        "AHORROS_COMPRAS",
        "CONCILIACION_INVENTARIOS",
    ]

    valid = RaasPilotSpecification(
        pilot_code="AHORROS_COMPRAS",
        scope="Laboratorio de comparacion de cotizaciones autorizadas sin OC real",
        baseline_value=5000.0,
        observed_value=4400.0,
        higher_is_better=False,
        estimated_cost_usd=20.0,
        authorization_ref="LAB-AUTH-MMB14-01",
        execution_mode="LAB_SIMULATION",
        baseline_evidence_ref="EV-BASE-COMP-01",
        independent_evidence_ref="EV-OBS-COMP-01",
        acceptance_criteria=("no_commission_bias", "evidence_sha256_verified"),
        settlement_preview_rule="deduct_pay_per_use_no_real_charge",
        execute_real_transaction=False,
    )
    r_ok = evaluate_raas_pilot_readiness(valid)
    assert r_ok["ready"] is True
    assert r_ok["real_transactions_executed"] is False
    assert r_ok["benefit_certification"]["net_verified_benefit_usd"] == 580.0

    real_tx = RaasPilotSpecification(
        **{**valid.__dict__, "execute_real_transaction": True}
    )
    r_bad = evaluate_raas_pilot_readiness(real_tx)
    assert r_bad["ready"] is False
    assert "REAL_TRANSACTIONS_FORBIDDEN_IN_LAB_PILOT" in r_bad["violations"]
