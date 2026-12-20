import pytest
from modules.worker_ingress import semantic_capabilities as caps


def test_scheduler_ownership_exact():
    allowed = {"backend/core/scheduler/job_logger.py", "backend/core/scheduler/routes.py"}
    assert caps._dev_context_owned_paths("SCHEDULER") == allowed
    for path in allowed:
        assert caps._dev_validate_path(path, context="SCHEDULER") == path
        with pytest.raises(caps.SemanticCapabilityError):
            caps._dev_validate_path(path, context="UNKNOWN_DOMAIN")
    for path in ("backend/core/scheduler/config.py", "backend/core/scheduler/scheduler_manager.py"):
        with pytest.raises(caps.SemanticCapabilityError):
            caps._dev_validate_path(path, context="SCHEDULER")
