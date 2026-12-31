"""Contract test for HO-CATALOGOAMPLIA-FINANZASCXP-37BDB0BEA23B30A1 Enterprise Tab identity."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "frontend/src/config/enterpriseTabRegistry.json"
COMP = ROOT / "frontend/src/components/finanzas/FinanzasTesoreriaCxP.jsx"
GUARDIAN = ROOT / "frontend/scripts/validate_enterprise_navigation.js"


def test_cxp_tesoreria_subtabs_registered_canonically():
    data = json.loads(REG.read_text(encoding="utf-8"))
    tabs = data["tabs"]
    by_id = {item["id"]: item for item in tabs}
    assert len(by_id) == len(tabs)
    entry = by_id["finanzas.tesoreria-cxp.subtabs"]
    assert entry["groupId"] == "finanzas-rentabilidad"
    assert entry["sectionId"] == "tesoreria-bancos"
    assert entry["parentScreen"] == "finanzas.dashboard"
    assert entry["parentRoute"] == "/finanzas"
    assert entry["status"] == "active"
    assert entry["releasedAt"] == "2026-12-08"
    assert not entry.get("legacy")


def test_cxp_component_declares_enterprise_tab_id_and_clears_guardian_error():
    src = COMP.read_text(encoding="utf-8")
    assert 'data-enterprise-tab-id="finanzas.tesoreria-cxp.subtabs"' in src
    assert "canEdit = false" in src
    assert "canAdmin = false" in src
    for subtab in ("disponibilidad", "programacion", "confirmacion", "conciliacion", "excepciones", "ciclo_integral"):
        assert f"id: '{subtab}'" in src

    proc = subprocess.run(["node", str(GUARDIAN)], capture_output=True, text=True, check=False)
    combined = f"{proc.stdout}\n{proc.stderr}"
    assert "FinanzasTesoreriaCxP.jsx" not in combined, f"CxP tab still failing Guardian: {combined}"
