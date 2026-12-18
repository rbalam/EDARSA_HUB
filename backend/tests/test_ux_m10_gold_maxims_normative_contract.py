"""M10: Contrato normativo de Máximas de Oro (EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md)
y cumplimiento de criterios de aceptación de HO-UX-ARCHITECTURE-87844855D29B8DA1.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MAXIMS_DOC = REPO_ROOT / "docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md"


def test_gold_maxims_preserves_existing_rules_and_adds_m12_to_m15_without_duplicates():
    text = MAXIMS_DOC.read_text(encoding="utf-8")

    # 1. Existing Máximas 1-11 + Sync Sales Legacy preserved intact
    for n in range(1, 12):
        assert f"### MÁXIMA {n}:" in text, f"Missing preserved Máxima {n}"
    assert "## MÁXIMA — SYNC_SALES SOFTRESTAURANT LEGACY" in text

    # 2. New certified Máximas 12-15 present with zero duplicate headings
    for n in range(12, 16):
        assert f"### MÁXIMA {n}:" in text, f"Missing normative Máxima {n}"

    headings = re.findall(r"^### MÁXIMA (\d+):", text, flags=re.MULTILINE)
    assert len(headings) == len(set(headings)), f"Duplicate Máxima headings found: {headings}"

    # 3. HO-UX-ARCHITECTURE-87844855D29B8DA1 certified performance & financial criteria
    for token in (
        "HO-UX-ARCHITECTURE-87844855D29B8DA1",
        "SQL Aggregation First",
        "POOL_CONTEXT_WEB",
        "asyncio.to_thread",
        "KPI-First",
        "p95 <= 1,000 ms",
        "p95 <= 2,000 ms",
        "p95 <= 5,000 ms",
        "p95 <= 10,000 ms",
        "$0.00",
        "ventas_total",
    ):
        assert token in text, f"Missing M10 performance/financial normative token: {token}"

    # 4. Certified M3/M9/M11/Knowledge Loop operational maxims
    for token in (
        "520–530",
        "authRecovery.js",
        "AGENT_STORAGE_POLICY_V1",
        "Chromium",
        "WebKit",
        "1440x900",
        "390x844",
        "validate_ux_accessibility.js",
        "reporte_fallos",
    ):
        assert token in text, f"Missing M10 UX/resilience normative token: {token}"
