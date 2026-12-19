"""M8.5 synthetic contract tests: predictive & prescriptive advisory (zero real client data)."""
from modules.comercial_benchmark.predictive_prescriptive import generate_predictive_prescriptive_signal


def test_m8_5_predictive_prescriptive_advisory_and_fail_closed() -> None:
    ok = generate_predictive_prescriptive_signal(
        historical_series=[240.0, 232.0, 224.0],
        consented_group_values=[220.0, 240.0, 250.0, 260.0, 280.0],
        consent_verified=True,
        neutrality_approved=True,
    )
    assert ok["allowed"] is True
    assert ok["advisory_only"] is True
    assert ok["autonomous_execution"] is False
    assert ok["commission_influenced"] is False
    assert ok["projected_next_value"] == 216.0
    assert ok["prescriptive_option"] == "REVISAR_PALANCA_MIX_Y_TICKET"
    assert ok["production_touched"] is False

    denied = generate_predictive_prescriptive_signal(
        historical_series=[240.0, 232.0, 224.0],
        consented_group_values=[220.0, 240.0, 250.0],
        consent_verified=True,
        neutrality_approved=True,
    )
    assert denied["allowed"] is False
    assert denied["reason"] == "SUPPRESSED_K_ANONYMITY"
