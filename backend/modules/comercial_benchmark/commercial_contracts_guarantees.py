"""MMB16 — Commercial Contracts & Guarantees Specification (Adaptive BOS).

Owner: COMMERCIAL_STRATEGY (coordinated with BILLING & SEC_RBAC).
Reuses `collective_consent`, `commercial_neutrality`, `ethical_monetization`, and `value_tracker`.
Mandatory legal & fiscal specialized validation before any commercial launch.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from modules.comercial_benchmark.commercial_neutrality import (
    CommercialProposalCheck,
    evaluate_commercial_neutrality_guard,
)
from modules.comercial_benchmark.ethical_monetization import (
    MonetizationModelCheck,
    evaluate_ethical_monetization_guard,
)

MANDATORY_CONTRACT_CLAUSES = (
    "UNIVERSAL_SERVICE_AND_OUTCOME_SCOPE",
    "SLA_MEASURABLE_COMMITMENTS",
    "ECONOMIC_BASELINE_AND_ATTRIBUTION",
    "ACCEPTANCE_DISPUTE_AND_COMPENSATION",
    "CUSTOMER_DATA_OWNERSHIP_AND_RIGHTS",
    "COMMERCIAL_NEUTRALITY_AND_ZERO_BIAS",
    "WARRANTIES_AND_LIABILITY_CAP",
    "CANCELLATION_AND_REVERSAL_RULES",
)


@dataclass(frozen=True)
class CommercialContractDraft:
    contract_id: str
    clauses_present: tuple[str, ...]
    customer_retains_data_ownership: bool = True
    sells_raw_client_data: bool = False
    commissions_influence_ranking: bool = False
    deducts_pay_per_use_from_raas: bool = True
    legal_counsel_signoff_ref: str | None = None
    fiscal_counsel_signoff_ref: str | None = None
    explicit_tariff_approval_ref: str | None = None


def evaluate_commercial_contract_draft(draft: CommercialContractDraft) -> dict[str, Any]:
    """Fail-closed validation of universal commercial contract draft & legal/fiscal gates."""
    missing_clauses = [c for c in MANDATORY_CONTRACT_CLAUSES if c not in set(draft.clauses_present)]
    neutrality = evaluate_commercial_neutrality_guard(
        CommercialProposalCheck(
            proposal_text=draft.contract_id,
            exposes_identifiable_competitor=draft.sells_raw_client_data,
            includes_future_price_coordination=False,
            has_undisclosed_commission=draft.commissions_influence_ranking,
            requires_supplier_quote=False,
            benefit_metric_defined=True,
        )
    )
    monetization = evaluate_ethical_monetization_guard(
        MonetizationModelCheck(
            model_mode="HYBRID_SAAS_RAAS",
            sells_raw_client_data=draft.sells_raw_client_data,
            commissions_influence_ranking=draft.commissions_influence_ranking,
            deducts_pay_per_use_from_raas=draft.deducts_pay_per_use_from_raas,
            scoped_idempotency_key=draft.contract_id,
            explicit_tariff_approval_ref=draft.explicit_tariff_approval_ref,
        )
    )
    violations: list[str] = []
    if missing_clauses:
        violations.extend(f"MISSING_CLAUSE:{c}" for c in missing_clauses)
    if not draft.customer_retains_data_ownership:
        violations.append("CUSTOMER_DATA_OWNERSHIP_REQUIRED")
    if not neutrality["allowed"]:
        violations.extend(neutrality["violations"])
    if not monetization["allowed"]:
        violations.extend(monetization["violations"])

    legal_ready = bool(str(draft.legal_counsel_signoff_ref or "").strip())
    fiscal_ready = bool(str(draft.fiscal_counsel_signoff_ref or "").strip())

    return {
        "schema": "edarsahub.mmb16-commercial-contract.v1",
        "contract_id": draft.contract_id,
        "draft_structurally_valid": len(violations) == 0,
        "ready_for_commercial_launch": len(violations) == 0 and legal_ready and fiscal_ready,
        "violations": violations,
        "legal_and_fiscal_review_required": not (legal_ready and fiscal_ready),
        "legal_signoff_present": legal_ready,
        "fiscal_signoff_present": fiscal_ready,
        "tariffs_approved": False,
        "production_touched": False,
    }
