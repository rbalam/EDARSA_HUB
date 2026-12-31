"""M8.2A synthetic contract tests: voluntary granular consent (zero real client data)."""
from datetime import datetime, timezone
from modules.comercial_benchmark.collective_consent import (
    CollectiveConsentCategory,
    GranularConsentRecord,
    evaluate_collective_consent,
    revoke_collective_consent,
)


def _synthetic_record(**overrides) -> GranularConsentRecord:
    base = dict(
        consent_id="CONS-SYNTH-001",
        usuario_id=9001,
        unidad_negocio_pk=101,
        policy_version="M8-PRIVACY-V1",
        granted_categories=frozenset({CollectiveConsentCategory.BENCHMARK_VENTAS_AGREGADO}),
        granted_at_utc="2026-12-18T00:00:00Z",
        expires_at_utc="2027-06-18T00:00:00Z",
        revoked=False,
        allow_raw_data_sale=False,
    )
    base.update(overrides)
    return GranularConsentRecord(**base)


def test_m8_2a_granular_opt_in_and_category_isolation() -> None:
    now = datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc)
    rec = _synthetic_record()
    ok = evaluate_collective_consent(
        rec,
        required_category=CollectiveConsentCategory.BENCHMARK_VENTAS_AGREGADO,
        expected_unidad_negocio_pk=101,
        expected_policy_version="M8-PRIVACY-V1",
        now_utc=now,
    )
    assert ok["allowed"] is True
    assert ok["raw_data_sale_forbidden"] is True
    assert ok["production_touched"] is False

    denied_cat = evaluate_collective_consent(
        rec,
        required_category=CollectiveConsentCategory.INTELIGENCIA_PROACTIVA_JARVIS,
        expected_unidad_negocio_pk=101,
        expected_policy_version="M8-PRIVACY-V1",
        now_utc=now,
    )
    assert denied_cat["allowed"] is False
    assert denied_cat["reason"] == "CONSENT_CATEGORY_NOT_GRANTED"


def test_m8_2a_fail_closed_on_revoked_expired_mismatch_or_sale() -> None:
    now = datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc)
    assert evaluate_collective_consent(
        None,
        required_category=CollectiveConsentCategory.BENCHMARK_VENTAS_AGREGADO,
        expected_unidad_negocio_pk=101,
        expected_policy_version="M8-PRIVACY-V1",
        now_utc=now,
    )["reason"] == "CONSENT_ABSENT"

    revoked = revoke_collective_consent(_synthetic_record())
    assert evaluate_collective_consent(
        revoked,
        required_category=CollectiveConsentCategory.BENCHMARK_VENTAS_AGREGADO,
        expected_unidad_negocio_pk=101,
        expected_policy_version="M8-PRIVACY-V1",
        now_utc=now,
    )["reason"] == "CONSENT_REVOKED"

    expired = _synthetic_record(expires_at_utc="2026-12-01T00:00:00Z")
    assert evaluate_collective_consent(
        expired,
        required_category=CollectiveConsentCategory.BENCHMARK_VENTAS_AGREGADO,
        expected_unidad_negocio_pk=101,
        expected_policy_version="M8-PRIVACY-V1",
        now_utc=now,
    )["reason"] == "CONSENT_EXPIRED"

    sale = _synthetic_record(allow_raw_data_sale=True)
    assert evaluate_collective_consent(
        sale,
        required_category=CollectiveConsentCategory.BENCHMARK_VENTAS_AGREGADO,
        expected_unidad_negocio_pk=101,
        expected_policy_version="M8-PRIVACY-V1",
        now_utc=now,
    )["reason"] == "RAW_DATA_COMMERCIALIZATION_FORBIDDEN"
