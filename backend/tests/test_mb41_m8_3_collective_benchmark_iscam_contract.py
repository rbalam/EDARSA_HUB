"""M8.3 synthetic contract tests: collective benchmark reusing ISCAM & Comercial Benchmark."""
from modules.comercial_benchmark.collective_benchmark_adapter import (
    build_collective_benchmark_envelope,
    compute_canonical_commercial_kpis,
)


def test_m8_3_canonical_kpis_and_collective_envelope() -> None:
    kpis = compute_canonical_commercial_kpis(ventas_total=12500.0, tickets_total=50, pax_total=100)
    assert kpis["ventas"] == 12500.0
    assert kpis["cheque_promedio"] == 250.0
    assert kpis["consumo_por_persona"] == 125.0

    out = build_collective_benchmark_envelope(
        source_name="KPIsCanonicosService.acumulado_cerrado",
        connection_mode="SQL_EDARSAHUB_NO_LIVE",
        consent_verified=True,
        own_metric=250.0,
        consented_group_metrics=[220.0, 235.0, 250.0, 265.0, 280.0],
    )
    assert out["allowed"] is True
    assert out["status"] == "COLLECTIVE_BENCHMARK_READY"
    assert out["envelope"]["mediana_grupo"] == 250.0
    assert out["production_touched"] is False


def test_m8_3_rejects_live_mongo_unconsented_or_non_canonical_source() -> None:
    assert build_collective_benchmark_envelope(
        source_name="mongodb.fake_sales",
        connection_mode="SQL_EDARSAHUB_NO_LIVE",
        consent_verified=True,
        own_metric=250.0,
        consented_group_metrics=[220.0, 235.0, 250.0, 265.0, 280.0],
    )["status"] == "REJECTED_NON_CANONICAL_SOURCE"

    assert build_collective_benchmark_envelope(
        source_name="dbo.Sync_Sales",
        connection_mode="LIVE_POS",
        consent_verified=True,
        own_metric=250.0,
        consented_group_metrics=[220.0, 235.0, 250.0, 265.0, 280.0],
    )["status"] == "REJECTED_LIVE_OR_NON_SQL_FORBIDDEN"

    assert build_collective_benchmark_envelope(
        source_name="dbo.Sync_Sales",
        connection_mode="SQL_EDARSAHUB_NO_LIVE",
        consent_verified=False,
        own_metric=250.0,
        consented_group_metrics=[220.0, 235.0, 250.0, 265.0, 280.0],
    )["status"] == "REJECTED_CONSENT_REQUIRED"
