"""M8.2B synthetic contract tests: k-anonymity, dominance suppression & PII guard."""
import pytest
from modules.comercial_benchmark.safe_aggregation import (
    assert_no_raw_tenant_identifiers,
    compute_safe_collective_aggregate,
)


def test_m8_2b_suppresses_below_k_anonymity_and_dominance() -> None:
    small = compute_safe_collective_aggregate(own_value=120.0, consented_participant_values=[100.0, 110.0, 120.0, 130.0])
    assert small["suppressed"] is True
    assert small["status"] == "SUPPRESSED_K_ANONYMITY"
    assert small["envelope"] is None

    dominant = compute_safe_collective_aggregate(own_value=100.0, consented_participant_values=[100.0, 100.0, 100.0, 100.0, 900.0])
    assert dominant["suppressed"] is True
    assert dominant["status"] == "SUPPRESSED_DOMINANCE_RULE"
    assert dominant["envelope"] is None


def test_m8_2b_emits_safe_envelope_without_extremes_or_pii() -> None:
    res = compute_safe_collective_aggregate(
        own_value=250.0,
        consented_participant_values=[210.0, 230.0, 250.0, 270.0, 290.0],
    )
    assert res["suppressed"] is False
    assert res["status"] == "AGGREGATED_SAFE"
    env = res["envelope"]
    assert env["cobertura_unidades"] == 5
    assert env["mediana_grupo"] == 250.0
    assert "minimo_grupo" not in env and "maximo_grupo" not in env
    with pytest.raises(ValueError, match="FORBIDDEN_TENANT_IDENTIFIER_LEAK"):
        assert_no_raw_tenant_identifiers({"rfc": "SYNTH010101AAA"})
