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
