"""MMB19 — Commercial Launch Readiness Evaluator (Adaptive BOS).

Owner: COMMERCIAL_STRATEGY.
Reuses MMB05 certified launch criteria (`HO-ARCHITECTURE-COMMERCIALSTRA-09D4D94740C19A35`),
`ethical_monetization`, and `collective_consent`.

Hard human gates (fail-closed):
- Never approves tariffs (`tariffs_approved`), data commercialization, or public launch
  without explicit, verifiable human authorization references.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

LAUNCH_PILLARS = (
    "PROGRESSIVE_CUSTOMER_ONBOARDING",
    "OPEN_FULL_SUSTAINABLE_SUBSIDY",
    "COMMUNITY_STUDENTS_DEVELOPERS",
    "COLLECTIVE_INTELLIGENCE",
    "AUTONOMOUS_SERVICES",
    "RAAS_CERTIFIED_PILOTS",
    "CONDITIONED_INTERNATIONAL_EXPANSION",
    "PROFITABILITY_AND_SUSTAINABILITY",
)


@dataclass(frozen=True)
class LaunchReadinessInput:
    mmb18_integral_certified: bool
    subsidized_burn_within_policy: bool
    verified_pillars: tuple[str, ...]
    tariff_approval_ref: str | None = None
    data_commercialization_approval_ref: str | None = None
    public_launch_approval_ref: str | None = None
    legal_fiscal_signoff_ref: str | None = None


def evaluate_commercial_launch_readiness(inp: LaunchReadinessInput) -> dict[str, Any]:
    """Fail-closed readiness evaluator blocking unapproved tariffs, data sales, or launch."""
    blockers: list[str] = []
    missing_pillars = [p for p in LAUNCH_PILLARS if p not in set(inp.verified_pillars)]
    if missing_pillars:
        blockers.extend(f"MISSING_PILLAR:{p}" for p in missing_pillars)
    if not inp.mmb18_integral_certified:
        blockers.append("MMB18_INTEGRAL_CERTIFICATION_REQUIRED")
    if not inp.subsidized_burn_within_policy:
        blockers.append("SUBSIDIZED_OPEN_FULL_BURN_EXCEEDS_POLICY")
    if not str(inp.legal_fiscal_signoff_ref or "").strip():
        blockers.append("LEGAL_FISCAL_SIGNOFF_REQUIRED")
    if not str(inp.tariff_approval_ref or "").strip():
        blockers.append("EXPLICIT_TARIFF_APPROVAL_REQUIRED")
    if not str(inp.public_launch_approval_ref or "").strip():
        blockers.append("EXPLICIT_PUBLIC_LAUNCH_APPROVAL_REQUIRED")

    return {
        "schema": "edarsahub.mmb19-commercial-launch-readiness.v1",
        "launch_ready": len(blockers) == 0,
        "status": "READY_FOR_AUTHORIZED_LAUNCH" if not blockers else "HOLD_PENDING_CERTIFICATION_AND_HUMAN_APPROVAL",
        "blockers": blockers,
        "tariffs_approved": bool(str(inp.tariff_approval_ref or "").strip()),
        "data_commercialization_approved": bool(str(inp.data_commercialization_approval_ref or "").strip()),
        "public_launch_approved": bool(str(inp.public_launch_approval_ref or "").strip()),
        "production_touched": False,
    }
