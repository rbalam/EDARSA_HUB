"""Validate the fixed suite without triggering any live dispatch."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for base in (ROOT, ROOT / "backend", ROOT / "tools" / "mirror_sync"):
    if str(base) not in sys.path:
        sys.path.insert(0, str(base))

from modules.worker_ingress import semantic_capabilities as caps


def test_jarvis_suite_is_fixed_and_hermetic():
    suite = caps.pytest_certification_suites()["JARVIS"]
    assert suite.isolation == "HERMETIC_READONLY"
    assert suite.requires_sql is False
    assert tuple(suite.paths) == (
        "backend/tests/test_p0_jarvis_worker_autonomous_continuity.py",
        "backend/tests/test_jarvis_conciliacion_comercial.py",
    )
    assert all((ROOT / path).is_file() for path in suite.paths)
