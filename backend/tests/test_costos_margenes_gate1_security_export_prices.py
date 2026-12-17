"""
Pruebas herméticas de contrato — GATE 1: Seguridad, Exportación y Precios (P0).
"""
from decimal import Decimal
from types import SimpleNamespace
import csv
import io

import pytest
from fastapi import HTTPException

from modules.costos_margenes import (
    reglas_margen_repository as rm_repo,
    repository_precios as rp,
    routes as cm_routes,
    routes_precios as prices,
)
from modules.costos_margenes.schemas_precios import (
    AccionSolicitudRequest,
    SimulacionPrecioRequest,
    SolicitudCambioPrecioCreate,
)
from modules.comercial import routes_alertas_margen as ra_routes


def test_reglas_margen_sql_alias_casing_lowercase_en_listar_obtener_y_umbrales():
    src = open(rm_repo.__file__, encoding="utf-8").read()
    for bad in ("as EmpresaID", "as SucursalID", "as ServerID", "as Descripcion", "as Activo", "as Severidad", "as Orden"):
        assert bad not in src, f"Casing SQL defectuoso aún presente: {bad}"


def test_rule_is_in_scope_bloquea_idor_en_servidor_mpro_compartido():
    scope_130qro = SimpleNamespace(empresa_id=2, sucursal_origen_id="0021", server_id="1b230a06-ffaf-4c70-bd27-b1be3579dea6")
    regla_origen = {"empresa_id": 1, "sucursal_id": "0023", "server_id": "1b230a06-ffaf-4c70-bd27-b1be3579dea6"}
    regla_130qro = {"empresa_id": 2, "sucursal_id": "0021", "server_id": "1b230a06-ffaf-4c70-bd27-b1be3579dea6"}
    assert ra_routes._rule_is_in_scope(regla_origen, scope_130qro) is False
    assert ra_routes._rule_is_in_scope(regla_130qro, scope_130qro) is True


@pytest.mark.asyncio
async def test_simulacion_no_retorna_500_con_impuesto_o_sin_impuesto_y_usa_decimal(monkeypatch):
    monkeypatch.setattr(prices, "_verify_costos_margenes_access", lambda u: {"permitido": True})

    async def ok_scope(*args, **kwargs):
        return "6d053c22-523e-48c0-b72b-96081e2d781b", "B06EE652-0370-4267-B0A8-DA6FC39B590A", False

    monkeypatch.setattr(prices, "_resolve_precio_scope", ok_scope)
    monkeypatch.setattr(
        prices,
        "resolver_configuracion_efectiva",
        lambda unidad_pk, usuario_id=None: {
            "margen_minimo_porcentaje": Decimal("65.0"),
            "multiplo_redondeo": Decimal("1"),
            "metodo_redondeo": "MAS_CERCANO",
        },
    )
    monkeypatch.setattr(
        prices,
        "obtener_datos_producto_para_simulacion",
        lambda pid, sid: {
            "producto_id": pid,
            "codigo_producto": "A030002",
            "nombre_producto": "AGUACHILE CIENFUEGOS",
            "server_id": sid,
            "system_type": "SoftRestaurant",
            "familia_nombre": "ENTRADAS",
            "precio_actual": 290.0,
            "precio_sin_impuestos": 250.0,
            "tasa_impuesto": 16.0,
            "costo_actual": 85.0,
            "margen_objetivo": None,
            "sync_run_id": "SYNC-1",
            "fecha_datos_costo": None,
        },
    )

    resp = await prices.simular_precio(
        request=SimpleNamespace(client=None),
        data=SimulacionPrecioRequest(
            producto_id="P1",
            unidad="CIENFUEGOS",
            precio_nuevo=319.6,
            guardar_simulacion=False,
        ),
        current_user={"id": "8", "email": "ricardo@edarsa.com.mx", "role": "SUPERADMIN"},
    )
    assert resp.precio_simulado == 320.0  # redondeado canónico MAS_CERCANO a múltiplo 1
    assert resp.margen_simulado_pesos is not None
    assert resp.margen_simulado_porcentaje is not None

    # Producto sin tasa_impuesto -> tampoco debe fallar con HTTP 500
    monkeypatch.setattr(
        prices,
        "obtener_datos_producto_para_simulacion",
        lambda pid, sid: {
            "producto_id": pid,
            "codigo_producto": "A030003",
            "nombre_producto": "SIN IVA",
            "server_id": sid,
            "system_type": "SoftRestaurant",
            "familia_nombre": "ENTRADAS",
            "precio_actual": 100.0,
            "precio_sin_impuestos": 0.0,
            "tasa_impuesto": None,
            "costo_actual": 30.0,
            "margen_objetivo": None,
            "sync_run_id": "SYNC-1",
            "fecha_datos_costo": None,
        },
    )
    resp2 = await prices.simular_precio(
        request=SimpleNamespace(client=None),
        data=SimulacionPrecioRequest(producto_id="P2", unidad="CIENFUEGOS", precio_nuevo=110.0),
        current_user={"id": "8", "email": "ricardo@edarsa.com.mx", "role": "SUPERADMIN"},
    )
    assert resp2.recomendacion.value == "SIN_DATOS"
    assert resp2.margen_simulado_pesos is None


@pytest.mark.asyncio
async def test_bloquea_autoaprobacion_autoaplicacion_y_cancelacion_ajena_o_aprobada(monkeypatch):
    monkeypatch.setattr(prices, "_verify_costos_margenes_access", lambda u: {"permitido": True})

    async def ok_assert(*args, **kwargs):
        return None

    monkeypatch.setattr(prices, "_assert_solicitud_scope", ok_assert)

    admin_user = {"id": "USER-1", "email": "u1@edarsa.com.mx", "role": "SUPERADMIN"}
    otro_user = {"id": "USER-2", "email": "u2@edarsa.com.mx", "role": "SUPERADMIN"}

    # Autoaprobación prohibida
    monkeypatch.setattr(
        prices,
        "obtener_solicitud",
        lambda sid: {"solicitud_id": sid, "estatus": "SOLICITADA", "solicitante_usuario_id": "USER-1", "solicitante_email": "u1@edarsa.com.mx"},
    )
    with pytest.raises(HTTPException) as e1:
        await prices.aprobar_solicitud("S1", SimpleNamespace(client=None), None, admin_user)
    assert e1.value.status_code == 403
    assert e1.value.detail["error"] == "AUTOAPROBACION_PROHIBIDA"

    # Autoaplicación prohibida (por solicitante o por aprobador)
    monkeypatch.setattr(
        prices,
        "obtener_solicitud",
        lambda sid: {
            "solicitud_id": sid,
            "estatus": "APROBADA",
            "precio_solicitado": 120.0,
            "solicitante_usuario_id": "USER-3",
            "solicitante_email": "u3@edarsa.com.mx",
            "autorizador_usuario_id": "USER-1",
            "autorizador_email": "u1@edarsa.com.mx",
        },
    )
    with pytest.raises(HTTPException) as e2:
        await prices.aplicar_solicitud("S1", SimpleNamespace(client=None), None, admin_user)
    assert e2.value.status_code == 403
    assert e2.value.detail["error"] == "AUTOAPLICACION_PROHIBIDA"

    # Cancelación ajena prohibida
    monkeypatch.setattr(
        prices,
        "obtener_solicitud",
        lambda sid: {"solicitud_id": sid, "estatus": "BORRADOR", "solicitante_usuario_id": "USER-1", "solicitante_email": "u1@edarsa.com.mx"},
    )
    with pytest.raises(HTTPException) as e3:
        await prices.cancelar_solicitud("S1", SimpleNamespace(client=None), None, otro_user)
    assert e3.value.status_code == 403
    assert e3.value.detail["error"] == "CANCELACION_AJENA_PROHIBIDA"

    # Cancelación de solicitud APROBADA prohibida (incluso por solicitante)
    monkeypatch.setattr(
        prices,
        "obtener_solicitud",
        lambda sid: {"solicitud_id": sid, "estatus": "APROBADA", "solicitante_usuario_id": "USER-1", "solicitante_email": "u1@edarsa.com.mx"},
    )
    with pytest.raises(HTTPException) as e4:
        await prices.cancelar_solicitud("S1", SimpleNamespace(client=None), None, admin_user)
    assert e4.value.status_code == 409


@pytest.mark.asyncio
async def test_solicitud_sin_unidad_o_empresa_mismatched_bloqueada_fail_closed(monkeypatch):
    user = {"id": "7002", "email": "sup@example.invalid", "role": "SUPERVISOR"}
    with pytest.raises(HTTPException) as e1:
        await prices._assert_solicitud_scope(user, {"server_id": "1b230a06-ffaf-4c70-bd27-b1be3579dea6"})
    assert e1.value.status_code == 403

    async def ok_scope(*args, **kwargs):
        return "1b230a06-ffaf-4c70-bd27-b1be3579dea6", "9BC05CED-6B2B-4A0A-AA90-CE649B78E12C", False

    monkeypatch.setattr(prices, "_resolve_precio_scope", ok_scope)
    monkeypatch.setattr(prices, "resolver_empresa_id_desde_unidad", lambda u: 2)  # 130QRO
    sol_empresa_origen = {
        "unidad_negocio_pk": "9BC05CED-6B2B-4A0A-AA90-CE649B78E12C",
        "server_id": "1b230a06-ffaf-4c70-bd27-b1be3579dea6",
        "empresa_id": rp.empresa_id_to_canonical_uuid(1),  # ORIGEN != 130QRO
    }
    with pytest.raises(HTTPException) as e2:
        await prices._assert_solicitud_scope(user, sol_empresa_origen)
    assert e2.value.status_code == 403
    assert e2.value.detail["error"] == "AISLAMIENTO_EMPRESA_DENEGADO"


def test_transicion_atomica_y_concurrencia_rollback(monkeypatch):
    events = []

    class FakeCursor:
        def __init__(self, fail_hist=False, rowcount=1):
            self.fail_hist = fail_hist
            self.rowcount = rowcount
            self._step = 0

        def execute(self, sql, params=None):
            self._step += 1
            if "INSERT INTO Comercial_SolicitudesCambioPrecioHistorial" in sql and self.fail_hist:
                raise RuntimeError("HIST_FAIL")

        def fetchone(self):
            return {"Estatus": "SOLICITADA", "PrecioSolicitado": Decimal("150.00")}

    class FakeConn:
        def __init__(self, fail_hist=False, rowcount=1):
            self.fail_hist = fail_hist
            self.rowcount = rowcount

        def cursor(self, as_dict=True):
            return FakeCursor(self.fail_hist, self.rowcount)

        def commit(self):
            events.append("COMMIT")

        def rollback(self):
            events.append("ROLLBACK")

        def close(self):
            events.append("CLOSE")

    # 1) Si falla historial, hace rollback completo (atomicidad)
    monkeypatch.setattr(rp, "_open_tx_connection", lambda: FakeConn(fail_hist=True, rowcount=1))
    with pytest.raises(RuntimeError, match="HIST_FAIL"):
        rp.cambiar_estatus_solicitud("S1", "APROBADA", "U2", "u2@e.mx")
    assert "ROLLBACK" in events and "COMMIT" not in events

    # 2) Si rowcount == 0 (carrera concurrente), lanza ConcurrentTransitionError y rollback
    events.clear()
    monkeypatch.setattr(rp, "_open_tx_connection", lambda: FakeConn(fail_hist=False, rowcount=0))
    with pytest.raises(rp.ConcurrentTransitionError):
        rp.cambiar_estatus_solicitud("S1", "APROBADA", "U2", "u2@e.mx")
    assert "ROLLBACK" in events and "COMMIT" not in events


@pytest.mark.asyncio
async def test_exportar_csv_permiso_exportar_formula_injection_12_columnas_y_filtros(monkeypatch):
    checked_perms = []

    def fake_verify(user, perm_code=cm_routes.COSTOS_MARGENES_VER):
        checked_perms.append(perm_code)
        if not user.get("can_export"):
            raise HTTPException(status_code=403, detail={"error": "PERMISO_DENEGADO", "permiso_requerido": perm_code})
        return {"permitido": True}

    async def fake_scope(*args, **kwargs):
        return "6d053c22-523e-48c0-b72b-96081e2d781b", None, False, "B06EE652-0370-4267-B0A8-DA6FC39B590A"

    captured_filters = {}

    def fake_get_productos(**kw):
        captured_filters.update(kw)
        return (
            [
                {
                    "codigo": "=CMD|' /C calc'!A0",
                    "nombre": "+AGUACHILE",
                    "familia": "@ENTRADAS",
                    "subfamilia": "-FRIOS",
                    "sistema": "SoftRestaurant",
                    "precio_venta": 290.0,
                    "costo_receta": 85.0,
                    "margen_bruto_pesos": 165.0,
                    "margen_porcentaje": 66.0,
                    "tiene_receta": True,
                    "total_componentes_receta": 9,
                    "total_insumos_directos": 8,
                }
            ],
            1,
        )

    monkeypatch.setattr(cm_routes, "_verify_costos_margenes_access", fake_verify)
    monkeypatch.setattr(cm_routes, "_resolve_servidor_filtro", fake_scope)
    monkeypatch.setattr(cm_routes, "get_productos_con_costos", fake_get_productos)

    # Sin permiso EXPORTAR -> 403 fail-closed
    with pytest.raises(HTTPException) as denied:
        await cm_routes.exportar_productos_csv(current_user={"id": 10, "can_export": False}, unidad="CIENFUEGOS")
    assert denied.value.status_code == 403
    assert checked_perms[-1] == "comercial.costos_margenes_EXPORTAR"

    with pytest.raises(HTTPException) as no_permiso:
        await cm_routes.exportar_productos_csv(current_user={"can_export": False}, unidad="CIENFUEGOS", solo_validar_permiso=True)
    assert no_permiso.value.status_code == 403
    assert await cm_routes.exportar_productos_csv(current_user={"can_export": True}, unidad="CIENFUEGOS", solo_validar_permiso=True) == {"permitido": True}
    async def sin_alcance(*args, **kwargs):
        return None, None, True, None
    with monkeypatch.context() as scoped:
        scoped.setattr(cm_routes, "_resolve_servidor_filtro", sin_alcance)
        with pytest.raises(HTTPException) as no_unidad:
            await cm_routes.exportar_productos_csv(current_user={"can_export": True}, unidad="CIENFUEGOS", solo_validar_permiso=True)
        assert no_unidad.value.status_code == 403
    assert not captured_filters

    # Con permiso EXPORTAR -> 12/12 columnas, sanitizado CSV, filtros exactos
    resp = await cm_routes.exportar_productos_csv(
        current_user={"id": 8, "email": "ricardo@edarsa.com.mx", "can_export": True},
        unidad="CIENFUEGOS",
        familia="ENTRADAS",
        subfamilia="FRIOS",
        busqueda="AGUACHILE",
        sistema="SoftRestaurant",
        solo_con_receta=True,
        margen_bajo=False,
        incluir_inactivos=False,
    )
    chunks = []
    async for chunk in resp.body_iterator:
        chunks.append(chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk)
    raw_csv = "".join(chunks).lstrip("\ufeff")
    rows = list(csv.DictReader(io.StringIO(raw_csv)))
    assert len(rows) == 1
    assert len(rows[0]) == 12
    assert rows[0]["Código"].startswith("'=CMD")
    assert rows[0]["Nombre"].startswith("'+AGUACHILE")
    assert rows[0]["Familia"].startswith("'@ENTRADAS")
    assert rows[0]["SubFamilia"].startswith("'-FRIOS")
    assert captured_filters["subfamilia"] == "FRIOS"
    assert captured_filters["busqueda"] == "AGUACHILE"
    assert captured_filters["solo_con_receta"] is True
    assert captured_filters["incluir_inactivos"] is False
