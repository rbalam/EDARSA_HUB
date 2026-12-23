from pathlib import Path


def test_sidebar_accessibility_contract():
    source = (Path(__file__).resolve().parents[2] / 'frontend/src/components/navigation/EnterpriseSidebarMenu.jsx').read_text()
    for marker in ['aria-label={item.label}', 'aria-current={active', 'aria-pressed={isFavorite}', 'aria-expanded={isExpanded}', 'aria-label="Buscar módulo o tablero"', 'role="status"', '[id]: prev[id] === false']:
        assert marker in source
    assert 'SQL_CANONICAL_RBAC' in source
