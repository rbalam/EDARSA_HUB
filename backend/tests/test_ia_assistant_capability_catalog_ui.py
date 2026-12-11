"""Static integration contract for the shared, visibility-only IA catalog UI."""
from pathlib import Path

from modules.agent_harness.transversal_capability_registry import list_domain_capabilities


ROOT = Path(__file__).resolve().parents[2]
COMPONENT = ROOT / "frontend/src/components/ia/IACapabilityCatalog.jsx"


def test_canonical_registry_has_readable_labels_for_every_registered_capability():
    capabilities = list_domain_capabilities()
    assert capabilities
    for spec in capabilities:
        assert spec.display_name_es.strip()
        assert spec.display_name_es != spec.code


def test_both_existing_assistant_surfaces_reuse_the_same_catalog():
    page = (ROOT / "frontend/src/pages/IAAsistente.jsx").read_text(encoding="utf-8")
    contextual = (ROOT / "frontend/src/components/ia/IAContextual.jsx").read_text(encoding="utf-8")
    assert "from '../components/ia/IACapabilityCatalog'" in page
    assert "from './IACapabilityCatalog'" in contextual
    assert "<IACapabilityCatalog />" in page
    assert "<IACapabilityCatalog dark />" in contextual


def test_catalog_uses_only_canonical_client_and_does_not_expose_execution():
    source = COMPONENT.read_text(encoding="utf-8")
    assert "from '../../services/iaAssistantApi'" in source
    assert "await listarCapacidades()" in source
    assert "response.visibility_only !== true" in source
    assert "response.execution_ready !== false" in source
    assert "item.execution_ready !== false" in source
    assert "REGISTERED_NOT_ACTIVATED" in source
    assert "if (active)" in source and "active = false" in source
    assert "No habilitada" in source
    for forbidden in ("axios", "fetch(", "localStorage", "sessionStorage", "enviarMensaje", "dangerouslySetInnerHTML", "EDARSA_AI_API_KEY"):
        assert forbidden not in source
    assert (COMPONENT.parent / "IACapabilityCatalog.test.jsx").is_file()
