"""
M4 Frente A — Pruebas dinámicas SQL-Only sin dependencia operativa MongoDB.

Demuestra que el dominio INVENTARIOS_FISICOS (fase2_operativo, inventory_analysis_core
e inventarios_detector_job) importa y ejecuta sin pymongo, sin motor y sin core.mongo_stub,
y rechaza cualquier fallback silencioso a Mongo.
"""
import os

for _k, _v in (
    ("EDARSAHUB_SQL_HOST", "127.0.0.1"),
    ("EDARSAHUB_SQL_PORT", "1433"),
    ("EDARSAHUB_SQL_DATABASE", "SYNTHETIC_HERMETIC_LAB"),
    ("EDARSAHUB_SQL_USER", "SYNTHETIC_HERMETIC_USER"),
    ("EDARSAHUB_SQL_PASSWORD", "SYNTHETIC_HERMETIC_PASS"),
    ("JWT_SECRET", "SYNTHETIC_HERMETIC_TEST_SECRET_DO_NOT_USE_IN_PROD"),
):
    os.environ.setdefault(_k, _v)

import ast
import importlib
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


class _BlockedModulesFinder:
    def __init__(self, blocked_prefixes):
        self.blocked_prefixes = tuple(blocked_prefixes)

    def find_spec(self, fullname, path, target=None):
        if any(fullname == p or fullname.startswith(p + ".") for p in self.blocked_prefixes):
            raise ImportError(f"BLOCKED_FOR_SQL_ONLY_TEST: {fullname}")
        return None


class _MongoTrap:
    """Objeto trampa: cualquier acceso como cliente/colección Mongo falla inmediatamente."""

    def __getattr__(self, name):
        raise AssertionError(f"SILENT_MONGO_FALLBACK_DETECTED: getattr({name!r})")

    def __getitem__(self, key):
        raise AssertionError(f"SILENT_MONGO_FALLBACK_DETECTED: getitem({key!r})")


def test_static_zero_mongo_or_stub_imports_in_fase2_operativo_and_detector():
    backend_root = Path(__file__).resolve().parents[1]
    targets = list((backend_root / "modules" / "fase2_operativo").rglob("*.py"))
    targets.append(backend_root / "core" / "scheduler" / "jobs" / "inventarios_detector_job.py")
    targets.append(backend_root / "core" / "inventory_analysis_core.py")

    forbidden = ("pymongo", "motor", "core.mongo_stub")
    offenders = []
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(alias.name == f or alias.name.startswith(f + ".") for f in forbidden):
                        offenders.append(f"{path.name}:L{node.lineno}:import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if any(mod == f or mod.startswith(f + ".") for f in forbidden):
                    offenders.append(f"{path.name}:L{node.lineno}:from {mod}")
    assert offenders == [], f"Imports Mongo/Stub activos detectados: {offenders}"


def test_dynamic_import_and_instantiation_without_mongo_or_stub(monkeypatch):
    blocked = ("pymongo", "motor", "core.mongo_stub")
    for mod in list(sys.modules):
        if any(mod == b or mod.startswith(b + ".") for b in blocked):
            monkeypatch.delitem(sys.modules, mod, raising=False)

    finder = _BlockedModulesFinder(blocked)
    monkeypatch.setattr(sys, "meta_path", [finder, *sys.meta_path])

    from modules.fase2_operativo.db_utils import close_database, ensure_sql_only_handle, get_database
    from modules.fase2_operativo.repositories.base_repository import BaseRepository, SQLBaseRepository
    from modules.fase2_operativo.repositories.tarea_repository import TareaRepository
    from modules.fase2_operativo.repositories.workflow_repository import WorkflowRepository
    from modules.fase2_operativo.services.auditoria_programada_service import AuditoriaProgramadaService
    from modules.fase2_operativo.services.cargos_service import CargosService
    from modules.fase2_operativo.services.document_data_service import DocumentDataService
    from core.scheduler.jobs.inventarios_detector_job import InventariosDetectorJob

    assert get_database() is None
    assert close_database() is None
    assert ensure_sql_only_handle(None) is None

    # Rechazar cliente Mongo simulado (fail-closed)
    FakeMongoClient = type("MongoClient", (), {"__module__": "pymongo.mongo_client"})
    with pytest.raises(RuntimeError, match="MONGO_RUNTIME_FORBIDDEN"):
        ensure_sql_only_handle(FakeMongoClient())

    # Instanciar repositorios y servicios con db=None y con trampa Mongo sin tocarla
    trap = _MongoTrap()
    for handle in (None, trap):
        wf_repo = WorkflowRepository(handle)
        t_repo = TareaRepository(handle)
        assert isinstance(wf_repo, BaseRepository)
        assert isinstance(wf_repo._sql_repo, SQLBaseRepository)
        assert isinstance(t_repo._sql_repo, SQLBaseRepository)
        AuditoriaProgramadaService(handle)
        CargosService(handle)
        DocumentDataService(handle)

    job = InventariosDetectorJob(db=None)
    assert job.db is None
    assert job._is_stub_db() is True


@pytest.mark.asyncio
async def test_detector_email_idempotency_and_currency_format(monkeypatch):
    from core.scheduler.jobs.inventarios_detector_job import (
        ClaveIdempotencia,
        InventarioDetectado,
        InventariosDetectorJob,
    )

    monkeypatch.setenv("SCHEDULER_INVENTARIOS_EMAIL_ENABLED", "true")
    monkeypatch.setenv("SCHEDULER_INVENTARIOS_EMAIL_SEND_ZERO", "false")

    job = InventariosDetectorJob(db=None)
    inv = InventarioDetectado(
        clave=ClaveIdempotencia(
            sistema_origen="MPRO",
            server_id="srv-mpro",
            sucursal_id="0023",
            almacen_id="ALM01",
            folio_inventario="INV-9001",
        ),
        server_name="MPRO-SYNTH",
        fecha_inventario="2026-12-09",
        almacen_nombre="Bodega Principal",
        folio_inicial="INV-9000",
        fecha_inicial="2026-12-01",
        metadata={"unidad_negocio_codigo": "ORIGEN"},
    )
    diffs = [{"Nombre": "Carne Prime", "Diferencia_Cantidad": -3.0, "Diferencia_Costo": -1250.50}]

    logged_messages = []

    class FakeNotifSvc:
        async def registrar_evento_workflow(self, **kwargs):
            logged_messages.append(kwargs)

    send_mock = AsyncMock(return_value={"success": True, "recipients": ["auditor@edarsa.com.mx"]})

    with patch("core.centro_control.email_notifications.send_critical_alert_email", send_mock),          patch("modules.fase2_operativo.services.notification_service.get_notification_service", return_value=FakeNotifSvc()),          patch.object(job, "_email_ya_enviado_sql", return_value=False):
        await job._enviar_reporte_analisis_email(
            servidor={"name": "MPRO"},
            inv=inv,
            productos_diferencia=diffs,
            valor_total=1250.50,
            workflow_id="WF-9001",
            resultados=diffs,
        )
        # Segundo intento con la misma alerta debe ser idempotente (no reenviar)
        await job._enviar_reporte_analisis_email(
            servidor={"name": "MPRO"},
            inv=inv,
            productos_diferencia=diffs,
            valor_total=1250.50,
            workflow_id="WF-9001",
            resultados=diffs,
        )

    assert send_mock.await_count == 1
    assert len(logged_messages) == 1
    assert "$1,250.50" in logged_messages[0]["mensaje"]
    assert "()" not in logged_messages[0]["mensaje"]
