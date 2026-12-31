from __future__ import annotations

from types import SimpleNamespace

import pytest

from tools.mirror_sync import agent_guard_telemetry as telemetry


@pytest.fixture
def preview_environment(monkeypatch):
    for key in ("EDARSA_ENV", "APP_ENV", "ENVIRONMENT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("EDARSA_ENV", "PREVIEW")


def test_preview_storage_metrics_are_measured_without_mutation(
    monkeypatch, tmp_path, preview_environment
):
    monkeypatch.setattr(
        telemetry.os, "statvfs",
        lambda _root: SimpleNamespace(
            f_blocks=1000, f_bavail=250, f_frsize=4096,
            f_files=500, f_favail=400,
        ),
    )
    result = telemetry.read_preview_storage_diagnostics(
        root=tmp_path, branch="Edarsahub_Desarrollo"
    )
    assert result["status"] == "MEASURED"
    assert result["used_percent"] == 75.0
    assert result["total_bytes"] == 4096000
    assert result["available_bytes"] == 1024000
    assert result["inodes_available"] == 400
    assert result["policy"]["block_percent"] == telemetry.STORAGE_BLOCK_PERCENT
    assert result["production_touched"] is False


def test_failed_measurement_is_not_reported_as_zero(
    monkeypatch, tmp_path, preview_environment
):
    def unavailable(_root):
        raise OSError("fixture")
    monkeypatch.setattr(telemetry.os, "statvfs", unavailable)
    result = telemetry.read_preview_storage_diagnostics(
        root=tmp_path, branch="Edarsahub_Desarrollo"
    )
    assert result["status"] == "UNAVAILABLE_MEASUREMENT_FAILED"
    assert result["measurement_valid"] is False
    assert "used_percent" not in result


@pytest.mark.parametrize("env,branch", [
    ("PRODUCTION", "Edarsahub_Desarrollo"),
    ("PREVIEW", "Produccion"),
    ("", "Edarsahub_Desarrollo"),
])
def test_unverified_environment_never_measures(
    monkeypatch, tmp_path, preview_environment, env, branch
):
    monkeypatch.setenv("EDARSA_ENV", env)
    def forbidden(_root):
        pytest.fail("storage measurement must not run")
    monkeypatch.setattr(telemetry, "_disk_storage_snapshot", forbidden)
    result = telemetry.read_preview_storage_diagnostics(root=tmp_path, branch=branch)
    assert result["status"] == "UNAVAILABLE_ENVIRONMENT_UNVERIFIED"
    assert result["measurement_valid"] is False


def test_unavailable_inodes_are_explicit(monkeypatch, tmp_path, preview_environment):
    monkeypatch.setattr(
        telemetry.os, "statvfs",
        lambda _root: SimpleNamespace(
            f_blocks=1000, f_bavail=250, f_frsize=4096,
            f_files=0, f_favail=0,
        ),
    )
    result = telemetry.read_preview_storage_diagnostics(
        root=tmp_path, branch="Edarsahub_Desarrollo"
    )
    assert result["status"] == "PARTIAL_INODES_UNAVAILABLE"
    assert result["inodes_available"] is None
    assert result["measurement_valid"] is True


def _write_hygiene_fixture(root, **overrides):
    import json
    path = root / ".git" / "universal-worker-queue" / "runtime" / "control_plane_status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    cycle = {
        "schema": telemetry.SCHEMA_STORAGE_POLICY_HYGIENE,
        "policy_code": "AGENT_STORAGE_POLICY_V1",
        "production_touched": False,
        "at_utc": telemetry.utc_now(),
        "action": "CLEANED_EPHEMERAL_CACHES",
        "dry_run": False,
        "reclaimed_bytes": 12345,
        "cleaned_targets": [{"path": "private-target"}],
        "skipped_targets": [],
    }
    cycle.update(overrides)
    path.write_text(json.dumps({
        "schema": "edarsahub.worker-control-plane.v1",
        "production_touched": False,
        "storage_policy_hygiene": cycle,
    }), encoding="utf-8")
    return path


def test_hygiene_cycle_exposes_estimate_not_actual_recovery(tmp_path):
    path = _write_hygiene_fixture(tmp_path)
    before = path.read_bytes()
    report = telemetry._read_preview_hygiene_cycle(tmp_path)
    assert report["status"] == "REPORTED"
    assert report["reported_reclaimed_bytes_estimate"] == 12345
    assert report["actual_reclaimed_bytes_verified"] is False
    assert report["protected_dependencies_verified"] is False
    assert report["candidate_or_cleaned_count"] == 1
    assert "private-target" not in str(report)
    assert path.read_bytes() == before


def test_hygiene_dry_run_never_claims_bytes_freed(tmp_path):
    _write_hygiene_fixture(tmp_path, dry_run=True, action="DRY_RUN_CANDIDATES")
    report = telemetry._read_preview_hygiene_cycle(tmp_path)
    assert report["reported_candidate_bytes"] == 12345
    assert report["reported_reclaimed_bytes_estimate"] is None


@pytest.mark.parametrize("overrides", [
    {"production_touched": True},
    {"reclaimed_bytes": -1},
    {"reclaimed_bytes": True},
    {"policy_code": "OTHER"},
    {"action": "UNRECOGNIZED"},
])
def test_invalid_hygiene_report_fails_closed(tmp_path, overrides):
    _write_hygiene_fixture(tmp_path, **overrides)
    assert telemetry._read_preview_hygiene_cycle(tmp_path)["status"] == "UNAVAILABLE"


def test_stale_hygiene_report_is_not_current(tmp_path):
    _write_hygiene_fixture(tmp_path, at_utc="2000-01-01T00:00:00Z")
    report = telemetry._read_preview_hygiene_cycle(tmp_path)
    assert report["status"] == "STALE_OR_FUTURE"
    assert "reported_reclaimed_bytes_estimate" not in report


def test_hygiene_read_does_not_follow_symlink(tmp_path):
    path = _write_hygiene_fixture(tmp_path)
    redirected = tmp_path / "other.json"
    path.rename(redirected)
    path.symlink_to(redirected)
    assert telemetry._read_preview_hygiene_cycle(tmp_path)["status"] == "UNAVAILABLE"
