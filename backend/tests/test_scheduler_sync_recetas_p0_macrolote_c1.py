"""
Pruebas de contrato — Gate 3A / Macrolote C1 (Scheduler canónico, DistributedLock, Heartbeat, JobLogger y anti-solapamiento GitHub Actions).
"""
from pathlib import Path
import pytest

from core.scheduler.config import SchedulerConfig
from tools import run_soft_insumos_github_owner as gh_owner


def test_scheduler_config_jobs_independientes_configurables(monkeypatch):
    monkeypatch.setenv("SCHEDULER_SYNC_INSUMOS_COSTOS_INTERVAL_SECONDS", "7200")
    monkeypatch.setenv("COSTOS_STALE_HOURS_INSUMOS_COSTOS", "12")
    monkeypatch.setenv("SCHEDULER_SYNC_RECETAS_ESTRUCTURA_CRON", "30 3 * * *")
    monkeypatch.setenv("COSTOS_STALE_HOURS_RECETAS", "36")

    cfg = SchedulerConfig.from_env()
    for job_id in (
        "sync_recetas_insumos_costos",
        "sync_recetas_productos_precios",
        "sync_recetas_estructura",
        "sync_recetas_elaborados",
    ):
        assert job_id in cfg.jobs
        assert cfg.jobs[job_id].max_instances == 1
        assert cfg.jobs[job_id].coalesce is True

    assert cfg.jobs["sync_recetas_insumos_costos"].interval_seconds == 7200
    assert cfg.jobs["sync_recetas_insumos_costos"].freshness_threshold_hours == 12
    assert cfg.jobs["sync_recetas_estructura"].cron_expression == "30 3 * * *"
    assert cfg.jobs["sync_recetas_estructura"].freshness_threshold_hours == 36


def test_scheduler_manager_reutiliza_lock_heartbeat_y_job_logger():
    src = Path(gh_owner.__file__).resolve().parents[1] / "core/scheduler/scheduler_manager.py"
    txt = src.read_text(encoding="utf-8")
    assert "async def _run_sync_recetas_entidad_job" in txt
    assert "start_heartbeat_loop" in txt
    assert "stop_heartbeat_loop" in txt
    assert "get_lock_manager(self.db)" in txt
    assert "get_job_logger()" in txt


def test_github_owner_bloquea_produccion_y_usa_lock_canonico(monkeypatch):
    monkeypatch.setenv("EDARSA_ENV", "PRODUCTION")
    with pytest.raises(RuntimeError, match="PRODUCTION_FORBIDDEN"):
        gh_owner._assert_development()
    src = Path(gh_owner.__file__).read_text(encoding="utf-8")
    assert "get_lock_manager" in src
    assert "SKIPPED_LOCK_ACTIVE" in src
    assert "start_heartbeat_loop" in src


def test_workflow_github_actions_tiene_concurrencia_y_no_solapa():
    wf = Path(gh_owner.__file__).resolve().parents[2] / ".github/workflows/softrestaurant-insumos-catalog-clock.yml"
    txt = wf.read_text(encoding="utf-8")
    assert "concurrency:" in txt
    assert "cancel-in-progress: false" in txt
