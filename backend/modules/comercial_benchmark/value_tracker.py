"""M8.8 — Value Tracker & Tamper-Evident Benefit Certification Contract.

Measures verifiable pre/post deltas, emits SHA-256 evidence digests, deducts any already-metered
Pay-per-Use cost to prevent double billing, and fails closed when baseline evidence is absent.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any


def certify_verifiable_benefit(
    *,
    initiative_id: str,
    baseline_value: float | None,
    observed_value: float | None,
    higher_is_better: bool,
    baseline_evidence_ref: str | None,
    observed_evidence_ref: str | None,
    pay_per_use_already_billed_usd: float = 0.0,
) -> dict[str, Any]:
    """Fail-closed benefit certification with SHA-256 digest and no-double-billing deduction."""
    if (
        baseline_value is None
        or observed_value is None
        or not str(baseline_evidence_ref or "").strip()
        or not str(observed_evidence_ref or "").strip()
    ):
        return {
            "certified": False,
            "status": "NOT_CERTIFIED_UNVERIFIED_BASELINE",
            "net_verified_benefit_usd": 0.0,
            "tariffs_approved": False,
            "production_touched": False,
        }
    if pay_per_use_already_billed_usd < 0:
        raise ValueError("NEGATIVE_BILLED_AMOUNT_FORBIDDEN")

    raw_delta = (observed_value - baseline_value) if higher_is_better else (baseline_value - observed_value)
    gross_benefit = round(max(0.0, float(raw_delta)), 4)
    net_benefit = round(max(0.0, gross_benefit - float(pay_per_use_already_billed_usd)), 4)
    canonical = json.dumps(
        {
            "initiative_id": initiative_id,
            "baseline_value": round(float(baseline_value), 4),
            "observed_value": round(float(observed_value), 4),
            "baseline_evidence_ref": baseline_evidence_ref,
            "observed_evidence_ref": observed_evidence_ref,
            "gross_benefit_usd": gross_benefit,
            "pay_per_use_deducted_usd": round(float(pay_per_use_already_billed_usd), 4),
            "net_verified_benefit_usd": net_benefit,
        },
        sort_keys=True,
    )
    return {
        "certified": True,
        "status": "BENEFIT_EVIDENCE_CERTIFIED",
        "initiative_id": initiative_id,
        "gross_benefit_usd": gross_benefit,
        "pay_per_use_deducted_usd": round(float(pay_per_use_already_billed_usd), 4),
        "net_verified_benefit_usd": net_benefit,
        "double_billing_prevented": True,
        "evidence_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "tariffs_approved": False,
        "production_touched": False,
    }
