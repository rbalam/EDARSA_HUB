from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
def test_active_page_uses_canonical_panel():
    page = (ROOT / 'frontend/src/pages/CatalogoConsultas.js').read_text()
    assert '<ParametrosPanel' in page
    assert 'nombre: param' in page
    assert "param.includes('fecha')" in page
    assert "parametros[param] || ''" not in page
    assert 'setParametros(prev => ({...prev, [nombre]: valor}))' in page

def test_panel_preserves_zero_and_label():
    panel = (ROOT / 'frontend/src/components/catalogo-consultas/ConsultasComponents.jsx').read_text()
    assert "valores[param.nombre] ?? ''" in panel
    assert 'htmlFor={`consulta-param-${param.nombre}`}' in panel
    assert 'id={`consulta-param-${param.nombre}`}' in panel
