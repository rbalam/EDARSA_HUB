"""M8.7 — Governed JARVIS Execution Boundary Policy (Advisory R0/R1, Human Gate R3+, Block R5).

Reuses `core.agent_capability_policy.RiskLevel` and `proactive_collective_advisor.py`.
Guarantees JARVIS stays strictly in advisory mode for commercial intelligence without
autonomous commercial execution, tariff approval, or Production access.
"""
from __future__ import annotations

from typing import Any, Mapping

from core.agent_capability_policy import RiskLevel


def evaluate_governed_jarvis_action(
    *,
    access_context: Mapping[str, Any] | None,
    requested_risk: RiskLevel,
    is_commercial_execution: bool,
    human_consent_verified: bool,
    estimated_cost_usd: float,
    budget_remaining_usd: float,
) -> dict[str, Any]:
    """Fail-closed governance gate for JARVIS actions in collective intelligence."""
    if not isinstance(access_context, Mapping) or (
        access_context.get("authorized") is not True
        or access_context.get("source") != "RBAC_SQL"
        or access_context.get("source_policy") != "EDARSAHUB_ONLY"
    ):
        return {"allowed": False, "reason": "JARVIS_RBAC_SQL_DENIED", "advisory_only": True, "production_touched": False}
    if estimated_cost_usd < 0 or estimated_cost_usd > budget_remaining_usd:
        return {"allowed": False, "reason": "FINOPS_BUDGET_EXCEEDED", "advisory_only": True, "production_touched": False}
    if is_commercial_execution:
        return {"allowed": False, "reason": "AUTONOMOUS_COMMERCIAL_EXECUTION_FORBIDDEN", "advisory_only": True, "production_touched": False}
    if requested_risk in (RiskLevel.R3, RiskLevel.R4) and not human_consent_verified:
        return {"allowed": False, "reason": "HUMAN_CONSENT_REQUIRED_FOR_RISK_LEVEL", "advisory_only": True, "production_touched": False}
    if requested_risk not in (RiskLevel.R0, RiskLevel.R1, RiskLevel.R2):
        return {"allowed": False, "reason": "ADVISORY_RISK_CEILING_EXCEEDED", "advisory_only": True, "production_touched": False}

    return {
        "allowed": True,
        "status": "JARVIS_GOVERNED_ADVISORY_ALLOWED",
        "risk_level": requested_risk.name,
        "advisory_only": True,
        "autonomous_commercial_execution": False,
        "production_touched": False,
    }
