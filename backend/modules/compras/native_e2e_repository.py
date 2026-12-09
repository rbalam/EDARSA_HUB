"""Repositorio SQL transaccional P0-R3 para el ciclo nativo E2E de COMPRAS (0 DDL).

Tablas fisicas verificadas: Compras_Pedidos/Detalle/Estatus, Compras_Ordenes/Detalle/Estatus,
Compras_Recepciones/Detalle/Estatus, Inventario_Almacenes/Existencias/Movimientos/Detalle/TipoMovimiento,
Proveedor_Catalogo/Monedas/UsuariosPortal, Producto_Catalogo/Presentaciones/Familias/SubFamilias/Lineas,
Finanzas_Presupuestos, Unidades_Negocio, Usuario_Autorizaciones/Detalle/TiposAutorizacion/RolesContexto,
Operativo_BitacoraCompras, Operativo_Notificaciones_Queue.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from core.sql_first.db import (
    fetch_all_dict,
    fetch_all_dict_readonly,
    fetch_one_dict,
    fetch_one_dict_readonly,
    sql_connection,
)

from .native_e2e_contracts import (
    AUTORIZACION_TIPO_COMPRAS_OC,
    AcusePortalProveedorVerificado,
    AlmacenInfo,
    CategoriaPresupuestoCatalogInfo,
    EstatusCatalogInfo,
    EstatusOrdenCompra,
    EstatusPedidoCompra,
    EstatusRecepcionCompra,
    EventoTrazabilidadCompra,
    ExistenciaInventarioRecord,
    LineaOrdenRecord,
    LineaPedidoRecord,
    LineaRecepcionRecord,
    MonedaCatalogInfo,
    MovimientoInventarioRecord,
    NIVELES_JERARQUIA_PRESUPUESTO,
    NodoPresupuestoJerarquico,
    OrdenCompraRecord,
    PedidoCompraRecord,
    PresentacionProductoInfo,
    ProductoCatalogoInfo,
    ProveedorInfo,
    RecepcionCompraRecord,
    RegistroIdempotenciaCompra,
    TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO,
    TipoMovimientoCatalogInfo,
    q2,
    q4,
)


class ConflictoConcurrenciaRowVerError(ValueError):
    """Conflicto optimista de RowVer o bloqueo atomico."""

    def __init__(self, codigo: str = "ROWVER_CONCURRENCIA_CONFLICTO", detalle: str = ""):
        self.codigo = codigo
        super().__init__(f"{codigo}: {detalle}" if detalle else codigo)


class MovimientoDuplicadoBloqueadoError(RuntimeError):
    """Evita insertar mas de un movimiento de inventario para la misma recepcion."""


class ComprasNativoRepositoryProtocol(Protocol):
    def obtener_producto(self, producto_id: int) -> Optional[ProductoCatalogoInfo]: ...
    def obtener_presentacion(self, presentacion_id: int) -> Optional[PresentacionProductoInfo]: ...
    def obtener_almacen(self, almacen_id: int) -> Optional[AlmacenInfo]: ...
    def obtener_proveedor(self, proveedor_id: int) -> Optional[ProveedorInfo]: ...
    def obtener_moneda(self, moneda_id: int) -> Optional[MonedaCatalogInfo]: ...
    def resolver_tipo_movimiento_por_codigo(self, codigo: str) -> Optional[TipoMovimientoCatalogInfo]: ...
    def usuario_tiene_acceso_almacen(
        self, *, usuario_id: int, empresa_id: int, unidad_negocio_pk: str, almacen_id: int
    ) -> bool: ...
    def verificar_acuse_portal_proveedor(
        self,
        *,
        orden_compra_id: int,
        folio_orden: str,
        proveedor_id: int,
        acuse_referencia: str,
        destino_notificacion: str,
        canal_envio: str,
    ) -> Optional[AcusePortalProveedorVerificado]: ...
    def obtener_autorizacion_canonica_sql(self, autorizacion_id: int) -> Optional[Any]: ...
    def listar_catalogos_operativos(self, *, empresa_id: int, unidad_negocio_pk: str) -> dict[str, Any]: ...
    def obtener_existencia(
        self, *, sucursal_id: int, almacen_id: int, producto_id: int, presentacion_producto_id: Optional[int]
    ) -> Optional[ExistenciaInventarioRecord]: ...
    def obtener_en_transito(self, *, almacen_id: int, producto_id: int) -> Decimal: ...
    def obtener_presupuesto_jerarquico_nodos(
        self,
        *,
        empresa_id: int,
        unidad_negocio_pk: str,
        anio: int,
        mes: int,
        categoria: str,
        subcategoria: Optional[str],
        productos: Sequence[ProductoCatalogoInfo] = (),
        excluir_pedido_id: Optional[int] = None,
        for_update: bool = False,
    ) -> list[NodoPresupuestoJerarquico]: ...
    def obtener_idempotencia(self, *, operacion: str, idempotency_key: str) -> Optional[RegistroIdempotenciaCompra]: ...
    def obtener_pedido_por_id(self, pedido_id: int) -> Optional[PedidoCompraRecord]: ...
    def listar_pedidos_por_alcance(self, *, empresa_id: int, unidad_negocio_pk: str) -> list[PedidoCompraRecord]: ...
    def listar_ordenes_por_alcance(self, *, empresa_id: int, unidad_negocio_pk: str) -> list[OrdenCompraRecord]: ...
    def crear_pedido_atomico(
        self, pedido: PedidoCompraRecord, *, idempotencia: RegistroIdempotenciaCompra, evento: EventoTrazabilidadCompra
    ) -> PedidoCompraRecord: ...
    def solicitar_autorizacion_pedido_atomico(
        self,
        *,
        pedido: PedidoCompraRecord,
        row_ver_esperado: str,
        actor_usuario_id: int,
        enviar_a_autorizacion: bool,
        validar_presupuesto_en_lock: Optional[Callable[[list[NodoPresupuestoJerarquico]], None]],
        productos: Sequence[ProductoCatalogoInfo],
        evento: EventoTrazabilidadCompra,
    ) -> PedidoCompraRecord: ...
    def resolver_autorizacion_pedido_atomico(
        self,
        *,
        pedido: PedidoCompraRecord,
        row_ver_esperado: str,
        actor_usuario_id: int,
        aprobar: bool,
        comentario: str,
        validar_presupuesto_en_lock: Optional[Callable[[list[NodoPresupuestoJerarquico]], None]],
        productos: Sequence[ProductoCatalogoInfo],
        evento: EventoTrazabilidadCompra,
    ) -> PedidoCompraRecord: ...
    def recuperar_pedido_rechazado_atomico(
        self,
        *,
        pedido: PedidoCompraRecord,
        row_ver_esperado: str,
        evento: EventoTrazabilidadCompra,
    ) -> PedidoCompraRecord: ...
    def verificar_autorizacion_vigente_sql(
        self,
        *,
        autorizacion_id: int,
        entidad_id: str,
        monto: Optional[Decimal] = None,
        moneda_id: Optional[int] = None,
        unidad_negocio_pk: Optional[str] = None,
    ) -> bool: ...
    def obtener_orden_por_id(self, orden_id: int) -> Optional[OrdenCompraRecord]: ...
    def emitir_orden_desde_pedido_atomico(
        self,
        *,
        pedido: PedidoCompraRecord,
        orden: OrdenCompraRecord,
        row_ver_pedido_esperado: str,
        idempotencia: RegistroIdempotenciaCompra,
        evento: EventoTrazabilidadCompra,
    ) -> tuple[PedidoCompraRecord, OrdenCompraRecord]: ...
    def marcar_orden_enviada_portal_atomico(
        self,
        *,
        orden_id: int,
        row_ver_esperado: str,
        evidencia_envio: Mapping[str, Any],
        actor_usuario_id: int,
        evento: EventoTrazabilidadCompra,
    ) -> OrdenCompraRecord: ...
    def registrar_recepcion_e_inventario_atomico(
        self,
        *,
        orden: OrdenCompraRecord,
        recepcion: RecepcionCompraRecord,
        row_ver_orden_esperado: str,
        actor_usuario_id: int,
        idempotencia: RegistroIdempotenciaCompra,
        evento: EventoTrazabilidadCompra,
    ) -> tuple[OrdenCompraRecord, RecepcionCompraRecord, MovimientoInventarioRecord, list[ExistenciaInventarioRecord]]: ...
    def cancelar_pedido_atomico(
        self,
        *,
        pedido_id: int,
        row_ver_esperado: str,
        motivo: str,
        actor_usuario_id: int,
        evento: EventoTrazabilidadCompra,
    ) -> PedidoCompraRecord: ...
    def cancelar_orden_pendiente_atomico(
        self,
        *,
        orden_id: int,
        row_ver_esperado: str,
        motivo: str,
        actor_usuario_id: int,
        evento: EventoTrazabilidadCompra,
    ) -> OrdenCompraRecord: ...
    def obtener_recepcion_por_id(self, recepcion_id: int) -> Optional[RecepcionCompraRecord]: ...
    def listar_recepciones_por_orden(self, orden_id: int) -> list[RecepcionCompraRecord]: ...
    def listar_movimientos_por_recepcion(self, recepcion_id: int) -> list[MovimientoInventarioRecord]: ...
    def registrar_evento(self, evento: EventoTrazabilidadCompra) -> None: ...
    def listar_eventos_expediente(self, pedido_id: int) -> list[EventoTrazabilidadCompra]: ...


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _rowver_to_hex(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray, memoryview)):
        return "0x" + bytes(raw).hex().upper()
    s = str(raw or "").strip()
    if s.startswith("0x") or s.startswith("0X"):
        return "0x" + s[2:].upper()
    return s


def _idempotency_slot(operacion: str, idempotency_key: str) -> str:
    digest = hashlib.sha256(f"{operacion.strip().upper()}::{idempotency_key.strip()}".encode("utf-8")).hexdigest()
    return f"IDEMP:{operacion.strip().upper()}:{digest[:40]}"


def _expediente_slot(pedido_id: int) -> str:
    return f"COMPRAS_NATIVO_PED:{int(pedido_id)}"


def _metadata_slot(entidad_tipo: str, entidad_id: int) -> str:
    return f"COMPRAS_META:{entidad_tipo.upper()}:{int(entidad_id)}"


def _rows(cursor: Any, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    cursor.execute(sql, tuple(params))
    if not cursor.description:
        return []
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, row)) for row in cursor.fetchall()]


def _atomic(operation: Callable[[Any], Any], *, profile: str = "default") -> Any:
    with sql_connection(profile=profile) as conn:
        cursor = conn.cursor()
        try:
            result = operation(cursor)
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            cursor.close()


class ComprasNativoSQLRepository:
    """Implementacion SQL canonica R2 sobre tablas fisicas verificadas de EDARSAHUB."""

    def __init__(self, *, profile: str = "default"):
        self._profile = profile

    # ------------------------------------------------------------------
    # Helpers internos de persistencia SQL (misma transaccion / cursor)
    # ------------------------------------------------------------------

    def _insert_bitacora_tx(self, cursor: Any, *, slot: str, accion: str, usuario_id: Any, detalle: Mapping[str, Any], fecha: datetime) -> None:
        cursor.execute(
            """
            INSERT INTO dbo.Operativo_BitacoraCompras
            (BitacoraID, AutomatizacionID, Accion, UsuarioID, Detalle, Fecha)
            VALUES (%s, %s, %s, %s, %s, %s);
            """,
            (
                str(uuid.uuid4()).upper(),
                slot,
                accion,
                str(usuario_id),
                json.dumps(dict(detalle), ensure_ascii=False, default=str),
                fecha,
            ),
        )

    def _persist_evento_tx(self, cursor: Any, evento: EventoTrazabilidadCompra) -> None:
        ped_id = evento.pedido_compra_id or int(evento.detalle.get("pedido_compra_id") or 0)
        payload = {
            "evento_id": evento.evento_id or str(uuid.uuid4()).upper(),
            "etapa": evento.etapa,
            "accion": evento.accion,
            "actor_usuario_id": evento.actor_usuario_id,
            "entidad_tipo": evento.entidad_tipo,
            "entidad_id": evento.entidad_id,
            "folio": evento.folio,
            "pedido_compra_id": ped_id,
            "orden_compra_id": evento.orden_compra_id,
            "recepcion_compra_id": evento.recepcion_compra_id,
            "empresa_id": evento.empresa_id,
            "unidad_negocio_pk": evento.unidad_negocio_pk,
            "detalle": dict(evento.detalle),
        }
        self._insert_bitacora_tx(
            cursor,
            slot=_expediente_slot(ped_id),
            accion=f"EVENTO:{evento.etapa}:{evento.accion}",
            usuario_id=evento.actor_usuario_id,
            detalle=payload,
            fecha=evento.timestamp_utc,
        )

    def _persist_idempotencia_tx(self, cursor: Any, reg: RegistroIdempotenciaCompra) -> None:
        slot = _idempotency_slot(reg.operacion, reg.idempotency_key)
        existing = _rows(
            cursor,
            """
            SELECT TOP 1 BitacoraID
            FROM dbo.Operativo_BitacoraCompras WITH (UPDLOCK, HOLDLOCK)
            WHERE AutomatizacionID = %s AND Accion = 'IDEMPOTENCY_RECORD';
            """,
            (slot,),
        )
        if existing:
            raise ConflictoConcurrenciaRowVerError(
                "IDEMPOTENCY_CONCURRENT_DUPLICATE",
                f"Clave de idempotencia ya registrada concurrentemente para {reg.operacion}.",
            )
        payload = {
            "operacion": reg.operacion,
            "idempotency_key": reg.idempotency_key,
            "empresa_id": reg.empresa_id,
            "unidad_negocio_pk": reg.unidad_negocio_pk,
            "actor_usuario_id": reg.actor_usuario_id,
            "payload_fingerprint": reg.payload_fingerprint,
            "entidad_tipo": reg.entidad_tipo,
            "entidad_id": reg.entidad_id,
            "folio": reg.folio,
            "created_at_utc": reg.created_at_utc.isoformat(),
            "response_snapshot": dict(reg.response_snapshot),
        }
        self._insert_bitacora_tx(
            cursor,
            slot=slot,
            accion="IDEMPOTENCY_RECORD",
            usuario_id=reg.actor_usuario_id,
            detalle=payload,
            fecha=reg.created_at_utc,
        )

    def _persist_metadata_tx(self, cursor: Any, *, entidad_tipo: str, entidad_id: int, actor_usuario_id: int, data: Mapping[str, Any], fecha: datetime) -> None:
        self._insert_bitacora_tx(
            cursor,
            slot=_metadata_slot(entidad_tipo, entidad_id),
            accion="DOC_METADATA",
            usuario_id=actor_usuario_id,
            detalle=data,
            fecha=fecha,
        )

    def _load_metadata_cursor(self, cursor: Any, *, entidad_tipo: str, entidad_id: int) -> dict[str, Any]:
        rows = _rows(
            cursor,
            """
            SELECT TOP 1 Detalle
            FROM dbo.Operativo_BitacoraCompras
            WHERE AutomatizacionID = %s AND Accion = 'DOC_METADATA'
            ORDER BY Fecha DESC;
            """,
            (_metadata_slot(entidad_tipo, entidad_id),),
        )
        if not rows or not rows[0].get("Detalle"):
            return {}
        try:
            return json.loads(rows[0]["Detalle"])
        except Exception:
            return {}

    def _load_metadata(self, *, entidad_tipo: str, entidad_id: int) -> dict[str, Any]:
        row = fetch_one_dict(
            """
            SELECT TOP 1 Detalle
            FROM dbo.Operativo_BitacoraCompras
            WHERE AutomatizacionID = %s AND Accion = 'DOC_METADATA'
            ORDER BY Fecha DESC;
            """,
            (_metadata_slot(entidad_tipo, entidad_id),),
            profile=self._profile,
        )
        if not row or not row.get("Detalle"):
            return {}
        try:
            return json.loads(row["Detalle"])
        except Exception:
            return {}

    # ------------------------------------------------------------------
    # Catalogos maestros canonicos (solo lectura, sin hardcodes)
    # ------------------------------------------------------------------

    def obtener_producto(self, producto_id: int) -> Optional[ProductoCatalogoInfo]:
        row = fetch_one_dict_readonly(
            """
            SELECT TOP 1
                p.ProductoID, p.CodigoProducto, p.NombreProducto, p.PermiteCompra,
                p.EsInventariable, p.UnidadCompra, p.UnidadInventario, p.Activo,
                p.FamiliaID, f.Nombre AS FamiliaNombre,
                p.SubFamiliaID, sf.Nombre AS SubFamiliaNombre,
                p.LineaID AS GrupoID, l.Nombre AS GrupoNombre
            FROM dbo.Producto_Catalogo AS p
            LEFT JOIN dbo.Producto_Familias AS f ON f.FamiliaID = p.FamiliaID
            LEFT JOIN dbo.Producto_SubFamilias AS sf ON sf.SubFamiliaID = p.SubFamiliaID
            LEFT JOIN dbo.Producto_Lineas AS l ON l.LineaID = p.LineaID
            WHERE p.ProductoID = %s;
            """,
            [int(producto_id)],
        )
        if not row:
            return None
        return ProductoCatalogoInfo(
            producto_id=int(row["ProductoID"]),
            codigo_producto=str(row["CodigoProducto"] or "").strip(),
            nombre_producto=str(row["NombreProducto"] or "").strip(),
            permite_compra=bool(row.get("PermiteCompra")),
            es_inventariable=bool(row.get("EsInventariable")),
            unidad_compra=str(row.get("UnidadCompra") or "").strip().upper(),
            unidad_inventario=str(row.get("UnidadInventario") or "").strip().upper(),
            activo=bool(row.get("Activo")),
            familia_id=int(row["FamiliaID"]) if row.get("FamiliaID") is not None else None,
            familia_nombre=str(row["FamiliaNombre"]).strip() if row.get("FamiliaNombre") else None,
            subfamilia_id=int(row["SubFamiliaID"]) if row.get("SubFamiliaID") is not None else None,
            subfamilia_nombre=str(row["SubFamiliaNombre"]).strip() if row.get("SubFamiliaNombre") else None,
            grupo_id=int(row["GrupoID"]) if row.get("GrupoID") is not None else None,
            grupo_nombre=str(row["GrupoNombre"]).strip() if row.get("GrupoNombre") else None,
        )

    def obtener_presentacion(self, presentacion_id: int) -> Optional[PresentacionProductoInfo]:
        row = fetch_one_dict_readonly(
            """
            SELECT TOP 1
                PresentacionProductoID, ProductoID, CodigoPresentacion, NombrePresentacion,
                UnidadPresentacion, FactorConversionInventario, EsPresentacionCompra, Activo
            FROM dbo.Producto_Presentaciones
            WHERE PresentacionProductoID = %s;
            """,
            [int(presentacion_id)],
        )
        if not row:
            return None
        return PresentacionProductoInfo(
            presentacion_producto_id=int(row["PresentacionProductoID"]),
            producto_id=int(row["ProductoID"]),
            codigo_presentacion=str(row.get("CodigoPresentacion") or "").strip(),
            nombre_presentacion=str(row.get("NombrePresentacion") or "").strip(),
            unidad_presentacion=str(row.get("UnidadPresentacion") or "").strip().upper(),
            factor_conversion_inventario=q4(row.get("FactorConversionInventario") or Decimal("1")),
            es_presentacion_compra=bool(row.get("EsPresentacionCompra")),
            activo=bool(row.get("Activo")),
        )

    def obtener_almacen(self, almacen_id: int) -> Optional[AlmacenInfo]:
        row = fetch_one_dict_readonly(
            """
            SELECT TOP 1
                a.AlmacenID, a.EmpresaID, a.SucursalID, a.CodigoAlmacen,
                a.NombreAlmacen, a.PermiteCompras, a.Activo,
                CONVERT(VARCHAR(64), u.id) AS unidad_negocio_pk
            FROM dbo.Inventario_Almacenes AS a
            LEFT JOIN dbo.Unidades_Negocio AS u
                ON TRY_CONVERT(INT, u.sucursal_origen_id) = a.SucursalID
               AND ISNULL(u.activo, 1) = 1
            WHERE a.AlmacenID = %s;
            """,
            [int(almacen_id)],
        )
        if not row:
            return None
        return AlmacenInfo(
            almacen_id=int(row["AlmacenID"]),
            empresa_id=int(row.get("EmpresaID") or 0),
            sucursal_id=int(row["SucursalID"]),
            unidad_negocio_pk=str(row.get("unidad_negocio_pk") or "").strip(),
            codigo_almacen=str(row.get("CodigoAlmacen") or "").strip(),
            nombre_almacen=str(row.get("NombreAlmacen") or "").strip(),
            permite_compras=bool(row.get("PermiteCompras")),
            activo=bool(row.get("Activo")),
        )

    def obtener_proveedor(self, proveedor_id: int) -> Optional[ProveedorInfo]:
        row = fetch_one_dict_readonly(
            """
            SELECT TOP 1
                ProveedorID, CodigoProveedor, RazonSocial, RFC,
                EstatusProveedorID, DiasCredito, LimiteCredito, Activo
            FROM dbo.Proveedor_Catalogo
            WHERE ProveedorID = %s;
            """,
            [int(proveedor_id)],
        )
        if not row:
            return None
        return ProveedorInfo(
            proveedor_id=int(row["ProveedorID"]),
            codigo_proveedor=str(row.get("CodigoProveedor") or "").strip(),
            razon_social=str(row.get("RazonSocial") or "").strip(),
            rfc=str(row.get("RFC") or "").strip(),
            estatus_proveedor_id=int(row.get("EstatusProveedorID") or 0),
            dias_credito=int(row.get("DiasCredito") or 0),
            limite_credito=q2(row["LimiteCredito"]) if row.get("LimiteCredito") is not None else None,
            activo=bool(row.get("Activo")),
        )

    def obtener_moneda(self, moneda_id: int) -> Optional[MonedaCatalogInfo]:
        row = fetch_one_dict_readonly(
            "SELECT TOP 1 MonedaID, Codigo, Descripcion, Activo FROM dbo.Proveedor_Monedas WHERE MonedaID = %s;",
            [int(moneda_id)],
        )
        if not row:
            return None
        return MonedaCatalogInfo(
            moneda_id=int(row["MonedaID"]),
            codigo=str(row.get("Codigo") or "").strip().upper(),
            descripcion=str(row.get("Descripcion") or "").strip(),
            activo=bool(row.get("Activo")),
        )

    def resolver_tipo_movimiento_por_codigo(self, codigo: str) -> Optional[TipoMovimientoCatalogInfo]:
        clean = str(codigo or "").strip().upper()
        if not clean:
            return None
        row = fetch_one_dict_readonly(
            "SELECT TOP 1 TipoMovimientoID, Codigo, Descripcion, Naturaleza, AfectaCostoPromedio, Activo "
            "FROM dbo.Inventario_TipoMovimiento WHERE UPPER(LTRIM(RTRIM(Codigo))) = %s AND Activo = 1;",
            [clean],
        )
        if not row:
            return None
        return TipoMovimientoCatalogInfo(
            tipo_movimiento_id=int(row["TipoMovimientoID"]),
            codigo=str(row.get("Codigo") or "").strip().upper(),
            descripcion=str(row.get("Descripcion") or "").strip(),
            naturaleza=str(row.get("Naturaleza") or "").strip().upper(),
            afecta_costo_promedio=bool(row.get("AfectaCostoPromedio")),
            activo=bool(row.get("Activo")),
        )

    def usuario_tiene_acceso_almacen(
        self, *, usuario_id: int, empresa_id: int, unidad_negocio_pk: str, almacen_id: int
    ) -> bool:
        row = fetch_one_dict_readonly(
            """
            SELECT TOP 1 a.AlmacenID
            FROM dbo.Inventario_Almacenes AS a
            INNER JOIN dbo.Unidades_Negocio AS u
                ON TRY_CONVERT(INT, u.sucursal_origen_id) = a.SucursalID AND ISNULL(u.activo, 1) = 1
            INNER JOIN dbo.Usuario_EmpresasAsignacion AS ue
                ON ue.EmpresaID = a.EmpresaID AND ue.UsuarioID = %s AND ue.Activo = 1
            INNER JOIN dbo.Usuario_RolesContexto AS urc
                ON urc.UsuarioID = %s AND urc.Activo = 1
               AND (urc.FechaBaja IS NULL OR urc.FechaBaja > SYSDATETIME())
               AND (urc.UnidadNegocioID IS NULL OR LOWER(CONVERT(VARCHAR(64), urc.UnidadNegocioID)) = LOWER(%s))
            WHERE a.AlmacenID = %s AND a.EmpresaID = %s AND a.Activo = 1
              AND LOWER(CONVERT(VARCHAR(64), u.id)) = LOWER(%s);
            """,
            [int(usuario_id), int(usuario_id), unidad_negocio_pk, int(almacen_id), int(empresa_id), unidad_negocio_pk],
        )
        return bool(row)

    def verificar_acuse_portal_proveedor(
        self,
        *,
        orden_compra_id: int,
        folio_orden: str,
        proveedor_id: int,
        acuse_referencia: str,
        destino_notificacion: str,
        canal_envio: str,
    ) -> Optional[AcusePortalProveedorVerificado]:
        acuse_clean = str(acuse_referencia or "").strip()
        destino_clean = str(destino_notificacion or "").strip()
        if not acuse_clean or not destino_clean:
            return None
        portal_user = fetch_one_dict_readonly(
            """
            SELECT TOP 1 up.UsuarioPortalID, up.Email
            FROM dbo.Proveedor_UsuariosPortal AS up
            INNER JOIN dbo.Proveedor_Catalogo AS pc ON pc.ProveedorID = up.ProveedorID
            WHERE up.ProveedorID = %s AND up.Activo = 1 AND pc.Activo = 1 AND pc.EstatusProveedorID = 1
              AND LOWER(LTRIM(RTRIM(ISNULL(up.Email, '')))) = LOWER(%s);
            """,
            [int(proveedor_id), destino_clean],
        )
        if not portal_user:
            return None
        qrow = fetch_one_dict_readonly(
            """
            SELECT TOP 1 CONVERT(VARCHAR(64), q.ID) AS QueueID, q.Estado, q.UpdatedAtUTC, q.CreatedAtUTC, q.PayloadJSON
            FROM dbo.Operativo_Notificaciones_Queue AS q
            WHERE UPPER(LTRIM(RTRIM(q.Modulo))) IN ('COMPRAS', 'PORTAL_PROVEEDORES')
              AND UPPER(LTRIM(RTRIM(q.Estado))) IN ('ENVIADO', 'ENTREGADO', 'ACUSADO')
              AND q.ReferenciaID IN (%s, %s)
              AND (CONVERT(VARCHAR(64), q.ID) = %s OR q.PayloadJSON LIKE %s)
            ORDER BY ISNULL(q.UpdatedAtUTC, q.CreatedAtUTC) DESC;
            """,
            [folio_orden, str(int(orden_compra_id)), acuse_clean, f'%"{acuse_clean}"%'],
        )
        if not qrow:
            return None
        estado_ent = str(qrow.get("Estado") or "").strip().upper()
        verif_ts = qrow.get("UpdatedAtUTC") or qrow.get("CreatedAtUTC") or _utc_now()
        if not isinstance(verif_ts, datetime):
            verif_ts = _utc_now()
        elif verif_ts.tzinfo is None:
            verif_ts = verif_ts.replace(tzinfo=timezone.utc)
        digest = hashlib.sha256(
            json.dumps(
                {
                    "acuse": acuse_clean,
                    "orden_compra_id": int(orden_compra_id),
                    "folio_orden": folio_orden,
                    "proveedor_id": int(proveedor_id),
                    "usuario_portal_id": int(portal_user["UsuarioPortalID"]),
                    "destino": destino_clean.lower(),
                    "estado": estado_ent,
                    "queue_id": str(qrow.get("QueueID") or ""),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return AcusePortalProveedorVerificado(
            acuse_referencia=acuse_clean,
            orden_compra_id=int(orden_compra_id),
            folio_orden=folio_orden,
            proveedor_id=int(proveedor_id),
            usuario_portal_id=int(portal_user["UsuarioPortalID"]),
            destino_notificacion=destino_clean,
            canal_envio=str(canal_envio or "").strip().upper(),
            estado_entrega=estado_ent,
            acuse_sha256=digest,
            verificado_en_utc=verif_ts,
        )

    def obtener_autorizacion_canonica_sql(self, autorizacion_id: int) -> Optional[Any]:
        from .policy_rules import cargar_autorizacion_canonica_sql

        return cargar_autorizacion_canonica_sql(
            int(autorizacion_id),
            fetch_all_fn=lambda sql, params: fetch_all_dict(sql, params, profile=self._profile),
        )

    def listar_catalogos_operativos(self, *, empresa_id: int, unidad_negocio_pk: str) -> dict[str, Any]:
        almacenes = fetch_all_dict_readonly(
            """
            SELECT
                a.AlmacenID, a.EmpresaID, a.SucursalID, a.CodigoAlmacen,
                a.NombreAlmacen, a.PermiteCompras, a.Activo,
                CONVERT(VARCHAR(64), u.id) AS unidad_negocio_pk
            FROM dbo.Inventario_Almacenes AS a
            INNER JOIN dbo.Unidades_Negocio AS u
                ON TRY_CONVERT(INT, u.sucursal_origen_id) = a.SucursalID
               AND ISNULL(u.activo, 1) = 1
            WHERE a.EmpresaID = %s
              AND LOWER(CONVERT(VARCHAR(64), u.id)) = LOWER(%s)
              AND a.PermiteCompras = 1
              AND a.Activo = 1
            ORDER BY a.NombreAlmacen;
            """,
            [int(empresa_id), unidad_negocio_pk],
        )
        proveedores = fetch_all_dict_readonly(
            """
            SELECT ProveedorID, CodigoProveedor, RazonSocial, RFC, DiasCredito, LimiteCredito
            FROM dbo.Proveedor_Catalogo
            WHERE Activo = 1 AND EstatusProveedorID = 1
            ORDER BY RazonSocial;
            """,
            [],
        )
        productos = fetch_all_dict_readonly(
            """
            SELECT
                p.ProductoID, p.CodigoProducto, p.NombreProducto,
                p.UnidadCompra, p.UnidadInventario, p.EsInventariable,
                p.FamiliaID, f.Nombre AS FamiliaNombre,
                p.SubFamiliaID, sf.Nombre AS SubFamiliaNombre,
                p.LineaID AS GrupoID, l.Nombre AS GrupoNombre
            FROM dbo.Producto_Catalogo AS p
            LEFT JOIN dbo.Producto_Familias AS f ON f.FamiliaID = p.FamiliaID
            LEFT JOIN dbo.Producto_SubFamilias AS sf ON sf.SubFamiliaID = p.SubFamiliaID
            LEFT JOIN dbo.Producto_Lineas AS l ON l.LineaID = p.LineaID
            WHERE p.Activo = 1 AND p.PermiteCompra = 1
            ORDER BY p.NombreProducto;
            """,
            [],
        )
        presentaciones = fetch_all_dict_readonly(
            """
            SELECT
                PresentacionProductoID, ProductoID, CodigoPresentacion,
                NombrePresentacion, UnidadPresentacion, FactorConversionInventario
            FROM dbo.Producto_Presentaciones
            WHERE Activo = 1 AND EsPresentacionCompra = 1
            ORDER BY ProductoID, NombrePresentacion;
            """,
            [],
        )
        monedas = fetch_all_dict_readonly(
            "SELECT MonedaID, Codigo, Descripcion FROM dbo.Proveedor_Monedas WHERE Activo = 1 ORDER BY MonedaID;",
            [],
        )
        estatus_pedidos = fetch_all_dict_readonly(
            "SELECT EstatusID, Descripcion FROM dbo.Compras_PedidosEstatus WHERE Activo = 1 ORDER BY EstatusID;",
            [],
        )
        estatus_ordenes = fetch_all_dict_readonly(
            "SELECT EstatusID, Descripcion FROM dbo.Compras_OrdenesEstatus WHERE Activo = 1 ORDER BY EstatusID;",
            [],
        )
        estatus_recepciones = fetch_all_dict_readonly(
            "SELECT EstatusID, Descripcion FROM dbo.Compras_RecepcionesEstatus WHERE Activo = 1 ORDER BY EstatusID;",
            [],
        )
        tipos_movimiento = fetch_all_dict_readonly(
            "SELECT TipoMovimientoID, Codigo, Descripcion, Naturaleza, AfectaCostoPromedio FROM dbo.Inventario_TipoMovimiento WHERE Activo = 1 ORDER BY TipoMovimientoID;",
            [],
        )
        now = _utc_now()
        categorias_presupuesto = fetch_all_dict_readonly(
            """
            SELECT DISTINCT Categoria, SubCategoria, Anio, Mes
            FROM dbo.Finanzas_Presupuestos
            WHERE LOWER(CONVERT(VARCHAR(64), UnidadNegocioID)) = LOWER(%s)
              AND Anio = %s AND Mes = %s
              AND ISNULL(Activo, 1) = 1
            ORDER BY Categoria, SubCategoria;
            """,
            [unidad_negocio_pk, now.year, now.month],
        )
        return {
            "empresa_id": int(empresa_id),
            "unidad_negocio_pk": unidad_negocio_pk,
            "almacenes": almacenes,
            "proveedores": proveedores,
            "productos": productos,
            "presentaciones": presentaciones,
            "monedas": monedas,
            "categorias_presupuesto": categorias_presupuesto,
            "estatus_pedidos": estatus_pedidos,
            "estatus_ordenes": estatus_ordenes,
            "estatus_recepciones": estatus_recepciones,
            "tipos_movimiento": tipos_movimiento,
        }

    def obtener_existencia(
        self,
        *,
        sucursal_id: int,
        almacen_id: int,
        producto_id: int,
        presentacion_producto_id: Optional[int],
    ) -> Optional[ExistenciaInventarioRecord]:
        row = fetch_one_dict_readonly(
            """
            SELECT TOP 1
                EmpresaID, SucursalID, AlmacenID, ProductoID, PresentacionProductoID,
                ExistenciaActual, CostoPromedio, UltimoMovimientoDetalleID
            FROM dbo.Inventario_Existencias
            WHERE SucursalID = %s
              AND AlmacenID = %s
              AND ProductoID = %s
              AND ((PresentacionProductoID IS NULL AND %s IS NULL) OR PresentacionProductoID = %s);
            """,
            [sucursal_id, almacen_id, producto_id, presentacion_producto_id, presentacion_producto_id],
        )
        if not row:
            return None
        return ExistenciaInventarioRecord(
            empresa_id=int(row.get("EmpresaID") or 0),
            sucursal_id=int(row["SucursalID"]),
            almacen_id=int(row["AlmacenID"]),
            producto_id=int(row["ProductoID"]),
            presentacion_producto_id=int(row["PresentacionProductoID"]) if row.get("PresentacionProductoID") is not None else None,
            existencia_actual=q4(row.get("ExistenciaActual") or 0),
            costo_promedio=q4(row.get("CostoPromedio") or 0),
            ultimo_movimiento_detalle_id=int(row["UltimoMovimientoDetalleID"]) if row.get("UltimoMovimientoDetalleID") is not None else None,
        )

    def obtener_en_transito(self, *, almacen_id: int, producto_id: int) -> Decimal:
        row = fetch_one_dict_readonly(
            """
            SELECT ISNULL(SUM(d.CantidadPendiente * ISNULL(pp.FactorConversionInventario, 1)), 0) AS en_transito
            FROM dbo.Compras_OrdenesDetalle AS d
            INNER JOIN dbo.Compras_Ordenes AS o ON o.OrdenCompraID = d.OrdenCompraID
            LEFT JOIN dbo.Producto_Presentaciones AS pp ON pp.PresentacionProductoID = d.PresentacionProductoID
            WHERE o.AlmacenID = %s
              AND d.ProductoID = %s
              AND o.Activo = 1
              AND d.Activo = 1
              AND o.EstatusOrdenCompraID IN (3, 4, 5);
            """,
            [int(almacen_id), int(producto_id)],
        )
        return q4((row or {}).get("en_transito") or 0)

    # ------------------------------------------------------------------
    # Presupuesto jerarquico (producto -> subfamilia -> familia -> grupo -> unidad -> empresa -> general)
    # ------------------------------------------------------------------

    def _query_presupuesto_jerarquico_cursor(
        self,
        cursor: Any,
        *,
        empresa_id: int,
        unidad_negocio_pk: str,
        anio: int,
        mes: int,
        categoria: str,
        subcategoria: Optional[str],
        productos: Sequence[ProductoCatalogoInfo] = (),
        excluir_pedido_id: Optional[int] = None,
        for_update: bool = False,
    ) -> list[NodoPresupuestoJerarquico]:
        lock_hint = " WITH (UPDLOCK, HOLDLOCK)" if for_update else ""
        # Aislamiento multiempresa: filas de UNIDAD/EMPRESA restringidas a empresa_id via dbo.Unidades_Negocio; GENERAL corporativo
        rows = _rows(
            cursor,
            f"""
            SELECT p.PresupuestoID, CONVERT(VARCHAR(64), p.UnidadNegocioID) AS UnidadNegocioID,
                   p.Categoria, p.SubCategoria, p.Monto_Presupuestado, p.Monto_Ejecutado, p.Anio, p.Mes, p.Notas,
                   u.empresa_id AS UnidadEmpresaID
            FROM dbo.Finanzas_Presupuestos AS p{lock_hint}
            LEFT JOIN dbo.Unidades_Negocio AS u ON u.id = p.UnidadNegocioID AND ISNULL(u.activo, 1) = 1
            WHERE p.Anio = %s AND p.Mes = %s AND p.Tipo = 'Egreso' AND ISNULL(p.Activo, 1) = 1
              AND (
                  LOWER(CONVERT(VARCHAR(64), p.UnidadNegocioID)) = LOWER(%s)
                  OR (UPPER(LTRIM(RTRIM(p.Categoria))) = 'EMPRESA' AND (u.empresa_id = %s OR p.Notas LIKE %s))
                  OR UPPER(LTRIM(RTRIM(p.Categoria))) = 'GENERAL'
              )
            ORDER BY p.PresupuestoID ASC;
            """,
            (int(anio), int(mes), unidad_negocio_pk, int(empresa_id), f"%EMPRESA_ID={int(empresa_id)}%"),
        )
        if not rows:
            return []

        monedas_rows = _rows(cursor, "SELECT MonedaID, Codigo FROM dbo.Proveedor_Monedas WHERE Activo = 1;")
        moneda_by_id = {int(m["MonedaID"]): str(m["Codigo"] or "").strip().upper() for m in monedas_rows}
        moneda_by_code = {v: k for k, v in moneda_by_id.items() if v}

        def _sum_reservas(scope_sql: str, params: tuple[Any, ...]) -> Decimal:
            rr = _rows(
                cursor,
                f"SELECT ISNULL(SUM(Total), 0) AS m FROM dbo.Compras_Pedidos{lock_hint} "
                f"WHERE YEAR(FechaPedido)=%s AND MONTH(FechaPedido)=%s AND Activo=1 "
                f"AND EstatusPedidoCompraID IN (%s,%s) AND (%s IS NULL OR PedidoCompraID<>%s) {scope_sql};",
                (
                    int(anio), int(mes), int(EstatusPedidoCompra.POR_AUTORIZAR),
                    int(EstatusPedidoCompra.AUTORIZADO), excluir_pedido_id, excluir_pedido_id, *params,
                ),
            )
            return q2((rr[0] if rr else {}).get("m") or 0)

        def _sum_compromisos(scope_sql: str, params: tuple[Any, ...]) -> Decimal:
            cr = _rows(
                cursor,
                f"SELECT ISNULL(SUM(ROUND(d.CantidadPendiente*d.PrecioUnitario*(1.0-d.DescuentoPorcentaje/100.0)*(1.0+d.TasaImpuesto/100.0),2)),0) AS m "
                f"FROM dbo.Compras_OrdenesDetalle AS d INNER JOIN dbo.Compras_Ordenes AS o{lock_hint} ON o.OrdenCompraID=d.OrdenCompraID "
                f"WHERE YEAR(o.FechaOrden)=%s AND MONTH(o.FechaOrden)=%s AND o.Activo=1 AND d.Activo=1 "
                f"AND o.EstatusOrdenCompraID IN (%s,%s,%s) {scope_sql};",
                (
                    int(anio), int(mes), int(EstatusOrdenCompra.AUTORIZADA),
                    int(EstatusOrdenCompra.ENVIADA), int(EstatusOrdenCompra.SURTIDO_PARCIAL), *params,
                ),
            )
            return q2((cr[0] if cr else {}).get("m") or 0)

        res_unidad = _sum_reservas("AND LOWER(CONVERT(VARCHAR(64), unidad_negocio_pk))=LOWER(%s)", (unidad_negocio_pk,))
        comp_unidad = _sum_compromisos("AND LOWER(CONVERT(VARCHAR(64), o.unidad_negocio_pk))=LOWER(%s)", (unidad_negocio_pk,))
        res_empresa = _sum_reservas("AND EmpresaID=%s", (int(empresa_id),))
        comp_empresa = _sum_compromisos("AND o.EmpresaID=%s", (int(empresa_id),))
        res_general = _sum_reservas("", ())
        comp_general = _sum_compromisos("", ())

        prod_codes = {p.codigo_producto.upper() for p in productos if p.codigo_producto}
        subfam_names = {(p.subfamilia_nombre or "").upper() for p in productos if p.subfamilia_nombre}
        fam_names = {(p.familia_nombre or "").upper() for p in productos if p.familia_nombre}
        grp_names = {(p.grupo_nombre or "").upper() for p in productos if p.grupo_nombre}

        nodos: list[NodoPresupuestoJerarquico] = []
        for r in rows:
            cat_u = str(r.get("Categoria") or "").strip().upper()
            sub_raw = r.get("SubCategoria")
            sub_u = str(sub_raw).strip().upper() if sub_raw else None
            unid_str = str(r.get("UnidadNegocioID") or "")
            same_unidad = unid_str.casefold() == unidad_negocio_pk.casefold()

            nivel: Optional[str] = None
            clave = cat_u
            if same_unidad and sub_u and sub_u in prod_codes:
                nivel, clave = "PRODUCTO", sub_u
            elif same_unidad and sub_u and (sub_u in subfam_names or (subcategoria and sub_u == subcategoria.upper())):
                nivel, clave = "SUBFAMILIA", sub_u
            elif same_unidad and (cat_u in fam_names or (cat_u == categoria.upper() and sub_u is None)):
                nivel, clave = "FAMILIA" if cat_u in fam_names else "UNIDAD", cat_u
            elif same_unidad and cat_u in grp_names:
                nivel, clave = "GRUPO", cat_u
            elif cat_u == "EMPRESA":
                if r.get("UnidadEmpresaID") is not None and int(r["UnidadEmpresaID"]) != int(empresa_id):
                    continue
                nivel, clave = "EMPRESA", f"EMPRESA:{empresa_id}"
            elif cat_u == "GENERAL":
                nivel, clave = "GENERAL", "GENERAL"
            if nivel is None:
                continue

            notas_u = str(r.get("Notas") or "").upper()
            moneda_id_res: Optional[int] = None
            moneda_cod_res = ""
            if "MONEDA_ID=" in notas_u:
                try:
                    cid = int(notas_u.split("MONEDA_ID=", 1)[1].split()[0].strip(",;"))
                    if cid in moneda_by_id:
                        moneda_id_res, moneda_cod_res = cid, moneda_by_id[cid]
                except Exception:
                    pass
            elif "MONEDA=" in notas_u:
                tok = notas_u.split("MONEDA=", 1)[1].split()[0].strip(",;")
                if tok in moneda_by_code:
                    moneda_id_res, moneda_cod_res = moneda_by_code[tok], tok
            elif len(moneda_by_id) == 1:
                moneda_id_res, moneda_cod_res = next(iter(moneda_by_id.items()))
            if moneda_id_res is None:
                raise RuntimeError(f"MONEDA_PRESUPUESTO_NO_RESUELTA:{nivel}:{r['PresupuestoID']}")

            quincenal: Optional[Decimal] = None
            if "QUINCENAL=" in notas_u:
                try:
                    quincenal = q2(notas_u.split("QUINCENAL=", 1)[1].split()[0].strip(",;"))
                except Exception:
                    quincenal = None
            es_superior = nivel in ("UNIDAD", "EMPRESA", "GENERAL")
            permite_flex = (not es_superior) and ("FLEXIBLE=1" in notas_u)
            if nivel == "EMPRESA":
                r_amt, c_amt = res_empresa, comp_empresa
            elif nivel == "GENERAL":
                r_amt, c_amt = res_general, comp_general
            else:
                r_amt, c_amt = res_unidad, comp_unidad

            nodos.append(
                NodoPresupuestoJerarquico(
                    nivel=nivel, clave_nivel=clave,
                    unidad_negocio_pk=unid_str if same_unidad else None,
                    empresa_id=int(empresa_id) if nivel != "GENERAL" else None,
                    anio=int(r["Anio"]), mes=int(r["Mes"]),
                    moneda_id=moneda_id_res, moneda_codigo=moneda_cod_res,
                    categoria=str(r["Categoria"]),
                    subcategoria=str(sub_raw) if sub_raw is not None else None,
                    monto_presupuestado_mensual=q2(r["Monto_Presupuestado"]),
                    monto_ejecutado_mensual=q2(r["Monto_Ejecutado"]),
                    monto_reservado_pedidos=r_amt, monto_comprometido_ordenes=c_amt,
                    monto_presupuestado_quincenal=quincenal,
                    es_obligatorio=es_superior or not permite_flex,
                    permite_flexibilidad=permite_flex,
                )
            )
        orden_map = {lvl: idx for idx, lvl in enumerate(NIVELES_JERARQUIA_PRESUPUESTO)}
        nodos.sort(key=lambda n: orden_map.get(n.nivel, 99))
        return nodos

    def obtener_presupuesto_jerarquico_nodos(
        self,
        *,
        empresa_id: int,
        unidad_negocio_pk: str,
        anio: int,
        mes: int,
        categoria: str,
        subcategoria: Optional[str],
        productos: Sequence[ProductoCatalogoInfo] = (),
        excluir_pedido_id: Optional[int] = None,
        for_update: bool = False,
    ) -> list[NodoPresupuestoJerarquico]:
        def _op(cursor: Any) -> list[NodoPresupuestoJerarquico]:
            return self._query_presupuesto_jerarquico_cursor(
                cursor,
                empresa_id=empresa_id,
                unidad_negocio_pk=unidad_negocio_pk,
                anio=anio,
                mes=mes,
                categoria=categoria,
                subcategoria=subcategoria,
                productos=productos,
                excluir_pedido_id=excluir_pedido_id,
                for_update=for_update,
            )

        return _atomic(_op, profile=self._profile)

    # ------------------------------------------------------------------
    # Idempotencia persistente exacta (sin LIKE, sin truncar, sin confundir folio)
    # ------------------------------------------------------------------

    def obtener_idempotencia(self, *, operacion: str, idempotency_key: str) -> Optional[RegistroIdempotenciaCompra]:
        slot = _idempotency_slot(operacion, idempotency_key)
        row = fetch_one_dict(
            """
            SELECT TOP 1 Detalle, Fecha
            FROM dbo.Operativo_BitacoraCompras
            WHERE AutomatizacionID = %s AND Accion = 'IDEMPOTENCY_RECORD'
            ORDER BY Fecha ASC;
            """,
            (slot,),
            profile=self._profile,
        )
        if not row or not row.get("Detalle"):
            return None
        data = json.loads(row["Detalle"])
        # Verificacion exacta sobre clave sin colision de hash
        if str(data.get("idempotency_key") or "") != idempotency_key.strip():
            return None
        if str(data.get("operacion") or "").upper() != operacion.strip().upper():
            return None
        created = row["Fecha"]
        if not isinstance(created, datetime):
            created = datetime.fromisoformat(str(data.get("created_at_utc")))
        return RegistroIdempotenciaCompra(
            operacion=str(data["operacion"]),
            idempotency_key=str(data["idempotency_key"]),
            empresa_id=int(data["empresa_id"]),
            unidad_negocio_pk=str(data["unidad_negocio_pk"]),
            actor_usuario_id=int(data["actor_usuario_id"]),
            payload_fingerprint=str(data["payload_fingerprint"]),
            entidad_tipo=str(data["entidad_tipo"]),
            entidad_id=int(data["entidad_id"]),
            folio=str(data["folio"]),
            created_at_utc=created,
            response_snapshot=data.get("response_snapshot") or {},
        )

    # ------------------------------------------------------------------
    # Operaciones transaccionales atomicas (misma conexion / mismo cursor)
    # ------------------------------------------------------------------

    def _hydrate_pedido_cursor(self, cursor: Any, pedido_id: int) -> Optional[PedidoCompraRecord]:
        rows = _rows(
            cursor,
            """
            SELECT TOP 1
                p.*,
                a.NombreAlmacen,
                pr.RazonSocial AS ProveedorNombre,
                m.Codigo AS MonedaCodigo
            FROM dbo.Compras_Pedidos AS p
            LEFT JOIN dbo.Inventario_Almacenes AS a ON a.AlmacenID = p.AlmacenID
            LEFT JOIN dbo.Proveedor_Catalogo AS pr ON pr.ProveedorID = p.ProveedorSugeridoID
            LEFT JOIN dbo.Proveedor_Monedas AS m ON m.MonedaID = p.MonedaID
            WHERE p.PedidoCompraID = %s AND p.Activo = 1;
            """,
            (int(pedido_id),),
        )
        if not rows:
            return None
        row = rows[0]
        drows = _rows(
            cursor,
            """
            SELECT
                d.*,
                prod.CodigoProducto,
                prod.NombreProducto,
                prod.UnidadCompra,
                prod.UnidadInventario,
                pp.UnidadPresentacion,
                pp.FactorConversionInventario
            FROM dbo.Compras_PedidosDetalle AS d
            INNER JOIN dbo.Producto_Catalogo AS prod ON prod.ProductoID = d.ProductoID
            LEFT JOIN dbo.Producto_Presentaciones AS pp ON pp.PresentacionProductoID = d.PresentacionProductoID
            WHERE d.PedidoCompraID = %s AND d.Activo = 1
            ORDER BY d.Renglon;
            """,
            (int(pedido_id),),
        )
        meta = self._load_metadata_cursor(cursor, entidad_tipo="Compras_Pedidos", entidad_id=int(pedido_id))
        conv_snap = meta.get("lineas_conversion_snapshot") or {}
        lineas = []
        for d in drows:
            snap = conv_snap.get(str(d["DetallePedidoCompraID"])) or conv_snap.get(str(d["Renglon"])) or {}
            lineas.append(
                LineaPedidoRecord(
                    detalle_pedido_compra_id=int(d["DetallePedidoCompraID"]),
                    pedido_compra_id=int(d["PedidoCompraID"]),
                    renglon=int(d["Renglon"]),
                    producto_id=int(d["ProductoID"]),
                    presentacion_producto_id=int(d["PresentacionProductoID"]) if d.get("PresentacionProductoID") is not None else None,
                    unidad_medida=str(snap.get("unidad_medida") or d.get("UnidadPresentacion") or d.get("UnidadCompra") or d.get("UnidadInventario") or "").strip().upper(),
                    factor_conversion_inventario=q4(snap.get("factor_conversion_inventario") or d.get("FactorConversionInventario") or Decimal("1")),
                    cantidad=q4(d["Cantidad"]),
                    cantidad_atendida=q4(d["CantidadAtendida"]),
                    cantidad_cancelada=q4(d["CantidadCancelada"]),
                    precio_estimado=q4(d["PrecioEstimado"]),
                    descuento_porcentaje=q2(d["DescuentoPorcentaje"]),
                    tasa_impuesto=q2(d["TasaImpuesto"]),
                    observaciones=d.get("Observaciones"),
                    row_ver=_rowver_to_hex(d["RowVer"]),
                    codigo_producto=str(d.get("CodigoProducto") or "").strip(),
                    nombre_producto=str(d.get("NombreProducto") or "").strip(),
                    unidad_inventario=str(snap.get("unidad_inventario") or d.get("UnidadInventario") or "").strip().upper(),
                )
            )
        return PedidoCompraRecord(
            pedido_compra_id=int(row["PedidoCompraID"]),
            folio_pedido=str(row["FolioPedido"]),
            empresa_id=int(row.get("EmpresaID") or 0),
            unidad_negocio_pk=str(row["unidad_negocio_pk"]),
            sucursal_id=int(row["SucursalID"]),
            almacen_id=int(row.get("AlmacenID") or 0),
            solicitante_usuario_id=int(row["SolicitanteUsuarioID"]),
            comprador_usuario_id=int(row["CompradorUsuarioID"]) if row.get("CompradorUsuarioID") is not None else None,
            autorizador_usuario_id=int(meta["autorizador_usuario_id"]) if meta.get("autorizador_usuario_id") is not None else None,
            auditor_usuario_id=int(meta["auditor_usuario_id"]) if meta.get("auditor_usuario_id") is not None else None,
            proveedor_sugerido_id=int(row.get("ProveedorSugeridoID") or 0),
            motivo_compra=str(row["MotivoCompra"]),
            prioridad=str(row["Prioridad"]),
            categoria_presupuesto=str(meta.get("categoria_presupuesto") or "").strip().upper(),
            subcategoria_presupuesto=meta.get("subcategoria_presupuesto"),
            periodo_anio=int(meta["periodo_anio"]) if meta.get("periodo_anio") is not None else None,
            periodo_mes=int(meta["periodo_mes"]) if meta.get("periodo_mes") is not None else None,
            estatus_id=EstatusPedidoCompra(int(row["EstatusPedidoCompraID"])),
            requiere_autorizacion=bool(row["RequiereAutorizacion"]),
            autorizacion_id=int(row["AutorizacionID"]) if row.get("AutorizacionID") is not None else None,
            subtotal=q2(row["Subtotal"]),
            descuento_total=q2(row["DescuentoTotal"]),
            impuesto_total=q2(row["ImpuestoTotal"]),
            total=q2(row["Total"]),
            moneda_id=int(row["MonedaID"]),
            tipo_cambio=q4(row.get("TipoCambio") or 1),
            idempotency_key=str(meta.get("idempotency_key") or row.get("ReferenciaExterna") or ""),
            payload_fingerprint=str(meta.get("payload_fingerprint") or ""),
            row_ver=_rowver_to_hex(row["RowVer"]),
            created_at_utc=row["CreatedAt"],
            observaciones=row.get("Observaciones"),
            almacen_nombre=str(row.get("NombreAlmacen") or "").strip(),
            proveedor_nombre=str(row.get("ProveedorNombre") or "").strip(),
            moneda_codigo=str(row.get("MonedaCodigo") or "").strip().upper(),
            auditoria_cobertura_ok=bool(meta.get("auditoria_cobertura_ok", False)),
            auditoria_presupuesto_ok=bool(meta.get("auditoria_presupuesto_ok", False)),
            auditoria_detalle=dict(meta.get("auditoria_detalle") or {}),
            lineas=lineas,
        )

    def _hydrate_orden_cursor(self, cursor: Any, orden_id: int) -> Optional[OrdenCompraRecord]:
        rows = _rows(
            cursor,
            """
            SELECT TOP 1
                o.*,
                a.NombreAlmacen,
                pr.RazonSocial AS ProveedorNombre,
                m.Codigo AS MonedaCodigo
            FROM dbo.Compras_Ordenes AS o
            LEFT JOIN dbo.Inventario_Almacenes AS a ON a.AlmacenID = o.AlmacenID
            LEFT JOIN dbo.Proveedor_Catalogo AS pr ON pr.ProveedorID = o.ProveedorID
            LEFT JOIN dbo.Proveedor_Monedas AS m ON m.MonedaID = o.MonedaID
            WHERE o.OrdenCompraID = %s AND o.Activo = 1;
            """,
            (int(orden_id),),
        )
        if not rows:
            return None
        row = rows[0]
        drows = _rows(
            cursor,
            """
            SELECT
                d.*,
                prod.CodigoProducto,
                prod.NombreProducto,
                prod.UnidadCompra,
                prod.UnidadInventario,
                pp.UnidadPresentacion,
                pp.FactorConversionInventario
            FROM dbo.Compras_OrdenesDetalle AS d
            INNER JOIN dbo.Producto_Catalogo AS prod ON prod.ProductoID = d.ProductoID
            LEFT JOIN dbo.Producto_Presentaciones AS pp ON pp.PresentacionProductoID = d.PresentacionProductoID
            WHERE d.OrdenCompraID = %s AND d.Activo = 1
            ORDER BY d.Renglon;
            """,
            (int(orden_id),),
        )
        meta = self._load_metadata_cursor(cursor, entidad_tipo="Compras_Ordenes", entidad_id=int(orden_id))
        conv_snap = meta.get("lineas_conversion_snapshot") or {}
        lineas = []
        for d in drows:
            snap = conv_snap.get(str(d["DetalleOrdenCompraID"])) or conv_snap.get(str(d["Renglon"])) or {}
            lineas.append(
                LineaOrdenRecord(
                    detalle_orden_compra_id=int(d["DetalleOrdenCompraID"]),
                    orden_compra_id=int(d["OrdenCompraID"]),
                    pedido_detalle_compra_id=int(d["PedidoDetalleCompraID"]) if d.get("PedidoDetalleCompraID") is not None else None,
                    renglon=int(d["Renglon"]),
                    producto_id=int(d["ProductoID"]),
                    presentacion_producto_id=int(d["PresentacionProductoID"]) if d.get("PresentacionProductoID") is not None else None,
                    unidad_medida=str(snap.get("unidad_medida") or d.get("UnidadPresentacion") or d.get("UnidadCompra") or d.get("UnidadInventario") or "").strip().upper(),
                    factor_conversion_inventario=q4(snap.get("factor_conversion_inventario") or d.get("FactorConversionInventario") or Decimal("1")),
                    cantidad=q4(d["Cantidad"]),
                    cantidad_recibida=q4(d["CantidadRecibida"]),
                    cantidad_cancelada=q4(d["CantidadCancelada"]),
                    precio_unitario=q4(d["PrecioUnitario"]),
                    descuento_porcentaje=q2(d["DescuentoPorcentaje"]),
                    tasa_impuesto=q2(d["TasaImpuesto"]),
                    row_ver=_rowver_to_hex(d["RowVer"]),
                    codigo_producto=str(d.get("CodigoProducto") or "").strip(),
                    nombre_producto=str(d.get("NombreProducto") or "").strip(),
                    unidad_inventario=str(snap.get("unidad_inventario") or d.get("UnidadInventario") or "").strip().upper(),
                )
            )
        fecha_envio_raw = meta.get("fecha_envio_portal_utc")
        fecha_envio = datetime.fromisoformat(fecha_envio_raw) if fecha_envio_raw else None
        return OrdenCompraRecord(
            orden_compra_id=int(row["OrdenCompraID"]),
            folio_orden=str(row["FolioOrden"]),
            pedido_compra_id=int(row.get("PedidoCompraID") or 0),
            empresa_id=int(row.get("EmpresaID") or 0),
            unidad_negocio_pk=str(row["unidad_negocio_pk"]),
            sucursal_id=int(row["SucursalID"]),
            almacen_id=int(row.get("AlmacenID") or 0),
            proveedor_id=int(row["ProveedorID"]),
            comprador_usuario_id=int(row["CompradorUsuarioID"]),
            solicitante_usuario_id=int(row.get("SolicitanteUsuarioID") or 0),
            autorizacion_id=int(row["AutorizacionID"]) if row.get("AutorizacionID") is not None else None,
            estatus_id=EstatusOrdenCompra(int(row["EstatusOrdenCompraID"])),
            subtotal=q2(row["Subtotal"]),
            descuento_total=q2(row["DescuentoTotal"]),
            impuesto_total=q2(row["ImpuestoTotal"]),
            total=q2(row["Total"]),
            moneda_id=int(row["MonedaID"]),
            tipo_cambio=q4(row.get("TipoCambio") or 1),
            idempotency_key=str(meta.get("idempotency_key") or row.get("ReferenciaExterna") or ""),
            payload_fingerprint=str(meta.get("payload_fingerprint") or ""),
            row_ver=_rowver_to_hex(row["RowVer"]),
            created_at_utc=row["CreatedAt"],
            observaciones=row.get("Observaciones"),
            almacen_nombre=str(row.get("NombreAlmacen") or "").strip(),
            proveedor_nombre=str(row.get("ProveedorNombre") or "").strip(),
            moneda_codigo=str(row.get("MonedaCodigo") or "").strip().upper(),
            evidencia_envio_portal=meta.get("evidencia_envio_portal"),
            fecha_envio_portal_utc=fecha_envio,
            lineas=lineas,
        )

    def crear_pedido_atomico(
        self, pedido: PedidoCompraRecord, *, idempotencia: RegistroIdempotenciaCompra, evento: EventoTrazabilidadCompra
    ) -> PedidoCompraRecord:
        def _op(cursor: Any) -> PedidoCompraRecord:
            cursor.execute(
                """
                INSERT INTO dbo.Compras_Pedidos
                (FolioPedido, EmpresaID, SucursalID, AlmacenID, FechaPedido,
                 SolicitanteUsuarioID, ProveedorSugeridoID, MonedaID, TipoCambio,
                 Prioridad, MotivoCompra, RequiereAutorizacion, EstatusPedidoCompraID,
                 Subtotal, DescuentoTotal, ImpuestoTotal, Total, Observaciones,
                 ReferenciaExterna, Activo, CreatedAt, CreatedBy, unidad_negocio_pk)
                OUTPUT INSERTED.PedidoCompraID, INSERTED.RowVer
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s,CONVERT(UNIQUEIDENTIFIER,%s));
                """,
                (
                    pedido.folio_pedido, pedido.empresa_id, pedido.sucursal_id, pedido.almacen_id,
                    pedido.created_at_utc, pedido.solicitante_usuario_id, pedido.proveedor_sugerido_id,
                    pedido.moneda_id, str(pedido.tipo_cambio), pedido.prioridad, pedido.motivo_compra[:500],
                    int(pedido.requiere_autorizacion), int(pedido.estatus_id), str(pedido.subtotal),
                    str(pedido.descuento_total), str(pedido.impuesto_total), str(pedido.total),
                    pedido.observaciones, pedido.idempotency_key[:100], pedido.created_at_utc,
                    str(pedido.solicitante_usuario_id), pedido.unidad_negocio_pk,
                ),
            )
            inserted = cursor.fetchone()
            pedido.pedido_compra_id = int(inserted[0])
            pedido.row_ver = _rowver_to_hex(inserted[1])
            for ln in pedido.lineas:
                cursor.execute(
                    """
                    INSERT INTO dbo.Compras_PedidosDetalle
                    (PedidoCompraID, Renglon, ProductoID, PresentacionProductoID,
                     Cantidad, CantidadAtendida, CantidadCancelada, PrecioEstimado,
                     DescuentoPorcentaje, TasaImpuesto, Observaciones, Activo, CreatedAt, CreatedBy)
                    OUTPUT INSERTED.DetallePedidoCompraID, INSERTED.RowVer
                    VALUES (%s,%s,%s,%s,%s,0,0,%s,%s,%s,%s,1,%s,%s);
                    """,
                    (
                        pedido.pedido_compra_id, ln.renglon, ln.producto_id, ln.presentacion_producto_id,
                        str(ln.cantidad), str(ln.precio_estimado), str(ln.descuento_porcentaje),
                        str(ln.tasa_impuesto), ln.observaciones, pedido.created_at_utc,
                        str(pedido.solicitante_usuario_id),
                    ),
                )
                lrow = cursor.fetchone()
                ln.detalle_pedido_compra_id = int(lrow[0])
                ln.pedido_compra_id = pedido.pedido_compra_id
                ln.row_ver = _rowver_to_hex(lrow[1])

            self._persist_metadata_tx(
                cursor,
                entidad_tipo="Compras_Pedidos",
                entidad_id=pedido.pedido_compra_id,
                actor_usuario_id=pedido.solicitante_usuario_id,
                data={
                    "categoria_presupuesto": pedido.categoria_presupuesto,
                    "subcategoria_presupuesto": pedido.subcategoria_presupuesto,
                    "periodo_anio": pedido.periodo_anio,
                    "periodo_mes": pedido.periodo_mes,
                    "idempotency_key": pedido.idempotency_key,
                    "payload_fingerprint": pedido.payload_fingerprint,
                    "lineas_conversion_snapshot": {
                        str(ln.detalle_pedido_compra_id): {
                            "renglon": ln.renglon,
                            "unidad_medida": ln.unidad_medida,
                            "unidad_inventario": ln.unidad_inventario,
                            "factor_conversion_inventario": str(ln.factor_conversion_inventario),
                        }
                        for ln in pedido.lineas
                    },
                },
                fecha=pedido.created_at_utc,
            )
            reg_final = RegistroIdempotenciaCompra(
                operacion=idempotencia.operacion,
                idempotency_key=idempotencia.idempotency_key,
                empresa_id=idempotencia.empresa_id,
                unidad_negocio_pk=idempotencia.unidad_negocio_pk,
                actor_usuario_id=idempotencia.actor_usuario_id,
                payload_fingerprint=idempotencia.payload_fingerprint,
                entidad_tipo="Compras_Pedidos",
                entidad_id=pedido.pedido_compra_id,
                folio=pedido.folio_pedido,
                created_at_utc=pedido.created_at_utc,
                response_snapshot={"pedido_compra_id": pedido.pedido_compra_id, "folio_pedido": pedido.folio_pedido},
            )
            self._persist_idempotencia_tx(cursor, reg_final)
            ev_final = EventoTrazabilidadCompra(
                timestamp_utc=evento.timestamp_utc,
                etapa=evento.etapa,
                accion=evento.accion,
                actor_usuario_id=evento.actor_usuario_id,
                entidad_tipo=evento.entidad_tipo,
                entidad_id=str(pedido.pedido_compra_id),
                folio=pedido.folio_pedido,
                pedido_compra_id=pedido.pedido_compra_id,
                empresa_id=pedido.empresa_id,
                unidad_negocio_pk=pedido.unidad_negocio_pk,
                detalle={**dict(evento.detalle), "pedido_compra_id": pedido.pedido_compra_id},
            )
            self._persist_evento_tx(cursor, ev_final)
            return pedido

        return _atomic(_op, profile=self._profile)

    def solicitar_autorizacion_pedido_atomico(
        self,
        *,
        pedido: PedidoCompraRecord,
        row_ver_esperado: str,
        actor_usuario_id: int,
        enviar_a_autorizacion: bool,
        validar_presupuesto_en_lock: Optional[Callable[[list[NodoPresupuestoJerarquico]], None]],
        productos: Sequence[ProductoCatalogoInfo],
        evento: EventoTrazabilidadCompra,
    ) -> PedidoCompraRecord:
        def _op(cursor: Any) -> PedidoCompraRecord:
            locked = _rows(
                cursor,
                """
                SELECT PedidoCompraID, EstatusPedidoCompraID, RowVer
                FROM dbo.Compras_Pedidos WITH (UPDLOCK, HOLDLOCK)
                WHERE PedidoCompraID = %s AND Activo = 1;
                """,
                (pedido.pedido_compra_id,),
            )
            if not locked or _rowver_to_hex(locked[0]["RowVer"]) != row_ver_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            if int(locked[0]["EstatusPedidoCompraID"]) != int(EstatusPedidoCompra.BORRADOR):
                raise ConflictoConcurrenciaRowVerError("PEDIDO_NO_EN_BORRADOR")

            if validar_presupuesto_en_lock is not None:
                nodos_lock = self._query_presupuesto_jerarquico_cursor(
                    cursor,
                    empresa_id=pedido.empresa_id,
                    unidad_negocio_pk=pedido.unidad_negocio_pk,
                    anio=pedido.periodo_anio or _utc_now().year,
                    mes=pedido.periodo_mes or _utc_now().month,
                    categoria=pedido.categoria_presupuesto,
                    subcategoria=pedido.subcategoria_presupuesto,
                    productos=productos,
                    excluir_pedido_id=pedido.pedido_compra_id,
                    for_update=True,
                )
                validar_presupuesto_en_lock(nodos_lock)

            if enviar_a_autorizacion:
                folio_aut = f"COM-{pedido.pedido_compra_id}-{actor_usuario_id}"[:30]
                entidad_id = f"PEDIDO:{pedido.pedido_compra_id}"
                sp_rows = _rows(
                    cursor,
                    """
                    DECLARE @AutorizacionID BIGINT;
                    DECLARE @UnidadNegocioID UNIQUEIDENTIFIER = CONVERT(UNIQUEIDENTIFIER, %s);
                    EXEC dbo.sp_Usuario_CrearAutorizacion
                        @FolioAutorizacion = %s,
                        @TipoAutorizacionCodigo = %s,
                        @EntidadNombre = 'Compras_Pedidos',
                        @EntidadID = %s,
                        @FolioReferencia = %s,
                        @UsuarioSolicitanteID = %s,
                        @Monto = %s,
                        @MonedaID = %s,
                        @Justificacion = %s,
                        @UnidadNegocioID = @UnidadNegocioID,
                        @AutorizacionID = @AutorizacionID OUTPUT;
                    SELECT @AutorizacionID AS AutorizacionID;
                    """,
                    (
                        pedido.unidad_negocio_pk, folio_aut, AUTORIZACION_TIPO_COMPRAS_OC,
                        entidad_id, pedido.folio_pedido[:50], pedido.solicitante_usuario_id,
                        str(pedido.total), pedido.moneda_id, pedido.motivo_compra[:2000],
                    ),
                )
                aut_id = int((sp_rows[0] if sp_rows else {}).get("AutorizacionID") or 0)
                if aut_id <= 0:
                    raise RuntimeError("AUTORIZACION_CANONICA_NO_CREADA")
                arow = _rows(
                    cursor,
                    """
                    SELECT TOP 1 AutorizacionID, EstatusAutorizacion
                    FROM dbo.Usuario_Autorizaciones WITH (UPDLOCK, HOLDLOCK)
                    WHERE AutorizacionID = %s AND EntidadNombre = 'Compras_Pedidos' AND EntidadID = %s AND Activo = 1;
                    """,
                    (aut_id, entidad_id),
                )
                if not arow:
                    raise RuntimeError("AUTORIZACION_CANONICA_NO_VERIFICABLE_EN_SQL")
                pedido.autorizacion_id = int(arow[0]["AutorizacionID"])
                pedido.estatus_id = EstatusPedidoCompra.POR_AUTORIZAR

            cursor.execute(
                """
                UPDATE dbo.Compras_Pedidos
                SET EstatusPedidoCompraID = %s,
                    AutorizacionID = %s,
                    ModifiedAt = SYSUTCDATETIME(),
                    ModifiedBy = %s
                WHERE PedidoCompraID = %s
                  AND RowVer = CONVERT(VARBINARY(8), %s, 1);
                """,
                (
                    int(pedido.estatus_id),
                    pedido.autorizacion_id,
                    str(actor_usuario_id),
                    pedido.pedido_compra_id,
                    row_ver_esperado,
                ),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

            meta = self._load_metadata_cursor(cursor, entidad_tipo="Compras_Pedidos", entidad_id=pedido.pedido_compra_id)
            meta.update(
                {
                    "auditor_usuario_id": actor_usuario_id,
                    "auditoria_cobertura_ok": pedido.auditoria_cobertura_ok,
                    "auditoria_presupuesto_ok": pedido.auditoria_presupuesto_ok,
                    "auditoria_detalle": pedido.auditoria_detalle,
                }
            )
            self._persist_metadata_tx(
                cursor,
                entidad_tipo="Compras_Pedidos",
                entidad_id=pedido.pedido_compra_id,
                actor_usuario_id=actor_usuario_id,
                data=meta,
                fecha=evento.timestamp_utc,
            )
            self._persist_evento_tx(cursor, evento)
            hydrated = self._hydrate_pedido_cursor(cursor, pedido.pedido_compra_id)
            assert hydrated is not None
            return hydrated

        return _atomic(_op, profile=self._profile)

    def resolver_autorizacion_pedido_atomico(
        self,
        *,
        pedido: PedidoCompraRecord,
        row_ver_esperado: str,
        actor_usuario_id: int,
        aprobar: bool,
        comentario: str,
        validar_presupuesto_en_lock: Optional[Callable[[list[NodoPresupuestoJerarquico]], None]],
        productos: Sequence[ProductoCatalogoInfo],
        evento: EventoTrazabilidadCompra,
    ) -> PedidoCompraRecord:
        def _op(cursor: Any) -> PedidoCompraRecord:
            locked = _rows(
                cursor,
                """
                SELECT PedidoCompraID, EstatusPedidoCompraID, AutorizacionID, RowVer
                FROM dbo.Compras_Pedidos WITH (UPDLOCK, HOLDLOCK)
                WHERE PedidoCompraID = %s AND Activo = 1;
                """,
                (pedido.pedido_compra_id,),
            )
            if not locked or _rowver_to_hex(locked[0]["RowVer"]) != row_ver_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            if int(locked[0]["EstatusPedidoCompraID"]) != int(EstatusPedidoCompra.POR_AUTORIZAR):
                raise ConflictoConcurrenciaRowVerError("PEDIDO_NO_PENDIENTE_AUTORIZACION")

            if aprobar and validar_presupuesto_en_lock is not None:
                nodos_lock = self._query_presupuesto_jerarquico_cursor(
                    cursor,
                    empresa_id=pedido.empresa_id,
                    unidad_negocio_pk=pedido.unidad_negocio_pk,
                    anio=pedido.periodo_anio or _utc_now().year,
                    mes=pedido.periodo_mes or _utc_now().month,
                    categoria=pedido.categoria_presupuesto,
                    subcategoria=pedido.subcategoria_presupuesto,
                    productos=productos,
                    excluir_pedido_id=pedido.pedido_compra_id,
                    for_update=True,
                )
                validar_presupuesto_en_lock(nodos_lock)

            resultado = "AUTORIZADA" if aprobar else "RECHAZADA"
            cursor.execute(
                """
                EXEC dbo.sp_Usuario_ResolverAutorizacion
                    @AutorizacionID = %s,
                    @UsuarioAutorizadorID = %s,
                    @Resultado = %s,
                    @Comentarios = %s;
                """,
                (int(pedido.autorizacion_id or 0), int(actor_usuario_id), resultado, (comentario or "").strip()[:2000] or None),
            )
            arow = _rows(
                cursor,
                """
                SELECT TOP 1 EstatusAutorizacion, Activo, NivelActual, NivelFinalRequerido
                FROM dbo.Usuario_Autorizaciones WITH (UPDLOCK, HOLDLOCK)
                WHERE AutorizacionID = %s AND Activo = 1;
                """,
                (int(pedido.autorizacion_id or 0),),
            )
            if not arow:
                raise RuntimeError("AUTORIZACION_SQL_NO_ENCONTRADA")
            estatus_sql = str(arow[0].get("EstatusAutorizacion") or "").strip().upper()
            if aprobar:
                if estatus_sql != "AUTORIZADA" or int(arow[0].get("NivelActual") or 0) < int(arow[0].get("NivelFinalRequerido") or 1):
                    raise RuntimeError(f"AUTORIZACION_SQL_NO_CONFIRMADA:{estatus_sql or 'VACIO'}")
            elif estatus_sql != "RECHAZADA":
                raise RuntimeError(f"AUTORIZACION_SQL_RECHAZO_NO_CONFIRMADO:{estatus_sql or 'VACIO'}")

            nuevo_est = EstatusPedidoCompra.AUTORIZADO if aprobar else EstatusPedidoCompra.RECHAZADO
            cursor.execute(
                """
                UPDATE dbo.Compras_Pedidos
                SET EstatusPedidoCompraID = %s,
                    ModifiedAt = SYSUTCDATETIME(),
                    ModifiedBy = %s
                WHERE PedidoCompraID = %s
                  AND RowVer = CONVERT(VARBINARY(8), %s, 1);
                """,
                (int(nuevo_est), str(actor_usuario_id), pedido.pedido_compra_id, row_ver_esperado),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

            meta = self._load_metadata_cursor(cursor, entidad_tipo="Compras_Pedidos", entidad_id=pedido.pedido_compra_id)
            meta["autorizador_usuario_id"] = actor_usuario_id
            self._persist_metadata_tx(
                cursor,
                entidad_tipo="Compras_Pedidos",
                entidad_id=pedido.pedido_compra_id,
                actor_usuario_id=actor_usuario_id,
                data=meta,
                fecha=evento.timestamp_utc,
            )
            self._persist_evento_tx(cursor, evento)
            hydrated = self._hydrate_pedido_cursor(cursor, pedido.pedido_compra_id)
            assert hydrated is not None
            return hydrated

        return _atomic(_op, profile=self._profile)

    def recuperar_pedido_rechazado_atomico(
        self,
        *,
        pedido: PedidoCompraRecord,
        row_ver_esperado: str,
        evento: EventoTrazabilidadCompra,
    ) -> PedidoCompraRecord:
        """Persiste en una sola transaccion TODAS las lineas modificadas y el encabezado."""
        def _op(cursor: Any) -> PedidoCompraRecord:
            locked = _rows(
                cursor,
                """
                SELECT PedidoCompraID, EstatusPedidoCompraID, RowVer
                FROM dbo.Compras_Pedidos WITH (UPDLOCK, HOLDLOCK)
                WHERE PedidoCompraID = %s AND Activo = 1;
                """,
                (pedido.pedido_compra_id,),
            )
            if not locked or _rowver_to_hex(locked[0]["RowVer"]) != row_ver_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            if int(locked[0]["EstatusPedidoCompraID"]) != int(EstatusPedidoCompra.RECHAZADO):
                raise ConflictoConcurrenciaRowVerError("PEDIDO_NO_RECHAZADO")

            for ln in pedido.lineas:
                cursor.execute(
                    """
                    UPDATE dbo.Compras_PedidosDetalle
                    SET Cantidad = %s,
                        PrecioEstimado = %s,
                        DescuentoPorcentaje = %s,
                        Observaciones = %s,
                        ModifiedAt = SYSUTCDATETIME(),
                        ModifiedBy = %s
                    WHERE DetallePedidoCompraID = %s
                      AND PedidoCompraID = %s
                      AND Activo = 1;
                    """,
                    (
                        str(ln.cantidad),
                        str(ln.precio_estimado),
                        str(ln.descuento_porcentaje),
                        ln.observaciones,
                        str(pedido.solicitante_usuario_id),
                        ln.detalle_pedido_compra_id,
                        pedido.pedido_compra_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ConflictoConcurrenciaRowVerError("DETALLE_PEDIDO_NO_ACTUALIZADO")

            cursor.execute(
                """
                UPDATE dbo.Compras_Pedidos
                SET EstatusPedidoCompraID = %s,
                    AutorizacionID = NULL,
                    Subtotal = %s,
                    DescuentoTotal = %s,
                    ImpuestoTotal = %s,
                    Total = %s,
                    Observaciones = %s,
                    ModifiedAt = SYSUTCDATETIME(),
                    ModifiedBy = %s
                WHERE PedidoCompraID = %s
                  AND RowVer = CONVERT(VARBINARY(8), %s, 1);
                """,
                (
                    int(EstatusPedidoCompra.BORRADOR),
                    str(pedido.subtotal),
                    str(pedido.descuento_total),
                    str(pedido.impuesto_total),
                    str(pedido.total),
                    pedido.observaciones,
                    str(pedido.solicitante_usuario_id),
                    pedido.pedido_compra_id,
                    row_ver_esperado,
                ),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

            meta = self._load_metadata_cursor(cursor, entidad_tipo="Compras_Pedidos", entidad_id=pedido.pedido_compra_id)
            meta.update(
                {
                    "autorizador_usuario_id": None,
                    "auditoria_cobertura_ok": False,
                    "auditoria_presupuesto_ok": False,
                }
            )
            self._persist_metadata_tx(
                cursor,
                entidad_tipo="Compras_Pedidos",
                entidad_id=pedido.pedido_compra_id,
                actor_usuario_id=pedido.solicitante_usuario_id,
                data=meta,
                fecha=evento.timestamp_utc,
            )
            self._persist_evento_tx(cursor, evento)
            hydrated = self._hydrate_pedido_cursor(cursor, pedido.pedido_compra_id)
            assert hydrated is not None
            return hydrated

        return _atomic(_op, profile=self._profile)

    def verificar_autorizacion_vigente_sql(
        self,
        *,
        autorizacion_id: int,
        entidad_id: str,
        monto: Optional[Decimal] = None,
        moneda_id: Optional[int] = None,
        unidad_negocio_pk: Optional[str] = None,
    ) -> bool:
        row = fetch_one_dict(
            """
            SELECT TOP 1 AutorizacionID, Monto, MonedaID, NivelActual, NivelFinalRequerido
            FROM dbo.Usuario_Autorizaciones
            WHERE AutorizacionID = %s AND EntidadNombre = 'Compras_Pedidos' AND EntidadID = %s
              AND Activo = 1 AND EstatusAutorizacion = 'AUTORIZADA'
              AND ISNULL(NivelActual, 0) >= ISNULL(NivelFinalRequerido, 1);
            """,
            (int(autorizacion_id), entidad_id),
            profile=self._profile,
        )
        if not row:
            return False
        if monto is not None and row.get("Monto") is not None and q2(row["Monto"]) != q2(monto):
            return False
        if moneda_id is not None and row.get("MonedaID") is not None and int(row["MonedaID"]) != int(moneda_id):
            return False
        return True

    def emitir_orden_desde_pedido_atomico(
        self,
        *,
        pedido: PedidoCompraRecord,
        orden: OrdenCompraRecord,
        row_ver_pedido_esperado: str,
        idempotencia: RegistroIdempotenciaCompra,
        evento: EventoTrazabilidadCompra,
    ) -> tuple[PedidoCompraRecord, OrdenCompraRecord]:
        def _op(cursor: Any) -> tuple[PedidoCompraRecord, OrdenCompraRecord]:
            locked = _rows(
                cursor,
                """
                SELECT PedidoCompraID, EstatusPedidoCompraID, RowVer
                FROM dbo.Compras_Pedidos WITH (UPDLOCK, HOLDLOCK)
                WHERE PedidoCompraID = %s AND Activo = 1;
                """,
                (pedido.pedido_compra_id,),
            )
            if not locked or _rowver_to_hex(locked[0]["RowVer"]) != row_ver_pedido_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            if int(locked[0]["EstatusPedidoCompraID"]) != int(EstatusPedidoCompra.AUTORIZADO):
                raise ConflictoConcurrenciaRowVerError("PEDIDO_NO_AUTORIZADO_PARA_OC")
            # Revalidacion fail-closed de autorizacion SQL vigente dentro del lock atomico
            aut_lock = _rows(
                cursor,
                """
                SELECT TOP 1 AutorizacionID, Monto, MonedaID
                FROM dbo.Usuario_Autorizaciones WITH (UPDLOCK, HOLDLOCK)
                WHERE AutorizacionID = %s AND EntidadNombre = 'Compras_Pedidos' AND EntidadID = %s
                  AND Activo = 1 AND EstatusAutorizacion = 'AUTORIZADA'
                  AND ISNULL(NivelActual, 0) >= ISNULL(NivelFinalRequerido, 1);
                """,
                (int(pedido.autorizacion_id or 0), f"PEDIDO:{pedido.pedido_compra_id}"),
            )
            if not aut_lock or (
                aut_lock[0].get("Monto") is not None and q2(aut_lock[0]["Monto"]) != q2(pedido.total)
            ) or (
                aut_lock[0].get("MonedaID") is not None and int(aut_lock[0]["MonedaID"]) != int(pedido.moneda_id)
            ):
                raise ConflictoConcurrenciaRowVerError("AUTORIZACION_SQL_REVOCADA_O_INCONSISTENTE")

            cursor.execute(
                """
                INSERT INTO dbo.Compras_Ordenes
                (FolioOrden, PedidoCompraID, EmpresaID, SucursalID, AlmacenID, FechaOrden,
                 ProveedorID, CompradorUsuarioID, SolicitanteUsuarioID, MonedaID, TipoCambio,
                 RequiereAutorizacion, AutorizacionID, EstatusOrdenCompraID, Observaciones,
                 ReferenciaExterna, Subtotal, DescuentoTotal, ImpuestoTotal, Total,
                 Activo, CreatedAt, CreatedBy, unidad_negocio_pk)
                OUTPUT INSERTED.OrdenCompraID, INSERTED.RowVer
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s,CONVERT(UNIQUEIDENTIFIER,%s));
                """,
                (
                    orden.folio_orden, pedido.pedido_compra_id, orden.empresa_id, orden.sucursal_id,
                    orden.almacen_id, orden.created_at_utc, orden.proveedor_id, orden.comprador_usuario_id,
                    orden.solicitante_usuario_id, orden.moneda_id, str(orden.tipo_cambio),
                    orden.autorizacion_id, int(orden.estatus_id), orden.observaciones,
                    orden.idempotency_key[:100], str(orden.subtotal), str(orden.descuento_total),
                    str(orden.impuesto_total), str(orden.total), orden.created_at_utc,
                    str(orden.comprador_usuario_id), orden.unidad_negocio_pk,
                ),
            )
            orow = cursor.fetchone()
            orden.orden_compra_id = int(orow[0])
            orden.row_ver = _rowver_to_hex(orow[1])

            for ln in orden.lineas:
                cursor.execute(
                    """
                    INSERT INTO dbo.Compras_OrdenesDetalle
                    (OrdenCompraID, PedidoDetalleCompraID, Renglon, ProductoID, PresentacionProductoID,
                     Cantidad, CantidadRecibida, CantidadCancelada, PrecioUnitario,
                     DescuentoPorcentaje, TasaImpuesto, Activo, CreatedAt, CreatedBy)
                    OUTPUT INSERTED.DetalleOrdenCompraID, INSERTED.RowVer
                    VALUES (%s,%s,%s,%s,%s,%s,0,0,%s,%s,%s,1,%s,%s);
                    """,
                    (
                        orden.orden_compra_id, ln.pedido_detalle_compra_id, ln.renglon, ln.producto_id,
                        ln.presentacion_producto_id, str(ln.cantidad), str(ln.precio_unitario),
                        str(ln.descuento_porcentaje), str(ln.tasa_impuesto), orden.created_at_utc,
                        str(orden.comprador_usuario_id),
                    ),
                )
                ld = cursor.fetchone()
                ln.detalle_orden_compra_id = int(ld[0])
                ln.orden_compra_id = orden.orden_compra_id
                ln.row_ver = _rowver_to_hex(ld[1])
                if ln.pedido_detalle_compra_id:
                    cursor.execute(
                        """
                        UPDATE dbo.Compras_PedidosDetalle
                        SET CantidadAtendida = CantidadAtendida + %s
                        WHERE DetallePedidoCompraID = %s AND (CantidadAtendida + CantidadCancelada + %s) <= Cantidad;
                        """,
                        (str(ln.cantidad), ln.pedido_detalle_compra_id, str(ln.cantidad)),
                    )
                    if cursor.rowcount != 1:
                        raise ConflictoConcurrenciaRowVerError("CANTIDAD_PEDIDO_EXCEDIDA")

            cursor.execute(
                """
                UPDATE dbo.Compras_Pedidos
                SET EstatusPedidoCompraID = %s, CompradorUsuarioID = %s, ModifiedAt = SYSUTCDATETIME()
                WHERE PedidoCompraID = %s AND RowVer = CONVERT(VARBINARY(8), %s, 1);
                """,
                (
                    int(EstatusPedidoCompra.ATENDIDO_TOTAL), orden.comprador_usuario_id,
                    pedido.pedido_compra_id, row_ver_pedido_esperado,
                ),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

            self._persist_metadata_tx(
                cursor,
                entidad_tipo="Compras_Ordenes",
                entidad_id=orden.orden_compra_id,
                actor_usuario_id=orden.comprador_usuario_id,
                data={
                    "idempotency_key": orden.idempotency_key,
                    "payload_fingerprint": orden.payload_fingerprint,
                    "evidencia_envio_portal": None,
                    "fecha_envio_portal_utc": None,
                    "lineas_conversion_snapshot": {
                        str(ln.detalle_orden_compra_id): {
                            "renglon": ln.renglon,
                            "unidad_medida": ln.unidad_medida,
                            "unidad_inventario": ln.unidad_inventario,
                            "factor_conversion_inventario": str(ln.factor_conversion_inventario),
                        }
                        for ln in orden.lineas
                    },
                },
                fecha=orden.created_at_utc,
            )
            reg_final = RegistroIdempotenciaCompra(
                operacion=idempotencia.operacion,
                idempotency_key=idempotencia.idempotency_key,
                empresa_id=idempotencia.empresa_id,
                unidad_negocio_pk=idempotencia.unidad_negocio_pk,
                actor_usuario_id=idempotencia.actor_usuario_id,
                payload_fingerprint=idempotencia.payload_fingerprint,
                entidad_tipo="Compras_Ordenes",
                entidad_id=orden.orden_compra_id,
                folio=orden.folio_orden,
                created_at_utc=orden.created_at_utc,
                response_snapshot={"orden_compra_id": orden.orden_compra_id, "folio_orden": orden.folio_orden},
            )
            self._persist_idempotencia_tx(cursor, reg_final)
            ev_final = EventoTrazabilidadCompra(
                timestamp_utc=evento.timestamp_utc,
                etapa=evento.etapa,
                accion=evento.accion,
                actor_usuario_id=evento.actor_usuario_id,
                entidad_tipo=evento.entidad_tipo,
                entidad_id=str(orden.orden_compra_id),
                folio=orden.folio_orden,
                pedido_compra_id=pedido.pedido_compra_id,
                orden_compra_id=orden.orden_compra_id,
                empresa_id=orden.empresa_id,
                unidad_negocio_pk=orden.unidad_negocio_pk,
                detalle={**dict(evento.detalle), "orden_compra_id": orden.orden_compra_id},
            )
            self._persist_evento_tx(cursor, ev_final)
            ped_act = self._hydrate_pedido_cursor(cursor, pedido.pedido_compra_id)
            oc_act = self._hydrate_orden_cursor(cursor, orden.orden_compra_id)
            assert ped_act is not None and oc_act is not None
            return ped_act, oc_act

        return _atomic(_op, profile=self._profile)

    def marcar_orden_enviada_portal_atomico(
        self,
        *,
        orden_id: int,
        row_ver_esperado: str,
        evidencia_envio: Mapping[str, Any],
        actor_usuario_id: int,
        evento: EventoTrazabilidadCompra,
    ) -> OrdenCompraRecord:
        def _op(cursor: Any) -> OrdenCompraRecord:
            locked = _rows(
                cursor,
                """
                SELECT OrdenCompraID, EstatusOrdenCompraID, RowVer
                FROM dbo.Compras_Ordenes WITH (UPDLOCK, HOLDLOCK)
                WHERE OrdenCompraID = %s AND Activo = 1;
                """,
                (orden_id,),
            )
            if not locked or _rowver_to_hex(locked[0]["RowVer"]) != row_ver_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            if int(locked[0]["EstatusOrdenCompraID"]) != int(EstatusOrdenCompra.AUTORIZADA):
                raise ConflictoConcurrenciaRowVerError("ORDEN_NO_EN_ESTADO_AUTORIZADA_PARA_ENVIO")

            cursor.execute(
                """
                UPDATE dbo.Compras_Ordenes
                SET EstatusOrdenCompraID = %s,
                    ModifiedAt = SYSUTCDATETIME(),
                    ModifiedBy = %s
                WHERE OrdenCompraID = %s
                  AND RowVer = CONVERT(VARBINARY(8), %s, 1);
                """,
                (int(EstatusOrdenCompra.ENVIADA), str(actor_usuario_id), orden_id, row_ver_esperado),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

            meta = self._load_metadata_cursor(cursor, entidad_tipo="Compras_Ordenes", entidad_id=orden_id)
            meta["evidencia_envio_portal"] = dict(evidencia_envio)
            meta["fecha_envio_portal_utc"] = evento.timestamp_utc.isoformat()
            self._persist_metadata_tx(
                cursor,
                entidad_tipo="Compras_Ordenes",
                entidad_id=orden_id,
                actor_usuario_id=actor_usuario_id,
                data=meta,
                fecha=evento.timestamp_utc,
            )
            self._persist_evento_tx(cursor, evento)
            oc_act = self._hydrate_orden_cursor(cursor, orden_id)
            assert oc_act is not None
            return oc_act

        return _atomic(_op, profile=self._profile)

    def registrar_recepcion_e_inventario_atomico(
        self,
        *,
        orden: OrdenCompraRecord,
        recepcion: RecepcionCompraRecord,
        row_ver_orden_esperado: str,
        actor_usuario_id: int,
        idempotencia: RegistroIdempotenciaCompra,
        evento: EventoTrazabilidadCompra,
    ) -> tuple[OrdenCompraRecord, RecepcionCompraRecord, MovimientoInventarioRecord, list[ExistenciaInventarioRecord]]:
        def _op(cursor: Any):
            locked = _rows(
                cursor,
                """
                SELECT OrdenCompraID, EstatusOrdenCompraID, RowVer
                FROM dbo.Compras_Ordenes WITH (UPDLOCK, HOLDLOCK)
                WHERE OrdenCompraID = %s AND Activo = 1;
                """,
                (orden.orden_compra_id,),
            )
            if not locked or _rowver_to_hex(locked[0]["RowVer"]) != row_ver_orden_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

            cursor.execute(
                """
                INSERT INTO dbo.Compras_Recepciones
                (FolioRecepcion, OrdenCompraID, EmpresaID, SucursalID, AlmacenID, ProveedorID,
                 FechaRecepcion, DocumentoProveedor, EstatusRecepcionID, RecibioUsuarioID,
                 Subtotal, ImpuestoTotal, Total, Observaciones, TieneIncidencias,
                 Activo, CreatedAt, unidad_negocio_pk)
                OUTPUT INSERTED.RecepcionCompraID
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,CONVERT(UNIQUEIDENTIFIER,%s));
                """,
                (
                    recepcion.folio_recepcion, orden.orden_compra_id, recepcion.empresa_id,
                    recepcion.sucursal_id, recepcion.almacen_id, recepcion.proveedor_id,
                    recepcion.created_at_utc, recepcion.documento_proveedor, int(recepcion.estatus_id),
                    actor_usuario_id, str(recepcion.subtotal), str(recepcion.impuesto_total),
                    str(recepcion.total), recepcion.observaciones, int(recepcion.tiene_incidencias),
                    recepcion.created_at_utc, recepcion.unidad_negocio_pk,
                ),
            )
            recepcion.recepcion_compra_id = int(cursor.fetchone()[0])

            dup = _rows(
                cursor,
                """
                SELECT TOP 1 MovimientoID
                FROM dbo.Inventario_Movimientos WITH (UPDLOCK, HOLDLOCK)
                WHERE ReferenciaTipo = 'COMPRA_RECEPCION' AND ReferenciaID = %s AND Activo = 1;
                """,
                (recepcion.recepcion_compra_id,),
            )
            if dup:
                raise MovimientoDuplicadoBloqueadoError(f"MOVIMIENTO_DUPLICADO_RECEPCION:{recepcion.recepcion_compra_id}")

            tm_rows = _rows(
                cursor,
                "SELECT TOP 1 TipoMovimientoID, Codigo, Descripcion, Naturaleza, AfectaCostoPromedio "
                "FROM dbo.Inventario_TipoMovimiento WHERE UPPER(LTRIM(RTRIM(Codigo))) = %s AND Activo = 1;",
                (TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO,),
            )
            if not tm_rows:
                raise RuntimeError(f"TIPO_MOVIMIENTO_NO_CONFIGURADO:{TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO}")
            tipo_mov_id = int(tm_rows[0]["TipoMovimientoID"])
            afecta_costo_promedio = bool(tm_rows[0].get("AfectaCostoPromedio", True))

            cursor.execute(
                """
                INSERT INTO dbo.Inventario_Movimientos
                (TipoMovimientoID, EmpresaID, SucursalID, AlmacenID, FechaMovimiento,
                 ReferenciaTipo, ReferenciaID, FolioReferencia, Observaciones, UsuarioID, Activo, CreatedAt)
                OUTPUT INSERTED.MovimientoID
                VALUES (%s,%s,%s,%s,%s,'COMPRA_RECEPCION',%s,%s,%s,%s,1,%s);
                """,
                (
                    tipo_mov_id, recepcion.empresa_id, recepcion.sucursal_id,
                    recepcion.almacen_id, recepcion.created_at_utc, recepcion.recepcion_compra_id,
                    recepcion.folio_recepcion, recepcion.observaciones, actor_usuario_id,
                    recepcion.created_at_utc,
                ),
            )
            mov_id = int(cursor.fetchone()[0])
            recepcion.movimiento_inventario_id = mov_id
            mov = MovimientoInventarioRecord(
                movimiento_id=mov_id,
                tipo_movimiento_id=tipo_mov_id,
                empresa_id=recepcion.empresa_id,
                sucursal_id=recepcion.sucursal_id,
                almacen_id=recepcion.almacen_id,
                referencia_tipo="COMPRA_RECEPCION",
                referencia_id=recepcion.recepcion_compra_id,
                folio_referencia=recepcion.folio_recepcion,
                usuario_id=actor_usuario_id,
                created_at_utc=recepcion.created_at_utc,
            )

            existencias_actualizadas: list[ExistenciaInventarioRecord] = []
            lineas_orden_map = {ln.detalle_orden_compra_id: ln for ln in orden.lineas}

            for rln in recepcion.lineas:
                oln = lineas_orden_map[rln.orden_detalle_id]
                cantidad_base = rln.cantidad_base_inventario
                costo_base = rln.costo_unitario_base_moneda_local

                cursor.execute(
                    """
                    INSERT INTO dbo.Compras_RecepcionesDetalle
                    (RecepcionCompraID, OrdenDetalleID, ProductoID, PresentacionProductoID,
                     Renglon, CantidadEsperada, CantidadRecibida, CantidadRechazada,
                     CostoUnitario, Lote, FechaCaducidad, TieneIncidencia, CreatedAt)
                    OUTPUT INSERTED.RecepcionDetalleID
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s);
                    """,
                    (
                        recepcion.recepcion_compra_id, rln.orden_detalle_id, rln.producto_id,
                        rln.presentacion_producto_id, rln.renglon, str(rln.cantidad_esperada),
                        str(rln.cantidad_recibida), str(rln.cantidad_rechazada), str(rln.costo_unitario),
                        rln.lote, rln.fecha_caducidad, int(rln.cantidad_rechazada > 0), recepcion.created_at_utc,
                    ),
                )
                rln.recepcion_detalle_id = int(cursor.fetchone()[0])
                rln.recepcion_compra_id = recepcion.recepcion_compra_id

                if cantidad_base > 0:
                    cursor.execute(
                        """
                        INSERT INTO dbo.Inventario_MovimientosDetalle
                        (MovimientoID, ProductoID, PresentacionProductoID, Cantidad, CostoUnitario,
                         Lote, FechaCaducidad, ReferenciaDetalleTipo, ReferenciaDetalleID, CreatedAt)
                        OUTPUT INSERTED.MovimientoDetalleID
                        VALUES (%s,%s,%s,%s,%s,%s,%s,'COMPRA_RECEPCION_DETALLE',%s,%s);
                        """,
                        (
                            mov_id, rln.producto_id, rln.presentacion_producto_id,
                            str(cantidad_base), str(costo_base), rln.lote, rln.fecha_caducidad,
                            rln.recepcion_detalle_id, recepcion.created_at_utc,
                        ),
                    )
                    mov_det_id = int(cursor.fetchone()[0])
                    rln.movimiento_detalle_id = mov_det_id
                    cursor.execute(
                        "UPDATE dbo.Compras_RecepcionesDetalle SET MovimientoDetalleID = %s WHERE RecepcionDetalleID = %s;",
                        (mov_det_id, rln.recepcion_detalle_id),
                    )
                    mov.detalles.append({
                        "movimiento_detalle_id": mov_det_id,
                        "producto_id": rln.producto_id,
                        "presentacion_producto_id": rln.presentacion_producto_id,
                        "cantidad": cantidad_base,
                        "costo_unitario": costo_base,
                        "importe": q2(cantidad_base * costo_base),
                    })

                    ex_rows = _rows(
                        cursor,
                        """
                        SELECT TOP 1 ExistenciaID, ExistenciaActual, CostoPromedio
                        FROM dbo.Inventario_Existencias WITH (UPDLOCK, HOLDLOCK)
                        WHERE SucursalID = %s AND AlmacenID = %s AND ProductoID = %s
                          AND ((PresentacionProductoID IS NULL AND %s IS NULL) OR PresentacionProductoID = %s);
                        """,
                        (
                            recepcion.sucursal_id, recepcion.almacen_id, rln.producto_id,
                            rln.presentacion_producto_id, rln.presentacion_producto_id,
                        ),
                    )
                    if ex_rows:
                        ex_ant = q4(ex_rows[0]["ExistenciaActual"])
                        cp_ant = q4(ex_rows[0]["CostoPromedio"])
                        nueva_ex = q4(ex_ant + cantidad_base)
                        if not afecta_costo_promedio:
                            nuevo_cp = cp_ant
                        elif ex_ant <= Decimal("0") or nueva_ex <= Decimal("0"):
                            nuevo_cp = costo_base
                        else:
                            nuevo_cp = q4(((ex_ant * cp_ant) + (cantidad_base * costo_base)) / nueva_ex)
                        cursor.execute(
                            """
                            UPDATE dbo.Inventario_Existencias
                            SET ExistenciaActual = %s, CostoPromedio = %s,
                                UltimaFechaMovimiento = %s, UltimoMovimientoDetalleID = %s,
                                FechaModificacion = SYSUTCDATETIME()
                            WHERE ExistenciaID = %s;
                            """,
                            (str(nueva_ex), str(nuevo_cp), recepcion.created_at_utc, mov_det_id, ex_rows[0]["ExistenciaID"]),
                        )
                    else:
                        nueva_ex = cantidad_base
                        nuevo_cp = costo_base
                        cursor.execute(
                            """
                            INSERT INTO dbo.Inventario_Existencias
                            (EmpresaID, SucursalID, AlmacenID, ProductoID, PresentacionProductoID,
                             ExistenciaActual, CostoPromedio, UltimaFechaMovimiento, UltimoMovimientoDetalleID, FechaAlta)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,SYSUTCDATETIME());
                            """,
                            (
                                recepcion.empresa_id, recepcion.sucursal_id, recepcion.almacen_id,
                                rln.producto_id, rln.presentacion_producto_id, str(nueva_ex),
                                str(nuevo_cp), recepcion.created_at_utc, mov_det_id,
                            ),
                        )
                    existencias_actualizadas.append(
                        ExistenciaInventarioRecord(
                            empresa_id=recepcion.empresa_id,
                            sucursal_id=recepcion.sucursal_id,
                            almacen_id=recepcion.almacen_id,
                            producto_id=rln.producto_id,
                            presentacion_producto_id=rln.presentacion_producto_id,
                            existencia_actual=nueva_ex,
                            costo_promedio=nuevo_cp,
                            ultimo_movimiento_detalle_id=mov_det_id,
                        )
                    )

                cursor.execute(
                    """
                    UPDATE dbo.Compras_OrdenesDetalle
                    SET CantidadRecibida = CantidadRecibida + %s
                    WHERE DetalleOrdenCompraID = %s
                      AND (CantidadRecibida + CantidadCancelada + %s) <= Cantidad;
                    """,
                    (str(rln.cantidad_aceptada), rln.orden_detalle_id, str(rln.cantidad_aceptada)),
                )
                if cursor.rowcount != 1:
                    raise ConflictoConcurrenciaRowVerError("CANTIDAD_EXCEDE_PENDIENTE")
                oln.cantidad_recibida = q4(oln.cantidad_recibida + rln.cantidad_aceptada)

            cursor.execute(
                "UPDATE dbo.Compras_Recepciones SET MovimientoInventarioID = %s WHERE RecepcionCompraID = %s;",
                (mov_id, recepcion.recepcion_compra_id),
            )
            todas_surtidas = all(ln.cantidad_pendiente == Decimal("0") for ln in orden.lineas)
            nuevo_est_oc = EstatusOrdenCompra.SURTIDA_TOTAL if todas_surtidas else EstatusOrdenCompra.SURTIDO_PARCIAL
            cursor.execute(
                """
                UPDATE dbo.Compras_Ordenes
                SET EstatusOrdenCompraID = %s, ModifiedAt = SYSUTCDATETIME()
                WHERE OrdenCompraID = %s AND RowVer = CONVERT(VARBINARY(8), %s, 1);
                """,
                (int(nuevo_est_oc), orden.orden_compra_id, row_ver_orden_esperado),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

            reg_final = RegistroIdempotenciaCompra(
                operacion=idempotencia.operacion,
                idempotency_key=idempotencia.idempotency_key,
                empresa_id=idempotencia.empresa_id,
                unidad_negocio_pk=idempotencia.unidad_negocio_pk,
                actor_usuario_id=idempotencia.actor_usuario_id,
                payload_fingerprint=idempotencia.payload_fingerprint,
                entidad_tipo="Compras_Recepciones",
                entidad_id=recepcion.recepcion_compra_id,
                folio=recepcion.folio_recepcion,
                created_at_utc=recepcion.created_at_utc,
                response_snapshot={
                    "recepcion_compra_id": recepcion.recepcion_compra_id,
                    "folio_recepcion": recepcion.folio_recepcion,
                    "movimiento_inventario_id": mov_id,
                },
            )
            self._persist_idempotencia_tx(cursor, reg_final)
            ev_final = EventoTrazabilidadCompra(
                timestamp_utc=evento.timestamp_utc,
                etapa=evento.etapa,
                accion=evento.accion,
                actor_usuario_id=evento.actor_usuario_id,
                entidad_tipo=evento.entidad_tipo,
                entidad_id=str(recepcion.recepcion_compra_id),
                folio=recepcion.folio_recepcion,
                pedido_compra_id=orden.pedido_compra_id,
                orden_compra_id=orden.orden_compra_id,
                recepcion_compra_id=recepcion.recepcion_compra_id,
                empresa_id=recepcion.empresa_id,
                unidad_negocio_pk=recepcion.unidad_negocio_pk,
                detalle={
                    **dict(evento.detalle),
                    "recepcion_compra_id": recepcion.recepcion_compra_id,
                    "movimiento_inventario_id": mov_id,
                },
            )
            self._persist_evento_tx(cursor, ev_final)
            oc_act = self._hydrate_orden_cursor(cursor, orden.orden_compra_id)
            assert oc_act is not None
            return oc_act, recepcion, mov, existencias_actualizadas

        return _atomic(_op, profile=self._profile)

    def cancelar_pedido_atomico(
        self,
        *,
        pedido_id: int,
        row_ver_esperado: str,
        motivo: str,
        actor_usuario_id: int,
        evento: EventoTrazabilidadCompra,
    ) -> PedidoCompraRecord:
        def _op(cursor: Any) -> PedidoCompraRecord:
            cursor.execute(
                """
                UPDATE dbo.Compras_Pedidos
                SET EstatusPedidoCompraID = %s,
                    Observaciones = LEFT(CONCAT(ISNULL(Observaciones, ''), ' | CANCELADO: ', %s), 1000),
                    ModifiedAt = SYSUTCDATETIME(),
                    ModifiedBy = %s
                WHERE PedidoCompraID = %s
                  AND RowVer = CONVERT(VARBINARY(8), %s, 1)
                  AND EstatusPedidoCompraID IN (1, 2, 3, 4);
                """,
                (int(EstatusPedidoCompra.CANCELADO), motivo, str(actor_usuario_id), pedido_id, row_ver_esperado),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaRowVerError("PEDIDO_NO_CANCELABLE_O_ROWVER_OBSOLETO")
            cursor.execute(
                """
                UPDATE dbo.Compras_PedidosDetalle
                SET CantidadCancelada = Cantidad - CantidadAtendida
                WHERE PedidoCompraID = %s AND Activo = 1;
                """,
                (pedido_id,),
            )
            self._persist_evento_tx(cursor, evento)
            ped = self._hydrate_pedido_cursor(cursor, pedido_id)
            assert ped is not None
            return ped

        return _atomic(_op, profile=self._profile)

    def cancelar_orden_pendiente_atomico(
        self,
        *,
        orden_id: int,
        row_ver_esperado: str,
        motivo: str,
        actor_usuario_id: int,
        evento: EventoTrazabilidadCompra,
    ) -> OrdenCompraRecord:
        def _op(cursor: Any) -> OrdenCompraRecord:
            cursor.execute(
                """
                UPDATE dbo.Compras_OrdenesDetalle
                SET CantidadCancelada = Cantidad - CantidadRecibida
                WHERE OrdenCompraID = %s AND Activo = 1 AND (Cantidad - CantidadRecibida - CantidadCancelada) > 0;
                """,
                (orden_id,),
            )
            cursor.execute(
                """
                UPDATE dbo.Compras_Ordenes
                SET EstatusOrdenCompraID = CASE WHEN EstatusOrdenCompraID = 5 THEN 8 ELSE 7 END,
                    Observaciones = LEFT(CONCAT(ISNULL(Observaciones, ''), ' | CANCELADO_PENDIENTE: ', %s), 1000),
                    ModifiedAt = SYSUTCDATETIME(),
                    ModifiedBy = %s
                WHERE OrdenCompraID = %s
                  AND RowVer = CONVERT(VARBINARY(8), %s, 1)
                  AND EstatusOrdenCompraID IN (1, 2, 3, 4, 5);
                """,
                (motivo, str(actor_usuario_id), orden_id, row_ver_esperado),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaRowVerError("ORDEN_NO_CANCELABLE_O_ROWVER_OBSOLETO")
            self._persist_evento_tx(cursor, evento)
            oc = self._hydrate_orden_cursor(cursor, orden_id)
            assert oc is not None
            return oc

        return _atomic(_op, profile=self._profile)

    # ------------------------------------------------------------------
    # Consultas de expediente, bandejas persistentes y bitacora SQL
    # ------------------------------------------------------------------

    def obtener_pedido_por_id(self, pedido_id: int) -> Optional[PedidoCompraRecord]:
        return _atomic(lambda cur: self._hydrate_pedido_cursor(cur, pedido_id), profile=self._profile)

    def obtener_orden_por_id(self, orden_id: int) -> Optional[OrdenCompraRecord]:
        return _atomic(lambda cur: self._hydrate_orden_cursor(cur, orden_id), profile=self._profile)

    def listar_pedidos_por_alcance(self, *, empresa_id: int, unidad_negocio_pk: str) -> list[PedidoCompraRecord]:
        rows = fetch_all_dict(
            """
            SELECT TOP 100 PedidoCompraID
            FROM dbo.Compras_Pedidos
            WHERE EmpresaID = %s
              AND LOWER(CONVERT(VARCHAR(64), unidad_negocio_pk)) = LOWER(%s)
              AND Activo = 1
            ORDER BY PedidoCompraID DESC;
            """,
            (int(empresa_id), unidad_negocio_pk),
            profile=self._profile,
        )
        res: list[PedidoCompraRecord] = []
        for r in rows:
            p = self.obtener_pedido_por_id(int(r["PedidoCompraID"]))
            if p is not None:
                res.append(p)
        return res

    def listar_ordenes_por_alcance(self, *, empresa_id: int, unidad_negocio_pk: str) -> list[OrdenCompraRecord]:
        rows = fetch_all_dict(
            """
            SELECT TOP 100 OrdenCompraID
            FROM dbo.Compras_Ordenes
            WHERE EmpresaID = %s
              AND LOWER(CONVERT(VARCHAR(64), unidad_negocio_pk)) = LOWER(%s)
              AND Activo = 1
            ORDER BY OrdenCompraID DESC;
            """,
            (int(empresa_id), unidad_negocio_pk),
            profile=self._profile,
        )
        res: list[OrdenCompraRecord] = []
        for r in rows:
            o = self.obtener_orden_por_id(int(r["OrdenCompraID"]))
            if o is not None:
                res.append(o)
        return res

    def obtener_recepcion_por_id(self, recepcion_id: int) -> Optional[RecepcionCompraRecord]:
        row = fetch_one_dict(
            "SELECT TOP 1 * FROM dbo.Compras_Recepciones WHERE RecepcionCompraID = %s AND Activo = 1;",
            (int(recepcion_id),),
            profile=self._profile,
        )
        if not row:
            return None
        return RecepcionCompraRecord(
            recepcion_compra_id=int(row["RecepcionCompraID"]),
            folio_recepcion=str(row["FolioRecepcion"]),
            orden_compra_id=int(row["OrdenCompraID"]),
            empresa_id=int(row.get("EmpresaID") or 0),
            unidad_negocio_pk=str(row["unidad_negocio_pk"]),
            sucursal_id=int(row["SucursalID"]),
            almacen_id=int(row["AlmacenID"]),
            proveedor_id=int(row["ProveedorID"]),
            recibio_usuario_id=int(row.get("RecibioUsuarioID") or 0),
            estatus_id=EstatusRecepcionCompra(int(row["EstatusRecepcionID"])),
            movimiento_inventario_id=int(row["MovimientoInventarioID"]) if row.get("MovimientoInventarioID") is not None else None,
            subtotal=q2(row["Subtotal"]),
            impuesto_total=q2(row["ImpuestoTotal"]),
            total=q2(row["Total"]),
            tiene_incidencias=bool(row.get("TieneIncidencias")),
            idempotency_key="",
            payload_fingerprint="",
            created_at_utc=row["CreatedAt"],
            documento_proveedor=row.get("DocumentoProveedor"),
            observaciones=row.get("Observaciones"),
        )

    def listar_recepciones_por_orden(self, orden_id: int) -> list[RecepcionCompraRecord]:
        rows = fetch_all_dict(
            "SELECT * FROM dbo.Compras_Recepciones WHERE OrdenCompraID = %s AND Activo = 1 ORDER BY RecepcionCompraID;",
            (int(orden_id),),
            profile=self._profile,
        )
        return [
            RecepcionCompraRecord(
                recepcion_compra_id=int(r["RecepcionCompraID"]),
                folio_recepcion=str(r["FolioRecepcion"]),
                orden_compra_id=int(r["OrdenCompraID"]),
                empresa_id=int(r.get("EmpresaID") or 0),
                unidad_negocio_pk=str(r["unidad_negocio_pk"]),
                sucursal_id=int(r["SucursalID"]),
                almacen_id=int(r["AlmacenID"]),
                proveedor_id=int(r["ProveedorID"]),
                recibio_usuario_id=int(r.get("RecibioUsuarioID") or 0),
                estatus_id=EstatusRecepcionCompra(int(r["EstatusRecepcionID"])),
                movimiento_inventario_id=int(r["MovimientoInventarioID"]) if r.get("MovimientoInventarioID") is not None else None,
                subtotal=q2(r["Subtotal"]),
                impuesto_total=q2(r["ImpuestoTotal"]),
                total=q2(r["Total"]),
                tiene_incidencias=bool(r.get("TieneIncidencias")),
                idempotency_key="",
                payload_fingerprint="",
                created_at_utc=r["CreatedAt"],
                documento_proveedor=r.get("DocumentoProveedor"),
                observaciones=r.get("Observaciones"),
            )
            for r in rows
        ]

    def listar_movimientos_por_recepcion(self, recepcion_id: int) -> list[MovimientoInventarioRecord]:
        rows = fetch_all_dict(
            """
            SELECT * FROM dbo.Inventario_Movimientos
            WHERE ReferenciaTipo = 'COMPRA_RECEPCION' AND ReferenciaID = %s AND Activo = 1
            ORDER BY MovimientoID;
            """,
            (int(recepcion_id),),
            profile=self._profile,
        )
        return [
            MovimientoInventarioRecord(
                movimiento_id=int(r["MovimientoID"]),
                tipo_movimiento_id=int(r["TipoMovimientoID"]),
                empresa_id=int(r.get("EmpresaID") or 0),
                sucursal_id=int(r["SucursalID"]),
                almacen_id=int(r["AlmacenID"]),
                referencia_tipo=str(r["ReferenciaTipo"]),
                referencia_id=int(r["ReferenciaID"]),
                folio_referencia=str(r["FolioReferencia"]),
                usuario_id=int(r.get("UsuarioID") or 0),
                created_at_utc=r["CreatedAt"],
            )
            for r in rows
        ]

    def registrar_evento(self, evento: EventoTrazabilidadCompra) -> None:
        _atomic(lambda cur: self._persist_evento_tx(cur, evento), profile=self._profile)

    def listar_eventos_expediente(self, pedido_id: int) -> list[EventoTrazabilidadCompra]:
        rows = fetch_all_dict(
            """
            SELECT BitacoraID, Accion, UsuarioID, Detalle, Fecha
            FROM dbo.Operativo_BitacoraCompras
            WHERE AutomatizacionID = %s
              AND Accion LIKE 'EVENTO:%'
            ORDER BY Fecha ASC, BitacoraID ASC;
            """,
            (_expediente_slot(pedido_id),),
            profile=self._profile,
        )
        eventos: list[EventoTrazabilidadCompra] = []
        for r in rows:
            data = json.loads(r["Detalle"]) if r.get("Detalle") else {}
            eventos.append(
                EventoTrazabilidadCompra(
                    evento_id=str(data.get("evento_id") or r["BitacoraID"]),
                    timestamp_utc=r["Fecha"] if isinstance(r["Fecha"], datetime) else datetime.fromisoformat(str(r["Fecha"])),
                    etapa=str(data.get("etapa") or ""),
                    accion=str(data.get("accion") or r["Accion"]),
                    actor_usuario_id=int(data.get("actor_usuario_id") or r.get("UsuarioID") or 0),
                    entidad_tipo=str(data.get("entidad_tipo") or ""),
                    entidad_id=str(data.get("entidad_id") or ""),
                    folio=str(data.get("folio") or ""),
                    pedido_compra_id=data.get("pedido_compra_id"),
                    orden_compra_id=data.get("orden_compra_id"),
                    recepcion_compra_id=data.get("recepcion_compra_id"),
                    empresa_id=data.get("empresa_id"),
                    unidad_negocio_pk=data.get("unidad_negocio_pk"),
                    detalle=data.get("detalle") or {},
                    fuente_bitacora="dbo.Operativo_BitacoraCompras",
                )
            )
        return eventos
