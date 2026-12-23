"""Regression tests for explicit prepared package submission."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for candidate in (ROOT, ROOT / "backend"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from modules.worker_ingress import service
from tools.mirror_sync import worker_lifecycle_recovery as lifecycle


@pytest.fixture
def scenario(monkeypatch):
    package = {
        "status": "PREPARED", "expired": False, "live_sha_intact": True,
        "domain": "WORKER_CONTROL_PLANE", "package_sha256": "a" * 64,
        "target_paths": ["backend/tests/test_example.py"],
        "authorized_operations": ["write_file"], "base_head_sha": "b" * 40,
        "objective": "Canonical prepared objective", "request_key": "test-aap07c",
        "change_spec": [{"operation": "write_file"}], "verification_tests": [],
    }
    auth = {"authorized": True}
    monkeypatch.setattr(service, "_assert_mutation_rbac", lambda user: None)
    monkeypatch.setattr(lifecycle, "get_prepared_change_package", lambda *a, **kw: package)
    monkeypatch.setattr(lifecycle, "revalidate_gate_authorization_for_mutation", lambda *a, **kw: auth)
    payload = {
        "capability": "PREPARED_CHANGE_LIFECYCLE", "mode": "MUTATION",
        "bounded_context": "WORKER_CONTROL_PLANE", "objective": "Submit by ID",
        "constraints": {"action": "SUBMIT", "prepared_id": "PREP-TEST",
                        "package_sha256": "a" * 64, "authorization_ref": "GO-TEST"},
    }
    return payload, package, auth


def test_expands_registered_spec(scenario):
    payload, package, _ = scenario
    expanded = service._expand_prepared_submission(payload, current_user={})
    assert expanded["capability"] == "DEVELOPMENT_MUTATION_BOUNDED"
    assert expanded["request_key"] == package["request_key"]
    assert expanded["constraints"]["change_spec"] == package["change_spec"]


@pytest.mark.parametrize("field,value", [
    ("expired", True), ("status", "RELEASED"), ("live_sha_intact", False),
    ("domain", "OTHER_DOMAIN"), ("package_sha256", "c" * 64),
])
def test_rejects_invalid_package(scenario, field, value):
    payload, package, _ = scenario
    package[field] = value
    with pytest.raises(service.WorkerIngressError):
        service._expand_prepared_submission(payload, current_user={})


def test_rejects_missing_authorization(scenario):
    payload, _, auth = scenario
    auth["authorized"] = False
    with pytest.raises(service.WorkerIngressError):
        service._expand_prepared_submission(payload, current_user={})


def test_rejects_injected_spec(scenario):
    payload, _, _ = scenario
    payload["constraints"]["change_spec"] = []
    with pytest.raises(service.WorkerIngressError):
        service._expand_prepared_submission(payload, current_user={})


def test_rejects_readonly_submit(scenario):
    payload, _, _ = scenario
    payload["mode"] = "READ_ONLY"
    with pytest.raises(service.WorkerIngressError):
        service._expand_prepared_submission(payload, current_user={})
