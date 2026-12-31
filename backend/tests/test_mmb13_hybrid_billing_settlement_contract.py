"""MMB13 contract tests — Hybrid Billing & Economic Settlement."""
from __future__ import annotations

from decimal import Decimal

from modules.comercial_benchmark.hybrid_billing_settlement import (
    SettlementLine,
    build_hybrid_settlement_preview,
)
from modules.comercial_benchmark.value_tracker import certify_verifiable_benefit


def test_mmb13_consolidated_settlement_deducts_pay_per_use_and_applies_credits():
    cert = certify_verifiable_benefit(
        initiative_id="PILOT-COMP-01",
        baseline_value=1000.0,
        observed_value=700.0,
        higher_is_better=False,
        baseline_evidence_ref="SQL-BASE-1",
        observed_evidence_ref="SQL-OBS-1",
        pay_per_use_already_billed_usd=25.0,
    )
    assert cert["certified"] is True

    res = build_hybrid_settlement_preview(
        settlement_id="SET-2026-001",
        tenant_id="TENANT-A",
        empresa_id="EMP-1",
        budget_ceiling_usd=Decimal("500.0000"),
        lines=[
            SettlementLine(
                line_id="L1",
                charge_mode="PAY_PER_USE",
                gross_amount_usd=Decimal("25.0000"),
                authorization_ref="AUTH-BUDGET-1",
                idempotency_key="IK-L1",
            ),
            SettlementLine(
                line_id="L2",
                charge_mode="PAY_PER_RESULT",
                gross_amount_usd=Decimal("100.0000"),
                authorization_ref="AUTH-RAAS-1",
                idempotency_key="IK-L2",
                already_billed_pay_per_use_usd=Decimal("25.0000"),
                raas_outcome_certified=True,
                raas_evidence_sha256=cert["evidence_sha256"],
                commission_or_royalty_usd=Decimal("5.0000"),
            ),
        ],
        credits_and_subsidies_usd=Decimal("10.0000"),
        data_credits_usd=Decimal("15.0000"),
    )
    assert res["approved"] is True
    assert res["subtotal_usd"] == "100.0000"
    assert res["double_billing_deducted_usd"] == "25.0000"
    assert res["net_payable_usd"] == "75.0000"
    assert res["real_charges_executed"] is False
    assert res["tariffs_approved"] is False
    assert res["production_touched"] is False


def test_mmb13_blocks_duplicate_unauthorized_and_uncertified_raas():
    res = build_hybrid_settlement_preview(
        settlement_id="SET-2026-BAD",
        tenant_id="TENANT-A",
        empresa_id="EMP-1",
        budget_ceiling_usd=Decimal("500.0000"),
        lines=[
            SettlementLine("L1", "PAY_PER_USE", Decimal("10"), "AUTH-1", "DUP-KEY"),
            SettlementLine("L2", "PAY_PER_USE", Decimal("10"), "AUTH-1", "DUP-KEY"),
            SettlementLine("L3", "PAY_PER_TASK", Decimal("10"), None, "NO-AUTH-KEY"),
            SettlementLine("L4", "PAY_PER_RESULT", Decimal("50"), "AUTH-1", "UNCERT-RAAS", raas_outcome_certified=False),
        ],
    )
    assert res["approved"] is False
    assert any("DUPLICATE_CHARGE_BLOCKED" in r for r in res["blocked_reasons"])
    assert any("UNAUTHORIZED_CHARGE_BLOCKED" in r for r in res["blocked_reasons"])
    assert any("UNCERTIFIED_RAAS_OUTCOME_BLOCKED" in r for r in res["blocked_reasons"])
