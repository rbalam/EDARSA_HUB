"""Enterprise classification for RDP configuration preview; not remote activation."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "frontend/src/config/enterpriseTabRegistry.json"
PAGE = ROOT / "frontend/src/pages/Servidores.js"


def test_remote_access_tab_inherits_canonical_servers_location_without_claiming_release():
    tabs = json.loads(REG.read_text(encoding="utf-8"))["tabs"]
    by_id = {item["id"]: item for item in tabs}
    assert len(by_id) == len(tabs)
    parent = by_id["sistema.servidores.api-factory"]
    remote = by_id["sistema.servidores.remote-access"]
    for key in ("groupId", "sectionId", "parentScreen", "parentRoute"):
        assert remote[key] == parent[key]
    assert remote["status"] == "comingSoon"
    assert "releasedAt" not in remote and not remote.get("legacy")
    assert remote["parentRoute"] == "/servidores"


def test_existing_rdp_preview_is_preserved_and_new_tab_has_enterprise_id():
    page = PAGE.read_text(encoding="utf-8")
    assert 'from \'@/components/navigation/EnterpriseTabLabel\'' in page
    assert '<TabsTrigger value="remote-access" data-enterprise-tab-id="sistema.servidores.remote-access">' in page
    assert '<EnterpriseTabLabel tabId="sistema.servidores.remote-access">Acceso remoto</EnterpriseTabLabel>' in page
    assert '<TabsContent value="remote-access"><RdpImportPreview /></TabsContent>' in page
