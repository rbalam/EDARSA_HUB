import importlib.util
import sys
import types
from pathlib import Path

import pytest


class _DummyJobLogger:
    async def start_execution(self, *args, **kwargs):
        return {}

    async def finish_execution(self, *args, **kwargs):
        return None


def _load_detector_module(monkeypatch):
    """Carga solo el detector para evitar importar todo el scheduler en este test."""
    scheduler_pkg = types.ModuleType("core.scheduler")
    scheduler_pkg.__path__ = []
    jobs_pkg = types.ModuleType("core.scheduler.jobs")
    jobs_pkg.__path__ = []

    job_logger = types.ModuleType("core.scheduler.job_logger")
    job_logger.get_job_logger = lambda *args, **kwargs: _DummyJobLogger()

    sql_repository = types.ModuleType("core.scheduler.sql_repository")

    async def _noop(*args, **kwargs):
        return []

    sql_repository.get_active_servers = _noop
    sql_repository.get_server_by_id = _noop
    sql_repository.inventario_existe = _noop
    sql_repository.registrar_inventario_procesando = _noop
    sql_repository.actualizar_inventario_completado = _noop
    sql_repository.actualizar_inventario_error = _noop
    sql_repository.get_inventarios_pendientes_reintento = _noop
    sql_repository.get_inventario_error_by_id = _noop
    sql_repository.registrar_bitacora_job = _noop

    system_type_utils = types.ModuleType("core.system_type_utils")

    def normalize_system_type(value):
        normalized = str(value or "").strip().upper()
        if normalized in {"SOFTRESTAURANT", "SOFTRESTAURANT_PRO", "SOFTRESTAURANTPRO", "SR"}:
            return "SOFTRESTAURANT"
        if normalized in {"MPRO", "MANAGEMENTPRO"}:
            return "MANAGEMENTPRO"
        return "UNKNOWN"

    system_type_utils.normalize_system_type = normalize_system_type

    monkeypatch.setitem(sys.modules, "core.scheduler", scheduler_pkg)
    monkeypatch.setitem(sys.modules, "core.scheduler.jobs", jobs_pkg)
    monkeypatch.setitem(sys.modules, "core.scheduler.job_logger", job_logger)
    monkeypatch.setitem(sys.modules, "core.scheduler.sql_repository", sql_repository)
    monkeypatch.setitem(sys.modules, "core.system_type_utils", system_type_utils)

    module_path = (
        Path(__file__).resolve().parents[1]
        / "core"
        / "scheduler"
        / "jobs"
        / "inventarios_detector_job.py"
    )
    spec = importlib.util.spec_from_file_location(
        "core.scheduler.jobs.inventarios_detector_job",
        module_path,
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_normalizar_system_type_softrestaurant_variantes(monkeypatch):
    detector_module = _load_detector_module(monkeypatch)

    assert detector_module._normalizar_system_type("SoftRestaurant") == "SoftRestaurant"
    assert detector_module._normalizar_system_type("SOFTRESTAURANT_PRO") == "SoftRestaurant"
    assert detector_module._normalizar_system_type("softrestaurantpro") == "SoftRestaurant"
    assert detector_module._normalizar_system_type("sr") == "SoftRestaurant"


def test_normalizar_system_type_mpro_variantes(monkeypatch):
    detector_module = _load_detector_module(monkeypatch)

    assert detector_module._normalizar_system_type("MPRO") == "MPRO"
    assert detector_module._normalizar_system_type("MANAGEMENTPRO") == "MPRO"


@pytest.mark.asyncio
async def test_obtener_servidores_incluye_la_estelar_softrestaurant_pro(monkeypatch):
    detector_module = _load_detector_module(monkeypatch)

    async def fake_get_active_servers(server_id_filter=None):
        return [
            {
                "id": "a5ff0e25-f029-43db-b634-d4ac814c904f",
                "name": "LA ESTELAR",
                "system_type": "SOFTRESTAURANT_PRO",
            },
            {
                "id": "ignored",
                "name": "NO SOPORTADO",
                "system_type": "DESCONOCIDO",
            },
        ]

    monkeypatch.setattr(detector_module, "get_active_servers", fake_get_active_servers)

    job = detector_module.InventariosDetectorJob(db={})
    servidores = await job._obtener_servidores()

    assert len(servidores) == 1
    assert servidores[0]["name"] == "LA ESTELAR"
    assert servidores[0]["system_type_canonical"] == "SoftRestaurant"


@pytest.mark.asyncio
async def test_detectar_softrestaurant_usa_sync_edarsahub(monkeypatch):
    detector_module = _load_detector_module(monkeypatch)

    modules_pkg = types.ModuleType("modules")
    modules_pkg.__path__ = []
    compras_pkg = types.ModuleType("modules.compras")
    compras_pkg.__path__ = []
    sync_service = types.ModuleType("modules.compras.sync_service")

    def fake_obtener_inventarios_fisicos_sync(**kwargs):
        assert kwargs["server_id"] == "server-estelar"
        return [
            {
                "folio": "200",
                "fecha": "2026-06-30T10:00:00",
                "almacen_id": "1",
                "almacen": "BODEGA",
                "sucursal_id": "",
                "unidad_negocio_codigo": "ESTELAR",
                "comentario": "",
            },
            {
                "folio": "100",
                "fecha": "2026-06-01T09:00:00",
                "almacen_id": "1",
                "almacen": "BODEGA",
                "sucursal_id": "",
                "unidad_negocio_codigo": "ESTELAR",
                "comentario": "",
            },
        ]

    sync_service.obtener_inventarios_fisicos_sync = fake_obtener_inventarios_fisicos_sync
    monkeypatch.setitem(sys.modules, "modules", modules_pkg)
    monkeypatch.setitem(sys.modules, "modules.compras", compras_pkg)
    monkeypatch.setitem(sys.modules, "modules.compras.sync_service", sync_service)

    job = detector_module.InventariosDetectorJob(db={})
    inventarios = await job._detectar_soft({
        "id": "server-estelar",
        "name": "LA ESTELAR",
        "system_type": "SOFTRESTAURANT_PRO",
    })

    assert len(inventarios) == 1
    inv = inventarios[0]
    assert inv.clave.sistema_origen == "SOFTRESTAURANT"
    assert inv.clave.sucursal_id == "ESTELAR"
    assert inv.clave.almacen_id == "1"
    assert inv.clave.folio_inventario == "200"
    assert inv.folio_inicial == "100"
    assert inv.metadata["source"] == "EDARSAHUB_SYNC"


@pytest.mark.asyncio
async def test_reintento_rehidrata_contexto_persistido(monkeypatch):
    detector_module = _load_detector_module(monkeypatch)

    async def fake_get_pendientes(max_intentos=3, limit=5):
        assert max_intentos == detector_module.MAX_INTENTOS
        assert limit == 5
        return [{
            "SistemaOrigen": "MPRO",
            "ServerID": "server-mpro",
            "SucursalID": "0021",
            "AlmacenID": "0001",
            "FolioInventario": "QR-0001041",
            "Intentos": 2,
            "DetallesJSON": (
                '{"server_name":"ManagementPro",'
                '"almacen_nombre":"ALMACEN GENERAL",'
                '"folio_inicial":"QR-0001038",'
                '"fecha_inicial":"2026-08-01",'
                '"fecha_inventario":"2026-09-01",'
                '"metadata":{"source":"EDARSAHUB_SYNC"}}'
            ),
        }]

    monkeypatch.setattr(
        detector_module,
        "get_inventarios_pendientes_reintento",
        fake_get_pendientes,
    )

    capturado = {}

    async def fake_procesar(registro):
        capturado.update(registro)

    job = detector_module.InventariosDetectorJob(db={})
    monkeypatch.setattr(job, "_procesar_inventario_desde_registro", fake_procesar)

    await job._procesar_reintentos()

    assert capturado["clave"] == {
        "sistema_origen": "MPRO",
        "server_id": "server-mpro",
        "sucursal_id": "0021",
        "almacen_id": "0001",
        "folio_inventario": "QR-0001041",
    }
    assert capturado["server_name"] == "ManagementPro"
    assert capturado["almacen_nombre"] == "ALMACEN GENERAL"
    assert capturado["folio_inicial"] == "QR-0001038"
    assert capturado["fecha_inicial"] == "2026-08-01"
    assert capturado["fecha_inventario"] == "2026-09-01"
    assert capturado["metadata"] == {"source": "EDARSAHUB_SYNC"}
    assert capturado["intentos"] == 2
    assert job.stats["inventarios_reintentados"] == 1


@pytest.mark.asyncio
async def test_retry_error_by_id_reintenta_solo_el_registro_objetivo(monkeypatch):
    detector_module = _load_detector_module(monkeypatch)

    async def fake_get_by_id(record_id):
        assert record_id == 373
        return {
            "ID": 373,
            "SistemaOrigen": "SOFTRESTAURANT",
            "ServerID": "server-130mid",
            "SucursalID": "130MID",
            "AlmacenID": "3",
            "FolioInventario": "3913",
            "Estado": "ERROR",
            "Intentos": 3,
            "DetallesJSON": (
                '{"server_name":"130 MERIDA",'
                '"almacen_nombre":"PRODUCCION",'
                '"folio_inicial":"3905",'
                '"fecha_inicial":"2026-09-01T18:21:47",'
                '"fecha_inventario":"2026-09-08T13:49:35"}'
            ),
        }

    monkeypatch.setattr(detector_module, "get_inventario_error_by_id", fake_get_by_id)
    procesados = []

    async def fake_procesar(registro):
        procesados.append(registro)

    job = detector_module.InventariosDetectorJob(db={})
    monkeypatch.setattr(job, "_procesar_inventario_desde_registro", fake_procesar)

    result = await job.retry_error_by_id(373)

    assert result["status"] == "EXECUTED"
    assert result["record_id"] == 373
    assert len(procesados) == 1
    assert procesados[0]["clave"]["folio_inventario"] == "3913"
    assert procesados[0]["folio_inicial"] == "3905"
    assert procesados[0]["fecha_inicial"] == "2026-09-01T18:21:47"
    assert procesados[0]["fecha_inventario"] == "2026-09-08T13:49:35"
    assert procesados[0]["intentos"] == 3
    assert job.stats["inventarios_reintentados"] == 1


@pytest.mark.asyncio
async def test_ejecutar_analisis_lee_data_canonica_y_propaga_unidad_mpro(monkeypatch):
    detector_module = _load_detector_module(monkeypatch)
    captured = {}

    class FakeParams:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            captured["params"] = kwargs

    class FakeCore:
        def __init__(self, db_client=None):
            pass

        async def generar_analisis(self, params):
            return {
                "data": [
                    {"Codigo": "P1", "Producto": "Vino", "Diferencia_Cantidad": -2.0, "Diferencia_Costo": -350.0}
                ],
                "count": 1,
                "source": "EDARSAHUB_SQL_CANONICAL",
            }

    core_mod = types.ModuleType("core.inventory_analysis_core")
    core_mod.InventoryAnalysisCore = FakeCore
    core_mod.InventoryAnalysisParams = FakeParams
    monkeypatch.setitem(sys.modules, "core.inventory_analysis_core", core_mod)

    completados = []

    async def fake_completado(**kwargs):
        completados.append(kwargs)
        return True

    monkeypatch.setattr(detector_module, "actualizar_inventario_completado", fake_completado)

    job = detector_module.InventariosDetectorJob(db={})

    async def fake_orquestacion(**kwargs):
        captured["orquestacion_dif"] = len(kwargs["productos_diferencia"])
        return "WF-MPRO-001"

    async def fake_email(**kwargs):
        captured["email_dif"] = len(kwargs["productos_diferencia"])
        captured["email_wf"] = kwargs["workflow_id"]

    monkeypatch.setattr(job, "_ejecutar_orquestacion", fake_orquestacion)
    monkeypatch.setattr(job, "_enviar_reporte_analisis_email", fake_email)

    clave = detector_module.ClaveIdempotencia(
        sistema_origen="MPRO",
        server_id="1b230a06-ffaf-4c70-bd27-b1be3579dea6",
        sucursal_id="0023",
        almacen_id="0001",
        folio_inventario="SB-0001199",
    )
    inv = detector_module.InventarioDetectado(
        clave=clave,
        server_name="ManagmentPro",
        almacen_nombre="ALMACEN GENERAL",
        fecha_inventario="2026-11-30",
        folio_inicial="SB-0001194",
        fecha_inicial="2026-11-22",
        metadata={"unidad_negocio_codigo": "ORIGEN"},
    )

    await job._ejecutar_analisis({"clave": clave.to_dict()}, {"id": clave.server_id, "name": "ManagmentPro"}, inv)

    assert captured["params"]["unidad"] == "ORIGEN"
    assert captured["orquestacion_dif"] == 1
    assert captured["email_dif"] == 1
    assert captured["email_wf"] == "WF-MPRO-001"
    assert completados[0]["workflow_id"] == "WF-MPRO-001"
    assert job.stats["inventarios_procesados"] == 1


@pytest.mark.asyncio
async def test_run_final_status_success_cuando_solo_hay_duplicados_sin_errores(monkeypatch):
    detector_module = _load_detector_module(monkeypatch)
    statuses = []

    class CaptureLogger:
        async def start_execution(self, *args, **kwargs):
            return {}

        async def finish_execution(self, *args, **kwargs):
            statuses.append(kwargs.get("status"))

    job = detector_module.InventariosDetectorJob(db={})
    job.job_logger = CaptureLogger()

    async def fake_servers(server_id_filter=None):
        return [{"id": "srv-1", "name": "ESTELAR", "system_type_canonical": "SoftRestaurant"}]

    async def fake_escanear(servidor):
        job.stats["inventarios_detectados"] += 5
        job.stats["inventarios_duplicados"] += 5

    monkeypatch.setattr(job, "_obtener_servidores", fake_servers)
    monkeypatch.setattr(job, "_procesar_reintentos", lambda: _async_noop())
    monkeypatch.setattr(job, "_escanear_servidor", fake_escanear)

    await job.run()
    assert statuses == ["success"]


async def _async_noop():
    return None


@pytest.mark.asyncio
async def test_inventory_analysis_core_usa_puente_interno_y_falla_cerrado_mpro_ambiguo(monkeypatch):
    import core.inventory_analysis_core as core_mod
    from fastapi import HTTPException

    fake_units = [
        {"id": "u-origen", "codigo": "ORIGEN", "nombre": "ORIGEN", "server_id": "srv-mpro", "sucursal_origen_id": "0023", "system_type": "MPRO"},
        {"id": "u-qro", "codigo": "130QRO", "nombre": "130 QUERETARO", "server_id": "srv-mpro", "sucursal_origen_id": "0021", "system_type": "MPRO"},
    ]
    monkeypatch.setattr(core_mod.UnidadesService, "get_all", classmethod(lambda cls, solo_activas=True: fake_units))

    called = {}

    async def fake_internal(report_params, *, server_id, unidad_scope=None, access_context=None):
        called["server_id"] = server_id
        called["unidad"] = unidad_scope.unidad_codigo
        called["sucursal"] = unidad_scope.sucursal_origen_id
        called["access_context"] = access_context
        return {"data": [{"Codigo": "A"}], "count": 1}

    fake_server = types.ModuleType("server")
    fake_server._inventory_analysis_internal_ref = fake_internal
    monkeypatch.setitem(sys.modules, "server", fake_server)

    core = core_mod.InventoryAnalysisCore(db_client=None)
    res = await core.generar_analisis(
        core_mod.InventoryAnalysisParams(server_id="srv-mpro", sucursal="0023", folio_inicial="1", folio_final="2")
    )
    assert res["count"] == 1
    assert called == {"server_id": "srv-mpro", "unidad": "ORIGEN", "sucursal": "0023", "access_context": None}

    with pytest.raises(HTTPException) as exc:
        await core.generar_analisis(
            core_mod.InventoryAnalysisParams(server_id="srv-mpro", sucursal=None, folio_inicial="1", folio_final="2")
        )
    assert exc.value.status_code == 400
    assert exc.value.detail["code"] == "MPRO_CANONICAL_UNIT_REQUIRED"


@pytest.mark.asyncio
async def test_enviar_reporte_email_idempotencia_y_bitacora_notificaciones(monkeypatch):
    detector_module = _load_detector_module(monkeypatch)
    monkeypatch.setenv("SCHEDULER_INVENTARIOS_EMAIL_ENABLED", "true")

    sent_calls = []
    logged_events = []

    cc_pkg = types.ModuleType("core.centro_control")
    cc_pkg.__path__ = []
    email_mod = types.ModuleType("core.centro_control.email_notifications")

    async def fake_send(alerta, attachments=None):
        sent_calls.append((alerta["id"], len(attachments or [])))
        return {"success": True, "recipients": ["ops@edarsa.com.mx"]}

    email_mod.send_critical_alert_email = fake_send
    monkeypatch.setitem(sys.modules, "core.centro_control", cc_pkg)
    monkeypatch.setitem(sys.modules, "core.centro_control.email_notifications", email_mod)

    class FakeNotifSvc:
        async def registrar_evento_workflow(self, **kwargs):
            logged_events.append(kwargs)
            return {"registrado": True}

    notif_mod = types.ModuleType("modules.fase2_operativo.services.notification_service")
    notif_mod.get_notification_service = lambda db=None: FakeNotifSvc()
    monkeypatch.setitem(sys.modules, "modules.fase2_operativo.services.notification_service", notif_mod)

    job = detector_module.InventariosDetectorJob(db=None)
    clave = detector_module.ClaveIdempotencia("SOFTRESTAURANT", "srv-1", "ESTELAR", "1", "F-100")
    inv = detector_module.InventarioDetectado(
        clave=clave,
        server_name="LA ESTELAR",
        almacen_nombre="BODEGA",
        fecha_inventario="2026-12-07",
        folio_inicial="F-099",
        fecha_inicial="2026-12-01",
        metadata={"unidad_negocio_codigo": "ESTELAR"},
    )
    difs = [{"Producto": "Carne", "Diferencia_Cantidad": -3, "Diferencia_Costo": -600}]

    await job._enviar_reporte_analisis_email({"name": "LA ESTELAR"}, inv, difs, 600.0, "WF-1", difs)
    await job._enviar_reporte_analisis_email({"name": "LA ESTELAR"}, inv, difs, 600.0, "WF-1", difs)

    assert len(sent_calls) == 1
    assert sent_calls[0][1] == 1
    assert len(logged_events) == 1
    assert logged_events[0]["tipo_evento"] == "INVENTARIO_ANALISIS_AUTO_EMAIL"
    assert logged_events[0]["estado"] == "enviado"
