"""M8.10 — Manufacturer Macro-Intelligence & Governed Data Credits Contract.

Reuses `safe_aggregation.py` (`compute_safe_collective_aggregate`, `assert_no_raw_tenant_identifiers`).
Requires separate explicit opt-in, strict k-anonymity >= 5 + dominance suppression, zero tenant PII,
and keeps tariffs/SQL DDL unapproved (`tariffs_approved=False`, `sql_ddl_authorized=False`).
"""
from __future__ import annotations

from typing import Any, Sequence

from modules.comercial_benchmark.safe_aggregation import (
    assert_no_raw_tenant_identifiers,
    compute_safe_collective_aggregate,
)


def build_manufacturer_macro_report_and_credits(
    *,
    category_code: str,
    separate_manufacturer_opt_in: bool,
    consented_participant_values: Sequence[float],
    credit_units_per_verified_period: float = 1.0,
) -> dict[str, Any]:
    """Emit anonymized macro-category benchmark for manufacturers and non-monetary Data Credits."""
    if separate_manufacturer_opt_in is not True:
        return {
            "allowed": False,
            "reason": "SEPARATE_MANUFACTURER_CONSENT_REQUIRED",
            "macro_envelope": None,
            "data_credits_accrued": 0.0,
            "tariffs_approved": False,
            "sql_ddl_authorized": False,
            "production_touched": False,
        }
    if credit_units_per_verified_period < 0:
        raise ValueError("NEGATIVE_DATA_CREDITS_FORBIDDEN")

    agg = compute_safe_collective_aggregate(
        own_value=None,
        consented_participant_values=consented_participant_values,
    )
    if agg["suppressed"]:
        return {
            "allowed": False,
            "reason": agg["status"],
            "macro_envelope": None,
            "data_credits_accrued": 0.0,
            "tariffs_approved": False,
            "sql_ddl_authorized": False,
            "production_touched": False,
        }

    macro = {
        "category_code": str(category_code).strip().upper(),
        "cobertura_unidades": agg["cobertura_unidades"],
        "promedio_categoria": agg["envelope"]["promedio_grupo"],
        "mediana_categoria": agg["envelope"]["mediana_grupo"],
        "percentil_25_categoria": agg["envelope"]["percentil_25_grupo"],
        "percentil_75_categoria": agg["envelope"]["percentil_75_grupo"],
    }
    assert_no_raw_tenant_identifiers(macro)
    return {
        "allowed": True,
        "status": "MANUFACTURER_MACRO_SAFE_READY",
        "macro_envelope": macro,
        "data_credits_accrued": round(float(credit_units_per_verified_period), 4),
        "raw_tenant_data_disclosed": False,
        "tariffs_approved": False,
        "sql_ddl_authorized": False,
        "production_touched": False,
    }
