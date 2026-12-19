"""M8.6 — Smart Sourcing Contract (Strictly Commission-Blind, Authorized Quotes Only).

Reuses `commercial_neutrality.py`. Guarantees mathematically that supplier commissions
NEVER influence ranking or recommendation order, requires authorized quotes, and blocks
autonomous purchase-order execution (`autonomous_po_execution=False`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence


@dataclass(frozen=True)
class SyntheticQuoteCandidate:
    quote_id: str
    authorized_quote_ref: str | None
    landed_unit_cost: float
    quality_score: float
    lead_time_days: int
    commission_pct: float = 0.0
    undisclosed_commission: bool = False


def rank_smart_sourcing_quotes(
    *,
    candidates: Sequence[SyntheticQuoteCandidate],
    baseline_unit_cost: float,
) -> dict[str, Any]:
    """Rank supplier quotes purely on landed cost, quality, and lead time (commission-blind)."""
    if baseline_unit_cost <= 0:
        return {"allowed": False, "reason": "INVALID_BASELINE_COST", "ranked": [], "production_touched": False}

    eligible: list[SyntheticQuoteCandidate] = []
    rejected: list[dict[str, str]] = []
    for c in candidates:
        if c.undisclosed_commission:
            rejected.append({"quote_id": c.quote_id, "reason": "UNDISCLOSED_COMMISSION_FORBIDDEN"})
            continue
        if not str(c.authorized_quote_ref or "").strip():
            rejected.append({"quote_id": c.quote_id, "reason": "AUTHORIZED_QUOTE_REQUIRED"})
            continue
        if c.landed_unit_cost <= 0 or not (0.0 <= c.quality_score <= 100.0) or c.lead_time_days < 0:
            rejected.append({"quote_id": c.quote_id, "reason": "QUOTE_METRICS_INVALID"})
            continue
        eligible.append(c)

    if not eligible:
        return {
            "allowed": False,
            "reason": "NO_AUTHORIZED_NEUTRAL_QUOTES",
            "ranked": [],
            "rejected": rejected,
            "autonomous_po_execution": False,
            "tariffs_approved": False,
            "production_touched": False,
        }

    # Strictly commission-blind sort key: commission_pct is intentionally excluded!
    ordered = sorted(
        eligible,
        key=lambda q: (round(q.landed_unit_cost, 6), -round(q.quality_score, 4), int(q.lead_time_days), q.quote_id),
    )
    ranked = [
        {
            "rank": idx + 1,
            "quote_id": q.quote_id,
            "authorized_quote_ref": q.authorized_quote_ref,
            "landed_unit_cost": round(q.landed_unit_cost, 4),
            "quality_score": round(q.quality_score, 2),
            "lead_time_days": int(q.lead_time_days),
            "estimated_unit_saving": round(baseline_unit_cost - q.landed_unit_cost, 4),
            "commission_used_in_ranking": False,
        }
        for idx, q in enumerate(ordered)
    ]
    return {
        "allowed": True,
        "status": "SMART_SOURCING_ADVISORY_READY",
        "commission_blind_verified": True,
        "autonomous_po_execution": False,
        "tariffs_approved": False,
        "ranked": ranked,
        "rejected": rejected,
        "production_touched": False,
    }
