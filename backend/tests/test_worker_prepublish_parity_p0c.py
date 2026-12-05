"""Regression: semantic preflight must not accept an invalid publisher contract."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
for candidate in (ROOT, ROOT / "backend"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from modules.worker_ingress import service
from tools.mirror_sync import universal_job_bridge


def test_invalid_prepublish_contract_rejected(monkeypatch):
    job = {"job_id": "SEM-REQUEST-P0C-TEST", "actions": []}
    monkeypatch.setattr(service, "build_semantic_job", lambda *a, **k: job)
    monkeypatch.setattr(service, "_requester_from_authenticated_user", lambda *a, **k: {"email": "test@example.invalid"})
    monkeypatch.setattr(universal_job_bridge, "validate_prepublish_contract", lambda *a, **k: ["INVALID_ACTION"])
    result = service.preflight_semantic_objective(
        {"objective": "Validate contract parity", "bounded_context": "WORKER_CONTROL_PLANE", "mode": "READ_ONLY", "capability": "READ_ONLY_CANARY", "constraints": {}},
        current_user={},
    )
    assert result["ok"] is False
    assert result["status"] == "PREFLIGHT_REJECTED"
    assert result["error_code"] == "PREPUBLISH_CONTRACT_INVALID"
