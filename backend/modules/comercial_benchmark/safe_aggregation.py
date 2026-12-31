"""M8.2B — Privacy & Safe Collective Aggregation reusing comercial_benchmark/stats.py.

Enforces k-anonymity (default k >= 5 for collective pools, never < 3), dominance-rule
suppression (no single participant contributes > max_dominance_share), and strict
prohibition of raw tenant/client identifiers in output envelopes.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from modules.comercial_benchmark.stats import resumen_benchmark

COLLECTIVE_K_MIN_DEFAULT = 5
ABSOLUTE_K_MIN_FLOOR = 3
MAX_DOMINANCE_SHARE_DEFAULT = 0.40
FORBIDDEN_OUTPUT_KEYS = frozenset({
    "rfc", "razon_social", "nombre_cliente", "email", "telefono",
    "cliente_id", "empresa_nombre", "sucursal_nombre", "ticket_id",
})


def assert_no_raw_tenant_identifiers(payload: Any) -> None:
    """Fail-closed check guaranteeing no PII/tenant identifier keys leak into collective outputs."""
    if isinstance(payload, Mapping):
        for k, v in payload.items():
            if str(k).strip().lower() in FORBIDDEN_OUTPUT_KEYS:
                raise ValueError(f"FORBIDDEN_TENANT_IDENTIFIER_LEAK:{k}")
            assert_no_raw_tenant_identifiers(v)
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            assert_no_raw_tenant_identifiers(item)


def compute_safe_collective_aggregate(
    *,
    own_value: float | None,
    consented_participant_values: Sequence[float],
    k_min: int = COLLECTIVE_K_MIN_DEFAULT,
    max_dominance_share: float = MAX_DOMINANCE_SHARE_DEFAULT,
) -> dict[str, Any]:
    """Compute an anonymized collective benchmark envelope using canonical resumen_benchmark."""
    effective_k = max(int(k_min), ABSOLUTE_K_MIN_FLOOR)
    values = [float(v) for v in consented_participant_values if v is not None]
    n = len(values)
    if n < effective_k:
        return {
            "status": "SUPPRESSED_K_ANONYMITY",
            "suppressed": True,
            "cobertura_unidades": n,
            "k_min_required": effective_k,
            "envelope": None,
            "production_touched": False,
        }

    total_abs = sum(abs(v) for v in values)
    if total_abs > 0:
        max_share = max(abs(v) / total_abs for v in values)
        if max_share > float(max_dominance_share):
            return {
                "status": "SUPPRESSED_DOMINANCE_RULE",
                "suppressed": True,
                "cobertura_unidades": n,
                "max_dominance_share": round(max_share, 4),
                "dominance_ceiling": float(max_dominance_share),
                "envelope": None,
                "production_touched": False,
            }

    stats = resumen_benchmark(own_value, values)
    # Remove exact min/max outliers in collective cross-tenant mode to further prevent re-identification
    safe_envelope = {
        "valor_propio": stats["valor_propio"],
        "promedio_grupo": stats["promedio_grupo"],
        "mediana_grupo": stats["mediana_grupo"],
        "percentil_25_grupo": stats["percentil_25_grupo"],
        "percentil_75_grupo": stats["percentil_75_grupo"],
        "cobertura_unidades": stats["cobertura_unidades"],
        "diferencia_absoluta": stats["diferencia_absoluta"],
        "diferencia_porcentual": stats["diferencia_porcentual"],
        "percentil_propio": stats["percentil_propio"],
        "cuartil_propio": stats["cuartil_propio"],
    }
    assert_no_raw_tenant_identifiers(safe_envelope)
    return {
        "status": "AGGREGATED_SAFE",
        "suppressed": False,
        "cobertura_unidades": n,
        "k_min_required": effective_k,
        "envelope": safe_envelope,
        "production_touched": False,
    }
