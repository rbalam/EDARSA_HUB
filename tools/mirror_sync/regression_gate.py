"""Gate de no regresión (M3.2): clasifica evidencias; nunca permite certificación funcional positiva sin validación funcional real."""
from __future__ import annotations

from typing import Any, Iterable

FUNCTIONAL_CHECK_TYPES: set[str] = set()
STATIC_CHECK_TYPES = {"git_diff_check", "py_compile", "static_lint", "frontend_build"}


def build_regression_gate(check_results: Iterable[dict[str, Any]], requested_types: Iterable[str]) -> dict[str, Any]:
    results = [r for r in check_results if isinstance(r, dict)]
    executed = [r.get("type") for r in results]
    passed = [r.get("type") for r in results if r.get("status") == "PASS"]
    failed = [r.get("type") for r in results if r.get("status") != "PASS"]
    not_executed = [t for t in requested_types if t not in executed]
    lint = next((r.get("lint_evidence") for r in results if r.get("type") == "static_lint"), None) or {}
    impact = next((r.get("impact_evidence") for r in results if r.get("type") == "impact_analysis"), None) or {}
    new_lint = int((lint.get("summary") or {}).get("new") or 0)
    required = list(impact.get("functional_validation_required") or [])
    functional_executed = [t for t in passed if t in FUNCTIONAL_CHECK_TYPES]
    if failed or new_lint:
        functional = "REGRESION_NUEVA_SIN_RESOLVER"
    elif not_executed:
        functional = "PRUEBAS_NO_EJECUTADAS"
    elif not functional_executed:
        functional = "FUNCIONALIDAD_NO_VALIDADA"
    else:
        functional = "VALIDACION_FUNCIONAL_EJECUTADA"
    return {
        "schema": "edarsahub.regression-gate.v1",
        "checks_passed": passed,
        "checks_failed": failed,
        "checks_not_executed": not_executed,
        "lint_new_errors": new_lint,
        "lint_preexisting_errors": int((lint.get("summary") or {}).get("preexisting") or 0),
        "impact_analysis_executed": bool(impact),
        "consumer_domains_requiring_validation": required,
        "suggested_regression_tests": list(impact.get("suggested_regression_tests") or [])[:50],
        "functional_checks_executed": functional_executed,
        "functional_certification": functional,
        "positive_functional_certification_allowed": functional == "VALIDACION_FUNCIONAL_EJECUTADA" and not required,
        "basis": "Compilación, lint y pruebas unitarias no constituyen certificación funcional; requiere M3 en QA aislado.",
    }
