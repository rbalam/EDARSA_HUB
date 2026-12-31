"""Only the SQL connections domain may prepare changes to the canonical runner."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "backend", ROOT / "tools" / "mirror_sync"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from modules.worker_ingress import semantic_capabilities as caps

RUNNER = "backend/tools/edarsahub_sql_runner.py"
DOMAIN = "SQL_CONNECTIONS_8OF10"


def test_runner_path_only():
    assert caps._dev_validate_path(RUNNER, context=DOMAIN) == RUNNER
    for invalid in (RUNNER + ".bak", "backend/tools/another.py", "backend/tools/../tools/edarsahub_sql_runner.py"):
        with pytest.raises(caps.SemanticCapabilityError):
            caps._dev_validate_path(invalid, context=DOMAIN)


@pytest.mark.parametrize("domain", [None, "COMERCIAL_ANALYTICS", "JARVIS", "DBA_INFRA"])
def test_no_cross_domain_access(domain):
    with pytest.raises(caps.SemanticCapabilityError):
        caps._dev_validate_path(RUNNER, context=domain)
