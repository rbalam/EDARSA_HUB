"""Pruebas herméticas de contrato para Inventarios Físicos M5-C Macrolote 1 (Backend).

Valida en memoria (cero SQL compartido, cero LIVE, cero Producción):
- Separación estricta de Compras_Inventarios_Fisicos_*_Stage y SyncRuns (solo sync POS).
- Contrato de sesiones recuperables por unidad + almacén e idempotencia de creación.
- Captura provisional con cantidad cero (0.0), conversión de unidad/presentación y client_event_id.
- Reconteos auditables con delta, rondas y trazabilidad.
- Concurrencia optimista (expected_version -> 409 estructurado) e idempotencia ante replay/conflicto.
- Cierre autorizado con Segregación de Funciones (SoD) y preservación de Compras_Inventarios_Fisicos_Sync.
- RBAC fail-closed en rutas FastAPI sin duplicar handoffs SEC_RBAC.
"""

from __future__ import annotations

import copy
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence

for _k, _v in (
    ("EDARSAHUB_SQL_HOST", "127.0.0.1"),
    ("EDARSAHUB_SQL_PORT", "1433"),
    ("EDARSAHUB_SQL_DATABASE", "SYNTHETIC_HERMETIC_LAB"),
    ("EDARSAHUB_SQL_USER", "SYNTHETIC_HERMETIC_USER"),
    ("EDARSAHUB_SQL_PASSWORD", "SYNTHETIC_HERMETIC_PASS"),
    ("JWT_SECRET", "SYNTHETIC_HERMETIC_TEST_SECRET_DO_NOT_USE_IN_PROD"),
):
    os.environ.setdefault(_k, _v)

import pytest

from modules.fase2_operativo.repositories.captura_movil_repository import (
    CANONICAL_PROVISIONAL_TABLE,
    FORBIDDEN_HUMAN_WRITE_TABLES,
    LINKED_SEC_RBAC_HANDOFFS,
    CapturaRepositoryError,
    assert_not_sync_staging_table,
)
from modules.fase2_operativo.router import router_fase2_operativo
from modules.fase2_operativo.schemas.captura_movil import (
    CancelarSesionCapturaRequest,
    CapturaItemRequest,
    CerrarSesionCapturaRequest,
    ConciliarM4Request,
    CrearSesionCapturaRequest,
    EstadoSesionCaptura,
    LineaTeoricaM4,
    ReconteoItemRequest,
)
from modules.fase2_operativo.services.captura_movil_service import (
    CapturaMovilError,
    CapturaMovilService,
    ConflictoConcurrenciaError,
    IdempotenciaConflictoError,
    SegregacionFuncionesError,
)


class InMemoryCapturaRepository:
    """Repositorio hermético en memoria para pruebas sin SQL compartido."""

    def __init__(self, fail_next_save: bool = False) -> None:
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.fail_next_save = fail_next_save
        self.save_calls = 0

    async def guardar_sesion(
        self,
        session_doc: Dict[str, Any],
        *,
        auth_context: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        self.save_calls += 1
        if self.fail_next_save:
            self.fail_next_save = False
            raise RuntimeError("Simulated SQL failure")
        stored = copy.deepcopy(session_doc)
        self.sessions[stored["sesion_id"]] = stored
        return copy.deepcopy(stored)

    async def obtener_sesion(self, sesion_id: str) -> Optional[Dict[str, Any]]:
        doc = self.sessions.get(sesion_id)
        return copy.deepcopy(doc) if doc else None

    async def listar_sesiones(
        self,
        *,
        unidad_negocio_pks: Optional[Sequence[str]] = None,
        almacen_id: Optional[str] = None,
        estados: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        results = []
        for doc in self.sessions.values():
            if unidad_negocio_pks is not None and doc["unidad_negocio_pk"] not in unidad_negocio_pks:
                continue
            if almacen_id and doc["almacen_id"] != almacen_id:
                continue
            if estados and doc["estado"] not in estados:
                continue
            results.append(copy.deepcopy(doc))
        return results


UNIDAD_ORIGEN = {
    "unidad_negocio_pk": "UNI-ORIGEN-01",
    "empresa_id": "EMP-1",
    "codigo": "ORIGEN",
    "nombre": "Restaurante Origen",
    "server_id": "srv-mpro-shared",
    "sucursal_origen_id": "0023",
}


def test_sync_staging_tables_are_forbidden_for_human_capture():
    """Verifica que Compras_Inventarios_Fisicos_*_Stage y SyncRuns NO se reutilizan para captura humana."""
    for table in (
        "Compras_Inventarios_Fisicos_SyncRuns",
        "Compras_Inventarios_Fisicos_Stage",
        "Compras_Inventarios_Fisicos_Detalle_Stage",
        "Compras_Inventarios_Fisicos_Sync",
        "Compras_Inventarios_Fisicos_Detalle_Sync",
    ):
        assert table in FORBIDDEN_HUMAN_WRITE_TABLES
        with pytest.raises(CapturaRepositoryError, match="FORBIDDEN_SYNC_TABLE_WRITE"):
            assert_not_sync_staging_table(f"dbo.{table}")

    assert CANONICAL_PROVISIONAL_TABLE == "dbo.Auditoria_Inventario_Provisional"
    assert_not_sync_staging_table(CANONICAL_PROVISIONAL_TABLE)
    assert "HO-INVENTARIOSFIS-SECRBAC-197B30B799696967" in LINKED_SEC_RBAC_HANDOFFS
    assert "HO-INVENTARIOSFIS-SECRBAC-E61B83B9ABB01467" in LINKED_SEC_RBAC_HANDOFFS


def test_captura_movil_router_mounted_and_states_fit_sql_varchar20():
    """Verifica montaje bajo /captura-movil y que todos los estados quepan en VARCHAR(20)."""
    paths = {getattr(route, "path", "") for route in router_fase2_operativo.routes}
    assert "/captura-movil/almacenes" in paths
    assert "/captura-movil/productos" in paths
    assert "/captura-movil/sesiones" in paths
    assert "/captura-movil/sesiones/{sesion_id}/capturas" in paths
    assert "/captura-movil/sesiones/{sesion_id}/reconteos" in paths
    assert "/captura-movil/sesiones/{sesion_id}/cerrar" in paths
    assert "/captura-movil/sesiones/{sesion_id}/conciliar-m4" in paths
    for estado in EstadoSesionCaptura:
        assert len(estado.value) <= 20


@pytest.mark.asyncio
async def test_session_lifecycle_idempotency_uom_zero_recount_sod_and_m4_reconciliation():
    """Ciclo completo M5-C: apertura/recuperación, cantidad 0, conversión caja->pza, reconteo, 409, SoD y M4."""
    repo = InMemoryCapturaRepository()
    svc = CapturaMovilService(repository=repo)

    # 1. Crear sesión
    created = await svc.crear_o_recuperar_sesion(
        CrearSesionCapturaRequest(
            unidad_ref="UNI-ORIGEN-01",
            almacen_id="ALM-BAR",
            almacen_nombre="Barra Principal",
            idempotency_key="open-origen-bar-001",
            dispositivo_id="MOB-01",
        ),
        unidad_meta=UNIDAD_ORIGEN,
        actor_id="USR-CAP-1",
        actor_sql_id=101,
        actor_email="capturador@edarsa.com.mx",
        catalogo_total_skus=2,
    )
    assert created["recovered"] is False
    assert created["idempotent_replay"] is False
    sesion = created["sesion"]
    sid = sesion["sesion_id"]
    assert sesion["version"] == 1
    assert sesion["storage_contract"]["sync_staging_reused_for_human_capture"] is False

    # 2. Replay idempotente + recuperación activa con otra clave
    replayed = await svc.crear_o_recuperar_sesion(
        CrearSesionCapturaRequest(
            unidad_ref="UNI-ORIGEN-01",
            almacen_id="ALM-BAR",
            idempotency_key="open-origen-bar-001",
        ),
        unidad_meta=UNIDAD_ORIGEN,
        actor_id="USR-CAP-1",
        actor_sql_id=101,
        actor_email="capturador@edarsa.com.mx",
    )
    assert replayed["idempotent_replay"] is True
    assert replayed["sesion"]["sesion_id"] == sid

    recovered = await svc.crear_o_recuperar_sesion(
        CrearSesionCapturaRequest(
            unidad_ref="UNI-ORIGEN-01",
            almacen_id="ALM-BAR",
            idempotency_key="open-origen-bar-002",
            recuperar_activa=True,
        ),
        unidad_meta=UNIDAD_ORIGEN,
        actor_id="USR-CAP-1",
        actor_sql_id=101,
        actor_email="capturador@edarsa.com.mx",
    )
    assert recovered["recovered"] is True
    assert recovered["sesion"]["sesion_id"] == sid

    # 3. Captura provisional: 2 cajas (x24 pzas = 48 pzas) + 1 SKU con cantidad 0 válida
    cap1 = await svc.registrar_captura_items(
        sid,
        [
            CapturaItemRequest(
                client_event_id="evt-sku-cerveza-01",
                codigo_producto="SKU-CERV-01",
                nombre_producto="Cerveza Clara",
                cantidad=2.0,
                unidad_captura="CAJA",
                unidad_base="PZA",
                factor_conversion=24.0,
                es_presentacion=True,
                costo_unitario=18.5,
                requiere_reconteo=True,
            ),
            CapturaItemRequest(
                client_event_id="evt-sku-cero-01",
                codigo_producto="SKU-LIMA-00",
                nombre_producto="Limón Fresco",
                cantidad=0.0,
                unidad_captura="KG",
                unidad_base="KG",
                factor_conversion=1.0,
                costo_unitario=32.0,
            ),
        ],
        expected_version=1,
        actor_id="USR-CAP-1",
        actor_sql_id=101,
        actor_email="capturador@edarsa.com.mx",
    )
    assert cap1["applied_count"] == 2
    assert cap1["sesion"]["version"] == 2
    assert cap1["sesion"]["partidas"]["SKU-CERV-01"]["cantidad_base"] == 48.0
    assert cap1["sesion"]["partidas"]["SKU-LIMA-00"]["cantidad_base"] == 0.0
    assert cap1["sesion"]["avance"]["skus_cantidad_cero"] == 1
    assert cap1["sesion"]["avance"]["reconteos_pendientes"] == 1
    assert cap1["sesion"]["estado"] == EstadoSesionCaptura.EN_RECONTEO.value

    # 4. Replay idempotente exacto no duplica ni incrementa versión
    cap_replay = await svc.registrar_captura_items(
        sid,
        [
            CapturaItemRequest(
                client_event_id="evt-sku-cerveza-01",
                codigo_producto="SKU-CERV-01",
                nombre_producto="Cerveza Clara",
                cantidad=2.0,
                unidad_captura="CAJA",
                unidad_base="PZA",
                factor_conversion=24.0,
            )
        ],
        expected_version=1,
        actor_id="USR-CAP-1",
        actor_sql_id=101,
        actor_email="capturador@edarsa.com.mx",
    )
    assert cap_replay["idempotent_replay"] is True
    assert cap_replay["sesion"]["version"] == 2

    # 5. Mismo client_event_id con payload distinto -> 409 IDEMPOTENCY_PAYLOAD_MISMATCH
    with pytest.raises(IdempotenciaConflictoError):
        await svc.registrar_captura_items(
            sid,
            [
                CapturaItemRequest(
                    client_event_id="evt-sku-cerveza-01",
                    codigo_producto="SKU-CERV-01",
                    cantidad=5.0,
                    unidad_captura="CAJA",
                    unidad_base="PZA",
                    factor_conversion=24.0,
                )
            ],
            expected_version=2,
            actor_id="USR-CAP-1",
            actor_sql_id=101,
            actor_email="capturador@edarsa.com.mx",
        )

    # 6. Conflicto optimista de versión -> 409 con server_version y resolution_options
    with pytest.raises(ConflictoConcurrenciaError) as exc_conf:
        await svc.registrar_captura_items(
            sid,
            [
                CapturaItemRequest(
                    client_event_id="evt-stale-version-99",
                    codigo_producto="SKU-CERV-01",
                    cantidad=3.0,
                    unidad_captura="CAJA",
                    unidad_base="PZA",
                    factor_conversion=24.0,
                )
            ],
            expected_version=1,
            actor_id="USR-CAP-2",
            actor_sql_id=102,
            actor_email="segundo@edarsa.com.mx",
        )
    assert exc_conf.value.status_code == 409
    assert exc_conf.value.detail["server_version"] == 2
    assert "SUBMIT_RECOUNT" in exc_conf.value.detail["resolution_options"]

    # 7. No permite cierre mientras exista reconteo pendiente
    with pytest.raises(CapturaMovilError) as exc_rec:
        await svc.cerrar_sesion_autorizada(
            sid,
            CerrarSesionCapturaRequest(
                expected_version=2,
                comentario_cierre="Intento de cierre con reconteo pendiente",
                idempotency_key="close-001",
            ),
            actor_id="USR-AUD-9",
            actor_sql_id=909,
            actor_email="auditor@edarsa.com.mx",
        )
    assert exc_rec.value.code == "RECONTEOS_PENDIENTES"

    # 8. Ejecutar reconteo auditable (resuelve alerta)
    recounted = await svc.registrar_reconteo(
        sid,
        ReconteoItemRequest(
            client_event_id="evt-recount-cerv-02",
            codigo_producto="SKU-CERV-01",
            cantidad_reconteo=46.0,
            unidad_captura="PZA",
            unidad_base="PZA",
            factor_conversion=1.0,
            motivo="Se verificaron 2 piezas rotas en barra durante segundo conteo",
            expected_version=2,
        ),
        actor_id="USR-CAP-2",
        actor_sql_id=102,
        actor_email="segundo@edarsa.com.mx",
    )
    assert recounted["reconteo"]["ronda"] == 2
    assert recounted["reconteo"]["delta_base"] == -2.0
    assert recounted["sesion"]["version"] == 3
    assert recounted["sesion"]["avance"]["reconteos_pendientes"] == 0

    # 9. SoD bloquea autocierre por capturador o recontador
    with pytest.raises(SegregacionFuncionesError):
        await svc.cerrar_sesion_autorizada(
            sid,
            CerrarSesionCapturaRequest(
                expected_version=3,
                comentario_cierre="Intentando autorizar mi propio conteo",
                idempotency_key="close-sod-fail",
            ),
            actor_id="USR-CAP-1",
            actor_sql_id=101,
            actor_email="capturador@edarsa.com.mx",
        )

    # 10. Cierre autorizado por auditor independiente
    closed = await svc.cerrar_sesion_autorizada(
        sid,
        CerrarSesionCapturaRequest(
            expected_version=3,
            comentario_cierre="Conteo físico validado contra bitácora de almacén",
            idempotency_key="close-auth-001",
        ),
        actor_id="USR-AUD-9",
        actor_sql_id=909,
        actor_email="auditor@edarsa.com.mx",
    )
    assert closed["sesion"]["estado"] == EstadoSesionCaptura.CERRADA.value
    assert closed["sesion"]["cierre"]["sobrescribe_sync_canonico"] is False
    assert closed["sesion"]["version"] == 4

    # 11. Conciliación con M4 (SKU 0 preservado y fórmula exacta)
    conc = await svc.conciliar_con_m4(
        sid,
        ConciliarM4Request(
            expected_version=4,
            workflow_id="WF-M4-2026-01",
            lineas_teoricas=[
                LineaTeoricaM4(
                    codigo_producto="SKU-CERV-01",
                    nombre_producto="Cerveza Clara",
                    unidad_base="PZA",
                    inv_inicial=30.0,
                    entradas=40.0,
                    salidas=2.0,
                    consumo=18.0,
                    costo_unitario=18.5,
                ),
                LineaTeoricaM4(
                    codigo_producto="SKU-LIMA-00",
                    nombre_producto="Limón Fresco",
                    unidad_base="KG",
                    inv_inicial=5.0,
                    entradas=0.0,
                    salidas=0.0,
                    consumo=2.0,
                    costo_unitario=32.0,
                ),
            ],
        ),
        actor_id="USR-AUD-9",
        actor_sql_id=909,
        actor_email="auditor@edarsa.com.mx",
    )
    by_sku = {d["codigo_producto"]: d for d in conc["conciliacion"]["diferencias"]}
    # Teórico CERV = 30 + 40 - 2 - 18 = 50; físico = 46 -> diff = -4
    assert by_sku["SKU-CERV-01"]["diferencia_cantidad"] == -4.0
    assert by_sku["SKU-CERV-01"]["diferencia_valor_mxn"] == -74.0
    # Teórico LIMA = 5 - 2 = 3; físico = 0 (preservado) -> diff = -3
    assert by_sku["SKU-LIMA-00"]["inventario_fisico_provisional_base"] == 0.0
    assert by_sku["SKU-LIMA-00"]["diferencia_cantidad"] == -3.0
    assert by_sku["SKU-LIMA-00"]["diferencia_valor_mxn"] == -96.0
    assert conc["conciliacion"]["preserva_sync_canonico"] is True
    assert conc["sesion"]["estado"] == EstadoSesionCaptura.CONCILIADA.value


@pytest.mark.asyncio
async def test_cancel_and_persistence_rollback():
    """Valida cancelación limpia y preservación de estado ante error de persistencia."""
    repo = InMemoryCapturaRepository()
    svc = CapturaMovilService(repository=repo)
    res = await svc.crear_o_recuperar_sesion(
        CrearSesionCapturaRequest(
            unidad_ref="UNI-ORIGEN-01",
            almacen_id="ALM-COC",
            idempotency_key="open-cancel-01",
        ),
        unidad_meta=UNIDAD_ORIGEN,
        actor_id="USR-CAP-1",
        actor_sql_id=101,
        actor_email="capturador@edarsa.com.mx",
    )
    sid = res["sesion"]["sesion_id"]

    repo.fail_next_save = True
    with pytest.raises(CapturaMovilError) as exc_err:
        await svc.registrar_captura_items(
            sid,
            [
                CapturaItemRequest(
                    client_event_id="evt-fail-01",
                    codigo_producto="SKU-FAIL",
                    cantidad=4.0,
                    unidad_captura="PZA",
                    unidad_base="PZA",
                    factor_conversion=1.0,
                )
            ],
            expected_version=1,
            actor_id="USR-CAP-1",
            actor_sql_id=101,
            actor_email="capturador@edarsa.com.mx",
        )
    assert exc_err.value.code == "PERSISTENCE_ROLLBACK"
    still_v1 = await svc.obtener_sesion(sid)
    assert still_v1["version"] == 1
    assert still_v1["partidas"] == {}

    cancelled = await svc.cancelar_sesion(
        sid,
        CancelarSesionCapturaRequest(
            expected_version=1,
            motivo="Almacén seleccionado por error antes de iniciar conteo",
        ),
        actor_id="USR-CAP-1",
        actor_sql_id=101,
        actor_email="capturador@edarsa.com.mx",
    )
    assert cancelled["sesion"]["estado"] == EstadoSesionCaptura.CANCELADA.value
