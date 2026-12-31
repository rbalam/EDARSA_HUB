"""MB24-A contract test: Form accessibility & zero-value preservation in ui/form.jsx."""
from pathlib import Path

FORM_PATH = Path(__file__).resolve().parents[2] / 'frontend' / 'src' / 'components' / 'ui' / 'form.jsx'

def test_mb24a_form_accessibility_and_zero_preservation_contract() -> None:
    src = FORM_PATH.read_text(encoding='utf-8')
    assert 'if (!fieldContext || !fieldContext.name)' in src
    assert 'body === null || body === undefined || body === "" || body === false' in src
    assert 'role={error ? "alert" : "status"}' in src
    assert 'aria-live="polite"' in src
