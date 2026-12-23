"""Gate de no regresión (M3.2): clasifica evidencias; nunca permite certificación funcional positiva sin validación funcional real."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

CODE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx"}
MANDATORY_CODE_CHECKS = ("static_lint", "impact_analysis", "consumer_regression_tests")


def augment_mandatory_checks(checks: Iterable[dict[str, Any]], files: Iterable[str]) -> list[dict[str, Any]]:
    """Añade los checks obligatorios a todo cambio de código; nunca quita ni reemplaza los solicitados."""
    out = [dict(c) for c in checks if isinstance(c, dict)]
    if not any(Path(f).suffix in CODE_SUFFIXES for f in files):
        return out
    present = {c.get("type") for c in out}
    missing = [{"type": t, "auto_added": True} for t in MANDATORY_CODE_CHECKS if t not in present]
    if not missing:
        return out
    idx = next((i for i, c in enumerate(out) if c.get("type") in {"frontend_build", "git_diff_check"}), len(out))
    return out[:idx] + missing + out[idx:]


def fill_consumer_test_paths(check: dict[str, Any], results: Iterable[dict[str, Any]],
                             requested_checks: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
    """Completa consumer_regression_tests con las suites sugeridas por impact_analysis no ejecutadas ya por el job."""
    if check.get("type") != "consumer_regression_tests" or check.get("paths"):
        return check
    results = [r for r in results if isinstance(r, dict)]
    impact = next((r.get("impact_evidence") for r in reversed(results) if r.get("type") == "impact_analysis"), None) or {}
    already = set()
    for c in requested_checks:
        if isinstance(c, dict) and c.get("type") == "pytest":
            already |= {str(p) for p in c.get("paths") or []}
    suggested = [p for p in impact.get("suggested_regression_tests") or [] if p not in already]
    return {**check, "paths": suggested}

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
    consumer = next((r.get("consumer_tests_evidence") for r in results if r.get("type") == "consumer_regression_tests"), None) or {}
    new_lint = int((lint.get("summary") or {}).get("new") or 0)
    required = list(impact.get("functional_validation_required") or [])
    functional_executed = [t for t in passed if t in FUNCTIONAL_CHECK_TYPES]
    if failed or new_lint or consumer.get("new_failures"):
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
        "consumer_tests_executed": list(consumer.get("executed") or []),
        "consumer_tests_new_failures": list(consumer.get("new_failures") or []),
        "consumer_tests_preexisting_failures": list(consumer.get("preexisting_failures") or []),
        "functional_checks_executed": functional_executed,
        "functional_certification": functional,
        "positive_functional_certification_allowed": functional == "VALIDACION_FUNCIONAL_EJECUTADA" and not required,
        "basis": "Compilación, lint y pruebas unitarias no constituyen certificación funcional; requiere M3 en QA aislado.",
    }
