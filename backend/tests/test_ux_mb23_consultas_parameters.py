from pathlib import Path


def test_consultas_parameter_contract():
    root = Path(__file__).resolve().parents[2]
    source = (root / 'frontend/src/components/catalogo-consultas/ConsultasComponents.jsx').read_text()
    assert 'htmlFor={`consulta-param-${param.nombre}`}' in source
    assert 'id={`consulta-param-${param.nombre}`}' in source
    assert "value={valores[param.nombre] ?? ''}" in source
    assert "value={valores[param.nombre] || ''}" not in source
