import pytest
from modules.worker_ingress import semantic_capabilities as caps


def test_scheduler_ownership_exact():
    commercial = {
        "backend/core/scheduler/jobs/sync_comercial_v2_job.py",
        "backend/core/scheduler/jobs/sync_comercial_abiertas_v2_job.py",
        "backend/scripts/sync_comercial_v2_header_worker.py",
    }
    allowed = {"backend/core/scheduler/job_logger.py", "backend/core/scheduler/routes.py"} | commercial
    for path in commercial:
        for domain in ("COMERCIAL_ANALYTICS", "CONEXIONES_COMUNICACIONES", "WORKER_CONTROL_PLANE", ""):
            with pytest.raises(caps.SemanticCapabilityError):
                caps._dev_validate_path(path, context=domain)
    for path in ("backend/core/scheduler/jobs/sync_comercial_v2_job_copy.py",
                 "backend/scripts/sync_comercial_v2_header_worker_copy.py",
                 "backend/core/scheduler/jobs/../routes.py"):
        with pytest.raises(caps.SemanticCapabilityError):
            caps._dev_validate_path(path, context="SCHEDULER")
    assert caps._dev_context_owned_paths("SCHEDULER") == allowed
    for path in allowed:
        assert caps._dev_validate_path(path, context="SCHEDULER") == path
        with pytest.raises(caps.SemanticCapabilityError):
            caps._dev_validate_path(path, context="UNKNOWN_DOMAIN")
    for path in ("backend/core/scheduler/config.py", "backend/core/scheduler/scheduler_manager.py"):
        with pytest.raises(caps.SemanticCapabilityError):
            caps._dev_validate_path(path, context="SCHEDULER")
