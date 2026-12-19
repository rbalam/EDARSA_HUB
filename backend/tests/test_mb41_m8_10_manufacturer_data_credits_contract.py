"""M8.10 synthetic contract tests: Manufacturer Macro-Intelligence & Data Credits."""
from modules.comercial_benchmark.manufacturer_data_credits import (
    build_manufacturer_macro_report_and_credits,
)


def test_m8_10_requires_separate_consent_and_k_anonymity_and_accrues_credits() -> None:
    denied = build_manufacturer_macro_report_and_credits(
        category_code="BEBIDAS_SYNTH",
        separate_manufacturer_opt_in=False,
        consented_participant_values=[100.0, 110.0, 120.0, 130.0, 140.0],
    )
    assert denied["allowed"] is False
    assert denied["reason"] == "SEPARATE_MANUFACTURER_CONSENT_REQUIRED"

    small = build_manufacturer_macro_report_and_credits(
        category_code="BEBIDAS_SYNTH",
        separate_manufacturer_opt_in=True,
        consented_participant_values=[100.0, 110.0, 120.0],
    )
    assert small["allowed"] is False
    assert small["reason"] == "SUPPRESSED_K_ANONYMITY"

    ok = build_manufacturer_macro_report_and_credits(
        category_code="BEBIDAS_SYNTH",
        separate_manufacturer_opt_in=True,
        consented_participant_values=[100.0, 110.0, 120.0, 130.0, 140.0],
        credit_units_per_verified_period=2.5,
    )
    assert ok["allowed"] is True
    assert ok["raw_tenant_data_disclosed"] is False
    assert ok["data_credits_accrued"] == 2.5
    assert ok["tariffs_approved"] is False
    assert ok["sql_ddl_authorized"] is False
    assert ok["production_touched"] is False
