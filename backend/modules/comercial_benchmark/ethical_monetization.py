"""M8.9 — Ethical Hybrid Monetization Guardrail (Open Full + Pay per Use + Pay per Result).

Enforces:
- Zero raw client data sale.
- Zero commission-influenced commercial recommendations.
- Zero double billing across Pay per Use and Pay per Result.
- Explicit non-approval of commercial tariffs (`tariffs_approved=False`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class MonetizationModelCheck:
    model_mode: str  # OPEN_FULL | PAY_PER_USE | PAY_PER_RESULT | HYBRID_SAAS_RAAS
    sells_raw_client_data: bool = False
    commissions_influence_ranking: bool = False
    deducts_pay_per_use_from_raas: bool = True
    scoped_idempotency_key: str | None = None
    explicit_tariff_approval_ref: str | None = None


ALLOWED_MONETIZATION_MODES = frozenset({
    "OPEN_FULL",
    "PAY_PER_USE",
    "PAY_PER_RESULT",
    "HYBRID_SAAS_RAAS",
})


def evaluate_ethical_monetization_guard(check: MonetizationModelCheck) -> dict[str, Any]:
    """Fail-closed ethics and anti-double-billing verification for hybrid monetization."""
    violations: list[str] = []
    if check.model_mode not in ALLOWED_MONETIZATION_MODES:
        violations.append("MONETIZATION_MODE_INVALID")
    if check.sells_raw_client_data:
        violations.append("RAW_CLIENT_DATA_SALE_FORBIDDEN")
    if check.commissions_influence_ranking:
        violations.append("COMMISSION_BIASED_RECOMMENDATION_FORBIDDEN")
    if check.model_mode in ("PAY_PER_RESULT", "HYBRID_SAAS_RAAS") and not check.deducts_pay_per_use_from_raas:
        violations.append("DOUBLE_BILLING_PROTECTION_REQUIRED")
    if not str(check.scoped_idempotency_key or "").strip():
        violations.append("IDEMPOTENCY_KEY_REQUIRED")

    return {
        "allowed": len(violations) == 0,
        "status": "ETHICAL_MONETIZATION_COMPLIANT" if not violations else "ETHICAL_MONETIZATION_BLOCKED",
        "violations": violations,
        "tariffs_approved": False,
        "tariff_activation_blocked_pending_human_approval": check.explicit_tariff_approval_ref is None,
        "production_touched": False,
    }
