"""Contract test for HO-FINANZASCXP-COMPRAS-DCEC1BD0CC14FFD2 Enterprise Tab identity."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "frontend/src/config/enterpriseTabRegistry.json"
PAGE = ROOT / "frontend/src/pages/Compras.js"
GUARDIAN = ROOT / "frontend/scripts/validate_enterprise_navigation.js"


def test_compras_operacion_nativa_tab_registered_canonically():
    data = json.loads(REG.read_text(encoding="utf-8"))
    tabs = data["tabs"]
    by_id = {item["id"]: item for item in tabs}
    assert len(by_id) == len(tabs)
    entry = by_id["compras.dashboard.operacion-nativa"]
    assert entry["groupId"] == "operaciones-abasto"
    assert entry["sectionId"] == "compras"
    assert entry["parentScreen"] == "compras.dashboard"
    assert entry["parentRoute"] == "/compras"
    assert entry["status"] == "active"
    assert entry["releasedAt"] == "2026-12-09"
    assert not entry.get("legacy")


def test_compras_page_declares_enterprise_tab_id_and_guardian_passes():
    src = PAGE.read_text(encoding="utf-8")
    assert "import EnterpriseTabLabel from '../components/navigation/EnterpriseTabLabel';" in src
    assert 'data-enterprise-tab-id="compras.dashboard.operacion-nativa"' in src
    assert '<EnterpriseTabLabel tabId="compras.dashboard.operacion-nativa">' in src
    assert '<TabsContent value="operacion-nativa">' in src

    proc = subprocess.run(["node", str(GUARDIAN)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Enterprise Navigation Guardian failed: {proc.stdout}\n{proc.stderr}"
    assert "ENTERPRISE_NAVIGATION_GUARDIAN=PASS" in proc.stdout
