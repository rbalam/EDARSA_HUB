"""MB24-B contract test: Accessible visual states in ui/skeleton.jsx and ui/alert.jsx."""
from pathlib import Path

UI_DIR = Path(__file__).resolve().parents[2] / 'frontend' / 'src' / 'components' / 'ui'

def test_mb24b_skeleton_and_alert_visual_states_contract() -> None:
    skel = (UI_DIR / 'skeleton.jsx').read_text(encoding='utf-8')
    alert = (UI_DIR / 'alert.jsx').read_text(encoding='utf-8')
    assert 'role="status"' in skel and 'aria-busy="true"' in skel
    for variant in ('warning:', 'info:', 'success:', 'aria-live="polite"'):
        assert variant in alert
