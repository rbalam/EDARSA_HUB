"""M8.3 — Collective Benchmark Adapter reusing ISCAM & Comercial Benchmark canonical sources.

Pure orchestration contract (NO-LIVE, SQL Server EDARSAHUB canonical sources only, zero MongoDB):
- Reuses `modules.comercial_benchmark.stats.resumen_benchmark`.
- Binds strictly to canonical SQL sources proven in `inteligencia_comercial/iscam_routes.py`
  (`KPIsCanonicosService.acumulado_cerrado`, `dbo.Sync_Sales`, `dbo.Finanzas_CortesCaja`,
  `dbo.Unidades_Negocio`) and `comercial/services/benchmark_sectorial_service.py`.
- Enforces canonical Commercial KPI definitions (`ventas_total` with IVA, `cheque_promedio`,
  `consumo_por_persona = ventas_total / pax_total`).
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from modules.comercial_benchmark.stats import resumen_benchmark

CANONICAL_ISCAM_SOURCES = frozenset({
    "KPIsCanonicosService.acumulado_cerrado",
    "dbo.Sync_Sales",
    "dbo.Finanzas_CortesCaja",
    "dbo.Unidades_Negocio",
    "comercial.benchmark_sectorial",
})
CANONICAL_COLLECTIVE_K_MIN = 5


def compute_canonical_commercial_kpis(
    *,
    ventas_total: float,
    tickets_total: int,
    pax_total: int,
) -> dict[str, float | None]:
    """Canonical EDARSAHUB Commercial KPI formulas (ventas_total WITH IVA)."""
    if ventas_total < 0 or tickets_total < 0 or pax_total < 0:
        raise ValueError("NEGATIVE_KPI_INPUT_FORBIDDEN")
    cheque_promedio = round(ventas_total / tickets_total, 4) if tickets_total > 0 else None
    consumo_por_persona = round(ventas_total / pax_total, 4) if pax_total > 0 else None
    return {
        "ventas": round(float(ventas_total), 4),
        "cheque_promedio": cheque_promedio,
        "consumo_por_persona": consumo_por_persona,
    }


def build_collective_benchmark_envelope(
    *,
    source_name: str,
    connection_mode: str,
    consent_verified: bool,
    own_metric: float | None,
    consented_group_metrics: Sequence[float],
    metric_name: str = "cheque_promedio",
) -> dict[str, Any]:
    """Build a fail-closed collective benchmark response reusing ISCAM & Comercial Benchmark."""
    if source_name not in CANONICAL_ISCAM_SOURCES:
        return {"status": "REJECTED_NON_CANONICAL_SOURCE", "allowed": False, "envelope": None, "production_touched": False}
    if str(connection_mode or "").strip().upper() != "SQL_EDARSAHUB_NO_LIVE":
        return {"status": "REJECTED_LIVE_OR_NON_SQL_FORBIDDEN", "allowed": False, "envelope": None, "production_touched": False}
    if consent_verified is not True:
        return {"status": "REJECTED_CONSENT_REQUIRED", "allowed": False, "envelope": None, "production_touched": False}

    values = [float(v) for v in consented_group_metrics if v is not None]
    if len(values) < CANONICAL_COLLECTIVE_K_MIN:
        return {
            "status": "SUPPRESSED_K_ANONYMITY",
            "allowed": False,
            "cobertura_unidades": len(values),
            "envelope": None,
            "production_touched": False,
        }

    stats = resumen_benchmark(own_metric, values)
    return {
        "status": "COLLECTIVE_BENCHMARK_READY",
        "allowed": True,
        "metric": metric_name,
        "source": source_name,
        "connection_mode": "SQL_EDARSAHUB_NO_LIVE",
        "envelope": {
            "valor_propio": stats["valor_propio"],
            "promedio_grupo": stats["promedio_grupo"],
            "mediana_grupo": stats["mediana_grupo"],
            "percentil_25_grupo": stats["percentil_25_grupo"],
            "percentil_75_grupo": stats["percentil_75_grupo"],
            "cobertura_unidades": stats["cobertura_unidades"],
            "diferencia_porcentual": stats["diferencia_porcentual"],
            "percentil_propio": stats["percentil_propio"],
            "cuartil_propio": stats["cuartil_propio"],
        },
        "production_touched": False,
    }
