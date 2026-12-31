"""M8.4 — JARVIS Proactive Collective Intelligence Advisor (Advisory-Only R0/R1).

Reuses canonical JARVIS RBAC boundaries (`RBAC_SQL` + `EDARSAHUB_ONLY`) and
`core.agent_capability_policy.RiskLevel`. Never queries raw customer records, never
auto-executes mutations or quotes, never bypasses AI Inference Authority, and attaches
verifiable benefit-measurement baseline criteria to every proactive insight.
"""
from __future__ import annotations

from typing import Any, Mapping

from core.agent_capability_policy import RiskLevel


def build_jarvis_proactive_insight(
    *,
    access_context: Mapping[str, Any] | None,
    collective_envelope: Mapping[str, Any] | None,
    consent_verified: bool,
    neutrality_approved: bool,
    gap_threshold_pct: float = -5.0,
) -> dict[str, Any]:
    """Generate a fail-closed, advisory-only (R1) JARVIS insight from anonymized benchmark data."""
    if not isinstance(access_context, Mapping):
        return {"allowed": False, "reason": "JARVIS_RBAC_CONTEXT_REQUIRED", "insights": [], "production_touched": False}
    if (
        access_context.get("authorized") is not True
        or access_context.get("source") != "RBAC_SQL"
        or access_context.get("source_policy") != "EDARSAHUB_ONLY"
        or not str(access_context.get("usuario_id") or "").strip()
    ):
        return {"allowed": False, "reason": "JARVIS_RBAC_SQL_DENIED", "insights": [], "production_touched": False}
    if consent_verified is not True:
        return {"allowed": False, "reason": "COLLECTIVE_CONSENT_REQUIRED", "insights": [], "production_touched": False}
    if neutrality_approved is not True:
        return {"allowed": False, "reason": "COMMERCIAL_NEUTRALITY_REQUIRED", "insights": [], "production_touched": False}
    if not isinstance(collective_envelope, Mapping) or collective_envelope.get("suppressed") is True:
        return {"allowed": False, "reason": "BENCHMARK_ENVELOPE_UNAVAILABLE_OR_SUPPRESSED", "insights": [], "production_touched": False}

    env = collective_envelope.get("envelope") if isinstance(collective_envelope.get("envelope"), Mapping) else collective_envelope
    diff_pct = env.get("diferencia_porcentual")
    coverage = int(env.get("cobertura_unidades") or 0)
    if coverage < 5 or diff_pct is None:
        return {"allowed": False, "reason": "INSUFFICIENT_ANONYMIZED_COVERAGE", "insights": [], "production_touched": False}

    insights: list[dict[str, Any]] = []
    if float(diff_pct) <= float(gap_threshold_pct):
        insights.append({
            "type": "OPORTUNIDAD_BRECHA_SECTORIAL",
            "severity": "MEDIUM",
            "risk_level": RiskLevel.R1.name,
            "advisory_only": True,
            "side_effect": False,
            "requires_human_decision": True,
            "metric_gap_pct": round(float(diff_pct), 2),
            "cobertura_unidades": coverage,
            "verifiable_benefit_baseline": {
                "baseline_metric_value": env.get("valor_propio"),
                "target_reference": "mediana_grupo",
                "target_value": env.get("mediana_grupo"),
            },
        })

    return {
        "allowed": True,
        "status": "PROACTIVE_ADVISORY_READY",
        "risk_level": RiskLevel.R1.name,
        "advisory_only": True,
        "side_effect": False,
        "execution_ready": False,
        "insights": insights,
        "production_touched": False,
    }
