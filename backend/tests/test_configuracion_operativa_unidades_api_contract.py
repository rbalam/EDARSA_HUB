from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend/src/pages/ConfiguracionOperativaUnidades.jsx"
EDITOR = ROOT / "frontend/src/components/catalogos/ConfiguracionOperativaUnidad.jsx"


def test_existing_operational_configuration_uses_authenticated_client():
    page = PAGE.read_text(encoding="utf-8")
    editor = EDITOR.read_text(encoding="utf-8")
    for source in (page, editor):
        assert "import api from '@/lib/api';" in source
        assert "await fetch(" not in source
        assert "error.response?.status" in source
    assert "api.get('/admin/unidades-negocio/todas/configuracion-operativa')" in page
    assert "api.post(" in page
    assert "api.get(" in editor
    assert "api.put(" in editor
    assert "api.post(" in editor


def test_operational_configuration_does_not_report_success_after_failed_reload():
    page = PAGE.read_text(encoding="utf-8")
    assert "const refreshed = await loadUnidades();" in page
    assert "if (refreshed)" in page
    assert "no se pudo verificar la lista" in page
