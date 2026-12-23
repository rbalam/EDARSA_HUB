"""M8.2C — Commercial Neutrality, Antitrust & Ethics Guardrails.

Enforces economic competition safeguards:
- Blocks price-fixing, coordinated future pricing, or competitor-identifiable disclosure.
- Blocks undisclosed commercial incentives/kickbacks.
- Requires explicit authorized quote reference before surfacing supplier price comparisons.
- Keeps commercial tariffs explicitly unapproved (`tariffs_approved=False`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PROHIBITED_ANTITRUST_SIGNALS = (
    "fijar precios",
    "acordar tarifas",
    "reparto de mercado",
    "colusion",
    "colusión",
    "price fixing",
    "precio futuro competidor",
)


@dataclass(frozen=True)
class CommercialProposalCheck:
    proposal_text: str
    exposes_identifiable_competitor: bool = False
    includes_future_price_coordination: bool = False
    has_undisclosed_commission: bool = False
    requires_supplier_quote: bool = False
    authorized_quote_ref: str | None = None
    benefit_metric_defined: bool = True


def evaluate_commercial_neutrality_guard(proposal: CommercialProposalCheck) -> dict[str, Any]:
    """Fail-closed ethics and economic competition check."""
    violations: list[str] = []
    lower = str(proposal.proposal_text or "").strip().lower()
    if any(sig in lower for sig in PROHIBITED_ANTITRUST_SIGNALS):
        violations.append("ANTITRUST_SIGNAL_DETECTED")
    if proposal.exposes_identifiable_competitor:
        violations.append("COMPETITOR_IDENTIFIABILITY_FORBIDDEN")
    if proposal.includes_future_price_coordination:
        violations.append("FUTURE_PRICE_COORDINATION_FORBIDDEN")
    if proposal.has_undisclosed_commission:
        violations.append("UNDISCLOSED_COMMERCIAL_INCENTIVE_FORBIDDEN")
    if proposal.requires_supplier_quote and not str(proposal.authorized_quote_ref or "").strip():
        violations.append("AUTHORIZED_QUOTE_REQUIRED")
    if not proposal.benefit_metric_defined:
        violations.append("VERIFIABLE_BENEFIT_METRIC_REQUIRED")

    return {
        "allowed": len(violations) == 0,
        "status": "NEUTRALITY_APPROVED" if not violations else "NEUTRALITY_BLOCKED",
        "violations": violations,
        "tariffs_approved": False,
        "neutrality_disclosure_required": True,
        "production_touched": False,
    }
