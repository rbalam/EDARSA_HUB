"""M8.8 synthetic contract tests: Value Tracker & tamper-evident benefit certification."""
from modules.comercial_benchmark.value_tracker import certify_verifiable_benefit


def test_m8_8_certifies_net_benefit_with_deduction_and_fails_closed_without_baseline() -> None:
    cert = certify_verifiable_benefit(
        initiative_id="INIT-SYNTH-01",
        baseline_value=10000.0,
        observed_value=9200.0,
        higher_is_better=False,
        baseline_evidence_ref="EV-BASE-SYNTH-1",
        observed_evidence_ref="EV-OBS-SYNTH-1",
        pay_per_use_already_billed_usd=150.0,
    )
    assert cert["certified"] is True
    assert cert["gross_benefit_usd"] == 800.0
    assert cert["net_verified_benefit_usd"] == 650.0
    assert cert["double_billing_prevented"] is True
    assert len(cert["evidence_sha256"]) == 64
    assert cert["tariffs_approved"] is False

    unverified = certify_verifiable_benefit(
        initiative_id="INIT-SYNTH-02",
        baseline_value=None,
        observed_value=9200.0,
        higher_is_better=False,
        baseline_evidence_ref=None,
        observed_evidence_ref="EV-OBS-SYNTH-2",
    )
    assert unverified["certified"] is False
    assert unverified["status"] == "NOT_CERTIFIED_UNVERIFIED_BASELINE"
