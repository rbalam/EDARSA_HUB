"""MB24-C contract test: Strict numeric zero preservation in comercialStatusUtils.js."""
from pathlib import Path

UTILS_PATH = Path(__file__).resolve().parents[2] / 'frontend' / 'src' / 'utils' / 'comercialStatusUtils.js'

def test_mb24c_zero_preservation_in_comercial_status_utils() -> None:
    src = UTILS_PATH.read_text(encoding='utf-8')
    assert 'response.data ?? response.kpis ?? response.items ?? response' in src
    assert 'response.data ?? response' in src
    assert 'response.data !== null && response.data !== undefined' in src
    assert '!!response.data' not in src
