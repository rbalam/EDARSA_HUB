"""Endpoints HTTP FastAPI P0-R2 — Flujo Nativo E2E de COMPRAS.

Montado bajo /api/v2/compras-nativas via modules.fase2_operativo.router
(sin modificar backend/server.py).
Todos los endpoints exigen autenticacion JWT + RBAC SQL diferenciado + alcance
empresa/unidad/almacen y exponen catalogos y bandejas operativas sin IDs hardcodeados.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from core.security import get_current_user

from .native_e2e_contracts import (
    AuditoriaPresupuestoRequest,
    CancelarDocumentoRequest,
    EmitirOrdenCompraRequest,
    EnviarOrdenPortalProveedorRequest,
    PedidoCompraCreate,
    RecuperarPedidoRechazadoRequest,
    RegistrarRecepcionParcialRequest,
    ResolverAutorizacionPedidoRequest,
)
from .native_e2e_repository import ConflictoConcurrenciaRowVerError, MovimientoDuplicadoBloqueadoError
from .native_e2e_service import (
    ComprasNativoE2EService,
    ErrorDominioComprasNativo,
    ErrorIdempotenciaComprasNativo,
    ErrorPoliticaComprasNativo,
)

router = APIRouter(prefix="/compras-nativas", tags=["Compras-Nativo-E2E"])


def get_compras_nativo_service() -> ComprasNativoE2EService:
    return ComprasNativoE2EService()


def _map_domain_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ErrorPoliticaComprasNativo):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"codigo": exc.codigo, "mensaje": str(exc)})
    if isinstance(exc, (ConflictoConcurrenciaRowVerError, ErrorIdempotenciaComprasNativo, MovimientoDuplicadoBloqueadoError)):
        code = getattr(exc, "codigo", "CONFLICTO_OPERATIVO")
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"codigo": code, "mensaje": str(exc)})
    if isinstance(exc, ErrorDominioComprasNativo):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"codigo": exc.codigo, "mensaje": str(exc)})
    return HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="ERROR_INTERNO_COMPRAS_NATIVO")


@router.get("/catalogos")
def obtener_catalogos_nativos(
    empresa_id: int = Query(..., gt=0),
    unidad_negocio_pk: str = Query(..., min_length=1, max_length=64),
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        return svc.obtener_catalogos(
            empresa_id=empresa_id,
            unidad_negocio_pk=unidad_negocio_pk,
            current_user=current_user,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.get("/bandejas")
def listar_bandejas_nativas(
    empresa_id: int = Query(..., gt=0),
    unidad_negocio_pk: str = Query(..., min_length=1, max_length=64),
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        return svc.listar_bandejas(
            empresa_id=empresa_id,
            unidad_negocio_pk=unidad_negocio_pk,
            current_user=current_user,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/pedidos", status_code=status.HTTP_201_CREATED)
def crear_pedido_nativo(
    payload: PedidoCompraCreate,
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        pedido, reutilizado = svc.crear_pedido(payload, current_user)
        return {
            "idempotente_reutilizada": reutilizado,
            "pedido_compra_id": pedido.pedido_compra_id,
            "folio_pedido": pedido.folio_pedido,
            "estatus": pedido.estatus_id.name,
            "almacen_nombre": pedido.almacen_nombre,
            "proveedor_nombre": pedido.proveedor_nombre,
            "moneda_codigo": pedido.moneda_codigo,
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
                    "cantidad": str(ln.cantidad),
                    "unidad_medida": ln.unidad_medida,
                    "factor_conversion_inventario": str(ln.factor_conversion_inventario),
                    "precio_estimado": str(ln.precio_estimado),
                    "descuento_porcentaje": str(ln.descuento_porcentaje),
                    "tasa_impuesto": str(ln.tasa_impuesto),
                    "total_linea": str(ln.total_linea),
                }
                for ln in pedido.lineas
            ],
        }
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/pedidos/{pedido_compra_id}/auditar-presupuesto")
def auditar_y_presupuestar_pedido(
    pedido_compra_id: int,
    payload: AuditoriaPresupuestoRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        res = svc.auditar_y_evaluar_presupuesto(pedido_compra_id, payload, current_user)
        ev = res.evaluacion_presupuesto
        return {
            "pedido_compra_id": res.pedido.pedido_compra_id,
            "folio_pedido": res.pedido.folio_pedido,
            "estatus": res.pedido.estatus_id.name,
            "autorizacion_id": res.pedido.autorizacion_id,
            "cobertura_ok": res.cobertura_ok,
            "presupuesto_ok": res.presupuesto_ok,
            "servicios_integrados": list(res.servicios_integrados),
            "row_ver": res.pedido.row_ver,
            "detalle_cobertura": list(res.detalle_cobertura),
            "presupuesto": (
                {
                    "semaforo": ev.semaforo,
                    "disponible_mensual": str(ev.disponible_mensual_efectivo),
                    "disponible_quincenal": str(ev.disponible_quincenal_efectivo),
                    "nodos": [
                        {
                            "nivel": n.nivel,
                            "clave_nivel": n.clave_nivel,
                            "moneda_codigo": n.moneda_codigo,
                            "disponible_mensual": str(n.disponible_mensual),
                            "disponible_quincenal": str(n.disponible_quincenal),
                            "reservado": str(n.monto_reservado_pedidos),
                            "comprometido": str(n.monto_comprometido_ordenes),
                        }
                        for n in ev.nodos
                    ],
                }
                if ev
                else None
            ),
        }
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/pedidos/{pedido_compra_id}/autorizacion")
def resolver_autorizacion_pedido_nativo(
    pedido_compra_id: int,
    payload: ResolverAutorizacionPedidoRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        ped = svc.resolver_autorizacion_pedido(pedido_compra_id, payload, current_user)
        return {
            "pedido_compra_id": ped.pedido_compra_id,
            "folio_pedido": ped.folio_pedido,
            "estatus": ped.estatus_id.name,
            "autorizacion_id": ped.autorizacion_id,
            "row_ver": ped.row_ver,
        }
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/ordenes", status_code=status.HTTP_201_CREATED)
def emitir_orden_compra_nativa(
    payload: EmitirOrdenCompraRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        oc, reutilizada = svc.emitir_orden_compra(payload, current_user)
        return {
            "idempotente_reutilizada": reutilizada,
            "orden_compra_id": oc.orden_compra_id,
            "folio_orden": oc.folio_orden,
            "pedido_compra_id": oc.pedido_compra_id,
            "estatus": oc.estatus_id.name,
            "proveedor_nombre": oc.proveedor_nombre,
            "moneda_codigo": oc.moneda_codigo,
            "subtotal": str(oc.subtotal),
            "descuento_total": str(oc.descuento_total),
            "impuesto_total": str(oc.impuesto_total),
            "total": str(oc.total),
            "compromiso_pendiente": str(oc.compromiso_pendiente_total),
            "evidencia_envio_portal": oc.evidencia_envio_portal,
            "row_ver": oc.row_ver,
            "lineas": [
                {
                    "detalle_orden_compra_id": ln.detalle_orden_compra_id,
                    "producto_id": ln.producto_id,
                    "codigo_producto": ln.codigo_producto,
                    "nombre_producto": ln.nombre_producto,
                    "unidad_medida": ln.unidad_medida,
                    "factor_conversion_inventario": str(ln.factor_conversion_inventario),
                    "cantidad": str(ln.cantidad),
                    "cantidad_pendiente": str(ln.cantidad_pendiente),
                    "precio_unitario": str(ln.precio_unitario),
                    "descuento_porcentaje": str(ln.descuento_porcentaje),
                    "tasa_impuesto": str(ln.tasa_impuesto),
                    "total_linea": str(ln.total_linea),
                }
                for ln in oc.lineas
            ],
        }
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/ordenes/{orden_compra_id}/enviar-portal")
def confirmar_envio_orden_portal_nativa(
    orden_compra_id: int,
    payload: EnviarOrdenPortalProveedorRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        oc = svc.confirmar_envio_portal_proveedor(orden_compra_id, payload, current_user)
        return {
            "orden_compra_id": oc.orden_compra_id,
            "folio_orden": oc.folio_orden,
            "estatus": oc.estatus_id.name,
            "evidencia_envio_portal": oc.evidencia_envio_portal,
            "row_ver": oc.row_ver,
        }
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/recepciones", status_code=status.HTTP_201_CREATED)
def registrar_recepcion_parcial_nativa(
    payload: RegistrarRecepcionParcialRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        res = svc.registrar_recepcion_parcial(payload, current_user)
        return {
            "idempotente_reutilizada": res.idempotente_reutilizada,
            "recepcion_compra_id": res.recepcion.recepcion_compra_id,
            "folio_recepcion": res.recepcion.folio_recepcion,
            "estatus_recepcion": res.recepcion.estatus_id.name,
            "subtotal_recibido": str(res.recepcion.subtotal),
            "descuento_total": str(res.recepcion.descuento_total),
            "impuesto_total": str(res.recepcion.impuesto_total),
            "valor_recibido": str(res.recepcion.total),
            "movimiento_inventario_id": res.recepcion.movimiento_inventario_id,
            "orden_compra_id": res.orden.orden_compra_id,
            "estatus_orden": res.orden.estatus_id.name,
            "row_ver_orden": res.orden.row_ver,
            "valor_recibido_acumulado": str(res.orden.valor_recibido_total),
            "compromiso_pendiente_orden": str(res.orden.compromiso_pendiente_total),
            "existencias_actualizadas": [asdict(ex) for ex in res.existencias_actualizadas],
        }
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/pedidos/{pedido_compra_id}/cancelar")
def cancelar_pedido_nativo(
    pedido_compra_id: int,
    payload: CancelarDocumentoRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        ped = svc.cancelar_pedido(pedido_compra_id, payload, current_user)
        return {"pedido_compra_id": ped.pedido_compra_id, "estatus": ped.estatus_id.name, "row_ver": ped.row_ver}
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/ordenes/{orden_compra_id}/cancelar-pendiente")
def cancelar_orden_pendiente_nativa(
    orden_compra_id: int,
    payload: CancelarDocumentoRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        oc = svc.cancelar_orden_pendiente(orden_compra_id, payload, current_user)
        return {
            "orden_compra_id": oc.orden_compra_id,
            "estatus": oc.estatus_id.name,
            "compromiso_pendiente": str(oc.compromiso_pendiente_total),
            "row_ver": oc.row_ver,
        }
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/pedidos/{pedido_compra_id}/recuperar")
def recuperar_pedido_rechazado_nativo(
    pedido_compra_id: int,
    payload: RecuperarPedidoRechazadoRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        ped = svc.recuperar_pedido_rechazado(pedido_compra_id, payload, current_user)
        return {
            "pedido_compra_id": ped.pedido_compra_id,
            "estatus": ped.estatus_id.name,
            "total": str(ped.total),
            "row_ver": ped.row_ver,
            "lineas": [
                {
                    "detalle_pedido_compra_id": ln.detalle_pedido_compra_id,
                    "cantidad": str(ln.cantidad),
                    "precio_estimado": str(ln.precio_estimado),
                    "total_linea": str(ln.total_linea),
                }
                for ln in ped.lineas
            ],
        }
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.get("/expedientes/{pedido_compra_id}")
@router.get("/trazabilidad/{pedido_compra_id}")
def consultar_trazabilidad_nativa(
    pedido_compra_id: int,
    orden_compra_id: Optional[int] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
    svc: ComprasNativoE2EService = Depends(get_compras_nativo_service),
) -> Dict[str, Any]:
    try:
        return svc.consultar_trazabilidad_expediente(
            pedido_compra_id=pedido_compra_id,
            orden_compra_id=orden_compra_id,
            current_user=current_user,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
