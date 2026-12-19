"""MMB17 contract tests — Transversal Economic Integration."""
from __future__ import annotations

from pathlib import Path

from modules.comercial_benchmark.transversal_economic_integration import (
    CANONICAL_ECONOMIC_CAPABILITY_BINDINGS,
    audit_transversal_economic_integration,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_mmb17_binds_all_11_canonical_economic_pillars_without_parallel_engines():
    assert len(CANONICAL_ECONOMIC_CAPABILITY_BINDINGS) == 11
    res = audit_transversal_economic_integration(repo_root=REPO_ROOT)
    assert res["no_parallel_economic_engine"] is True
    assert res["tariffs_approved"] is False
    assert res["production_touched"] is False
    # All existing repo capabilities (9 of 11 already integrated; MMB12/MMB13 present when integrated)
    present_caps = {b["capability"] for b in res["bindings"] if b["present"]}
    for required_existing in (
        "FINOPS_TRACKER",
        "INFERENCE_AUTHORITY",
        "JARVIS_GOVERNED",
        "VALUE_TRACKER",
        "SMART_SOURCING",
        "DATA_CREDITS",
        "MARKETPLACE",
        "RENTABILIDAD",
        "INTELIGENCIA_COMERCIAL",
    ):
        assert required_existing in present_caps
