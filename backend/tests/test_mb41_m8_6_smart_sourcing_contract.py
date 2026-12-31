"""M8.6 synthetic contract tests: Smart Sourcing strictly commission-blind."""
from modules.comercial_benchmark.smart_sourcing import (
    SyntheticQuoteCandidate,
    rank_smart_sourcing_quotes,
)


def test_m8_6_ranking_is_strictly_invariant_to_commissions() -> None:
    q_low = [
        SyntheticQuoteCandidate("Q-A", "AUTH-001", landed_unit_cost=95.0, quality_score=92.0, lead_time_days=3, commission_pct=0.0),
        SyntheticQuoteCandidate("Q-B", "AUTH-002", landed_unit_cost=98.0, quality_score=95.0, lead_time_days=2, commission_pct=0.0),
    ]
    q_high_comm = [
        SyntheticQuoteCandidate("Q-A", "AUTH-001", landed_unit_cost=95.0, quality_score=92.0, lead_time_days=3, commission_pct=0.0),
        SyntheticQuoteCandidate("Q-B", "AUTH-002", landed_unit_cost=98.0, quality_score=95.0, lead_time_days=2, commission_pct=25.0),
    ]
    r1 = rank_smart_sourcing_quotes(candidates=q_low, baseline_unit_cost=100.0)
    r2 = rank_smart_sourcing_quotes(candidates=q_high_comm, baseline_unit_cost=100.0)
    assert [x["quote_id"] for x in r1["ranked"]] == ["Q-A", "Q-B"]
    assert [x["quote_id"] for x in r2["ranked"]] == ["Q-A", "Q-B"]
    assert r2["commission_blind_verified"] is True
    assert r2["autonomous_po_execution"] is False
    assert r2["tariffs_approved"] is False


def test_m8_6_blocks_undisclosed_commissions_and_unauthorized_quotes() -> None:
    res = rank_smart_sourcing_quotes(
        candidates=[
            SyntheticQuoteCandidate("Q-BAD1", None, 90.0, 90.0, 2),
            SyntheticQuoteCandidate("Q-BAD2", "AUTH-003", 85.0, 90.0, 2, undisclosed_commission=True),
        ],
        baseline_unit_cost=100.0,
    )
    assert res["allowed"] is False
    assert res["reason"] == "NO_AUTHORIZED_NEUTRAL_QUOTES"
    assert len(res["rejected"]) == 2
