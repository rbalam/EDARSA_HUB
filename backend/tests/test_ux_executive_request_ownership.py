from pathlib import Path
import re


def test_stale_requests_do_not_clear_current_loading():
    source = (Path(__file__).resolve().parents[2] / 'frontend/src/pages/TableroEjecutivo.js').read_text()
    blocks = re.findall(r'if \(currentRequestId !== latestRequestIdRef\.current\) \{\s*logger\.log\([^\n]+\);\s*return;\s*\}', source)
    assert len(blocks) >= 2
    assert 'if (currentRequestId !== latestRequestId)' not in source


def test_retry_is_guarded_by_current_request():
    source = (Path(__file__).resolve().parents[2] / 'frontend/src/pages/TableroEjecutivo.js').read_text()
    assert re.search(r'setTimeout\(\(\) => \{\s*if \(currentRequestId === latestRequestIdRef\.current\) \{\s*cargarDatos\(retry \+ 1, forceRefresh\);', source)
