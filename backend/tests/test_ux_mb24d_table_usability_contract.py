"""MB24-D contract test: Accessible keyboard scrollable region in ui/table.jsx."""
from pathlib import Path

TABLE_PATH = Path(__file__).resolve().parents[2] / 'frontend' / 'src' / 'components' / 'ui' / 'table.jsx'

def test_mb24d_table_accessible_scroll_region_contract() -> None:
    src = TABLE_PATH.read_text(encoding='utf-8')
    assert 'role="region"' in src
    assert 'tabIndex={0}' in src
    assert 'aria-label={ariaLabel || "Tabla de datos"}' in src
