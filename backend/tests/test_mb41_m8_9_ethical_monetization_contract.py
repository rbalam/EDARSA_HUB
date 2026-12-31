"""M8.9 synthetic contract tests: Ethical Monetization & anti-double-billing."""
from modules.comercial_benchmark.ethical_monetization import (
    MonetizationModelCheck,
    evaluate_ethical_monetization_guard,
)


def test_m8_9_blocks_data_sale_commission_bias_and_double_billing() -> None:
    bad = evaluate_ethical_monetization_guard(
        MonetizationModelCheck(
            model_mode="HYBRID_SAAS_RAAS",
            sells_raw_client_data=True,
            commissions_influence_ranking=True,
            deducts_pay_per_use_from_raas=False,
            scoped_idempotency_key=None,
        )
    )
    assert bad["allowed"] is False
    assert bad["tariffs_approved"] is False
    assert set(bad["violations"]) == {
        "RAW_CLIENT_DATA_SALE_FORBIDDEN",
        "COMMISSION_BIASED_RECOMMENDATION_FORBIDDEN",
        "DOUBLE_BILLING_PROTECTION_REQUIRED",
        "IDEMPOTENCY_KEY_REQUIRED",
    }

    ok = evaluate_ethical_monetization_guard(
        MonetizationModelCheck(
            model_mode="HYBRID_SAAS_RAAS",
            sells_raw_client_data=False,
            commissions_influence_ranking=False,
            deducts_pay_per_use_from_raas=True,
            scoped_idempotency_key="IDEMP-SYNTH-2026-001",
        )
    )
    assert ok["allowed"] is True
    assert ok["tariffs_approved"] is False
    assert ok["production_touched"] is False
