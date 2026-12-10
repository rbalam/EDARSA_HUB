"""Servicio de aplicacion P0-R3 — Flujo Nativo E2E de COMPRAS.

Orquesta sobre estructuras SQL verificadas (0 DDL, 0 Mongo, 0 LIVE):
  0. CATALOGOS & BANDEJAS PERSISTENTES POR ROL (obtener_catalogos, listar_bandejas, obtener_expediente)
  1. PEDIDO (crear_pedido)
  2. AUDITORIA (ConsumoRecetaService + AutomatizacionComprasService + FRENTE3 policy_rules)
     + PRESUPUESTO JERARQUICO MULTIEMPRESA -> POR_AUTORIZAR (auditar_y_evaluar_presupuesto)
  3. AUTORIZACION CANONICA SQL FAIL-CLOSED + SoD + REVALIDACION ATOMICA (resolver_autorizacion_pedido)
  4. ORDEN DE COMPRA (emitir_orden_compra -> estado AUTORIZADA)
  5. ENVIO PORTAL DE PROVEEDORES CON ACUSE VERIFICADO (confirmar_envio_portal_proveedor -> estado ENVIADA)
  6. RECEPCION PARCIAL + MOVIMIENTO DE INVENTARIO ATOMICO + VALUACION CANONICA (registrar_recepcion_parcial)
  7. CANCELACION Y RECUPERACION CON PERSISTENCIA DE LINEAS (cancelar_pedido, cancelar_orden_pendiente, recuperar_pedido_rechazado)
  8. TRAZABILIDAD SQL PERSISTENTE (consultar_trazabilidad_expediente)

No toca Tablajeria (delegada via HO-COMPRAS-TABLAJERIA-34B9E128B526AB35).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Mapping, Optional, Sequence

from core.rbac_sql.runtime import (
    can_access_empresa_sql,
    can_access_unidad_sql,
    get_permission_scope_by_code_sql,
)

from .access import (
    COMPRAS_NATIVO_ROLE_PERMISSIONS,
    COMPRAS_NATIVO_VER,
    COMPRAS_OC_EMITIR,
    COMPRAS_OC_ENVIAR,
    COMPRAS_PEDIDO_AUDITAR,
    COMPRAS_PEDIDO_AUTORIZAR,
    COMPRAS_PEDIDO_SOLICITAR,
    COMPRAS_RECEPCION_REGISTRAR,
    is_invoicing_only_permission,
)
from .native_e2e_contracts import (
    AcusePortalProveedorVerificado,
    AuditoriaPresupuestoRequest,
    CERTIFICACION_ALCANCE_DISCLAIMER,
    CancelarDocumentoRequest,
    ConsumoDiarioResuelto,
    DEFAULT_DIAS_COBERTURA_MAX,
    EmitirOrdenCompraRequest,
    EnviarOrdenPortalProveedorRequest,
    EstatusOrdenCompra,
    EstatusPedidoCompra,
    EstatusRecepcionCompra,
    EvaluacionPresupuestoJerarquico,
    EventoTrazabilidadCompra,
    ExcepcionPoliticaCompra,
    ExistenciaInventarioRecord,
    LineaOrdenRecord,
    LineaPedidoRecord,
    LineaRecepcionRecord,
    MovimientoInventarioRecord,
    NodoPresupuestoJerarquico,
    OrdenCompraRecord,
    PedidoCompraCreate,
    PedidoCompraRecord,
    ProductoCatalogoInfo,
    RecepcionCompraRecord,
    RecuperarPedidoRechazadoRequest,
    RegistrarRecepcionParcialRequest,
    RegistroIdempotenciaCompra,
    ResolverAutorizacionPedidoRequest,
    TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO,
    q2,
    q4,
)
from .native_e2e_repository import (
    ComprasNativoRepositoryProtocol,
    ComprasNativoSQLRepository,
    ConflictoConcurrenciaRowVerError,
)
from .policy_rules import (
    ContextoOperativoCompra as Frente3ContextoOperativoCompra,
    ErrorAutorizacionCompra as Frente3ErrorAutorizacionCompra,
    LineaEvaluacionCompra as Frente3LineaEvaluacionCompra,
    MAX_DIAS_COBERTURA_CANONICO as FRENTE3_MAX_DIAS_COBERTURA,
    PresupuestoCanonicoContexto as Frente3PresupuestoCanonicoContexto,
    RegistroAutorizacionCanonicaSQL as Frente3RegistroAutorizacionSQL,
    TrazabilidadAutorizacionCompra as Frente3TrazabilidadAutorizacion,
    evaluar_politica_compra as frente3_evaluar_politica_compra,
    validar_autorizacion_canonica_compra as frente3_validar_autorizacion_canonica,
)

# Integracion defensiva y sin duplicacion con servicios canonicos existentes (FRENTE3 / Core / Fase2)
try:
    from core.consumo_receta_service import ConsumoRecetaService as _CanonicalConsumoRecetaService
except Exception:  # pragma: no cover
    _CanonicalConsumoRecetaService = None

try:
    from modules.fase2_operativo.services.automatizacion_compras_service import (
        AutomatizacionComprasService as _CanonicalAutomatizacionComprasService,
    )
except Exception:  # pragma: no cover
    _CanonicalAutomatizacionComprasService = None

try:
    from . import policy_rules as _frente3_policy_rules
except Exception:  # pragma: no cover
    _frente3_policy_rules = None


# Permisos diferenciados por funcion operativa (NUNCA COMPRAS_FACT_*)
PERM_COMPRAS_VER = COMPRAS_NATIVO_VER
PERM_COMPRAS_SOLICITAR = COMPRAS_PEDIDO_SOLICITAR
PERM_COMPRAS_AUDITAR = COMPRAS_PEDIDO_AUDITAR
PERM_COMPRAS_AUTORIZAR = COMPRAS_PEDIDO_AUTORIZAR
PERM_COMPRAS_EMITIR_OC = COMPRAS_OC_EMITIR
PERM_COMPRAS_ENVIAR_OC = COMPRAS_OC_ENVIAR
PERM_COMPRAS_RECIBIR = COMPRAS_RECEPCION_REGISTRAR


class ErrorPoliticaComprasNativo(PermissionError):
    def __init__(self, codigo: str, detalle: str = ""):
        self.codigo = codigo
        super().__init__(f"{codigo}: {detalle}" if detalle else codigo)


class ErrorDominioComprasNativo(ValueError):
    def __init__(self, codigo: str, detalle: str = ""):
        self.codigo = codigo
        super().__init__(f"{codigo}: {detalle}" if detalle else codigo)


class ErrorIdempotenciaComprasNativo(ErrorDominioComprasNativo):
    pass


@dataclass(frozen=True)
class ResultadoAuditoriaPedido:
    pedido: PedidoCompraRecord
    cobertura_ok: bool
    presupuesto_ok: bool
    bloqueos: tuple[str, ...]
    evaluacion_presupuesto: Optional[EvaluacionPresupuestoJerarquico]
    detalle_cobertura: tuple[dict[str, Any], ...]
    servicios_integrados: tuple[str, ...] = ()

    @property
    def presupuesto_snapshot(self) -> Optional[NodoPresupuestoJerarquico]:
        if self.evaluacion_presupuesto and self.evaluacion_presupuesto.nodos:
            return self.evaluacion_presupuesto.nodos[0]
        return None


@dataclass(frozen=True)
class ResultadoRecepcionEInventario:
    orden: OrdenCompraRecord
    recepcion: RecepcionCompraRecord
    movimiento_inventario: Optional[MovimientoInventarioRecord]
    existencias_actualizadas: tuple[ExistenciaInventarioRecord, ...]
    idempotente_reutilizada: bool = False


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _folio(prefijo: str, now: datetime) -> str:
    return f"{prefijo}-{now.strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"


def _fingerprint(data: Mapping[str, Any]) -> str:
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _resolver_usuario_id(current_user: Mapping[str, Any]) -> int:
    if not isinstance(current_user, Mapping):
        raise ErrorPoliticaComprasNativo("IDENTIDAD_SQL_INVALIDA")
    raw = current_user.get("_sql_usuario_id") or current_user.get("UsuarioID") or current_user.get("usuario_id")
    if isinstance(raw, bool):
        raise ErrorPoliticaComprasNativo("IDENTIDAD_SQL_INVALIDA")
    try:
        uid = int(raw)
    except (TypeError, ValueError) as exc:
        raise ErrorPoliticaComprasNativo("IDENTIDAD_SQL_INVALIDA") from exc
    if uid <= 0:
        raise ErrorPoliticaComprasNativo("IDENTIDAD_SQL_INVALIDA")
    return uid


class ComprasNativoE2EService:
    """Orquestador E2E nativo R2 para Compras P0."""

    def __init__(
        self,
        *,
        repositorio: Optional[ComprasNativoRepositoryProtocol] = None,
        permission_resolver: Optional[Callable[[int, str], Optional[Mapping[str, Any]]]] = None,
        scope_checker: Optional[Callable[[int, int, str], bool]] = None,
        almacen_scope_checker: Optional[Callable[[int, int, str, int], bool]] = None,
        consumo_diario_resolver: Optional[Callable[[str, int], Optional[ConsumoDiarioResuelto]]] = None,
        automatizacion_compras_service: Optional[Any] = None,
        consumo_receta_service: Optional[Any] = None,
        portal_acuse_verifier: Optional[Callable[..., Optional[AcusePortalProveedorVerificado]]] = None,
    ):
        self._repo: ComprasNativoRepositoryProtocol = repositorio or ComprasNativoSQLRepository()
        self._perm_resolver = permission_resolver or get_permission_scope_by_code_sql
        self._scope_checker = scope_checker
        self._almacen_scope_checker = almacen_scope_checker
        self._consumo_diario_resolver = consumo_diario_resolver
        self._auto_compras_svc = automatizacion_compras_service
        self._consumo_receta_svc = consumo_receta_service or _CanonicalConsumoRecetaService
        self._portal_acuse_verifier = portal_acuse_verifier

    # ------------------------------------------------------------------
    # RBAC diferenciado y aislamiento estricto empresa/unidad/almacen
    # ------------------------------------------------------------------

    def _tiene_permiso(self, uid: int, permiso_codigo: str) -> Optional[Mapping[str, Any]]:
        if is_invoicing_only_permission(permiso_codigo):
            raise ErrorPoliticaComprasNativo(
                "PERMISO_FACTURACION_NO_VALIDO_PARA_COMPRAS_NATIVO",
                permiso_codigo,
            )
        perm = self._perm_resolver(uid, permiso_codigo)
        if not isinstance(perm, Mapping) or perm.get("permitido") not in (True, 1):
            return None
        return perm

    def _verificar_alcance_almacen(
        self,
        uid: int,
        *,
        empresa_id: int,
        unidad_negocio_pk: str,
        almacen_id: int,
        restriccion: bool,
    ) -> None:
        alm = self._repo.obtener_almacen(almacen_id)
        if alm is None or not alm.activo:
            raise ErrorPoliticaComprasNativo("ALCANCE_ALMACEN_INCONSISTENTE", f"Almacen {almacen_id} inexistente o inactivo.")
        if alm.empresa_id != empresa_id or not alm.unidad_negocio_pk or alm.unidad_negocio_pk.casefold() != unidad_negocio_pk.casefold():
            raise ErrorPoliticaComprasNativo(
                "ALCANCE_ALMACEN_INCONSISTENTE",
                f"Almacen {almacen_id} no pertenece a empresa={empresa_id}/unidad={unidad_negocio_pk}.",
            )
        if not restriccion:
            return
        try:
            if self._almacen_scope_checker is not None:
                ok_alm = bool(self._almacen_scope_checker(uid, empresa_id, unidad_negocio_pk, almacen_id))
            else:
                ok_alm = bool(
                    self._repo.usuario_tiene_acceso_almacen(
                        usuario_id=uid,
                        empresa_id=empresa_id,
                        unidad_negocio_pk=unidad_negocio_pk,
                        almacen_id=almacen_id,
                    )
                )
        except Exception as exc:
            raise ErrorPoliticaComprasNativo("ALCANCE_ALMACEN_NO_VERIFICABLE", str(exc)) from exc
        if not ok_alm:
            raise ErrorPoliticaComprasNativo(
                "ALCANCE_ALMACEN_DENEGADO",
                f"Usuario {uid} sin acceso al almacen={almacen_id}.",
            )

    def _verificar_rbac_y_alcance(
        self,
        current_user: Mapping[str, Any],
        *,
        permiso_codigo: str,
        empresa_id: int,
        unidad_negocio_pk: str,
        almacen_id: Optional[int] = None,
    ) -> int:
        uid = _resolver_usuario_id(current_user)
        perm = self._tiene_permiso(uid, permiso_codigo)
        if perm is None:
            raise ErrorPoliticaComprasNativo("PERMISO_DENEGADO", permiso_codigo)

        restriccion = bool(perm.get("restriccion_sucursal", True))
        if restriccion:
            try:
                if self._scope_checker is not None:
                    ok = bool(self._scope_checker(uid, empresa_id, unidad_negocio_pk))
                else:
                    ok = bool(can_access_empresa_sql(uid, empresa_id) and can_access_unidad_sql(uid, unidad_negocio_pk))
            except Exception as exc:
                raise ErrorPoliticaComprasNativo("ALCANCE_EMPRESA_UNIDAD_NO_VERIFICABLE", str(exc)) from exc
            if not ok:
                raise ErrorPoliticaComprasNativo(
                    "ALCANCE_EMPRESA_UNIDAD_DENEGADO",
                    f"Usuario {uid} sin acceso a empresa={empresa_id}/unidad={unidad_negocio_pk}.",
                )
        if almacen_id is not None:
            self._verificar_alcance_almacen(
                uid,
                empresa_id=empresa_id,
                unidad_negocio_pk=unidad_negocio_pk,
                almacen_id=almacen_id,
                restriccion=restriccion,
            )
        return uid

    def obtener_permisos_efectivos(self, current_user: Mapping[str, Any]) -> dict[str, bool]:
        uid = _resolver_usuario_id(current_user)
        out: dict[str, bool] = {}
        for rol, code in COMPRAS_NATIVO_ROLE_PERMISSIONS.items():
            out[rol] = self._tiene_permiso(uid, code) is not None
        return out

    def _calcular_acciones_permitidas(
        self,
        *,
        uid: int,
        permisos: Mapping[str, bool],
        pedido: PedidoCompraRecord,
        orden: Optional[OrdenCompraRecord] = None,
    ) -> list[str]:
        acciones: list[str] = []
        if pedido.estatus_id == EstatusPedidoCompra.BORRADOR:
            if permisos.get("auditor"):
                acciones.append("AUDITAR_PRESUPUESTO")
            if permisos.get("solicitante"):
                acciones.append("CANCELAR_PEDIDO")
        elif pedido.estatus_id == EstatusPedidoCompra.POR_AUTORIZAR:
            if permisos.get("autorizador") and uid != pedido.solicitante_usuario_id:
                acciones.append("AUTORIZAR_PEDIDO")
                acciones.append("RECHAZAR_PEDIDO")
            if permisos.get("solicitante"):
                acciones.append("CANCELAR_PEDIDO")
        elif pedido.estatus_id == EstatusPedidoCompra.RECHAZADO:
            if permisos.get("solicitante") and uid == pedido.solicitante_usuario_id:
                acciones.append("RECUPERAR_PEDIDO")
                acciones.append("CANCELAR_PEDIDO")
        elif pedido.estatus_id == EstatusPedidoCompra.AUTORIZADO and orden is None:
            if permisos.get("comprador"):
                acciones.append("EMITIR_ORDEN_COMPRA")

        if orden is not None:
            if orden.estatus_id == EstatusOrdenCompra.AUTORIZADA and permisos.get("envio_portal"):
                acciones.append("CONFIRMAR_ENVIO_PORTAL")
            if orden.estatus_id in (
                EstatusOrdenCompra.AUTORIZADA,
                EstatusOrdenCompra.ENVIADA,
                EstatusOrdenCompra.SURTIDO_PARCIAL,
            ):
                if permisos.get("almacenista") and (
                    pedido.autorizador_usuario_id is None or uid != pedido.autorizador_usuario_id
                ):
                    acciones.append("REGISTRAR_RECEPCION")
                if permisos.get("comprador"):
                    acciones.append("CANCELAR_SALDO_PENDIENTE_OC")
        return acciones

    # ------------------------------------------------------------------
    # 0. CATALOGOS CANONICOS, BANDEJAS PERSISTENTES Y EXPEDIENTE
    # ------------------------------------------------------------------

    def obtener_catalogos(
        self,
        *,
        empresa_id: int,
        unidad_negocio_pk: str,
        current_user: Mapping[str, Any],
    ) -> dict[str, Any]:
        self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_VER,
            empresa_id=empresa_id,
            unidad_negocio_pk=unidad_negocio_pk,
        )
        datos = self._repo.listar_catalogos_operativos(empresa_id=empresa_id, unidad_negocio_pk=unidad_negocio_pk)
        return {
            **datos,
            "permisos_efectivos": self.obtener_permisos_efectivos(current_user),
            "politica_cobertura_max_dias": (
                getattr(_frente3_policy_rules, "MAX_DIAS_COBERTURA_CANONICO", DEFAULT_DIAS_COBERTURA_MAX)
                if _frente3_policy_rules is not None
                else DEFAULT_DIAS_COBERTURA_MAX
            ),
            "certification_disclaimer": CERTIFICACION_ALCANCE_DISCLAIMER,
        }

    def listar_bandejas(
        self,
        *,
        empresa_id: int,
        unidad_negocio_pk: str,
        current_user: Mapping[str, Any],
    ) -> dict[str, Any]:
        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_VER,
            empresa_id=empresa_id,
            unidad_negocio_pk=unidad_negocio_pk,
        )
        permisos = self.obtener_permisos_efectivos(current_user)
        pedidos = self._repo.listar_pedidos_por_alcance(empresa_id=empresa_id, unidad_negocio_pk=unidad_negocio_pk)
        ordenes = self._repo.listar_ordenes_por_alcance(empresa_id=empresa_id, unidad_negocio_pk=unidad_negocio_pk)
        orden_por_pedido = {o.pedido_compra_id: o for o in ordenes}

        bandejas: dict[str, list[dict[str, Any]]] = {
            "solicitudes": [],
            "auditoria": [],
            "autorizacion": [],
            "ordenes_compra": [],
            "recepciones": [],
            "incidencias": [],
            "expedientes": [],
        }

        for ped in pedidos:
            try:
                self._verificar_rbac_y_alcance(
                    current_user,
                    permiso_codigo=PERM_COMPRAS_VER,
                    empresa_id=ped.empresa_id,
                    unidad_negocio_pk=ped.unidad_negocio_pk,
                    almacen_id=ped.almacen_id,
                )
            except ErrorPoliticaComprasNativo:
                continue
            oc = orden_por_pedido.get(ped.pedido_compra_id)
            recs = self._repo.listar_recepciones_por_orden(oc.orden_compra_id) if oc else []
            acciones = self._calcular_acciones_permitidas(uid=uid, permisos=permisos, pedido=ped, orden=oc)
            resumen = {
                "pedido_compra_id": ped.pedido_compra_id,
                "folio_pedido": ped.folio_pedido,
                "estatus_pedido": ped.estatus_id.name,
                "almacen_nombre": ped.almacen_nombre or f"Almacen {ped.almacen_id}",
                "proveedor_nombre": ped.proveedor_nombre or f"Proveedor {ped.proveedor_sugerido_id}",
                "moneda_codigo": ped.moneda_codigo or str(ped.moneda_id),
                "total": str(ped.total),
                "row_ver_pedido": ped.row_ver,
                "orden_compra_id": oc.orden_compra_id if oc else None,
                "folio_orden": oc.folio_orden if oc else None,
                "estatus_orden": oc.estatus_id.name if oc else None,
                "row_ver_orden": oc.row_ver if oc else None,
                "compromiso_pendiente": str(oc.compromiso_pendiente_total) if oc else None,
                "enviada_portal": bool(oc and oc.estatus_id == EstatusOrdenCompra.ENVIADA and oc.evidencia_envio_portal),
                "recepciones_count": len(recs),
                "tiene_incidencias": any(r.tiene_incidencias for r in recs),
                "acciones_permitidas": acciones,
            }
            bandejas["expedientes"].append(resumen)
            if ped.estatus_id in (EstatusPedidoCompra.BORRADOR, EstatusPedidoCompra.RECHAZADO):
                bandejas["solicitudes"].append(resumen)
            if ped.estatus_id == EstatusPedidoCompra.BORRADOR:
                bandejas["auditoria"].append(resumen)
            if ped.estatus_id == EstatusPedidoCompra.POR_AUTORIZAR:
                bandejas["autorizacion"].append(resumen)
            if ped.estatus_id == EstatusPedidoCompra.AUTORIZADO or (oc and oc.estatus_id == EstatusOrdenCompra.AUTORIZADA):
                bandejas["ordenes_compra"].append(resumen)
            if oc and oc.estatus_id in (
                EstatusOrdenCompra.AUTORIZADA,
                EstatusOrdenCompra.ENVIADA,
                EstatusOrdenCompra.SURTIDO_PARCIAL,
            ):
                bandejas["recepciones"].append(resumen)
            if any(r.tiene_incidencias for r in recs) or ped.estatus_id == EstatusPedidoCompra.RECHAZADO:
                bandejas["incidencias"].append(resumen)

        return {
            "empresa_id": empresa_id,
            "unidad_negocio_pk": unidad_negocio_pk,
            "permisos_efectivos": permisos,
            "bandejas": bandejas,
            "certification_disclaimer": CERTIFICACION_ALCANCE_DISCLAIMER,
        }

    # ------------------------------------------------------------------
    # Helpers de idempotencia, presupuesto jerarquico y consumo canonico
    # ------------------------------------------------------------------

    def _validar_idempotencia_existente(
        self,
        *,
        operacion: str,
        idempotency_key: str,
        empresa_id: int,
        unidad_negocio_pk: str,
        actor_usuario_id: int,
        payload_fingerprint: str,
    ) -> Optional[RegistroIdempotenciaCompra]:
        reg = self._repo.obtener_idempotencia(operacion=operacion, idempotency_key=idempotency_key)
        if reg is None:
            return None
        if (
            reg.actor_usuario_id != actor_usuario_id
            or reg.empresa_id != empresa_id
            or reg.unidad_negocio_pk.casefold() != unidad_negocio_pk.casefold()
        ):
            raise ErrorIdempotenciaComprasNativo(
                "IDEMPOTENCY_SCOPE_CONFLICT",
                "La clave de idempotencia pertenece a otro usuario, empresa o unidad de negocio.",
            )
        if reg.payload_fingerprint != payload_fingerprint:
            raise ErrorIdempotenciaComprasNativo(
                "IDEMPOTENCY_PAYLOAD_CONFLICT",
                "La clave de idempotencia fue reutilizada con un payload distinto.",
            )
        return reg

    def _evaluar_presupuesto_nodos(
        self,
        *,
        pedido: PedidoCompraRecord,
        nodos: Sequence[NodoPresupuestoJerarquico],
        anio: int,
        mes: int,
        exc_map: Mapping[str, tuple[Any, Optional[Frente3TrazabilidadAutorizacion]]],
    ) -> EvaluacionPresupuestoJerarquico:
        bloqueos: list[str] = []
        flexibilidades: list[str] = []
        excepciones_aplicadas: list[str] = []
        nivel_bloqueante: Optional[str] = None
        semaforo_global = "VERDE"

        if not nodos:
            return EvaluacionPresupuestoJerarquico(
                aprobado=False,
                anio=anio,
                mes=mes,
                moneda_id=pedido.moneda_id,
                monto_evaluado=pedido.total,
                semaforo="ROJO",
                nodos=(),
                bloqueos=("PRESUPUESTO_NO_CONFIGURADO",),
                nivel_bloqueante="UNIDAD",
            )

        niveles_superiores = {"UNIDAD", "EMPRESA", "GENERAL"}
        superior_excedido_sin_cubrir = False

        # Primera pasada: validar techos superiores obligatorios, periodos y monedas
        for nodo in nodos:
            if nodo.anio != anio or nodo.mes != mes:
                bloqueos.append(
                    f"PERIODO_PRESUPUESTO_INCONSISTENTE:{nodo.nivel}:{nodo.anio}-{nodo.mes}!={anio}-{mes}"
                )
                nivel_bloqueante = nivel_bloqueante or nodo.nivel
                semaforo_global = "ROJO"
                continue
            if nodo.moneda_id != pedido.moneda_id:
                bloqueos.append(
                    f"MONEDA_PRESUPUESTO_INCONSISTENTE:{nodo.nivel}:nodo={nodo.moneda_id},pedido={pedido.moneda_id}"
                )
                nivel_bloqueante = nivel_bloqueante or nodo.nivel
                semaforo_global = "ROJO"
                continue
            if nodo.empresa_id is not None and nodo.nivel != "GENERAL" and nodo.empresa_id != pedido.empresa_id:
                bloqueos.append(
                    f"PRESUPUESTO_EMPRESA_CRUZADA:{nodo.nivel}:nodo={nodo.empresa_id},pedido={pedido.empresa_id}"
                )
                nivel_bloqueante = nivel_bloqueante or nodo.nivel
                semaforo_global = "ROJO"
                continue

            sem = nodo.semaforo_para_monto(pedido.total)
            if sem == "ROJO":
                semaforo_global = "ROJO"
            elif sem == "AMARILLO" and semaforo_global == "VERDE":
                semaforo_global = "AMARILLO"

            exc_m = q2(pedido.total - nodo.disponible_mensual) if pedido.total > nodo.disponible_mensual else Decimal("0.00")
            exc_q = q2(pedido.total - nodo.disponible_quincenal) if pedido.total > nodo.disponible_quincenal else Decimal("0.00")
            exceso = max(exc_m, exc_q)
            if exceso <= Decimal("0.00"):
                continue

            if nodo.nivel in niveles_superiores or nodo.es_obligatorio or not nodo.permite_flexibilidad:
                pair = exc_map.get("SOBREPRESUPUESTO")
                cubierto = False
                if pair is not None:
                    exc_obj, traza = pair
                    monto_aut = getattr(exc_obj, "monto_adicional_autorizado", None)
                    if monto_aut is None:
                        monto_aut = getattr(exc_obj, "monto", None)
                    if monto_aut is not None and q2(monto_aut) >= exceso:
                        cubierto = True
                        ref_tag = traza.folio_autorizacion if traza is not None else str(getattr(exc_obj, "autorizacion_ref", ""))
                        if ref_tag and ref_tag not in excepciones_aplicadas:
                            excepciones_aplicadas.append(ref_tag)
                if not cubierto:
                    if nodo.nivel in niveles_superiores:
                        superior_excedido_sin_cubrir = True
                    bloqueos.append(
                        f"PRESUPUESTO_JERARQUICO_EXCEDIDO:{nodo.nivel}:{nodo.clave_nivel}:"
                        f"total={pedido.total},disp_m={nodo.disponible_mensual},disp_q={nodo.disponible_quincenal},exceso={exceso}"
                    )
                    nivel_bloqueante = nivel_bloqueante or nodo.nivel

        # Segunda pasada: evaluar flexibilidad en niveles inferiores (solo valida si ningun techo superior fallo)
        for nodo in nodos:
            if nodo.nivel in niveles_superiores or nodo.es_obligatorio or not nodo.permite_flexibilidad:
                continue
            if nodo.anio != anio or nodo.mes != mes or nodo.moneda_id != pedido.moneda_id:
                continue
            exc_m = q2(pedido.total - nodo.disponible_mensual) if pedido.total > nodo.disponible_mensual else Decimal("0.00")
            exc_q = q2(pedido.total - nodo.disponible_quincenal) if pedido.total > nodo.disponible_quincenal else Decimal("0.00")
            exceso = max(exc_m, exc_q)
            if exceso <= Decimal("0.00"):
                continue
            if superior_excedido_sin_cubrir or bloqueos:
                bloqueos.append(
                    f"FLEXIBILIDAD_INFERIOR_BLOQUEADA_POR_TECHO_SUPERIOR:{nodo.nivel}:{nodo.clave_nivel}"
                )
                nivel_bloqueante = nivel_bloqueante or nodo.nivel
            else:
                flexibilidades.append(f"FLEX:{nodo.nivel}:{nodo.clave_nivel}:exceso={exceso}")

        return EvaluacionPresupuestoJerarquico(
            aprobado=len(bloqueos) == 0,
            anio=anio,
            mes=mes,
            moneda_id=pedido.moneda_id,
            monto_evaluado=pedido.total,
            semaforo="ROJO" if bloqueos else semaforo_global,
            nodos=tuple(nodos),
            bloqueos=tuple(bloqueos),
            nivel_bloqueante=nivel_bloqueante,
            flexibilidades_aplicadas=tuple(flexibilidades),
            excepciones_aplicadas=tuple(excepciones_aplicadas),
        )

    def _resolver_consumo_canonico(self, unidad_negocio_pk: str, producto_id: int) -> ConsumoDiarioResuelto:
        """Resuelve consumo diario acreditado (fail-closed si no disponible)."""
        if self._consumo_diario_resolver is not None:
            res = self._consumo_diario_resolver(unidad_negocio_pk, producto_id)
            if isinstance(res, ConsumoDiarioResuelto):
                return res
            if res is None:
                return ConsumoDiarioResuelto(
                    producto_id=producto_id,
                    dato_disponible=False,
                    consumo_diario_base=None,
                    fuente="NO_DISPONIBLE",
                    detalle="Resolver canonico devolvio None; politica fail-closed.",
                )
            return ConsumoDiarioResuelto(
                producto_id=producto_id,
                dato_disponible=True,
                consumo_diario_base=q4(res),
                fuente="CONSUMO_RECETA_SERVICE",
                detalle="Consumo diario resuelto por adaptador canonico.",
            )

        # Sin resolver inyectado: intentar consultar servicio canonico si ofrece metodo directo; si no, fail-closed
        if self._consumo_receta_svc is not None and hasattr(self._consumo_receta_svc, "obtener_consumo_diario_insumo"):
            try:
                val = self._consumo_receta_svc.obtener_consumo_diario_insumo(unidad_negocio_pk, producto_id)
                if val is not None:
                    return ConsumoDiarioResuelto(
                        producto_id=producto_id,
                        dato_disponible=True,
                        consumo_diario_base=q4(val),
                        fuente="CONSUMO_RECETA_SERVICE",
                        detalle="Consumo diario calculado via ConsumoRecetaService.",
                    )
            except Exception as exc:
                return ConsumoDiarioResuelto(
                    producto_id=producto_id,
                    dato_disponible=False,
                    consumo_diario_base=None,
                    fuente="NO_DISPONIBLE",
                    detalle=f"Error consultando ConsumoRecetaService: {exc}",
                )

        return ConsumoDiarioResuelto(
            producto_id=producto_id,
            dato_disponible=False,
            consumo_diario_base=None,
            fuente="NO_DISPONIBLE",
            detalle="Sin datos de consumo acreditados para el producto; se bloquea en modo fail-closed.",
        )

    def _validar_excepciones(
        self,
        excepciones: Sequence[Any],
        now: datetime,
        *,
        pedido: PedidoCompraRecord,
    ) -> dict[str, tuple[Any, Optional[Frente3TrazabilidadAutorizacion]]]:
        """Valida fail-closed excepciones usando el motor canonico FRENTE3 (policy_rules).

        Prohibe el bypass de justificaciones libres sin RegistroAutorizacionCanonicaSQL verificado.
        """
        ctx = Frente3ContextoOperativoCompra(
            empresa_id=str(pedido.empresa_id),
            unidad_negocio_pk=str(pedido.unidad_negocio_pk),
            entidad_nombre="Compras_Pedidos",
            entidad_id=f"PEDIDO:{pedido.pedido_compra_id}",
            solicitado_por_usuario_id=int(pedido.solicitante_usuario_id),
        )
        exc_map: dict[str, tuple[Any, Optional[Frente3TrazabilidadAutorizacion]]] = {}
        for exc in excepciones:
            if isinstance(exc, str):
                raise ErrorPoliticaComprasNativo("EXCEPCION_JUSTIFICACION_NO_ES_AUTORIZACION", exc[:80])
            reg_sql: Optional[Frente3RegistroAutorizacionSQL] = None
            tipo_norm = ""
            if isinstance(exc, Frente3RegistroAutorizacionSQL):
                reg_sql = exc
                tipo_norm = str(exc.tipo_excepcion or "").strip().upper()
            elif isinstance(exc, ExcepcionPoliticaCompra):
                tipo_norm = str(exc.tipo or "").strip().upper()
                if isinstance(exc.registro_sql, Frente3RegistroAutorizacionSQL):
                    reg_sql = exc.registro_sql
                elif exc.autorizacion_id is not None:
                    loaded = self._repo.obtener_autorizacion_canonica_sql(int(exc.autorizacion_id))
                    if isinstance(loaded, Frente3RegistroAutorizacionSQL):
                        reg_sql = loaded
                if reg_sql is None:
                    raise ErrorPoliticaComprasNativo(
                        "EXCEPCION_AUTORIZACION_CANONICA_REQUERIDA",
                        f"Excepcion {tipo_norm} sin RegistroAutorizacionCanonicaSQL verificado en dbo.Usuario_Autorizaciones.",
                    )
            else:
                raise ErrorPoliticaComprasNativo("EXCEPCION_AUTORIZACION_CANONICA_REQUERIDA")

            try:
                traza = frente3_validar_autorizacion_canonica(reg_sql, contexto=ctx, now_utc=now)
            except Frente3ErrorAutorizacionCompra as f3_exc:
                raise ErrorPoliticaComprasNativo(str(f3_exc)) from f3_exc

            exc_map[traza.tipo_excepcion] = (reg_sql, traza)
            if traza.tipo_excepcion == "COBERTURA_MAYOR_10_DIAS":
                exc_map["COBERTURA_EXCEDIDA"] = (reg_sql, traza)
            if tipo_norm and tipo_norm not in exc_map:
                exc_map[tipo_norm] = (reg_sql, traza)
        return exc_map

    # ------------------------------------------------------------------
    # 1. PEDIDO DE COMPRA NATIVO
    # ------------------------------------------------------------------

    def crear_pedido(
        self,
        req: PedidoCompraCreate,
        current_user: Mapping[str, Any],
    ) -> tuple[PedidoCompraRecord, bool]:
        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_SOLICITAR,
            empresa_id=req.empresa_id,
            unidad_negocio_pk=req.unidad_negocio_pk,
            almacen_id=req.almacen_id,
        )

        fp = _fingerprint({"op": "CREAR_PEDIDO", "actor": uid, **req.model_dump(mode="json")})
        reg_prev = self._validar_idempotencia_existente(
            operacion="CREAR_PEDIDO",
            idempotency_key=req.idempotency_key,
            empresa_id=req.empresa_id,
            unidad_negocio_pk=req.unidad_negocio_pk,
            actor_usuario_id=uid,
            payload_fingerprint=fp,
        )
        if reg_prev is not None:
            existente = self._repo.obtener_pedido_por_id(reg_prev.entidad_id)
            if existente is None:
                raise ErrorIdempotenciaComprasNativo("IDEMPOTENCY_TARGET_NOT_FOUND")
            return existente, True

        moneda = self._repo.obtener_moneda(req.moneda_id)
        if moneda is None or not moneda.activo:
            raise ErrorDominioComprasNativo("MONEDA_NO_ENCONTRADA_O_INACTIVA", str(req.moneda_id))

        almacen = self._repo.obtener_almacen(req.almacen_id)
        if almacen is None or not almacen.activo:
            raise ErrorDominioComprasNativo("ALMACEN_NO_ENCONTRADO_O_INACTIVO")
        if not almacen.permite_compras:
            raise ErrorPoliticaComprasNativo("ALMACEN_NO_PERMITE_COMPRAS")
        if (
            almacen.empresa_id != req.empresa_id
            or almacen.sucursal_id != req.sucursal_id
            or not almacen.unidad_negocio_pk
            or almacen.unidad_negocio_pk.casefold() != req.unidad_negocio_pk.casefold()
        ):
            raise ErrorPoliticaComprasNativo("ALMACEN_CONTEXTO_INCONSISTENTE")

        proveedor = self._repo.obtener_proveedor(req.proveedor_sugerido_id)
        if proveedor is None or not proveedor.activo or proveedor.estatus_proveedor_id != 1:
            raise ErrorPoliticaComprasNativo("PROVEEDOR_NO_AUTORIZADO")
        if proveedor.empresa_id is not None and proveedor.empresa_id != req.empresa_id:
            raise ErrorPoliticaComprasNativo("PROVEEDOR_FUERA_DE_EMPRESA")

        now = _utc_now()
        periodo_anio = req.periodo_anio or (req.fecha_requerida.year if req.fecha_requerida else now.year)
        periodo_mes = req.periodo_mes or (req.fecha_requerida.month if req.fecha_requerida else now.month)
        if req.fecha_requerida is not None and (
            req.fecha_requerida.year != periodo_anio or req.fecha_requerida.month != periodo_mes
        ):
            raise ErrorDominioComprasNativo(
                "PERIODO_PRESUPUESTO_INCONSISTENTE",
                "fecha_requerida no coincide con periodo_anio/periodo_mes.",
            )

        lineas_rec: list[LineaPedidoRecord] = []
        subtotal_acc = Decimal("0.00")
        desc_acc = Decimal("0.00")
        imp_acc = Decimal("0.00")

        for idx, lreq in enumerate(req.lineas, start=1):
            prod = self._repo.obtener_producto(lreq.producto_id)
            if prod is None or not prod.activo:
                raise ErrorDominioComprasNativo("PRODUCTO_NO_ENCONTRADO_O_INACTIVO", str(lreq.producto_id))
            if not prod.permite_compra:
                raise ErrorPoliticaComprasNativo("PRODUCTO_NO_COMPRABLE", prod.codigo_producto)

            factor = Decimal("1.0000")
            uom_esperada = prod.unidad_compra or prod.unidad_inventario
            if lreq.presentacion_producto_id is not None:
                pres = self._repo.obtener_presentacion(lreq.presentacion_producto_id)
                if pres is None or not pres.activo or pres.producto_id != prod.producto_id:
                    raise ErrorDominioComprasNativo("PRESENTACION_PRODUCTO_INVALIDA")
                if not pres.es_presentacion_compra or pres.factor_conversion_inventario <= 0:
                    raise ErrorPoliticaComprasNativo("PRESENTACION_NO_COMPRABLE_O_FACTOR_INVALIDO")
                factor = pres.factor_conversion_inventario
                uom_esperada = pres.unidad_presentacion

            uom_req = str(lreq.unidad_medida or "").strip().upper()
            if uom_esperada and uom_req != uom_esperada:
                raise ErrorDominioComprasNativo(
                    "UNIDAD_MEDIDA_INCONSISTENTE",
                    f"Esperada '{uom_esperada}', recibida '{uom_req}'.",
                )

            ln = LineaPedidoRecord(
                detalle_pedido_compra_id=0,
                pedido_compra_id=0,
                renglon=idx,
                producto_id=prod.producto_id,
                presentacion_producto_id=lreq.presentacion_producto_id,
                unidad_medida=uom_req,
                factor_conversion_inventario=factor,
                cantidad=q4(lreq.cantidad),
                cantidad_atendida=Decimal("0.0000"),
                cantidad_cancelada=Decimal("0.0000"),
                precio_estimado=q4(lreq.precio_estimado),
                descuento_porcentaje=q2(lreq.descuento_porcentaje),
                tasa_impuesto=q2(lreq.tasa_impuesto),
                observaciones=lreq.observaciones,
                codigo_producto=prod.codigo_producto,
                nombre_producto=prod.nombre_producto,
                unidad_inventario=prod.unidad_inventario,
            )
            bruto = q2(ln.cantidad * ln.precio_estimado)
            desc_acc += q2(bruto - ln.subtotal_linea)
            subtotal_acc += ln.subtotal_linea
            imp_acc += ln.impuesto_importe
            lineas_rec.append(ln)

        total_pedido = q2(subtotal_acc + imp_acc)
        if proveedor.limite_credito is not None and proveedor.limite_credito > 0 and total_pedido > proveedor.limite_credito:
            raise ErrorPoliticaComprasNativo("PROVEEDOR_LIMITE_CREDITO_EXCEDIDO")

        folio_ped = _folio("PED", now)
        pedido = PedidoCompraRecord(
            pedido_compra_id=0,
            folio_pedido=folio_ped,
            empresa_id=req.empresa_id,
            unidad_negocio_pk=req.unidad_negocio_pk,
            sucursal_id=req.sucursal_id,
            almacen_id=req.almacen_id,
            solicitante_usuario_id=uid,
            proveedor_sugerido_id=req.proveedor_sugerido_id,
            motivo_compra=req.motivo_compra.strip(),
            prioridad=req.prioridad,
            categoria_presupuesto=req.categoria_presupuesto.strip().upper(),
            subcategoria_presupuesto=req.subcategoria_presupuesto.strip().upper() if req.subcategoria_presupuesto else None,
            periodo_anio=periodo_anio,
            periodo_mes=periodo_mes,
            estatus_id=EstatusPedidoCompra.BORRADOR,
            requiere_autorizacion=True,
            autorizacion_id=None,
            subtotal=q2(subtotal_acc),
            descuento_total=q2(desc_acc),
            impuesto_total=q2(imp_acc),
            total=total_pedido,
            moneda_id=req.moneda_id,
            tipo_cambio=q4(req.tipo_cambio),
            idempotency_key=req.idempotency_key,
            payload_fingerprint=fp,
            row_ver="",
            created_at_utc=now,
            observaciones=req.observaciones,
            almacen_nombre=almacen.nombre_almacen,
            proveedor_nombre=proveedor.razon_social,
            moneda_codigo=moneda.codigo,
            lineas=lineas_rec,
        )
        reg_idemp = RegistroIdempotenciaCompra(
            operacion="CREAR_PEDIDO",
            idempotency_key=req.idempotency_key,
            empresa_id=req.empresa_id,
            unidad_negocio_pk=req.unidad_negocio_pk,
            actor_usuario_id=uid,
            payload_fingerprint=fp,
            entidad_tipo="Compras_Pedidos",
            entidad_id=0,
            folio=folio_ped,
            created_at_utc=now,
        )
        evento = EventoTrazabilidadCompra(
            timestamp_utc=now,
            etapa="PEDIDO",
            accion="CREAR_PEDIDO",
            actor_usuario_id=uid,
            entidad_tipo="Compras_Pedidos",
            entidad_id="0",
            folio=folio_ped,
            empresa_id=req.empresa_id,
            unidad_negocio_pk=req.unidad_negocio_pk,
            detalle={"total": str(pedido.total), "moneda_codigo": moneda.codigo, "lineas": len(lineas_rec)},
        )
        creado = self._repo.crear_pedido_atomico(pedido, idempotencia=reg_idemp, evento=evento)
        return creado, False

    # ------------------------------------------------------------------
    # 2. AUDITORIA DE COBERTURA + PRESUPUESTO JERARQUICO -> POR_AUTORIZAR
    # ------------------------------------------------------------------

    def auditar_y_evaluar_presupuesto(
        self,
        pedido_compra_id: int,
        req: AuditoriaPresupuestoRequest,
        current_user: Mapping[str, Any],
        *,
        excepciones: Sequence[ExcepcionPoliticaCompra] = (),
    ) -> ResultadoAuditoriaPedido:
        pedido = self._repo.obtener_pedido_por_id(pedido_compra_id)
        if pedido is None:
            raise ErrorDominioComprasNativo("PEDIDO_NO_ENCONTRADO", str(pedido_compra_id))
        if pedido.estatus_id != EstatusPedidoCompra.BORRADOR:
            raise ErrorPoliticaComprasNativo("PEDIDO_NO_EN_BORRADOR", pedido.estatus_id.name)
        if pedido.row_ver != req.row_ver_esperado:
            raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_AUDITAR,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            almacen_id=pedido.almacen_id,
        )

        # Revalidar proveedor autorizado
        proveedor = self._repo.obtener_proveedor(pedido.proveedor_sugerido_id)
        if proveedor is None or not proveedor.activo or proveedor.estatus_proveedor_id != 1:
            raise ErrorPoliticaComprasNativo("PROVEEDOR_NO_AUTORIZADO")

        now = _utc_now()
        exc_map = self._validar_excepciones(excepciones, now, pedido=pedido)

        anio = req.periodo_anio or pedido.periodo_anio or now.year
        mes = req.periodo_mes or pedido.periodo_mes or now.month
        if pedido.periodo_anio is not None and pedido.periodo_mes is not None:
            if anio != pedido.periodo_anio or mes != pedido.periodo_mes:
                raise ErrorDominioComprasNativo(
                    "PERIODO_PRESUPUESTO_INCONSISTENTE",
                    f"Periodo solicitado {anio}-{mes} difiere del periodo del pedido {pedido.periodo_anio}-{pedido.periodo_mes}.",
                )
        pedido.periodo_anio = anio
        pedido.periodo_mes = mes

        max_dias_cobertura = FRENTE3_MAX_DIAS_COBERTURA

        servicios_integrados: list[str] = [
            "ConsumoRecetaService",
            "Finanzas_Presupuestos_Jerarquico",
            "FRENTE3:policy_rules.evaluar_politica_compra",
        ]
        if self._auto_compras_svc is not None or _CanonicalAutomatizacionComprasService is not None:
            servicios_integrados.append("AutomatizacionComprasService")

        bloqueos: list[str] = []
        detalle_cobertura: list[dict[str, Any]] = []
        productos_info: list[ProductoCatalogoInfo] = []
        lineas_frente3: list[Frente3LineaEvaluacionCompra] = []

        for ln in pedido.lineas:
            prod = self._repo.obtener_producto(ln.producto_id)
            if prod is None or not prod.activo or not prod.permite_compra:
                raise ErrorDominioComprasNativo("PRODUCTO_NO_COMPRABLE_O_INACTIVO", str(ln.producto_id))
            productos_info.append(prod)

            ex = self._repo.obtener_existencia(
                sucursal_id=pedido.sucursal_id,
                almacen_id=pedido.almacen_id,
                producto_id=ln.producto_id,
                presentacion_producto_id=ln.presentacion_producto_id,
            )
            existencia_actual = ex.existencia_actual if ex else Decimal("0")
            en_transito = self._repo.obtener_en_transito(almacen_id=pedido.almacen_id, producto_id=ln.producto_id)
            consumo_res = self._resolver_consumo_canonico(pedido.unidad_negocio_pk, ln.producto_id)
            cantidad_base = q4(ln.cantidad * ln.factor_conversion_inventario)
            proyeccion = q4(existencia_actual + en_transito + cantidad_base)

            # Integrar clasificacion de AutomatizacionComprasService si esta inyectado
            recomendacion_auto: Optional[str] = None
            if (
                self._auto_compras_svc is not None
                and consumo_res.dato_disponible
                and consumo_res.consumo_diario_base is not None
                and hasattr(self._auto_compras_svc, "_auditar_producto")
            ):
                audit_auto = self._auto_compras_svc._auditar_producto(
                    {
                        "codigo": prod.codigo_producto,
                        "consumo_diario": float(consumo_res.consumo_diario_base),
                        "inventario_final": float(existencia_actual),
                    },
                    req.dias_cobertura_objetivo,
                )
                recomendacion_auto = audit_auto.get("recomendacion")

            if not consumo_res.dato_disponible or consumo_res.consumo_diario_base is None:
                bloqueos.append(f"CONSUMO_NO_RESOLUBLE:PRODUCTO_{ln.producto_id}")
                max_permitido = None
                excede_stock = True
                excede_dias = req.dias_cobertura_objetivo > max_dias_cobertura
            else:
                consumo_diario = consumo_res.consumo_diario_base
                excede_dias = req.dias_cobertura_objetivo > max_dias_cobertura
                costo_base_f3 = (
                    q4(ln.precio_unitario_neto / ln.factor_conversion_inventario)
                    if ln.factor_conversion_inventario > 0
                    else ln.precio_unitario_neto
                )
                lineas_frente3.append(
                    Frente3LineaEvaluacionCompra(
                        sku_codigo=prod.codigo_producto,
                        descripcion=prod.nombre_producto,
                        inventario_disponible=existencia_actual,
                        consumo_diario_receta_venta=consumo_diario,
                        costo_unitario=costo_base_f3,
                        lead_time_dias=req.lead_time_dias,
                        dias_cobertura_solicitados=req.dias_cobertura_objetivo,
                        en_transito=en_transito,
                    )
                )
                if consumo_diario == Decimal("0"):
                    # Cero real acreditado: distinto de dato no disponible; exige excepcion canonica si solicita > 0
                    max_permitido = Decimal("0.0000")
                    excede_stock = cantidad_base > Decimal("0")
                    if excede_stock and "CERO_CONSUMO_EXCEPCIONAL" not in exc_map and "COBERTURA_MAYOR_10_DIAS" not in exc_map:
                        bloqueos.append(f"CONSUMO_CERO_ACREDITADO_SIN_EXCEPCION:PRODUCTO_{ln.producto_id}")
                else:
                    max_permitido = q4(consumo_diario * Decimal(req.dias_cobertura_objetivo + req.lead_time_dias))
                    excede_stock = proyeccion > max_permitido
                    if (excede_dias or excede_stock) and "COBERTURA_MAYOR_10_DIAS" not in exc_map:
                        bloqueos.append(f"COBERTURA_EXCEDE_POLITICA:PRODUCTO_{ln.producto_id}")

            detalle_cobertura.append(
                {
                    "producto_id": ln.producto_id,
                    "codigo_producto": prod.codigo_producto,
                    "existencia_actual_base": str(existencia_actual),
                    "en_transito_base": str(en_transito),
                    "cantidad_solicitada_base": str(cantidad_base),
                    "consumo_dato_disponible": consumo_res.dato_disponible,
                    "consumo_fuente": consumo_res.fuente,
                    "consumo_diario_base": str(consumo_res.consumo_diario_base) if consumo_res.consumo_diario_base is not None else None,
                    "max_permitido_base": str(max_permitido) if max_permitido is not None else None,
                    "recomendacion_automatizacion": recomendacion_auto,
                    "excede_cobertura": excede_dias or excede_stock,
                }
            )

        # Ejecutar motor canonico FRENTE3 (evaluar_politica_compra) sin duplicar reglas
        frente3_trazas: list[dict[str, Any]] = []
        if lineas_frente3 and not any(b.startswith("CONSUMO_NO_RESOLUBLE") for b in bloqueos):
            ctx_f3 = Frente3ContextoOperativoCompra(
                empresa_id=str(pedido.empresa_id),
                unidad_negocio_pk=str(pedido.unidad_negocio_pk),
                entidad_nombre="Compras_Pedidos",
                entidad_id=f"PEDIDO:{pedido.pedido_compra_id}",
                solicitado_por_usuario_id=int(pedido.solicitante_usuario_id),
            )
            regs_f3 = [
                pair[0]
                for pair in exc_map.values()
                if isinstance(pair[0], Frente3RegistroAutorizacionSQL)
            ]
            # Deduplicar por autorizacion_id preservando orden
            seen_ids: set[int] = set()
            regs_f3_uniq = []
            for r in regs_f3:
                if r.autorizacion_id not in seen_ids:
                    seen_ids.add(r.autorizacion_id)
                    regs_f3_uniq.append(r)
            try:
                res_f3 = frente3_evaluar_politica_compra(
                    lineas=lineas_frente3,
                    contexto=ctx_f3,
                    excepciones=regs_f3_uniq,
                    now_utc=now,
                )
            except Frente3ErrorAutorizacionCompra as f3_err:
                raise ErrorPoliticaComprasNativo(str(f3_err)) from f3_err
            # Propuesta informativa por linea; no es una orden ni una aprobacion.
            # El transito es saldo pendiente, no promesa de llegada en fecha.
            if len(res_f3.lineas) != len(detalle_cobertura):
                raise ErrorPoliticaComprasNativo("REPOSICION_CONTRATO_LINEAS_INCONSISTENTE")
            for detalle, resultado_linea in zip(detalle_cobertura, res_f3.lineas):
                if detalle["codigo_producto"] != resultado_linea.sku_codigo:
                    raise ErrorPoliticaComprasNativo("REPOSICION_CONTRATO_SKU_INCONSISTENTE")
                detalle["reposicion_canonica"] = {
                    "fuente": "policy_rules.evaluar_politica_compra",
                    "alcance": "INFORMATIVA_POR_LINEA_NO_AUTORIZA",
                    "cantidad_sugerida_base": str(resultado_linea.cantidad_sugerida),
                    "punto_reorden_base": str(resultado_linea.punto_reorden),
                    "demanda_objetivo_base": str(resultado_linea.demanda_objetivo),
                    "dias_cobertura": resultado_linea.dias_cobertura_aplicados,
                    "lead_time_dias": resultado_linea.lead_time_dias,
                }
            for b in res_f3.bloqueos:
                if b not in bloqueos:
                    bloqueos.append(b)
            for tr in res_f3.trazas_autorizacion:
                frente3_trazas.append(
                    {
                        "autorizacion_id": tr.autorizacion_id,
                        "folio_autorizacion": tr.folio_autorizacion,
                        "tipo_excepcion": tr.tipo_excepcion,
                        "traza_sha256": tr.traza_sha256,
                    }
                )

        cobertura_ok = not any(
            b.startswith(("COBERTURA_", "CONSUMO_", "FLETE_")) for b in bloqueos
        )
        if not cobertura_ok:
            raise ErrorPoliticaComprasNativo("AUDITORIA_O_PRESUPUESTO_BLOQUEADO", "; ".join(bloqueos))

        eval_box: dict[str, EvaluacionPresupuestoJerarquico] = {}

        def _validar_presupuesto_en_lock(nodos_lock: list[NodoPresupuestoJerarquico]) -> None:
            ev = self._evaluar_presupuesto_nodos(
                pedido=pedido,
                nodos=nodos_lock,
                anio=anio,
                mes=mes,
                exc_map=exc_map,
            )
            eval_box["eval"] = ev
            if not ev.aprobado:
                raise ErrorPoliticaComprasNativo("AUDITORIA_O_PRESUPUESTO_BLOQUEADO", "; ".join(ev.bloqueos))

        pedido.auditoria_cobertura_ok = True
        pedido.auditoria_presupuesto_ok = True
        pedido.auditoria_detalle = {
            "cobertura": detalle_cobertura,
            "servicios_integrados": servicios_integrados,
            "frente3_trazas_autorizacion": frente3_trazas,
            "periodo_anio": anio,
            "periodo_mes": mes,
        }

        evento = EventoTrazabilidadCompra(
            timestamp_utc=now,
            etapa="AUDITORIA_PRESUPUESTO",
            accion="EVALUAR_Y_SOLICITAR_AUTORIZACION" if req.enviar_a_autorizacion else "AUDITAR_SIN_ENVIO",
            actor_usuario_id=uid,
            entidad_tipo="Compras_Pedidos",
            entidad_id=str(pedido.pedido_compra_id),
            folio=pedido.folio_pedido,
            pedido_compra_id=pedido.pedido_compra_id,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            detalle={
                "pedido_compra_id": pedido.pedido_compra_id,
                "periodo": f"{anio}-{mes:02d}",
                "servicios_integrados": servicios_integrados,
            },
        )
        actualizado = self._repo.solicitar_autorizacion_pedido_atomico(
            pedido=pedido,
            row_ver_esperado=req.row_ver_esperado,
            actor_usuario_id=uid,
            enviar_a_autorizacion=req.enviar_a_autorizacion,
            validar_presupuesto_en_lock=_validar_presupuesto_en_lock,
            productos=productos_info,
            evento=evento,
        )
        ev_pres = eval_box.get("eval")
        return ResultadoAuditoriaPedido(
            pedido=actualizado,
            cobertura_ok=True,
            presupuesto_ok=bool(ev_pres and ev_pres.aprobado),
            bloqueos=(),
            evaluacion_presupuesto=ev_pres,
            detalle_cobertura=tuple(detalle_cobertura),
            servicios_integrados=tuple(servicios_integrados),
        )

    # ------------------------------------------------------------------
    # 3. AUTORIZACION CANONICA + SoD + REVALIDACION ATOMICA
    # ------------------------------------------------------------------

    def resolver_autorizacion_pedido(
        self,
        pedido_compra_id: int,
        req: ResolverAutorizacionPedidoRequest,
        current_user: Mapping[str, Any],
        *,
        excepciones: Sequence[ExcepcionPoliticaCompra] = (),
    ) -> PedidoCompraRecord:
        pedido = self._repo.obtener_pedido_por_id(pedido_compra_id)
        if pedido is None:
            raise ErrorDominioComprasNativo("PEDIDO_NO_ENCONTRADO", str(pedido_compra_id))
        if pedido.estatus_id != EstatusPedidoCompra.POR_AUTORIZAR:
            raise ErrorPoliticaComprasNativo("PEDIDO_NO_PENDIENTE_AUTORIZACION", pedido.estatus_id.name)
        if pedido.autorizacion_id is None:
            raise ErrorPoliticaComprasNativo("AUTORIZACION_CANONICA_AUSENTE")
        if pedido.row_ver != req.row_ver_esperado:
            raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_AUTORIZAR,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            almacen_id=pedido.almacen_id,
        )
        if uid == pedido.solicitante_usuario_id:
            raise ErrorPoliticaComprasNativo(
                "AUTOAUTORIZACION_PROHIBIDA",
                "El solicitante no puede autorizar ni rechazar su propio pedido.",
            )
        if not req.aprobar and not req.comentario.strip():
            raise ErrorDominioComprasNativo("MOTIVO_RECHAZO_REQUERIDO")

        now = _utc_now()
        productos_info: list[ProductoCatalogoInfo] = []
        validar_en_lock: Optional[Callable[[list[NodoPresupuestoJerarquico]], None]] = None

        if req.aprobar:
            # Revalidar proveedor, moneda, productos y presupuesto jerarquico al autorizar
            proveedor = self._repo.obtener_proveedor(pedido.proveedor_sugerido_id)
            if proveedor is None or not proveedor.activo or proveedor.estatus_proveedor_id != 1:
                raise ErrorPoliticaComprasNativo("PROVEEDOR_NO_AUTORIZADO")
            moneda = self._repo.obtener_moneda(pedido.moneda_id)
            if moneda is None or not moneda.activo:
                raise ErrorDominioComprasNativo("MONEDA_NO_ENCONTRADA_O_INACTIVA", str(pedido.moneda_id))
            for ln in pedido.lineas:
                prod = self._repo.obtener_producto(ln.producto_id)
                if prod is None or not prod.activo or not prod.permite_compra:
                    raise ErrorDominioComprasNativo("PRODUCTO_NO_COMPRABLE_O_INACTIVO", str(ln.producto_id))
                productos_info.append(prod)

            exc_map = self._validar_excepciones(excepciones, now, pedido=pedido)
            anio = pedido.periodo_anio or now.year
            mes = pedido.periodo_mes or now.month

            def _revalidar_presupuesto(nodos_lock: list[NodoPresupuestoJerarquico]) -> None:
                ev = self._evaluar_presupuesto_nodos(
                    pedido=pedido,
                    nodos=nodos_lock,
                    anio=anio,
                    mes=mes,
                    exc_map=exc_map,
                )
                if not ev.aprobado:
                    raise ErrorPoliticaComprasNativo("PRESUPUESTO_REVALIDACION_BLOQUEADA", "; ".join(ev.bloqueos))

            validar_en_lock = _revalidar_presupuesto

        evento = EventoTrazabilidadCompra(
            timestamp_utc=now,
            etapa="AUTORIZACION",
            accion="AUTORIZAR_PEDIDO" if req.aprobar else "RECHAZAR_PEDIDO",
            actor_usuario_id=uid,
            entidad_tipo="Compras_Pedidos",
            entidad_id=str(pedido.pedido_compra_id),
            folio=pedido.folio_pedido,
            pedido_compra_id=pedido.pedido_compra_id,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            detalle={
                "pedido_compra_id": pedido.pedido_compra_id,
                "autorizacion_id": pedido.autorizacion_id,
                "aprobar": req.aprobar,
                "comentario": req.comentario,
            },
        )
        return self._repo.resolver_autorizacion_pedido_atomico(
            pedido=pedido,
            row_ver_esperado=req.row_ver_esperado,
            actor_usuario_id=uid,
            aprobar=req.aprobar,
            comentario=req.comentario,
            validar_presupuesto_en_lock=validar_en_lock,
            productos=productos_info,
            evento=evento,
        )

    # ------------------------------------------------------------------
    # 4. EMISION DE ORDEN DE COMPRA (ESTADO AUTORIZADA — NO ENVIADA SIN EVIDENCIA)
    # ------------------------------------------------------------------

    def emitir_orden_compra(
        self,
        req: EmitirOrdenCompraRequest,
        current_user: Mapping[str, Any],
    ) -> tuple[OrdenCompraRecord, bool]:
        pedido = self._repo.obtener_pedido_por_id(req.pedido_compra_id)
        if pedido is None:
            raise ErrorDominioComprasNativo("PEDIDO_NO_ENCONTRADO", str(req.pedido_compra_id))

        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_EMITIR_OC,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            almacen_id=pedido.almacen_id,
        )

        fp = _fingerprint({"op": "EMITIR_ORDEN", "actor": uid, **req.model_dump(mode="json")})
        reg_prev = self._validar_idempotencia_existente(
            operacion="EMITIR_ORDEN",
            idempotency_key=req.idempotency_key,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            actor_usuario_id=uid,
            payload_fingerprint=fp,
        )
        if reg_prev is not None:
            existente = self._repo.obtener_orden_por_id(reg_prev.entidad_id)
            if existente is None:
                raise ErrorIdempotenciaComprasNativo("IDEMPOTENCY_TARGET_NOT_FOUND")
            return existente, True

        if pedido.estatus_id != EstatusPedidoCompra.AUTORIZADO:
            raise ErrorPoliticaComprasNativo("PEDIDO_NO_AUTORIZADO_PARA_OC", pedido.estatus_id.name)
        if pedido.autorizacion_id is None or not self._repo.verificar_autorizacion_vigente_sql(
            autorizacion_id=pedido.autorizacion_id,
            entidad_id=f"PEDIDO:{pedido.pedido_compra_id}",
            monto=pedido.total,
            moneda_id=pedido.moneda_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
        ):
            raise ErrorPoliticaComprasNativo("PEDIDO_SIN_AUTORIZACION_VIGENTE")
        if pedido.row_ver != req.row_ver_pedido_esperado:
            raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

        # Prohibir cambio de proveedor posterior a autorizacion sin nueva autorizacion
        if req.proveedor_id is not None and req.proveedor_id != pedido.proveedor_sugerido_id:
            raise ErrorPoliticaComprasNativo(
                "CAMBIO_PROVEEDOR_POST_AUTORIZACION_PROHIBIDO",
                f"Proveedor autorizado={pedido.proveedor_sugerido_id}, solicitado={req.proveedor_id}.",
            )
        proveedor_id = pedido.proveedor_sugerido_id
        proveedor = self._repo.obtener_proveedor(proveedor_id)
        if proveedor is None or not proveedor.activo or proveedor.estatus_proveedor_id != 1:
            raise ErrorPoliticaComprasNativo("PROVEEDOR_NO_AUTORIZADO")

        now = _utc_now()
        lineas_oc = [
            LineaOrdenRecord(
                detalle_orden_compra_id=0,
                orden_compra_id=0,
                pedido_detalle_compra_id=ln.detalle_pedido_compra_id,
                renglon=ln.renglon,
                producto_id=ln.producto_id,
                presentacion_producto_id=ln.presentacion_producto_id,
                unidad_medida=ln.unidad_medida,
                factor_conversion_inventario=ln.factor_conversion_inventario,
                cantidad=ln.cantidad_pendiente,
                cantidad_recibida=Decimal("0.0000"),
                cantidad_cancelada=Decimal("0.0000"),
                precio_unitario=ln.precio_estimado,
                descuento_porcentaje=ln.descuento_porcentaje,
                tasa_impuesto=ln.tasa_impuesto,
                codigo_producto=ln.codigo_producto,
                nombre_producto=ln.nombre_producto,
                unidad_inventario=ln.unidad_inventario,
            )
            for ln in pedido.lineas
            if ln.cantidad_pendiente > 0
        ]
        if not lineas_oc:
            raise ErrorDominioComprasNativo("PEDIDO_SIN_CANTIDAD_PENDIENTE")

        folio_oc = _folio("OC", now)
        orden = OrdenCompraRecord(
            orden_compra_id=0,
            folio_orden=folio_oc,
            pedido_compra_id=pedido.pedido_compra_id,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            sucursal_id=pedido.sucursal_id,
            almacen_id=pedido.almacen_id,
            proveedor_id=proveedor_id,
            comprador_usuario_id=uid,
            solicitante_usuario_id=pedido.solicitante_usuario_id,
            autorizacion_id=pedido.autorizacion_id,
            estatus_id=EstatusOrdenCompra.AUTORIZADA,  # NUNCA ENVIADA sin evidencia de Portal de Proveedores
            subtotal=pedido.subtotal,
            descuento_total=pedido.descuento_total,
            impuesto_total=pedido.impuesto_total,
            total=pedido.total,
            moneda_id=pedido.moneda_id,
            tipo_cambio=pedido.tipo_cambio,
            idempotency_key=req.idempotency_key,
            payload_fingerprint=fp,
            row_ver="",
            created_at_utc=now,
            observaciones=req.observaciones,
            almacen_nombre=pedido.almacen_nombre,
            proveedor_nombre=proveedor.razon_social,
            moneda_codigo=pedido.moneda_codigo,
            evidencia_envio_portal=None,
            fecha_envio_portal_utc=None,
            lineas=lineas_oc,
        )
        reg_idemp = RegistroIdempotenciaCompra(
            operacion="EMITIR_ORDEN",
            idempotency_key=req.idempotency_key,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            actor_usuario_id=uid,
            payload_fingerprint=fp,
            entidad_tipo="Compras_Ordenes",
            entidad_id=0,
            folio=folio_oc,
            created_at_utc=now,
        )
        evento = EventoTrazabilidadCompra(
            timestamp_utc=now,
            etapa="ORDEN_COMPRA",
            accion="EMITIR_ORDEN_COMPRA",
            actor_usuario_id=uid,
            entidad_tipo="Compras_Ordenes",
            entidad_id="0",
            folio=folio_oc,
            pedido_compra_id=pedido.pedido_compra_id,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            detalle={
                "pedido_compra_id": pedido.pedido_compra_id,
                "proveedor_id": proveedor_id,
                "estatus": EstatusOrdenCompra.AUTORIZADA.name,
                "total": str(orden.total),
            },
        )
        _, oc_creada = self._repo.emitir_orden_desde_pedido_atomico(
            pedido=pedido,
            orden=orden,
            row_ver_pedido_esperado=req.row_ver_pedido_esperado,
            idempotencia=reg_idemp,
            evento=evento,
        )
        return oc_creada, False

    def confirmar_envio_portal_proveedor(
        self,
        orden_compra_id: int,
        req: EnviarOrdenPortalProveedorRequest,
        current_user: Mapping[str, Any],
    ) -> OrdenCompraRecord:
        """Marca OC como ENVIADA unicamente con evidencia persistida de Portal de Proveedores."""
        orden = self._repo.obtener_orden_por_id(orden_compra_id)
        if orden is None:
            raise ErrorDominioComprasNativo("ORDEN_COMPRA_NO_ENCONTRADA", str(orden_compra_id))
        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_ENVIAR_OC,
            empresa_id=orden.empresa_id,
            unidad_negocio_pk=orden.unidad_negocio_pk,
            almacen_id=orden.almacen_id,
        )
        if orden.estatus_id != EstatusOrdenCompra.AUTORIZADA:
            raise ErrorPoliticaComprasNativo("ORDEN_NO_EN_ESTADO_AUTORIZADA_PARA_ENVIO", orden.estatus_id.name)
        if orden.row_ver != req.row_ver_esperado:
            raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

        acuse = req.acuse_portal_referencia.strip()
        destino = req.destino_notificacion.strip()
        if len(acuse) < 6 or len(destino) < 3:
            raise ErrorDominioComprasNativo("EVIDENCIA_PORTAL_PROVEEDOR_REQUERIDA")

        # Validacion real fail-closed del acuse contra Portal de Proveedores (nunca aceptar texto libre)
        verifier = self._portal_acuse_verifier or self._repo.verificar_acuse_portal_proveedor
        try:
            verif = verifier(
                orden_compra_id=orden.orden_compra_id,
                folio_orden=orden.folio_orden,
                proveedor_id=orden.proveedor_id,
                acuse_referencia=acuse,
                destino_notificacion=destino,
                canal_envio=req.canal_envio,
            )
        except Exception as exc:
            raise ErrorPoliticaComprasNativo("ACUSE_PORTAL_NO_VERIFICABLE", str(exc)) from exc

        if (
            not isinstance(verif, AcusePortalProveedorVerificado)
            or verif.orden_compra_id != orden.orden_compra_id
            or verif.proveedor_id != orden.proveedor_id
            or verif.folio_orden != orden.folio_orden
            or verif.canal_envio.upper() != req.canal_envio.upper()
            or verif.estado_entrega.upper() not in ("ENVIADO", "ENTREGADO", "ACUSADO")
            or len(str(verif.acuse_sha256 or "")) != 64
        ):
            raise ErrorPoliticaComprasNativo(
                "ACUSE_PORTAL_NO_VERIFICADO",
                "No existe acuse verificado en Portal de Proveedores para esta orden y proveedor.",
            )

        now = _utc_now()
        evidencia = {
            "canal_envio": verif.canal_envio,
            "acuse_portal_referencia": verif.acuse_referencia,
            "destino_notificacion": verif.destino_notificacion,
            "usuario_portal_id": verif.usuario_portal_id,
            "estado_entrega": verif.estado_entrega,
            "acuse_sha256": verif.acuse_sha256,
            "verificado_en_utc": verif.verificado_en_utc.isoformat(),
            "fuente_verificacion": verif.fuente,
            "confirmado_por_usuario_id": uid,
            "confirmado_en_utc": now.isoformat(),
            "observaciones": req.observaciones,
        }
        evento = EventoTrazabilidadCompra(
            timestamp_utc=now,
            etapa="PORTAL_PROVEEDORES",
            accion="CONFIRMAR_ENVIO_OC_PORTAL",
            actor_usuario_id=uid,
            entidad_tipo="Compras_Ordenes",
            entidad_id=str(orden.orden_compra_id),
            folio=orden.folio_orden,
            pedido_compra_id=orden.pedido_compra_id,
            orden_compra_id=orden.orden_compra_id,
            empresa_id=orden.empresa_id,
            unidad_negocio_pk=orden.unidad_negocio_pk,
            detalle=evidencia,
        )
        return self._repo.marcar_orden_enviada_portal_atomico(
            orden_id=orden_compra_id,
            row_ver_esperado=req.row_ver_esperado,
            evidencia_envio=evidencia,
            actor_usuario_id=uid,
            evento=evento,
        )

    # ------------------------------------------------------------------
    # 5. RECEPCION PARCIAL + MOVIMIENTO DE INVENTARIO ATOMICO
    # ------------------------------------------------------------------

    def registrar_recepcion_parcial(
        self,
        req: RegistrarRecepcionParcialRequest,
        current_user: Mapping[str, Any],
    ) -> ResultadoRecepcionEInventario:
        orden = self._repo.obtener_orden_por_id(req.orden_compra_id)
        if orden is None:
            raise ErrorDominioComprasNativo("ORDEN_COMPRA_NO_ENCONTRADA", str(req.orden_compra_id))

        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_RECIBIR,
            empresa_id=orden.empresa_id,
            unidad_negocio_pk=orden.unidad_negocio_pk,
            almacen_id=orden.almacen_id,
        )

        fp = _fingerprint({"op": "REGISTRAR_RECEPCION", "actor": uid, **req.model_dump(mode="json")})
        reg_prev = self._validar_idempotencia_existente(
            operacion="REGISTRAR_RECEPCION",
            idempotency_key=req.idempotency_key,
            empresa_id=orden.empresa_id,
            unidad_negocio_pk=orden.unidad_negocio_pk,
            actor_usuario_id=uid,
            payload_fingerprint=fp,
        )
        if reg_prev is not None:
            rec_existente = self._repo.obtener_recepcion_por_id(reg_prev.entidad_id)
            if rec_existente is None:
                raise ErrorIdempotenciaComprasNativo("IDEMPOTENCY_TARGET_NOT_FOUND")
            movs = self._repo.listar_movimientos_por_recepcion(rec_existente.recepcion_compra_id)
            return ResultadoRecepcionEInventario(
                orden=orden,
                recepcion=rec_existente,
                movimiento_inventario=movs[0] if movs else None,
                existencias_actualizadas=(),
                idempotente_reutilizada=True,
            )

        # Validar proveedor aun autorizado y segregacion autorizador != almacenista
        proveedor = self._repo.obtener_proveedor(orden.proveedor_id)
        if proveedor is None or not proveedor.activo or proveedor.estatus_proveedor_id != 1:
            raise ErrorPoliticaComprasNativo("PROVEEDOR_NO_AUTORIZADO")

        pedido = self._repo.obtener_pedido_por_id(orden.pedido_compra_id)
        if pedido is not None and pedido.autorizador_usuario_id is not None and uid == pedido.autorizador_usuario_id:
            raise ErrorPoliticaComprasNativo(
                "SEGREGACION_AUTORIZADOR_ALMACENISTA_VIOLADA",
                "El autorizador del pedido no puede registrar la recepcion fisica.",
            )

        if orden.estatus_id not in (
            EstatusOrdenCompra.AUTORIZADA,
            EstatusOrdenCompra.ENVIADA,
            EstatusOrdenCompra.SURTIDO_PARCIAL,
        ):
            raise ErrorPoliticaComprasNativo("ORDEN_NO_RECIBIBLE_EN_ESTADO_ACTUAL", orden.estatus_id.name)
        if orden.row_ver != req.row_ver_orden_esperado:
            raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

        # Verificar tipo de movimiento canonico DB-driven antes de mutar (fail-closed, sin hardcodes)
        tipo_mov = self._repo.resolver_tipo_movimiento_por_codigo(TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO)
        if tipo_mov is None or not tipo_mov.activo:
            raise ErrorPoliticaComprasNativo(
                "TIPO_MOVIMIENTO_NO_CONFIGURADO",
                f"Catalogo dbo.Inventario_TipoMovimiento sin registro activo para {TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO}.",
            )

        lineas_oc_map = {ln.detalle_orden_compra_id: ln for ln in orden.lineas}
        now = _utc_now()
        lineas_rec: list[LineaRecepcionRecord] = []
        sub_acc = Decimal("0.00")
        desc_acc = Decimal("0.00")
        imp_acc = Decimal("0.00")
        tiene_incidencias = False
        queda_pendiente = False

        recibidos_en_lote: dict[int, Decimal] = {}
        for idx, lr in enumerate(req.lineas, start=1):
            oln = lineas_oc_map.get(lr.orden_detalle_id)
            if oln is None:
                raise ErrorDominioComprasNativo("DETALLE_ORDEN_NO_ENCONTRADO", str(lr.orden_detalle_id))
            if lr.cantidad_rechazada > lr.cantidad_recibida:
                raise ErrorDominioComprasNativo("CANTIDAD_RECHAZADA_EXCEDE_RECIBIDA")
            aceptada = q4(lr.cantidad_recibida - lr.cantidad_rechazada)
            if aceptada <= 0:
                raise ErrorDominioComprasNativo("CANTIDAD_ACEPTADA_DEBE_SER_POSITIVA")

            acum = recibidos_en_lote.get(oln.detalle_orden_compra_id, Decimal("0")) + aceptada
            if acum > oln.cantidad_pendiente:
                raise ErrorDominioComprasNativo(
                    "CANTIDAD_EXCEDE_PENDIENTE",
                    f"Linea {oln.detalle_orden_compra_id}: aceptada {acum} > pendiente {oln.cantidad_pendiente}.",
                )
            recibidos_en_lote[oln.detalle_orden_compra_id] = acum
            if lr.cantidad_rechazada > 0:
                tiene_incidencias = True

            # Aplicar descuento e impuestos exactos de la linea de OC (costo neto real para recepcion e inventario)
            costo_neto = oln.precio_unitario_neto
            rln = LineaRecepcionRecord(
                recepcion_detalle_id=0,
                recepcion_compra_id=0,
                orden_detalle_id=oln.detalle_orden_compra_id,
                renglon=idx,
                producto_id=oln.producto_id,
                presentacion_producto_id=oln.presentacion_producto_id,
                cantidad_esperada=oln.cantidad_pendiente,
                cantidad_recibida=q4(lr.cantidad_recibida),
                cantidad_rechazada=q4(lr.cantidad_rechazada),
                costo_unitario=costo_neto,
                descuento_porcentaje=oln.descuento_porcentaje,
                tasa_impuesto=oln.tasa_impuesto,
                costo_unitario_bruto=oln.precio_unitario,
                unidad_medida=oln.unidad_medida,
                factor_conversion_inventario=oln.factor_conversion_inventario,
                tipo_cambio=orden.tipo_cambio,
                lote=lr.lote,
                fecha_caducidad=lr.fecha_caducidad,
            )
            bruto_ln = q2(aceptada * oln.precio_unitario)
            sub_ln = rln.subtotal_linea
            imp_ln = rln.impuesto_linea
            desc_acc += q2(bruto_ln - sub_ln)
            sub_acc += sub_ln
            imp_acc += imp_ln
            lineas_rec.append(rln)

        for oln in orden.lineas:
            pend_restante = q4(oln.cantidad_pendiente - recibidos_en_lote.get(oln.detalle_orden_compra_id, Decimal("0")))
            if pend_restante > 0:
                queda_pendiente = True

        est_rec = (
            EstatusRecepcionCompra.CON_INCIDENTES
            if tiene_incidencias
            else (EstatusRecepcionCompra.PARCIAL if queda_pendiente else EstatusRecepcionCompra.CONCLUIDA)
        )
        folio_rec = _folio("REC", now)  # Folio operativo independiente de idempotency_key
        recepcion = RecepcionCompraRecord(
            recepcion_compra_id=0,
            folio_recepcion=folio_rec,
            orden_compra_id=orden.orden_compra_id,
            empresa_id=orden.empresa_id,
            unidad_negocio_pk=orden.unidad_negocio_pk,
            sucursal_id=orden.sucursal_id,
            almacen_id=orden.almacen_id,
            proveedor_id=orden.proveedor_id,
            recibio_usuario_id=uid,
            estatus_id=est_rec,
            movimiento_inventario_id=None,
            subtotal=q2(sub_acc),
            descuento_total=q2(desc_acc),
            impuesto_total=q2(imp_acc),
            total=q2(sub_acc + imp_acc),
            tiene_incidencias=tiene_incidencias,
            idempotency_key=req.idempotency_key,
            payload_fingerprint=fp,
            created_at_utc=now,
            documento_proveedor=req.documento_proveedor,
            observaciones=req.observaciones,
            lineas=lineas_rec,
        )
        reg_idemp = RegistroIdempotenciaCompra(
            operacion="REGISTRAR_RECEPCION",
            idempotency_key=req.idempotency_key,
            empresa_id=orden.empresa_id,
            unidad_negocio_pk=orden.unidad_negocio_pk,
            actor_usuario_id=uid,
            payload_fingerprint=fp,
            entidad_tipo="Compras_Recepciones",
            entidad_id=0,
            folio=folio_rec,
            created_at_utc=now,
        )
        evento = EventoTrazabilidadCompra(
            timestamp_utc=now,
            etapa="RECEPCION_INVENTARIO",
            accion="REGISTRAR_RECEPCION_PARCIAL" if queda_pendiente else "REGISTRAR_RECEPCION_TOTAL",
            actor_usuario_id=uid,
            entidad_tipo="Compras_Recepciones",
            entidad_id="0",
            folio=folio_rec,
            pedido_compra_id=orden.pedido_compra_id,
            orden_compra_id=orden.orden_compra_id,
            empresa_id=orden.empresa_id,
            unidad_negocio_pk=orden.unidad_negocio_pk,
            detalle={
                "pedido_compra_id": orden.pedido_compra_id,
                "orden_compra_id": orden.orden_compra_id,
                "valor_recibido": str(recepcion.total),
                "descuento_total": str(recepcion.descuento_total),
                "impuesto_total": str(recepcion.impuesto_total),
            },
        )
        oc_act, rec_creada, mov_creado, existencias = self._repo.registrar_recepcion_e_inventario_atomico(
            orden=orden,
            recepcion=recepcion,
            row_ver_orden_esperado=req.row_ver_orden_esperado,
            actor_usuario_id=uid,
            idempotencia=reg_idemp,
            evento=evento,
        )
        return ResultadoRecepcionEInventario(
            orden=oc_act,
            recepcion=rec_creada,
            movimiento_inventario=mov_creado,
            existencias_actualizadas=tuple(existencias),
            idempotente_reutilizada=False,
        )

    # ------------------------------------------------------------------
    # 6. CANCELACION Y RECUPERACION CON PERSISTENCIA DE DETALLES
    # ------------------------------------------------------------------

    def cancelar_pedido(
        self,
        pedido_compra_id: int,
        req: CancelarDocumentoRequest,
        current_user: Mapping[str, Any],
    ) -> PedidoCompraRecord:
        pedido = self._repo.obtener_pedido_por_id(pedido_compra_id)
        if pedido is None:
            raise ErrorDominioComprasNativo("PEDIDO_NO_ENCONTRADO", str(pedido_compra_id))
        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_SOLICITAR,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            almacen_id=pedido.almacen_id,
        )
        if pedido.estatus_id in (EstatusPedidoCompra.ATENDIDO_PARCIAL, EstatusPedidoCompra.ATENDIDO_TOTAL, EstatusPedidoCompra.CERRADO):
            raise ErrorPoliticaComprasNativo("PEDIDO_YA_ATENDIDO_NO_CANCELABLE", pedido.estatus_id.name)
        evento = EventoTrazabilidadCompra(
            timestamp_utc=_utc_now(),
            etapa="CANCELACION",
            accion="CANCELAR_PEDIDO",
            actor_usuario_id=uid,
            entidad_tipo="Compras_Pedidos",
            entidad_id=str(pedido.pedido_compra_id),
            folio=pedido.folio_pedido,
            pedido_compra_id=pedido.pedido_compra_id,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            detalle={"pedido_compra_id": pedido.pedido_compra_id, "motivo": req.motivo},
        )
        return self._repo.cancelar_pedido_atomico(
            pedido_id=pedido_compra_id,
            row_ver_esperado=req.row_ver_esperado,
            motivo=req.motivo,
            actor_usuario_id=uid,
            evento=evento,
        )

    def cancelar_orden_pendiente(
        self,
        orden_compra_id: int,
        req: CancelarDocumentoRequest,
        current_user: Mapping[str, Any],
    ) -> OrdenCompraRecord:
        """Cancela SOLO el saldo pendiente de una OC (nunca borra inventario ya recibido)."""
        orden = self._repo.obtener_orden_por_id(orden_compra_id)
        if orden is None:
            raise ErrorDominioComprasNativo("ORDEN_COMPRA_NO_ENCONTRADA", str(orden_compra_id))
        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_EMITIR_OC,
            empresa_id=orden.empresa_id,
            unidad_negocio_pk=orden.unidad_negocio_pk,
            almacen_id=orden.almacen_id,
        )
        if orden.estatus_id in (EstatusOrdenCompra.SURTIDA_TOTAL, EstatusOrdenCompra.CANCELADA, EstatusOrdenCompra.CERRADA):
            raise ErrorPoliticaComprasNativo("ORDEN_NO_CANCELABLE_EN_ESTADO_ACTUAL", orden.estatus_id.name)
        evento = EventoTrazabilidadCompra(
            timestamp_utc=_utc_now(),
            etapa="CANCELACION",
            accion="CANCELAR_SALDO_PENDIENTE_OC",
            actor_usuario_id=uid,
            entidad_tipo="Compras_Ordenes",
            entidad_id=str(orden.orden_compra_id),
            folio=orden.folio_orden,
            pedido_compra_id=orden.pedido_compra_id,
            orden_compra_id=orden.orden_compra_id,
            empresa_id=orden.empresa_id,
            unidad_negocio_pk=orden.unidad_negocio_pk,
            detalle={"pedido_compra_id": orden.pedido_compra_id, "orden_compra_id": orden.orden_compra_id, "motivo": req.motivo},
        )
        return self._repo.cancelar_orden_pendiente_atomico(
            orden_id=orden_compra_id,
            row_ver_esperado=req.row_ver_esperado,
            motivo=req.motivo,
            actor_usuario_id=uid,
            evento=evento,
        )

    def recuperar_pedido_rechazado(
        self,
        pedido_compra_id: int,
        req: RecuperarPedidoRechazadoRequest,
        current_user: Mapping[str, Any],
    ) -> PedidoCompraRecord:
        """Ajusta lineas del pedido RECHAZADO, las persiste en Compras_PedidosDetalle y regresa a BORRADOR."""
        pedido = self._repo.obtener_pedido_por_id(pedido_compra_id)
        if pedido is None:
            raise ErrorDominioComprasNativo("PEDIDO_NO_ENCONTRADO", str(pedido_compra_id))
        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_SOLICITAR,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            almacen_id=pedido.almacen_id,
        )
        if uid != pedido.solicitante_usuario_id:
            raise ErrorPoliticaComprasNativo("RECUPERACION_SOLO_SOLICITANTE")
        if pedido.estatus_id != EstatusPedidoCompra.RECHAZADO:
            raise ErrorPoliticaComprasNativo("PEDIDO_NO_RECHAZADO", pedido.estatus_id.name)
        if pedido.row_ver != req.row_ver_esperado:
            raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

        ajustes_map = {a.detalle_pedido_compra_id: a for a in req.ajustes_lineas}
        lineas_ids = {ln.detalle_pedido_compra_id for ln in pedido.lineas}
        for det_id in set(req.nueva_cantidad_por_detalle.keys()) | set(ajustes_map.keys()):
            if det_id not in lineas_ids:
                raise ErrorDominioComprasNativo("DETALLE_PEDIDO_NO_PERTENECE_AL_PEDIDO", str(det_id))

        sub = Decimal("0.00")
        imp = Decimal("0.00")
        desc = Decimal("0.00")
        cambios_lineas: list[dict[str, Any]] = []
        for ln in pedido.lineas:
            cant_ant = ln.cantidad
            prec_ant = ln.precio_estimado
            if ln.detalle_pedido_compra_id in req.nueva_cantidad_por_detalle:
                nueva = q4(req.nueva_cantidad_por_detalle[ln.detalle_pedido_compra_id])
                if nueva <= 0:
                    raise ErrorDominioComprasNativo("CANTIDAD_AJUSTADA_INVALIDA")
                ln.cantidad = nueva
            if ln.detalle_pedido_compra_id in ajustes_map:
                aj = ajustes_map[ln.detalle_pedido_compra_id]
                if aj.cantidad is not None:
                    ln.cantidad = q4(aj.cantidad)
                if aj.precio_estimado is not None:
                    ln.precio_estimado = q4(aj.precio_estimado)
                if aj.descuento_porcentaje is not None:
                    ln.descuento_porcentaje = q2(aj.descuento_porcentaje)
                if aj.observaciones is not None:
                    ln.observaciones = aj.observaciones
            if ln.cantidad != cant_ant or ln.precio_estimado != prec_ant:
                cambios_lineas.append(
                    {
                        "detalle_pedido_compra_id": ln.detalle_pedido_compra_id,
                        "cantidad_anterior": str(cant_ant),
                        "cantidad_nueva": str(ln.cantidad),
                        "precio_anterior": str(prec_ant),
                        "precio_nuevo": str(ln.precio_estimado),
                    }
                )
            bruto = q2(ln.cantidad * ln.precio_estimado)
            desc += q2(bruto - ln.subtotal_linea)
            sub += ln.subtotal_linea
            imp += ln.impuesto_importe

        pedido.subtotal = q2(sub)
        pedido.descuento_total = q2(desc)
        pedido.impuesto_total = q2(imp)
        pedido.total = q2(sub + imp)
        pedido.estatus_id = EstatusPedidoCompra.BORRADOR
        pedido.autorizacion_id = None
        pedido.autorizador_usuario_id = None
        pedido.auditoria_cobertura_ok = False
        pedido.auditoria_presupuesto_ok = False
        pedido.observaciones = f"{pedido.observaciones or ''} | Recuperado: {req.motivo_ajuste.strip()}".strip()

        evento = EventoTrazabilidadCompra(
            timestamp_utc=_utc_now(),
            etapa="RECUPERACION",
            accion="RECUPERAR_PEDIDO_RECHAZADO",
            actor_usuario_id=uid,
            entidad_tipo="Compras_Pedidos",
            entidad_id=str(pedido.pedido_compra_id),
            folio=pedido.folio_pedido,
            pedido_compra_id=pedido.pedido_compra_id,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            detalle={
                "pedido_compra_id": pedido.pedido_compra_id,
                "nuevo_total": str(pedido.total),
                "motivo_ajuste": req.motivo_ajuste,
                "cambios_lineas": cambios_lineas,
            },
        )
        return self._repo.recuperar_pedido_rechazado_atomico(
            pedido=pedido,
            row_ver_esperado=req.row_ver_esperado,
            evento=evento,
        )

    # ------------------------------------------------------------------
    # 7. TRAZABILIDAD SQL PERSISTENTE Y EXPEDIENTE COMPARTIDO MULTISESION
    # ------------------------------------------------------------------

    def consultar_trazabilidad_expediente(
        self,
        *,
        pedido_compra_id: int,
        orden_compra_id: Optional[int],
        current_user: Mapping[str, Any],
    ) -> dict[str, Any]:
        pedido = self._repo.obtener_pedido_por_id(pedido_compra_id)
        if pedido is None:
            raise ErrorDominioComprasNativo("PEDIDO_NO_ENCONTRADO", str(pedido_compra_id))
        uid = self._verificar_rbac_y_alcance(
            current_user,
            permiso_codigo=PERM_COMPRAS_VER,
            empresa_id=pedido.empresa_id,
            unidad_negocio_pk=pedido.unidad_negocio_pk,
            almacen_id=pedido.almacen_id,
        )

        orden: Optional[OrdenCompraRecord] = None
        if orden_compra_id is not None:
            orden = self._repo.obtener_orden_por_id(orden_compra_id)
            if orden is None:
                raise ErrorDominioComprasNativo("ORDEN_COMPRA_NO_ENCONTRADA", str(orden_compra_id))
            if (
                orden.pedido_compra_id != pedido.pedido_compra_id
                or orden.empresa_id != pedido.empresa_id
                or orden.unidad_negocio_pk.casefold() != pedido.unidad_negocio_pk.casefold()
            ):
                raise ErrorPoliticaComprasNativo(
                    "ORDEN_NO_PERTENECE_AL_PEDIDO",
                    f"OC {orden.orden_compra_id} no corresponde al pedido {pedido.pedido_compra_id} o a su alcance.",
                )
        else:
            # Resolver automaticamente la OC vinculada al pedido para reanudacion multisesion
            for cand in self._repo.listar_ordenes_por_alcance(
                empresa_id=pedido.empresa_id,
                unidad_negocio_pk=pedido.unidad_negocio_pk,
            ):
                if cand.pedido_compra_id == pedido.pedido_compra_id:
                    orden = cand
                    break

        recepciones = self._repo.listar_recepciones_por_orden(orden.orden_compra_id) if orden else []
        movimientos = []
        for rec in recepciones:
            movimientos.extend(self._repo.listar_movimientos_por_recepcion(rec.recepcion_compra_id))
        eventos = self._repo.listar_eventos_expediente(pedido.pedido_compra_id)
        permisos = self.obtener_permisos_efectivos(current_user)
        acciones = self._calcular_acciones_permitidas(uid=uid, permisos=permisos, pedido=pedido, orden=orden)

        return {
            "permisos_efectivos": permisos,
            "acciones_permitidas": acciones,
            "fuente_bitacora": "dbo.Operativo_BitacoraCompras",
            "certification_disclaimer": CERTIFICACION_ALCANCE_DISCLAIMER,
            "pedido": {
                "pedido_compra_id": pedido.pedido_compra_id,
                "folio_pedido": pedido.folio_pedido,
                "empresa_id": pedido.empresa_id,
                "unidad_negocio_pk": pedido.unidad_negocio_pk,
                "almacen_id": pedido.almacen_id,
                "almacen_nombre": pedido.almacen_nombre,
                "proveedor_id": pedido.proveedor_sugerido_id,
                "proveedor_nombre": pedido.proveedor_nombre,
                "moneda_id": pedido.moneda_id,
                "moneda_codigo": pedido.moneda_codigo,
                "categoria_presupuesto": pedido.categoria_presupuesto,
                "subcategoria_presupuesto": pedido.subcategoria_presupuesto,
                "estatus": pedido.estatus_id.name,
                "autorizacion_id": pedido.autorizacion_id,
                "subtotal": str(pedido.subtotal),
                "descuento_total": str(pedido.descuento_total),
                "impuesto_total": str(pedido.impuesto_total),
                "total": str(pedido.total),
                "row_ver": pedido.row_ver,
                "lineas": [
                    {
                        "detalle_pedido_compra_id": ln.detalle_pedido_compra_id,
                        "producto_id": ln.producto_id,
                        "codigo_producto": ln.codigo_producto,
                        "nombre_producto": ln.nombre_producto,
                        "unidad_medida": ln.unidad_medida,
                        "factor_conversion_inventario": str(ln.factor_conversion_inventario),
                        "cantidad": str(ln.cantidad),
                        "precio_estimado": str(ln.precio_estimado),
                        "descuento_porcentaje": str(ln.descuento_porcentaje),
                        "tasa_impuesto": str(ln.tasa_impuesto),
                        "total_linea": str(ln.total_linea),
                    }
                    for ln in pedido.lineas
                ],
            },
            "orden_compra": (
                {
                    "orden_compra_id": orden.orden_compra_id,
                    "folio_orden": orden.folio_orden,
                    "estatus": orden.estatus_id.name,
                    "proveedor_id": orden.proveedor_id,
                    "proveedor_nombre": orden.proveedor_nombre,
                    "moneda_codigo": orden.moneda_codigo,
                    "subtotal": str(orden.subtotal),
                    "descuento_total": str(orden.descuento_total),
                    "impuesto_total": str(orden.impuesto_total),
                    "total": str(orden.total),
                    "valor_recibido": str(orden.valor_recibido_total),
                    "compromiso_pendiente": str(orden.compromiso_pendiente_total),
                    "evidencia_envio_portal": orden.evidencia_envio_portal,
                    "fecha_envio_portal_utc": orden.fecha_envio_portal_utc.isoformat() if orden.fecha_envio_portal_utc else None,
                    "row_ver": orden.row_ver,
                    "lineas": [
                        {
                            "detalle_orden_compra_id": ln.detalle_orden_compra_id,
                            "producto_id": ln.producto_id,
                            "codigo_producto": ln.codigo_producto,
                            "nombre_producto": ln.nombre_producto,
                            "unidad_medida": ln.unidad_medida,
                            "factor_conversion_inventario": str(ln.factor_conversion_inventario),
                            "cantidad": str(ln.cantidad),
                            "cantidad_recibida": str(ln.cantidad_recibida),
                            "cantidad_cancelada": str(ln.cantidad_cancelada),
                            "cantidad_pendiente": str(ln.cantidad_pendiente),
                            "precio_unitario": str(ln.precio_unitario),
                            "descuento_porcentaje": str(ln.descuento_porcentaje),
                            "tasa_impuesto": str(ln.tasa_impuesto),
                            "valor_recibido": str(ln.valor_recibido),
                            "compromiso_pendiente": str(ln.compromiso_pendiente),
                        }
                        for ln in orden.lineas
                    ],
                }
                if orden
                else None
            ),
            "recepciones": [
                {
                    "recepcion_compra_id": r.recepcion_compra_id,
                    "folio_recepcion": r.folio_recepcion,
                    "estatus": r.estatus_id.name,
                    "subtotal": str(r.subtotal),
                    "descuento_total": str(r.descuento_total),
                    "impuesto_total": str(r.impuesto_total),
                    "total": str(r.total),
                    "tiene_incidencias": r.tiene_incidencias,
                    "movimiento_inventario_id": r.movimiento_inventario_id,
                }
                for r in recepciones
            ],
            "movimientos_inventario": [
                {
                    "movimiento_id": m.movimiento_id,
                    "tipo_movimiento_id": m.tipo_movimiento_id,
                    "folio_referencia": m.folio_referencia,
                    "referencia_id": m.referencia_id,
                    "detalles": m.detalles,
                }
                for m in movimientos
            ],
            "eventos": [
                {
                    "evento_id": ev.evento_id,
                    "timestamp_utc": ev.timestamp_utc.isoformat(),
                    "etapa": ev.etapa,
                    "accion": ev.accion,
                    "actor_usuario_id": ev.actor_usuario_id,
                    "entidad_tipo": ev.entidad_tipo,
                    "entidad_id": ev.entidad_id,
                    "folio": ev.folio,
                    "fuente_bitacora": ev.fuente_bitacora,
                    "detalle": dict(ev.detalle),
                }
                for ev in eventos
            ],
        }
