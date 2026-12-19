"""MMB18 contract tests — Integral Non-Compensatory Commercial Certification."""
from __future__ import annotations

from modules.comercial_benchmark.integral_commercial_certification import (
    NON_COMPENSATORY_CERTIFICATION_DIMENSIONS,
    evaluate_integral_commercial_certification,
)


def test_mmb18_non_compensatory_gate_fails_if_even_one_dimension_fails_or_lacks_evidence():
    assert len(NON_COMPENSATORY_CERTIFICATION_DIMENSIONS) == 12
    all_pass = {
        dim: {"status": "PASS", "evidence_ref": f"SHA-{dim}"}
        for dim in NON_COMPENSATORY_CERTIFICATION_DIMENSIONS
    }
    ok = evaluate_integral_commercial_certification(all_pass)
    assert ok["certified"] is True
    assert ok["non_compensatory"] is True
    assert ok["passed_count"] == 12

    one_fail = dict(all_pass)
    one_fail["SEGURIDAD_Y_RBAC"] = {"status": "FAIL", "evidence_ref": "SHA-FAIL"}
    bad = evaluate_integral_commercial_certification(one_fail)
    assert bad["certified"] is False
    assert bad["failed_dimensions"] == ["SEGURIDAD_Y_RBAC"]

    no_ev = dict(all_pass)
    no_ev["PRIVACIDAD"] = {"status": "PASS", "evidence_ref": ""}
    bad_ev = evaluate_integral_commercial_certification(no_ev)
    assert bad_ev["certified"] is False
    assert bad_ev["failed_dimensions"] == ["PRIVACIDAD"]
