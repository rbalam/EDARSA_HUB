"""M8.7 synthetic contract tests: Governed JARVIS advisory boundary & FinOps gate."""
from core.agent_capability_policy import RiskLevel
from modules.ia_assistant.governed_jarvis_policy import evaluate_governed_jarvis_action


def _ctx() -> dict:
    return {"authorized": True, "source": "RBAC_SQL", "source_policy": "EDARSAHUB_ONLY", "usuario_id": "9001"}


def test_m8_7_allows_r1_advisory_and_blocks_commercial_execution_and_budget_overrun() -> None:
    ok = evaluate_governed_jarvis_action(
        access_context=_ctx(),
        requested_risk=RiskLevel.R1,
        is_commercial_execution=False,
        human_consent_verified=False,
        estimated_cost_usd=0.02,
        budget_remaining_usd=1.0,
    )
    assert ok["allowed"] is True
    assert ok["advisory_only"] is True
    assert ok["autonomous_commercial_execution"] is False

    exec_blocked = evaluate_governed_jarvis_action(
        access_context=_ctx(),
        requested_risk=RiskLevel.R1,
        is_commercial_execution=True,
        human_consent_verified=True,
        estimated_cost_usd=0.02,
        budget_remaining_usd=1.0,
    )
    assert exec_blocked["allowed"] is False
    assert exec_blocked["reason"] == "AUTONOMOUS_COMMERCIAL_EXECUTION_FORBIDDEN"

    over_budget = evaluate_governed_jarvis_action(
        access_context=_ctx(),
        requested_risk=RiskLevel.R1,
        is_commercial_execution=False,
        human_consent_verified=False,
        estimated_cost_usd=2.5,
        budget_remaining_usd=1.0,
    )
    assert over_budget["allowed"] is False
    assert over_budget["reason"] == "FINOPS_BUDGET_EXCEEDED"
