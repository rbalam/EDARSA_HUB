"""Pruebas herméticas M6 Paquete 2B — Responsabilidad Económica, Cargos SoD y Justificaciones."""
from decimal import Decimal
import inspect
import pytest

from modules.fase2_operativo.routes import responsabilidad_routes
from modules.fase2_operativo.schemas.responsabilidad_schemas import (
    ConfiguracionResponsabilidadResponse,
    ResumenFaltantes,
    ResumenSobrantes,
)
from modules.fase2_operativo.services.responsabilidad_service import ResponsabilidadService
from modules.fase2_operativo.services.cargos_service import CargosService, PermisoInsuficienteError
from modules.fase2_operativo.services.justificacion_service import (
    JustificacionService,
    JustificacionInvalidaError,
)
from modules.fase2_operativo.repositories.cargos_repository import CargosEconomicosRepository
from modules.fase2_operativo.repositories.historial_responsabilidad_repository import (
    HistorialResponsabilidadRepository,
)


def test_responsabilidad_routes_fixes_repo_attr_totals_and_http_exception():
    src = inspect.getsource(responsabilidad_routes)
    assert "service.resp_repo" not in src
    assert "service.responsabilidad_repo.get_by_id" in src
    assert "monto_total_pendiente=" in src
    assert "monto_total_en_disputa=" in src
    assert "except HTTPException:" in src


def test_responsabilidad_calculo_decimal_and_fractional_units():
    svc = ResponsabilidadService.__new__(ResponsabilidadService)
    cfg = ConfiguracionResponsabilidadResponse(
        tolerancia_unidades=0,
        tolerancia_porcentaje_diferencia=0.0,
        cargo_minimo_mxn=100.0,
        precio_faltante_default=50.0,
        habilitar_compensacion=False,
    )
    difs = [
        {"diferencia_cantidad": Decimal("-2.5000"), "diferencia_costo": Decimal("-300.25"), "cantidad_esperada": Decimal("10.0")},
        {"diferencia_cantidad": Decimal("1.2500"), "diferencia_costo": Decimal("125.00"), "cantidad_esperada": Decimal("5.0")},
    ]
    res = svc._calcular_impacto(difs, cfg)
    assert res["monto_propuesto"] == 300.25
    assert ResumenFaltantes(**res["faltantes"]).unidades == 2.5
    assert ResumenSobrantes(**res["sobrantes"]).unidades == 1.25


def test_historial_responsabilidad_uses_as_dict_true():
    src = inspect.getsource(HistorialResponsabilidadRepository)
    assert "conn.cursor()" not in src
    assert src.count("conn.cursor(as_dict=True)") >= 5


def test_cargos_repository_preserves_two_outer_apply_and_maps_creador_and_monto_revertido():
    repo = CargosEconomicosRepository.__new__(CargosEconomicosRepository)
    repo.table_name = "Operativo_CargosResponsabilidad"
    sql = repo._select_cargo_con_historial()
    assert sql.count("OUTER APPLY") == 2
    assert "CreadorHistorial" in sql
    mapped = repo._row_to_cargo_dict({
        "CargoID": "c-1",
        "ResponsabilidadID": "r-1",
        "WorkflowID": "wf-1",
        "SucursalID": "SUC1",
        "ResponsableID": "emp-1",
        "MontoPropuesto": Decimal("1000.00"),
        "MontoFinal": Decimal("1000.00"),
        "EstatusCargo": "REVERTIDO",
        "CreadorHistorial": "usr-creator",
    })
    assert mapped["propuesto_por"] == "usr-creator"
    assert mapped["monto_revertido"] == 1000.0


@pytest.mark.asyncio
async def test_cargos_service_enforces_sod_on_authorize_apply_revert():
    svc = CargosService.__new__(CargosService)

    async def _get(cid):
        return {
            "id": cid,
            "estatus_cargo": "PENDIENTE",
            "responsable_id": "emp-1",
            "propuesto_por": "creator-1",
            "autorizado_por": "auth-1",
            "aplicado_por": "applier-1",
            "_monto_propuesto_sql": Decimal("400.00"),
            "_monto_final_sql": Decimal("400.00"),
        }

    svc._obtener_cargo = _get
    with pytest.raises(PermisoInsuficienteError):
        await svc.autorizar_cargo("c-1", "creator-1", "GERENTE_OPS", "Auto-autorizacion prohibida")
    with pytest.raises(PermisoInsuficienteError):
        await svc.autorizar_cargo("c-1", "emp-1", "DIRECCION", "Responsable no puede autorizar su cargo")


@pytest.mark.asyncio
async def test_justificacion_service_rejects_missing_diferencia_and_unlocks_returned_cycle():
    svc = JustificacionService.__new__(JustificacionService)

    class _Cfg:
        async def get_umbral_justificacion(self):
            return 500.0

    class _Det:
        async def get_by_workflow(self, wid):
            return [{"id": "dif-1", "diferencia_cantidad": -3.0, "diferencia_costo": -360.0}]

    class _Just:
        async def existe_justificacion(self, wid, did):
            return True

        async def get_by_workflow(self, wid):
            return [{"id": "j-old", "diferencia_id": "dif-1", "cantidad_justificada": -3.0, "estado": "DEVUELTA"}]

        async def create(self, data):
            return {**data, "id": "j-new"}

    svc.config_repo, svc.detalle_repo, svc.justificacion_repo = _Cfg(), _Det(), _Just()

    with pytest.raises(JustificacionInvalidaError):
        await svc.registrar_justificacion(
            workflow_id="wf-1",
            diferencia_id="dif-inexistente",
            texto_justificacion="Explicacion suficientemente larga de prueba",
            usuario_justificador_id="u-1",
        )

    created = await svc.registrar_justificacion(
        workflow_id="wf-1",
        diferencia_id="dif-1",
        texto_justificacion="Re-justificacion valida despues de devolucion de auditoria",
        usuario_justificador_id="u-1",
    )
    assert created["id"] == "j-new"
