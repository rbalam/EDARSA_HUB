"""Contract test for consolidated MMB06-MMB11 -> MMB12-MMB19 traceability."""
from __future__ import annotations

from pathlib import Path

from modules.comercial_benchmark.integral_commercial_certification import (
    NON_COMPENSATORY_CERTIFICATION_DIMENSIONS,
    evaluate_integral_commercial_certification,
)
from modules.comercial_benchmark.transversal_economic_integration import (
    audit_transversal_economic_integration,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TRACEABILITY_DOC = REPO_ROOT / "docs" / "ARCHITECTURE" / "ADAPTIVE_BOS_MMB06_MMB19_TRACEABILITY_V1.md"


def test_mmb06_mmb19_traceability_doc_covers_all_mappings_commits_and_boundaries():
    text = TRACEABILITY_DOC.read_text(encoding="utf-8")
    for token in (
        "MMB06", "MMB07", "MMB08", "MMB09", "MMB10", "MMB11",
        "MMB12", "MMB13", "MMB14", "MMB15", "MMB16", "MMB17", "MMB18", "MMB19",
        "PREP-BILLING-16B032E7F1F0",
        "PREP-BILLING-153BD0E37B98",
        "PREP-COMMERCIAL_STR-76A6BBBA25A8",
        "PREP-UX-230661EE1FE6",
        "PREP-COMMERCIAL_STR-91B7D5439190",
        "PREP-ARCHITECTURE-0AAAED0A5ACE",
        "PREP-BOS_CERTIFICAT-7A38A8D3679D",
        "PREP-COMMERCIAL_STR-5D95A18691E1",
        "PRODUCTION_TOUCHED=FALSE",
        "TARIFFS_APPROVED=FALSE",
        "REAL_CHARGES_EXECUTED=FALSE",
        "SQL_DDL_EXECUTED=FALSE",
    ):
        assert token in text, f"Missing required traceability token: {token}"


def test_mmb17_all_11_canonical_bindings_are_live_and_mmb18_evaluates_12_dimensions():
    audit = audit_transversal_economic_integration(repo_root=REPO_ROOT)
    assert audit["integrated"] is True
    assert audit["no_parallel_economic_engine"] is True
    assert audit["bindings_count"] == 11
    assert audit["missing"] == []
    assert audit["tariffs_approved"] is False
    assert audit["production_touched"] is False

    all_pass = {
        dim: {"status": "PASS", "evidence_ref": f"V43-CERT-{dim}"}
        for dim in NON_COMPENSATORY_CERTIFICATION_DIMENSIONS
    }
    cert = evaluate_integral_commercial_certification(all_pass)
    assert cert["certified"] is True
    assert cert["passed_count"] == 12
    assert cert["production_touched"] is False
