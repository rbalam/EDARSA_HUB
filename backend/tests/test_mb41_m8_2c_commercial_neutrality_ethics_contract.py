"""M8.2C synthetic contract tests: commercial neutrality & competition ethics."""
from modules.comercial_benchmark.commercial_neutrality import (
    CommercialProposalCheck,
    evaluate_commercial_neutrality_guard,
)


def test_m8_2c_blocks_antitrust_and_unverified_quotes() -> None:
    collusion = evaluate_commercial_neutrality_guard(
        CommercialProposalCheck(
            proposal_text="Proponer fijar precios con competidores cercanos",
            exposes_identifiable_competitor=True,
            includes_future_price_coordination=True,
            has_undisclosed_commission=True,
            requires_supplier_quote=True,
            authorized_quote_ref=None,
            benefit_metric_defined=False,
        )
    )
    assert collusion["allowed"] is False
    assert collusion["tariffs_approved"] is False
    assert set(collusion["violations"]) == {
        "ANTITRUST_SIGNAL_DETECTED",
        "COMPETITOR_IDENTIFIABILITY_FORBIDDEN",
        "FUTURE_PRICE_COORDINATION_FORBIDDEN",
        "UNDISCLOSED_COMMERCIAL_INCENTIVE_FORBIDDEN",
        "AUTHORIZED_QUOTE_REQUIRED",
        "VERIFIABLE_BENEFIT_METRIC_REQUIRED",
    }


def test_m8_2c_allows_neutral_authorized_proposal() -> None:
    clean = evaluate_commercial_neutrality_guard(
        CommercialProposalCheck(
            proposal_text="Comparativo anonimizado contra mediana sectorial con cotizacion autorizada",
            requires_supplier_quote=True,
            authorized_quote_ref="QUOTE-SYNTH-2026-001",
            benefit_metric_defined=True,
        )
    )
    assert clean["allowed"] is True
    assert clean["status"] == "NEUTRALITY_APPROVED"
    assert clean["tariffs_approved"] is False
    assert clean["production_touched"] is False
