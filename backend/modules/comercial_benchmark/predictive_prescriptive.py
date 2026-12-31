"""M8.5 — Predictive & Prescriptive Collective Intelligence (Advisory-Only, Zero Real Data).

Reuses canonical M8.2A (`collective_consent`), M8.2B (`safe_aggregation`), and
`comercial_benchmark/stats.py`. Never auto-executes commercial actions or pricing changes.
"""
from __future__ import annotations

from typing import Any, Sequence

from modules.comercial_benchmark.safe_aggregation import compute_safe_collective_aggregate


def generate_predictive_prescriptive_signal(
    *,
    historical_series: Sequence[float],
    consented_group_values: Sequence[float],
    consent_verified: bool,
    neutrality_approved: bool,
    commission_bias_free: bool = True,
) -> dict[str, Any]:
    """Produce fail-closed predictive projection and prescriptive advisory options."""
    if consent_verified is not True:
        return {"allowed": False, "reason": "CONSENT_REQUIRED", "advisory_only": True, "autonomous_execution": False, "production_touched": False}
    if neutrality_approved is not True or commission_bias_free is not True:
        return {"allowed": False, "reason": "NEUTRALITY_AND_COMMISSION_INDEPENDENCE_REQUIRED", "advisory_only": True, "autonomous_execution": False, "production_touched": False}
    series = [float(x) for x in historical_series if x is not None]
    if len(series) < 3:
        return {"allowed": False, "reason": "INSUFFICIENT_HISTORY_POINTS", "advisory_only": True, "autonomous_execution": False, "production_touched": False}

    agg = compute_safe_collective_aggregate(own_value=series[-1], consented_participant_values=consented_group_values)
    if agg["suppressed"]:
        return {"allowed": False, "reason": agg["status"], "advisory_only": True, "autonomous_execution": False, "production_touched": False}

    deltas = [series[i] - series[i - 1] for i in range(1, len(series))]
    avg_slope = round(sum(deltas) / len(deltas), 4)
    projected_next = round(max(0.0, series[-1] + avg_slope), 4)
    median_group = agg["envelope"]["mediana_grupo"]
    prescriptive = (
        "REVISAR_PALANCA_MIX_Y_TICKET"
        if median_group is not None and projected_next < median_group
        else "MANTENER_SEGUIMIENTO_CONSERVADOR"
    )
    return {
        "allowed": True,
        "status": "PREDICTIVE_PRESCRIPTIVE_ADVISORY_READY",
        "advisory_only": True,
        "autonomous_execution": False,
        "tariffs_approved": False,
        "commission_influenced": False,
        "latest_value": series[-1],
        "average_period_slope": avg_slope,
        "projected_next_value": projected_next,
        "group_median_reference": median_group,
        "prescriptive_option": prescriptive,
        "cobertura_unidades": agg["cobertura_unidades"],
        "production_touched": False,
    }
