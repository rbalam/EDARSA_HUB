"""MMB18 — Integral Non-Compensatory Commercial Certification Evaluator (Adaptive BOS).

Owner: BOS_CERTIFICATION.
Evaluates all 12 critical dimensions. Critical criteria are strictly NON-COMPENSATORY:
any single unverified or failed critical gate prevents certification (`certified=False`).
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

NON_COMPENSATORY_CERTIFICATION_DIMENSIONS = (
    "SEGURIDAD_Y_RBAC",
    "AISLAMIENTO_EMPRESARIAL",
    "COSTOS_Y_MEDICION",
    "IDEMPOTENCIA",
    "FACTURACION",
    "RESULTADOS_RAAS",
    "NEUTRALIDAD_COMERCIAL",
    "PRIVACIDAD",
    "UX",
    "RENDIMIENTO",
    "CONCURRENCIA",
    "RECUPERACION_Y_ROLLBACK",
)


def evaluate_integral_commercial_certification(
    dimension_results: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Fail-closed non-compensatory certification over all 12 commercial dimensions."""
    passed: list[str] = []
    failed: list[str] = []
    missing: list[str] = []

    for dim in NON_COMPENSATORY_CERTIFICATION_DIMENSIONS:
        entry = dimension_results.get(dim)
        if not isinstance(entry, Mapping):
            missing.append(dim)
            continue
        status = str(entry.get("status") or "").upper()
        evidence_ref = str(entry.get("evidence_ref") or "").strip()
        if status == "PASS" and evidence_ref:
            passed.append(dim)
        else:
            failed.append(dim)

    certified = len(passed) == len(NON_COMPENSATORY_CERTIFICATION_DIMENSIONS) and not failed and not missing
    canonical = json.dumps(
        {
            "passed": passed,
            "failed": failed,
            "missing": missing,
            "certified": certified,
        },
        sort_keys=True,
    )
    return {
        "schema": "edarsahub.mmb18-integral-commercial-certification.v1",
        "non_compensatory": True,
        "certified": certified,
        "status": "INTEGRAL_COMMERCIAL_CERTIFIED" if certified else "NOT_CERTIFIED_CRITICAL_GATE_FAILED",
        "passed_count": len(passed),
        "total_dimensions": len(NON_COMPENSATORY_CERTIFICATION_DIMENSIONS),
        "passed_dimensions": passed,
        "failed_dimensions": failed,
        "missing_dimensions": missing,
        "evidence_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "tariffs_approved": False,
        "production_touched": False,
    }
