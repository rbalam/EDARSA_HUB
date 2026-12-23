"""R6 grants exact repository paths, never SQL execution."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "backend", ROOT / "tools" / "mirror_sync"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from modules.worker_ingress import semantic_capabilities as caps


@pytest.mark.parametrize("path", ["backend/database/migrations/20261219_002_comercial_runtime_intradia.sql","backend/database/migrations/20261219_002_comercial_runtime_intradia_rollback.sql"])
def test_exact_commercial_migration_paths(path):
    assert caps._dev_validate_path(path, context="COMERCIAL_ANALYTICS") == path
    for domain in ("JARVIS", "COMERCIAL_POS", None):
        with pytest.raises(caps.SemanticCapabilityError):
            caps._dev_validate_path(path, context=domain)
    for invalid in (path + ".bak", path.replace("002_", "003_"), path.replace("migrations/", "migrations/../")):
        with pytest.raises(caps.SemanticCapabilityError):
            caps._dev_validate_path(invalid, context="COMERCIAL_ANALYTICS")
