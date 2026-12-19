"""MMB19 contract tests — Commercial Launch Readiness."""
from __future__ import annotations

from modules.comercial_benchmark.commercial_launch_readiness import (
    LAUNCH_PILLARS,
    LaunchReadinessInput,
    evaluate_commercial_launch_readiness,
)


def test_mmb19_blocks_launch_without_mmb18_legal_tariff_and_public_launch_approvals():
    assert len(LAUNCH_PILLARS) == 8
    hold = evaluate_commercial_launch_readiness(
        LaunchReadinessInput(
            mmb18_integral_certified=False,
            subsidized_burn_within_policy=True,
            verified_pillars=LAUNCH_PILLARS,
        )
    )
    assert hold["launch_ready"] is False
    assert hold["tariffs_approved"] is False
    assert hold["data_commercialization_approved"] is False
    assert hold["public_launch_approved"] is False
    assert "MMB18_INTEGRAL_CERTIFICATION_REQUIRED" in hold["blockers"]
    assert "EXPLICIT_TARIFF_APPROVAL_REQUIRED" in hold["blockers"]
    assert "EXPLICIT_PUBLIC_LAUNCH_APPROVAL_REQUIRED" in hold["blockers"]
    assert hold["production_touched"] is False
