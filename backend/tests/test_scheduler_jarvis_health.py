from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
import json
import pytest
from core.scheduler import job_logger as log
from core.scheduler import config


def test_preview_scope(monkeypatch):
    monkeypatch.setenv("APP_URL", "https://example.org")
    assert "_scheduler_preview" not in json.loads(log._event_payload({"_scheduler_preview":"fake"}))
    with pytest.raises(PermissionError):
        log.preview_events(None, None)
    monkeypatch.setenv("APP_URL", "https://unit.preview.emergentagent.com")
    assert json.loads(log._event_payload({}))["_scheduler_preview"] == "unit.preview.emergentagent.com"


def test_scheduler_health(monkeypatch):
    monkeypatch.setenv("APP_URL", "https://unit.preview.emergentagent.com")
    now = datetime.now(timezone.utc)
    cfg = SimpleNamespace(enabled=True, cron_expression=None, interval_seconds=300, timeout_seconds=30, misfire_grace_time=60)
    monkeypatch.setattr(config, "get_scheduler_config", lambda: SimpleNamespace(jobs={"x":cfg,"y":cfg}))
    row = {"job_name":"x","status":"warning","at_utc":(now-timedelta(hours=1)).isoformat()}
    monkeypatch.setattr(log, "preview_events", lambda *a, **kw: [row])
    assert {a["reason"] for a in log.preview_health(now)["alerts"]} == {"warning","overdue","no_verified_history"}
    assert log._event_state(dict(action_name="FINISH", result_state="PARCIAL", ok=False)) == "warning"
    assert log._event_state(dict(action_name="SKIPPED", ok=True)) == "skipped"
    assert log._event_state(dict(action_name="FINISH", ok=False)) == "failed"
