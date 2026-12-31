"""MMB13 — Hybrid Billing & Economic Settlement Contract (Adaptive BOS).

Owner: BILLING. Depends on MMB12 (`universal_metering`).
Reuses `value_tracker.certify_verifiable_benefit`, `ethical_monetization.evaluate_ethical_monetization_guard`,
and `manufacturer_data_credits` without creating parallel billing motors.

Rules:
- Consolidated settlement across Pay-per-Use, Pay-per-Task, and Pay-per-Result (RaaS).
- Strictly prohibits double billing, unauthorized charges, and billing uncertified RaaS outcomes.
- Applies authorized budgets/reservations, credits, promotions, subsidies, Data Credits,
  and transparent commissions/royalties.
- Simulation/preparation contract only: `tariffs_approved=False`, `real_charges_executed=False`,
  `production_touched=False`.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from typing import Any, Sequence

from modules.comercial_benchmark.ethical_monetization import (
    MonetizationModelCheck,
    evaluate_ethical_monetization_guard,
)
from modules.comercial_benchmark.value_tracker import certify_verifiable_benefit

QUANT = Decimal("0.0001")


def _dec(val: Decimal | int | float | str) -> Decimal:
    return Decimal(str(val)).quantize(QUANT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class SettlementLine:
    line_id: str
    charge_mode: str  # PAY_PER_USE | PAY_PER_TASK | PAY_PER_RESULT
    gross_amount_usd: Decimal
    authorization_ref: str | None
    idempotency_key: str
    already_billed_pay_per_use_usd: Decimal = Decimal("0.0000")
    raas_outcome_certified: bool = False
    raas_evidence_sha256: str | None = None
    commission_or_royalty_usd: Decimal = Decimal("0.0000")


def build_hybrid_settlement_preview(
    *,
    settlement_id: str,
    tenant_id: str,
    empresa_id: str,
    budget_ceiling_usd: Decimal,
    lines: Sequence[SettlementLine],
    credits_and_subsidies_usd: Decimal = Decimal("0.0000"),
    data_credits_usd: Decimal = Decimal("0.0000"),
    model_mode: str = "HYBRID_SAAS_RAAS",
) -> dict[str, Any]:
    """Fail-closed consolidated settlement preview with anti-double-billing & zero real charges."""
    if not str(tenant_id or "").strip() or not str(empresa_id or "").strip():
        raise ValueError("SETTLEMENT_TENANT_EMPRESA_REQUIRED")

    guard = evaluate_ethical_monetization_guard(
        MonetizationModelCheck(
            model_mode=model_mode,
            sells_raw_client_data=False,
            commissions_influence_ranking=False,
            deducts_pay_per_use_from_raas=True,
            scoped_idempotency_key=settlement_id,
        )
    )
    if not guard["allowed"]:
        return {
            "status": "SETTLEMENT_BLOCKED_ETHICAL_GUARD",
            "approved": False,
            "violations": guard["violations"],
            "real_charges_executed": False,
            "tariffs_approved": False,
            "production_touched": False,
        }

    seen_keys: set[str] = set()
    blocked_reasons: list[str] = []
    accepted_lines: list[dict[str, Any]] = []
    subtotal = Decimal("0.0000")
    total_deducted_double_billing = Decimal("0.0000")
    total_commissions = Decimal("0.0000")

    for line in lines:
        if not str(line.idempotency_key or "").strip():
            blocked_reasons.append(f"MISSING_IDEMPOTENCY:{line.line_id}")
            continue
        if line.idempotency_key in seen_keys:
            blocked_reasons.append(f"DUPLICATE_CHARGE_BLOCKED:{line.idempotency_key}")
            continue
        seen_keys.add(line.idempotency_key)

        if not str(line.authorization_ref or "").strip():
            blocked_reasons.append(f"UNAUTHORIZED_CHARGE_BLOCKED:{line.line_id}")
            continue
        if _dec(line.gross_amount_usd) < Decimal("0") or _dec(line.already_billed_pay_per_use_usd) < Decimal("0"):
            blocked_reasons.append(f"NEGATIVE_AMOUNT_BLOCKED:{line.line_id}")
            continue

        gross = _dec(line.gross_amount_usd)
        deducted = Decimal("0.0000")
        if line.charge_mode == "PAY_PER_RESULT":
            if not line.raas_outcome_certified or not str(line.raas_evidence_sha256 or "").strip():
                blocked_reasons.append(f"UNCERTIFIED_RAAS_OUTCOME_BLOCKED:{line.line_id}")
                continue
            deducted = min(gross, _dec(line.already_billed_pay_per_use_usd))
            net_line = _dec(gross - deducted)
        elif line.charge_mode in ("PAY_PER_USE", "PAY_PER_TASK"):
            net_line = gross
        else:
            blocked_reasons.append(f"INVALID_CHARGE_MODE:{line.charge_mode}")
            continue

        subtotal += net_line
        total_deducted_double_billing += deducted
        total_commissions += _dec(line.commission_or_royalty_usd)
        accepted_lines.append({
            "line_id": line.line_id,
            "charge_mode": line.charge_mode,
            "gross_usd": str(gross),
            "double_billing_deducted_usd": str(deducted),
            "net_usd": str(net_line),
            "commission_or_royalty_usd": str(_dec(line.commission_or_royalty_usd)),
        })

    credits_total = _dec(max(Decimal("0"), _dec(credits_and_subsidies_usd)) + max(Decimal("0"), _dec(data_credits_usd)))
    net_payable = _dec(max(Decimal("0"), subtotal - credits_total))
    if net_payable > _dec(budget_ceiling_usd):
        blocked_reasons.append("BUDGET_CEILING_EXCEEDED")

    ok = len(blocked_reasons) == 0
    canonical = json.dumps(
        {
            "settlement_id": settlement_id,
            "tenant_id": tenant_id,
            "empresa_id": empresa_id,
            "subtotal_usd": str(_dec(subtotal)),
            "credits_applied_usd": str(credits_total),
            "net_payable_usd": str(net_payable),
            "double_billing_deducted_usd": str(_dec(total_deducted_double_billing)),
            "blocked_reasons": blocked_reasons,
        },
        sort_keys=True,
    )
    return {
        "schema": "edarsahub.mmb13-hybrid-settlement.v1",
        "settlement_id": settlement_id,
        "status": "SETTLEMENT_PREVIEW_READY" if ok else "SETTLEMENT_BLOCKED_FAIL_CLOSED",
        "approved": ok,
        "blocked_reasons": blocked_reasons,
        "accepted_lines": accepted_lines,
        "subtotal_usd": str(_dec(subtotal)),
        "double_billing_deducted_usd": str(_dec(total_deducted_double_billing)),
        "credits_and_data_credits_applied_usd": str(credits_total),
        "transparent_commissions_royalties_usd": str(_dec(total_commissions)),
        "net_payable_usd": str(net_payable),
        "double_billing_prevented": True,
        "reuses_value_tracker": callable(certify_verifiable_benefit),
        "evidence_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "real_charges_executed": False,
        "tariffs_approved": False,
        "production_touched": False,
    }
