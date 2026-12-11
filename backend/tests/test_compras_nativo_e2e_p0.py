"""Suite P0-R2 — Flujo Nativo E2E y Contratos Negativos de COMPRAS.

Verifica el ciclo completo canonico:
  100 kg x $300 MXN = $30,000 MXN (sin impuestos)
  -> Auditoria (ConsumoRecetaService + AutomatizacionComprasService + Cobertura)
  -> Presupuesto jerarquico (PRODUCTO -> SUBFAMILIA -> FAMILIA -> GRUPO -> UNIDAD -> EMPRESA -> GENERAL)
  -> Autorizacion canonica (Usuario_Autorizaciones) + SoD
  -> Orden de Compra (inicia AUTORIZADA; solo ENVIADA con evidencia Portal de Proveedores)
  -> Recepcion parcial 98 kg = $29,400 MXN | Pendiente 2 kg = $600 MXN
  -> Movimiento de inventario atomico + existencia + costo promedio
  -> Cierre / cancelacion saldo pendiente / recuperacion con persistencia de lineas / trazabilidad SQL

Y TODOS los casos negativos obligatorios de R2 (12 puntos):
  1. Catalogos canonicos filtrados sin hardcodes.
  2. Presupuesto jerarquico: nodo padre excedido bloquea compra; moneda/periodo inconsistentes bloquean.
  3. Sobrecompromiso concurrente (2 hilos simultaneos sobre disponible limitado).
  4. Idempotencia persistente tras reinicio del servicio, payload distinto (409), folio != idempotency_key.
  5. Trazabilidad SQL persistente tras reinicio y consulta desde otra sesion autorizada.
  6. RBAC diferenciado: permiso de facturacion (COMPRAS_FACT_*) NO otorga Compras/Recepcion nativo;
     aislamiento cruzado empresa/unidad/almacen y OC ajena al pedido bloqueados.
  7. Auditoria fail-closed ante consumo no resoluble vs cero real acreditado.
  8. Unidades CAJA -> KG (factor 25) preservado al recargar + recepcion con descuento 10% e IVA 16%.
  9. Transaccion atomica en autorizacion interrumpida + cambio de proveedor post-autorizacion bloqueado
     + recuperacion de pedido rechazado persiste cambios de lineas.
  10. Bandejas persistentes por rol y acciones ocultas segun permisos/SoD.
  11. Disclaimer explicito de gobernanza: dobles en memoria no acreditan SQL DEV ni UX real.
"""
from __future__ import annotations

import copy
import hashlib
import os
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Mapping, Optional, Sequence

os.environ.setdefault("EDARSAHUB_SQL_HOST", "unit-test.invalid")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB_UNIT_TEST")
os.environ.setdefault("EDARSAHUB_SQL_USER", "UNIT_TEST_READONLY")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "UNIT_TEST_NOT_A_SECRET")
os.environ.setdefault("JWT_SECRET", "UNIT_TEST_ONLY_PLACEHOLDER_NOT_A_SECRET")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from modules.compras.access import (
    COMPRAS_EJECUTAR,
    COMPRAS_GESTIONAR,
    COMPRAS_NATIVO_VER,
    COMPRAS_OC_EMITIR,
    COMPRAS_OC_ENVIAR,
    COMPRAS_PEDIDO_AUDITAR,
    COMPRAS_PEDIDO_AUTORIZAR,
    COMPRAS_PEDIDO_SOLICITAR,
    COMPRAS_RECEPCION_REGISTRAR,
    is_invoicing_only_permission,
)
from modules.compras.native_e2e_contracts import (
    AcusePortalProveedorVerificado,
    AjusteLineaPedidoInput,
    AlmacenInfo,
    AuditoriaPresupuestoRequest,
    CERTIFICACION_ALCANCE_DISCLAIMER,
    CancelarDocumentoRequest,
    ConsumoDiarioResuelto,
    EmitirOrdenCompraRequest,
    EnviarOrdenPortalProveedorRequest,
    EstatusOrdenCompra,
    EstatusPedidoCompra,
    EstatusRecepcionCompra,
    EventoTrazabilidadCompra,
    ExcepcionPoliticaCompra,
    ExistenciaInventarioRecord,
    LineaPedidoCreate,
    LineaRecepcionInput,
    MonedaCatalogInfo,
    MovimientoInventarioRecord,
    NodoPresupuestoJerarquico,
    OrdenCompraRecord,
    PedidoCompraCreate,
    PedidoCompraRecord,
    PresentacionProductoInfo,
    ProductoCatalogoInfo,
    ProveedorInfo,
    RecepcionCompraRecord,
    RecuperarPedidoRechazadoRequest,
    RegistrarRecepcionParcialRequest,
    RegistroIdempotenciaCompra,
    ResolverAutorizacionPedidoRequest,
    TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO,
    TIPO_MOVIMIENTO_ENTRADA_COMPRA_ID,
    TipoMovimientoCatalogInfo,
    q2,
    q4,
)
from modules.compras.policy_rules import (
    AutorizadorCanonicoVerificado,
    RegistroAutorizacionCanonicaSQL,
)
from modules.compras.native_e2e_repository import (
    ComprasNativoSQLRepository,
    ConflictoConcurrenciaRowVerError,
)
from modules.compras.native_e2e_service import (
    ComprasNativoE2EService,
    ErrorDominioComprasNativo,
    ErrorIdempotenciaComprasNativo,
    ErrorPoliticaComprasNativo,
)
from modules.compras.native_routes import get_compras_nativo_service, router as native_compras_router


UNIDAD_PK = "11111111-1111-1111-1111-111111111111"
UNIDAD_OTRA_PK = "22222222-2222-2222-2222-222222222222"


class _RepoTransaccionalComprasPersistenteDouble:
    """Doble transaccional atomico con locks, RowVer, jerarquia presupuestal e idempotencia persistente.

    Permite simular reinicios de ComprasNativoE2EService (nueva instancia sobre el mismo store),
    hilos concurrentes y fallas transaccionales con rollback completo.
    NO sustituye pruebas sobre SQL Server DEV aislado.
    """

    def __init__(
        self,
        *,
        nodos_presupuesto: Optional[list[NodoPresupuestoJerarquico]] = None,
        fallar_en_recepcion: bool = False,
        fallar_en_autorizacion: bool = False,
    ):
        self._lock = threading.Lock()
        self._rv_seq = 1
        self._ped_seq = 0
        self._ped_det_seq = 0
        self._oc_seq = 0
        self._oc_det_seq = 0
        self._rec_seq = 0
        self._rec_det_seq = 0
        self._mov_seq = 0
        self._mov_det_seq = 0
        self._aut_seq = 500
        self.fallar_en_recepcion = fallar_en_recepcion
        self.fallar_en_autorizacion = fallar_en_autorizacion

        self.monedas: dict[int, MonedaCatalogInfo] = {
            1: MonedaCatalogInfo(moneda_id=1, codigo="MXN", descripcion="Peso Mexicano", activo=True),
            2: MonedaCatalogInfo(moneda_id=2, codigo="USD", descripcion="Dolar Americano", activo=True),
        }
        self.productos: dict[int, ProductoCatalogoInfo] = {
            101: ProductoCatalogoInfo(
                producto_id=101,
                codigo_producto="INS-RES-001",
                nombre_producto="Mercancia Estandar KG",
                permite_compra=True,
                es_inventariable=True,
                unidad_compra="KG",
                unidad_inventario="KG",
                activo=True,
                familia_id=10,
                familia_nombre="CARNICOS",
                subfamilia_id=101,
                subfamilia_nombre="RES",
                grupo_id=1,
                grupo_nombre="ALIMENTOS",
            ),
            102: ProductoCatalogoInfo(
                producto_id=102,
                codigo_producto="INS-CAJA-002",
                nombre_producto="Mercancia en Caja",
                permite_compra=True,
                es_inventariable=True,
                unidad_compra="CAJA",
                unidad_inventario="KG",
                activo=True,
                familia_id=10,
                familia_nombre="CARNICOS",
                subfamilia_id=102,
                subfamilia_nombre="EMPACADOS",
                grupo_id=1,
                grupo_nombre="ALIMENTOS",
            ),
            199: ProductoCatalogoInfo(
                producto_id=199,
                codigo_producto="NO-COMPRA",
                nombre_producto="Producto No Comprable",
                permite_compra=False,
                es_inventariable=True,
                unidad_compra="KG",
                unidad_inventario="KG",
                activo=True,
            ),
        }
        self.presentaciones: dict[int, PresentacionProductoInfo] = {
            201: PresentacionProductoInfo(
                presentacion_producto_id=201,
                producto_id=101,
                codigo_presentacion="KG-STD",
                nombre_presentacion="Kilogramo Estandar",
                unidad_presentacion="KG",
                factor_conversion_inventario=Decimal("1.0000"),
                es_presentacion_compra=True,
                activo=True,
            ),
            202: PresentacionProductoInfo(
                presentacion_producto_id=202,
                producto_id=102,
                codigo_presentacion="CAJA-25KG",
                nombre_presentacion="Caja 25 KG",
                unidad_presentacion="CAJA",
                factor_conversion_inventario=Decimal("25.0000"),
                es_presentacion_compra=True,
                activo=True,
            ),
        }
        self.almacenes: dict[int, AlmacenInfo] = {
            10: AlmacenInfo(
                almacen_id=10,
                empresa_id=1,
                sucursal_id=1,
                unidad_negocio_pk=UNIDAD_PK,
                codigo_almacen="ALM-01",
                nombre_almacen="Almacen Central",
                permite_compras=True,
                activo=True,
            ),
            11: AlmacenInfo(
                almacen_id=11,
                empresa_id=1,
                sucursal_id=1,
                unidad_negocio_pk=UNIDAD_PK,
                codigo_almacen="ALM-NO-COMP",
                nombre_almacen="Almacen Solo Merma",
                permite_compras=False,
                activo=True,
            ),
            20: AlmacenInfo(
                almacen_id=20,
                empresa_id=2,
                sucursal_id=2,
                unidad_negocio_pk=UNIDAD_OTRA_PK,
                codigo_almacen="ALM-EMP2",
                nombre_almacen="Almacen Empresa Dos",
                permite_compras=True,
                activo=True,
            ),
        }
        self.proveedores: dict[int, ProveedorInfo] = {
            301: ProveedorInfo(
                proveedor_id=301,
                codigo_proveedor="PROV-001",
                razon_social="Proveedor Autorizado SA de CV",
                rfc="PAA010101AAA",
                estatus_proveedor_id=1,
                dias_credito=30,
                limite_credito=Decimal("500000.00"),
                activo=True,
                empresa_id=1,
            ),
            302: ProveedorInfo(
                proveedor_id=302,
                codigo_proveedor="PROV-002",
                razon_social="Proveedor Alterno SA de CV",
                rfc="PAB010101BBB",
                estatus_proveedor_id=1,
                dias_credito=15,
                limite_credito=Decimal("500000.00"),
                activo=True,
                empresa_id=1,
            ),
            399: ProveedorInfo(
                proveedor_id=399,
                codigo_proveedor="PROV-BLOQ",
                razon_social="Proveedor Bloqueado SA",
                rfc="PBB010101BBB",
                estatus_proveedor_id=2,
                dias_credito=0,
                limite_credito=Decimal("0.00"),
                activo=False,
                empresa_id=1,
            ),
        }
        now = datetime.now(timezone.utc)
        self.nodos_presupuesto_base: list[NodoPresupuestoJerarquico] = (
            list(nodos_presupuesto)
            if nodos_presupuesto is not None
            else [
                NodoPresupuestoJerarquico(
                    nivel="UNIDAD",
                    clave_nivel="INSUMOS",
                    unidad_negocio_pk=UNIDAD_PK,
                    empresa_id=1,
                    anio=now.year,
                    mes=now.month,
                    moneda_id=1,
                    moneda_codigo="MXN",
                    categoria="INSUMOS",
                    subcategoria=None,
                    monto_presupuestado_mensual=Decimal("100000.00"),
                    monto_ejecutado_mensual=Decimal("10000.00"),
                    monto_presupuestado_quincenal=Decimal("50000.00"),
                    monto_ejecutado_quincenal=Decimal("5000.00"),
                ),
                NodoPresupuestoJerarquico(
                    nivel="EMPRESA",
                    clave_nivel="EMPRESA:1",
                    unidad_negocio_pk=None,
                    empresa_id=1,
                    anio=now.year,
                    mes=now.month,
                    moneda_id=1,
                    moneda_codigo="MXN",
                    categoria="EMPRESA",
                    subcategoria=None,
                    monto_presupuestado_mensual=Decimal("200000.00"),
                    monto_ejecutado_mensual=Decimal("20000.00"),
                    monto_presupuestado_quincenal=Decimal("100000.00"),
                    monto_ejecutado_quincenal=Decimal("10000.00"),
                ),
            ]
        )

        # Tablas persistentes simuladas
        self.pedidos: dict[int, PedidoCompraRecord] = {}
        self.ordenes: dict[int, OrdenCompraRecord] = {}
        self.recepciones: dict[int, RecepcionCompraRecord] = {}
        self.movimientos: dict[int, MovimientoInventarioRecord] = {}
        self.existencias: dict[tuple[int, int, int, Optional[int]], ExistenciaInventarioRecord] = {}
        self.autorizaciones: dict[int, dict[str, Any]] = {}
        self.autorizaciones_frente3: dict[int, RegistroAutorizacionCanonicaSQL] = {}
        self.idempotencia: dict[tuple[str, str], RegistroIdempotenciaCompra] = {}
        self.bitacora_sql: dict[int, list[EventoTrazabilidadCompra]] = {}
        self.tipos_movimiento: dict[str, TipoMovimientoCatalogInfo] = {
            TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO: TipoMovimientoCatalogInfo(
                tipo_movimiento_id=TIPO_MOVIMIENTO_ENTRADA_COMPRA_ID,
                codigo=TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO,
                descripcion="Entrada por compra",
                naturaleza="ENTRADA",
                afecta_costo_promedio=True,
                activo=True,
            ),
        }
        self.portal_acuses: dict[tuple[int, str], AcusePortalProveedorVerificado] = {}
        self.almacenes_denegados_por_usuario: set[tuple[int, int]] = set()
        self.almacenes[12] = AlmacenInfo(
            almacen_id=12,
            empresa_id=1,
            sucursal_id=3,
            unidad_negocio_pk="33333333-3333-3333-3333-333333333333",
            codigo_almacen="ALM-U2-EMP1",
            nombre_almacen="Almacen Unidad 2 Empresa 1",
            permite_compras=True,
            activo=True,
        )

    def registrar_acuse_portal(
        self,
        *,
        orden: OrdenCompraRecord,
        acuse_referencia: str,
        destino_notificacion: str,
        canal_envio: str = "PORTAL_PROVEEDORES",
        usuario_portal_id: int = 901,
        estado_entrega: str = "ENTREGADO",
    ) -> AcusePortalProveedorVerificado:
        now = datetime.now(timezone.utc)
        digest = hashlib.sha256(
            f"{acuse_referencia}|{orden.orden_compra_id}|{orden.folio_orden}|{orden.proveedor_id}|{destino_notificacion}".encode("utf-8")
        ).hexdigest()
        acuse = AcusePortalProveedorVerificado(
            acuse_referencia=acuse_referencia,
            orden_compra_id=orden.orden_compra_id,
            folio_orden=orden.folio_orden,
            proveedor_id=orden.proveedor_id,
            usuario_portal_id=usuario_portal_id,
            destino_notificacion=destino_notificacion,
            canal_envio=canal_envio.upper(),
            estado_entrega=estado_entrega.upper(),
            acuse_sha256=digest,
            verificado_en_utc=now,
        )
        self.portal_acuses[(orden.orden_compra_id, acuse_referencia)] = acuse
        return acuse

    def resolver_tipo_movimiento_por_codigo(self, codigo: str) -> Optional[TipoMovimientoCatalogInfo]:
        tm = self.tipos_movimiento.get(str(codigo or "").strip().upper())
        return tm if (tm and tm.activo) else None

    def usuario_tiene_acceso_almacen(
        self, *, usuario_id: int, empresa_id: int, unidad_negocio_pk: str, almacen_id: int
    ) -> bool:
        if (usuario_id, almacen_id) in self.almacenes_denegados_por_usuario:
            return False
        alm = self.almacenes.get(almacen_id)
        if alm is None or not alm.activo:
            return False
        return alm.empresa_id == empresa_id and alm.unidad_negocio_pk.casefold() == unidad_negocio_pk.casefold()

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
        ac = self.portal_acuses.get((orden_compra_id, acuse_referencia.strip()))
        if ac is None:
            return None
        if (
            ac.proveedor_id != proveedor_id
            or ac.folio_orden != folio_orden
            or ac.destino_notificacion.casefold() != destino_notificacion.strip().casefold()
            or ac.canal_envio.upper() != canal_envio.strip().upper()
        ):
            return None
        return ac

    def obtener_autorizacion_canonica_sql(self, autorizacion_id: int) -> Optional[RegistroAutorizacionCanonicaSQL]:
        return self.autorizaciones_frente3.get(int(autorizacion_id))

    def _next_rv(self) -> str:
        self._rv_seq += 1
        return f"0x{self._rv_seq:016X}"

    def obtener_producto(self, producto_id: int) -> Optional[ProductoCatalogoInfo]:
        return self.productos.get(producto_id)

    def obtener_presentacion(self, presentacion_id: int) -> Optional[PresentacionProductoInfo]:
        return self.presentaciones.get(presentacion_id)

    def obtener_almacen(self, almacen_id: int) -> Optional[AlmacenInfo]:
        return self.almacenes.get(almacen_id)

    def obtener_proveedor(self, proveedor_id: int) -> Optional[ProveedorInfo]:
        return self.proveedores.get(proveedor_id)

    def obtener_moneda(self, moneda_id: int) -> Optional[MonedaCatalogInfo]:
        return self.monedas.get(moneda_id)

    def listar_catalogos_operativos(self, *, empresa_id: int, unidad_negocio_pk: str) -> dict[str, Any]:
        alms = [
            {
                "AlmacenID": a.almacen_id,
                "EmpresaID": a.empresa_id,
                "SucursalID": a.sucursal_id,
                "CodigoAlmacen": a.codigo_almacen,
                "NombreAlmacen": a.nombre_almacen,
                "unidad_negocio_pk": a.unidad_negocio_pk,
            }
            for a in self.almacenes.values()
            if a.empresa_id == empresa_id
            and a.unidad_negocio_pk.casefold() == unidad_negocio_pk.casefold()
            and a.permite_compras
            and a.activo
        ]
        provs = [
            {
                "ProveedorID": p.proveedor_id,
                "CodigoProveedor": p.codigo_proveedor,
                "RazonSocial": p.razon_social,
                "RFC": p.rfc,
            }
            for p in self.proveedores.values()
            if p.activo and p.estatus_proveedor_id == 1 and (p.empresa_id is None or p.empresa_id == empresa_id)
        ]
        prods = [
            {
                "ProductoID": pr.producto_id,
                "CodigoProducto": pr.codigo_producto,
                "NombreProducto": pr.nombre_producto,
                "UnidadCompra": pr.unidad_compra,
                "UnidadInventario": pr.unidad_inventario,
            }
            for pr in self.productos.values()
            if pr.activo and pr.permite_compra
        ]
        press = [
            {
                "PresentacionProductoID": pp.presentacion_producto_id,
                "ProductoID": pp.producto_id,
                "NombrePresentacion": pp.nombre_presentacion,
                "UnidadPresentacion": pp.unidad_presentacion,
                "FactorConversionInventario": str(pp.factor_conversion_inventario),
            }
            for pp in self.presentaciones.values()
            if pp.activo and pp.es_presentacion_compra
        ]
        mons = [
            {"MonedaID": m.moneda_id, "Codigo": m.codigo, "Descripcion": m.descripcion}
            for m in self.monedas.values()
            if m.activo
        ]
        cats = [
            {"Categoria": n.categoria, "SubCategoria": n.subcategoria, "Anio": n.anio, "Mes": n.mes}
            for n in self.nodos_presupuesto_base
            if n.unidad_negocio_pk is None or n.unidad_negocio_pk.casefold() == unidad_negocio_pk.casefold()
        ]
        return {
            "empresa_id": empresa_id,
            "unidad_negocio_pk": unidad_negocio_pk,
            "almacenes": alms,
            "proveedores": provs,
            "productos": prods,
            "presentaciones": press,
            "monedas": mons,
            "categorias_presupuesto": cats,
            "estatus_pedidos": [{"EstatusID": e.value, "Descripcion": e.name} for e in EstatusPedidoCompra],
            "estatus_ordenes": [{"EstatusID": e.value, "Descripcion": e.name} for e in EstatusOrdenCompra],
            "estatus_recepciones": [{"EstatusID": e.value, "Descripcion": e.name} for e in EstatusRecepcionCompra],
            "tipos_movimiento": [{"TipoMovimientoID": 1, "Codigo": "ENTRADA_COMPRA", "Descripcion": "Entrada por compra"}],
        }

    def obtener_existencia(self, *, sucursal_id: int, almacen_id: int, producto_id: int, presentacion_producto_id: Optional[int]) -> Optional[ExistenciaInventarioRecord]:
        ex = self.existencias.get((sucursal_id, almacen_id, producto_id, presentacion_producto_id))
        return copy.deepcopy(ex) if ex else None

    def obtener_en_transito(self, *, almacen_id: int, producto_id: int) -> Decimal:
        total = Decimal("0")
        for oc in self.ordenes.values():
            if oc.almacen_id == almacen_id and oc.estatus_id in (
                EstatusOrdenCompra.AUTORIZADA,
                EstatusOrdenCompra.ENVIADA,
                EstatusOrdenCompra.SURTIDO_PARCIAL,
            ):
                for ln in oc.lineas:
                    if ln.producto_id == producto_id:
                        total += q4(ln.cantidad_pendiente * ln.factor_conversion_inventario)
        return q4(total)

    def _compute_nodos_unlocked(
        self,
        *,
        empresa_id: int,
        unidad_negocio_pk: str,
        excluir_pedido_id: Optional[int],
    ) -> list[NodoPresupuestoJerarquico]:
        def _res(scope: str) -> Decimal:
            tot = Decimal("0.00")
            for p in self.pedidos.values():
                if p.estatus_id not in (EstatusPedidoCompra.POR_AUTORIZAR, EstatusPedidoCompra.AUTORIZADO):
                    continue
                if p.pedido_compra_id == excluir_pedido_id:
                    continue
                if scope == "UNIDAD" and not (p.empresa_id == empresa_id and p.unidad_negocio_pk.casefold() == unidad_negocio_pk.casefold()):
                    continue
                if scope == "EMPRESA" and p.empresa_id != empresa_id:
                    continue
                tot += p.total
            return q2(tot)

        def _comp(scope: str) -> Decimal:
            tot = Decimal("0.00")
            for o in self.ordenes.values():
                if o.estatus_id not in (EstatusOrdenCompra.AUTORIZADA, EstatusOrdenCompra.ENVIADA, EstatusOrdenCompra.SURTIDO_PARCIAL):
                    continue
                if scope == "UNIDAD" and not (o.empresa_id == empresa_id and o.unidad_negocio_pk.casefold() == unidad_negocio_pk.casefold()):
                    continue
                if scope == "EMPRESA" and o.empresa_id != empresa_id:
                    continue
                tot += o.compromiso_pendiente_total
            return q2(tot)

        res_u, comp_u = _res("UNIDAD"), _comp("UNIDAD")
        res_e, comp_e = _res("EMPRESA"), _comp("EMPRESA")
        res_g, comp_g = _res("GENERAL"), _comp("GENERAL")

        out: list[NodoPresupuestoJerarquico] = []
        for base in self.nodos_presupuesto_base:
            if base.nivel != "GENERAL":
                if base.empresa_id is not None and base.empresa_id != empresa_id:
                    continue
                if base.unidad_negocio_pk is not None and base.unidad_negocio_pk.casefold() != unidad_negocio_pk.casefold():
                    continue
            if base.nivel == "EMPRESA":
                r_amt, c_amt = res_e, comp_e
            elif base.nivel == "GENERAL":
                r_amt, c_amt = res_g, comp_g
            else:
                r_amt, c_amt = res_u, comp_u
            out.append(
                NodoPresupuestoJerarquico(
                    nivel=base.nivel,
                    clave_nivel=base.clave_nivel,
                    unidad_negocio_pk=base.unidad_negocio_pk,
                    empresa_id=base.empresa_id,
                    anio=base.anio,
                    mes=base.mes,
                    moneda_id=base.moneda_id,
                    moneda_codigo=base.moneda_codigo,
                    categoria=base.categoria,
                    subcategoria=base.subcategoria,
                    monto_presupuestado_mensual=base.monto_presupuestado_mensual,
                    monto_ejecutado_mensual=base.monto_ejecutado_mensual,
                    monto_reservado_pedidos=q2(base.monto_reservado_pedidos + r_amt),
                    monto_comprometido_ordenes=q2(base.monto_comprometido_ordenes + c_amt),
                    monto_presupuestado_quincenal=base.monto_presupuestado_quincenal,
                    monto_ejecutado_quincenal=base.monto_ejecutado_quincenal,
                    es_obligatorio=base.es_obligatorio,
                    permite_flexibilidad=base.permite_flexibilidad,
                    fuente=base.fuente,
                )
            )
        return out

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
        with self._lock:
            return self._compute_nodos_unlocked(
                empresa_id=empresa_id,
                unidad_negocio_pk=unidad_negocio_pk,
                excluir_pedido_id=excluir_pedido_id,
            )

    def obtener_idempotencia(self, *, operacion: str, idempotency_key: str) -> Optional[RegistroIdempotenciaCompra]:
        with self._lock:
            reg = self.idempotencia.get((operacion.upper(), idempotency_key))
            return copy.deepcopy(reg) if reg else None

    def obtener_pedido_por_id(self, pedido_id: int) -> Optional[PedidoCompraRecord]:
        with self._lock:
            p = self.pedidos.get(pedido_id)
            return copy.deepcopy(p) if p else None

    def obtener_orden_por_id(self, orden_id: int) -> Optional[OrdenCompraRecord]:
        with self._lock:
            o = self.ordenes.get(orden_id)
            return copy.deepcopy(o) if o else None

    def listar_pedidos_por_alcance(self, *, empresa_id: int, unidad_negocio_pk: str) -> list[PedidoCompraRecord]:
        with self._lock:
            return [
                copy.deepcopy(p)
                for p in self.pedidos.values()
                if p.empresa_id == empresa_id and p.unidad_negocio_pk.casefold() == unidad_negocio_pk.casefold()
            ]

    def listar_ordenes_por_alcance(self, *, empresa_id: int, unidad_negocio_pk: str) -> list[OrdenCompraRecord]:
        with self._lock:
            return [
                copy.deepcopy(o)
                for o in self.ordenes.values()
                if o.empresa_id == empresa_id and o.unidad_negocio_pk.casefold() == unidad_negocio_pk.casefold()
            ]

    def crear_pedido_atomico(
        self, pedido: PedidoCompraRecord, *, idempotencia: RegistroIdempotenciaCompra, evento: EventoTrazabilidadCompra
    ) -> PedidoCompraRecord:
        with self._lock:
            key = (idempotencia.operacion.upper(), idempotencia.idempotency_key)
            if key in self.idempotencia:
                raise ConflictoConcurrenciaRowVerError("IDEMPOTENCY_CONCURRENT_DUPLICATE")
            self._ped_seq += 1
            p = copy.deepcopy(pedido)
            p.pedido_compra_id = self._ped_seq
            p.row_ver = self._next_rv()
            for ln in p.lineas:
                self._ped_det_seq += 1
                ln.detalle_pedido_compra_id = self._ped_det_seq
                ln.pedido_compra_id = p.pedido_compra_id
                ln.row_ver = self._next_rv()
            self.pedidos[p.pedido_compra_id] = p
            self.idempotencia[key] = RegistroIdempotenciaCompra(
                operacion=idempotencia.operacion,
                idempotency_key=idempotencia.idempotency_key,
                empresa_id=idempotencia.empresa_id,
                unidad_negocio_pk=idempotencia.unidad_negocio_pk,
                actor_usuario_id=idempotencia.actor_usuario_id,
                payload_fingerprint=idempotencia.payload_fingerprint,
                entidad_tipo="Compras_Pedidos",
                entidad_id=p.pedido_compra_id,
                folio=p.folio_pedido,
                created_at_utc=p.created_at_utc,
            )
            ev = EventoTrazabilidadCompra(
                evento_id=f"EV-{len(self.bitacora_sql.get(p.pedido_compra_id, [])) + 1}",
                timestamp_utc=evento.timestamp_utc,
                etapa=evento.etapa,
                accion=evento.accion,
                actor_usuario_id=evento.actor_usuario_id,
                entidad_tipo=evento.entidad_tipo,
                entidad_id=str(p.pedido_compra_id),
                folio=p.folio_pedido,
                pedido_compra_id=p.pedido_compra_id,
                empresa_id=p.empresa_id,
                unidad_negocio_pk=p.unidad_negocio_pk,
                detalle={**dict(evento.detalle), "pedido_compra_id": p.pedido_compra_id},
            )
            self.bitacora_sql.setdefault(p.pedido_compra_id, []).append(ev)
            return copy.deepcopy(p)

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
        with self._lock:
            actual = self.pedidos.get(pedido.pedido_compra_id)
            if actual is None or actual.row_ver != row_ver_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            if actual.estatus_id != EstatusPedidoCompra.BORRADOR:
                raise ConflictoConcurrenciaRowVerError("PEDIDO_NO_EN_BORRADOR")
            if validar_presupuesto_en_lock is not None:
                nodos = self._compute_nodos_unlocked(
                    empresa_id=actual.empresa_id,
                    unidad_negocio_pk=actual.unidad_negocio_pk,
                    excluir_pedido_id=actual.pedido_compra_id,
                )
                validar_presupuesto_en_lock(nodos)

            snap_ped = copy.deepcopy(actual)
            snap_aut = copy.deepcopy(self.autorizaciones)
            try:
                if enviar_a_autorizacion:
                    self._aut_seq += 1
                    self.autorizaciones[self._aut_seq] = {
                        "autorizacion_id": self._aut_seq,
                        "entidad_id": f"PEDIDO:{actual.pedido_compra_id}",
                        "estatus": "PENDIENTE",
                        "actor": actor_usuario_id,
                        "monto": actual.total,
                        "moneda_id": actual.moneda_id,
                        "unidad_negocio_pk": actual.unidad_negocio_pk,
                    }
                    actual.autorizacion_id = self._aut_seq
                    actual.estatus_id = EstatusPedidoCompra.POR_AUTORIZAR
                actual.auditor_usuario_id = actor_usuario_id
                actual.auditoria_cobertura_ok = pedido.auditoria_cobertura_ok
                actual.auditoria_presupuesto_ok = pedido.auditoria_presupuesto_ok
                actual.auditoria_detalle = copy.deepcopy(pedido.auditoria_detalle)
                actual.periodo_anio = pedido.periodo_anio
                actual.periodo_mes = pedido.periodo_mes
                actual.row_ver = self._next_rv()
                self.bitacora_sql.setdefault(actual.pedido_compra_id, []).append(evento)
                return copy.deepcopy(actual)
            except Exception:
                self.pedidos[actual.pedido_compra_id] = snap_ped
                self.autorizaciones = snap_aut
                raise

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
        with self._lock:
            actual = self.pedidos.get(pedido.pedido_compra_id)
            if actual is None or actual.row_ver != row_ver_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            if aprobar and validar_presupuesto_en_lock is not None:
                nodos = self._compute_nodos_unlocked(
                    empresa_id=actual.empresa_id,
                    unidad_negocio_pk=actual.unidad_negocio_pk,
                    excluir_pedido_id=actual.pedido_compra_id,
                )
                validar_presupuesto_en_lock(nodos)

            snap_ped = copy.deepcopy(actual)
            snap_aut = copy.deepcopy(self.autorizaciones)
            snap_bit = copy.deepcopy(self.bitacora_sql)
            try:
                aut = self.autorizaciones[int(actual.autorizacion_id or 0)]
                aut["estatus"] = "AUTORIZADA" if aprobar else "RECHAZADA"
                aut["comentario"] = comentario
                aut["autorizador"] = actor_usuario_id
                if self.fallar_en_autorizacion:
                    raise RuntimeError("FALLA_INTERRUPCION_AUTORIZACION_SIMULADA")
                actual.estatus_id = EstatusPedidoCompra.AUTORIZADO if aprobar else EstatusPedidoCompra.RECHAZADO
                actual.autorizador_usuario_id = actor_usuario_id
                actual.row_ver = self._next_rv()
                self.bitacora_sql.setdefault(actual.pedido_compra_id, []).append(evento)
                return copy.deepcopy(actual)
            except Exception:
                self.pedidos[actual.pedido_compra_id] = snap_ped
                self.autorizaciones = snap_aut
                self.bitacora_sql = snap_bit
                raise

    def recuperar_pedido_rechazado_atomico(
        self,
        *,
        pedido: PedidoCompraRecord,
        row_ver_esperado: str,
        evento: EventoTrazabilidadCompra,
    ) -> PedidoCompraRecord:
        with self._lock:
            actual = self.pedidos.get(pedido.pedido_compra_id)
            if actual is None or actual.row_ver != row_ver_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            nuevo = copy.deepcopy(pedido)
            nuevo.row_ver = self._next_rv()
            for ln in nuevo.lineas:
                ln.row_ver = self._next_rv()
            self.pedidos[nuevo.pedido_compra_id] = nuevo
            self.bitacora_sql.setdefault(nuevo.pedido_compra_id, []).append(evento)
            return copy.deepcopy(nuevo)

    def verificar_autorizacion_vigente_sql(
        self,
        *,
        autorizacion_id: int,
        entidad_id: str,
        monto: Optional[Decimal] = None,
        moneda_id: Optional[int] = None,
        unidad_negocio_pk: Optional[str] = None,
    ) -> bool:
        with self._lock:
            aut = self.autorizaciones.get(autorizacion_id)
            if not (aut and aut["entidad_id"] == entidad_id and aut["estatus"] == "AUTORIZADA"):
                return False
            if monto is not None and aut.get("monto") is not None and q2(aut["monto"]) != q2(monto):
                return False
            if moneda_id is not None and aut.get("moneda_id") is not None and int(aut["moneda_id"]) != int(moneda_id):
                return False
            if unidad_negocio_pk is not None and aut.get("unidad_negocio_pk") and aut["unidad_negocio_pk"].casefold() != unidad_negocio_pk.casefold():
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
        with self._lock:
            actual_ped = self.pedidos.get(pedido.pedido_compra_id)
            if actual_ped is None or actual_ped.row_ver != row_ver_pedido_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            if actual_ped.estatus_id != EstatusPedidoCompra.AUTORIZADO:
                raise ConflictoConcurrenciaRowVerError("PEDIDO_NO_AUTORIZADO_PARA_OC")
            key = (idempotencia.operacion.upper(), idempotencia.idempotency_key)
            if key in self.idempotencia:
                raise ConflictoConcurrenciaRowVerError("IDEMPOTENCY_CONCURRENT_DUPLICATE")

            self._oc_seq += 1
            oc = copy.deepcopy(orden)
            oc.orden_compra_id = self._oc_seq
            oc.row_ver = self._next_rv()
            ped_lmap = {ln.detalle_pedido_compra_id: ln for ln in actual_ped.lineas}
            for ln in oc.lineas:
                self._oc_det_seq += 1
                ln.detalle_orden_compra_id = self._oc_det_seq
                ln.orden_compra_id = oc.orden_compra_id
                ln.row_ver = self._next_rv()
                if ln.pedido_detalle_compra_id:
                    pln = ped_lmap[ln.pedido_detalle_compra_id]
                    pln.cantidad_atendida = q4(pln.cantidad_atendida + ln.cantidad)
            actual_ped.estatus_id = EstatusPedidoCompra.ATENDIDO_TOTAL
            actual_ped.comprador_usuario_id = oc.comprador_usuario_id
            actual_ped.row_ver = self._next_rv()
            self.ordenes[oc.orden_compra_id] = oc
            self.idempotencia[key] = RegistroIdempotenciaCompra(
                operacion=idempotencia.operacion,
                idempotency_key=idempotencia.idempotency_key,
                empresa_id=idempotencia.empresa_id,
                unidad_negocio_pk=idempotencia.unidad_negocio_pk,
                actor_usuario_id=idempotencia.actor_usuario_id,
                payload_fingerprint=idempotencia.payload_fingerprint,
                entidad_tipo="Compras_Ordenes",
                entidad_id=oc.orden_compra_id,
                folio=oc.folio_orden,
                created_at_utc=oc.created_at_utc,
            )
            self.bitacora_sql.setdefault(actual_ped.pedido_compra_id, []).append(evento)
            return copy.deepcopy(actual_ped), copy.deepcopy(oc)

    def marcar_orden_enviada_portal_atomico(
        self,
        *,
        orden_id: int,
        row_ver_esperado: str,
        evidencia_envio: Mapping[str, Any],
        actor_usuario_id: int,
        evento: EventoTrazabilidadCompra,
    ) -> OrdenCompraRecord:
        with self._lock:
            oc = self.ordenes.get(orden_id)
            if oc is None or oc.row_ver != row_ver_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            if oc.estatus_id != EstatusOrdenCompra.AUTORIZADA:
                raise ConflictoConcurrenciaRowVerError("ORDEN_NO_EN_ESTADO_AUTORIZADA_PARA_ENVIO")
            oc.estatus_id = EstatusOrdenCompra.ENVIADA
            oc.evidencia_envio_portal = dict(evidencia_envio)
            oc.fecha_envio_portal_utc = evento.timestamp_utc
            oc.row_ver = self._next_rv()
            self.bitacora_sql.setdefault(oc.pedido_compra_id, []).append(evento)
            return copy.deepcopy(oc)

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
        with self._lock:
            actual_oc = self.ordenes.get(orden.orden_compra_id)
            if actual_oc is None or actual_oc.row_ver != row_ver_orden_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")

            snap_oc = copy.deepcopy(actual_oc)
            snap_recs = copy.deepcopy(self.recepciones)
            snap_movs = copy.deepcopy(self.movimientos)
            snap_exs = copy.deepcopy(self.existencias)
            snap_idemp = copy.deepcopy(self.idempotencia)
            snap_bit = copy.deepcopy(self.bitacora_sql)
            try:
                self._rec_seq += 1
                rec = copy.deepcopy(recepcion)
                rec.recepcion_compra_id = self._rec_seq

                tm = self.resolver_tipo_movimiento_por_codigo(TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO)
                if tm is None:
                    raise RuntimeError(f"TIPO_MOVIMIENTO_NO_CONFIGURADO:{TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO}")
                self._mov_seq += 1
                mov = MovimientoInventarioRecord(
                    movimiento_id=self._mov_seq,
                    tipo_movimiento_id=tm.tipo_movimiento_id,
                    empresa_id=rec.empresa_id,
                    sucursal_id=rec.sucursal_id,
                    almacen_id=rec.almacen_id,
                    referencia_tipo="COMPRA_RECEPCION",
                    referencia_id=rec.recepcion_compra_id,
                    folio_referencia=rec.folio_recepcion,
                    usuario_id=actor_usuario_id,
                    created_at_utc=rec.created_at_utc,
                )
                rec.movimiento_inventario_id = mov.movimiento_id
                existencias_out: list[ExistenciaInventarioRecord] = []
                oc_lmap = {ln.detalle_orden_compra_id: ln for ln in actual_oc.lineas}

                for rln in rec.lineas:
                    oln = oc_lmap[rln.orden_detalle_id]
                    if rln.cantidad_aceptada > oln.cantidad_pendiente:
                        raise ConflictoConcurrenciaRowVerError("CANTIDAD_EXCEDE_PENDIENTE")
                    self._rec_det_seq += 1
                    rln.recepcion_detalle_id = self._rec_det_seq
                    rln.recepcion_compra_id = rec.recepcion_compra_id

                    cant_base = rln.cantidad_base_inventario
                    costo_base = rln.costo_unitario_base_moneda_local
                    self._mov_det_seq += 1
                    rln.movimiento_detalle_id = self._mov_det_seq
                    mov.detalles.append(
                        {
                            "movimiento_detalle_id": self._mov_det_seq,
                            "producto_id": rln.producto_id,
                            "presentacion_producto_id": rln.presentacion_producto_id,
                            "cantidad": cant_base,
                            "costo_unitario": costo_base,
                            "importe": q2(cant_base * costo_base),
                        }
                    )
                    if self.fallar_en_recepcion:
                        raise RuntimeError("FALLA_TRANSACCIONAL_INVENTARIO_SIMULADA")

                    ex_key = (rec.sucursal_id, rec.almacen_id, rln.producto_id, rln.presentacion_producto_id)
                    ex_prev = self.existencias.get(ex_key)
                    if ex_prev:
                        nueva_ex = q4(ex_prev.existencia_actual + cant_base)
                        if not tm.afecta_costo_promedio:
                            nuevo_cp = ex_prev.costo_promedio
                        elif ex_prev.existencia_actual <= Decimal("0") or nueva_ex <= Decimal("0"):
                            nuevo_cp = costo_base
                        else:
                            nuevo_cp = q4(((ex_prev.existencia_actual * ex_prev.costo_promedio) + (cant_base * costo_base)) / nueva_ex)
                    else:
                        nueva_ex = cant_base
                        nuevo_cp = costo_base
                    ex_new = ExistenciaInventarioRecord(
                        empresa_id=rec.empresa_id,
                        sucursal_id=rec.sucursal_id,
                        almacen_id=rec.almacen_id,
                        producto_id=rln.producto_id,
                        presentacion_producto_id=rln.presentacion_producto_id,
                        existencia_actual=nueva_ex,
                        costo_promedio=nuevo_cp,
                        ultimo_movimiento_detalle_id=self._mov_det_seq,
                    )
                    self.existencias[ex_key] = ex_new
                    existencias_out.append(copy.deepcopy(ex_new))
                    oln.cantidad_recibida = q4(oln.cantidad_recibida + rln.cantidad_aceptada)

                todas = all(ln.cantidad_pendiente == Decimal("0") for ln in actual_oc.lineas)
                actual_oc.estatus_id = EstatusOrdenCompra.SURTIDA_TOTAL if todas else EstatusOrdenCompra.SURTIDO_PARCIAL
                actual_oc.row_ver = self._next_rv()
                self.recepciones[rec.recepcion_compra_id] = rec
                self.movimientos[mov.movimiento_id] = mov
                self.idempotencia[(idempotencia.operacion.upper(), idempotencia.idempotency_key)] = RegistroIdempotenciaCompra(
                    operacion=idempotencia.operacion,
                    idempotency_key=idempotencia.idempotency_key,
                    empresa_id=idempotencia.empresa_id,
                    unidad_negocio_pk=idempotencia.unidad_negocio_pk,
                    actor_usuario_id=idempotencia.actor_usuario_id,
                    payload_fingerprint=idempotencia.payload_fingerprint,
                    entidad_tipo="Compras_Recepciones",
                    entidad_id=rec.recepcion_compra_id,
                    folio=rec.folio_recepcion,
                    created_at_utc=rec.created_at_utc,
                )
                self.bitacora_sql.setdefault(actual_oc.pedido_compra_id, []).append(evento)
                return copy.deepcopy(actual_oc), copy.deepcopy(rec), copy.deepcopy(mov), existencias_out
            except Exception:
                self.ordenes[actual_oc.orden_compra_id] = snap_oc
                self.recepciones = snap_recs
                self.movimientos = snap_movs
                self.existencias = snap_exs
                self.idempotencia = snap_idemp
                self.bitacora_sql = snap_bit
                raise

    def cancelar_pedido_atomico(
        self, *, pedido_id: int, row_ver_esperado: str, motivo: str, actor_usuario_id: int, evento: EventoTrazabilidadCompra
    ) -> PedidoCompraRecord:
        with self._lock:
            p = self.pedidos.get(pedido_id)
            if p is None or p.row_ver != row_ver_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            p.estatus_id = EstatusPedidoCompra.CANCELADO
            for ln in p.lineas:
                ln.cantidad_cancelada = q4(ln.cantidad - ln.cantidad_atendida)
            p.row_ver = self._next_rv()
            self.bitacora_sql.setdefault(p.pedido_compra_id, []).append(evento)
            return copy.deepcopy(p)

    def cancelar_orden_pendiente_atomico(
        self, *, orden_id: int, row_ver_esperado: str, motivo: str, actor_usuario_id: int, evento: EventoTrazabilidadCompra
    ) -> OrdenCompraRecord:
        with self._lock:
            oc = self.ordenes.get(orden_id)
            if oc is None or oc.row_ver != row_ver_esperado:
                raise ConflictoConcurrenciaRowVerError("ROWVER_CONCURRENCIA_CONFLICTO")
            for ln in oc.lineas:
                ln.cantidad_cancelada = q4(ln.cantidad - ln.cantidad_recibida)
            oc.estatus_id = (
                EstatusOrdenCompra.CERRADA if oc.estatus_id == EstatusOrdenCompra.SURTIDO_PARCIAL else EstatusOrdenCompra.CANCELADA
            )
            oc.row_ver = self._next_rv()
            self.bitacora_sql.setdefault(oc.pedido_compra_id, []).append(evento)
            return copy.deepcopy(oc)

    def obtener_recepcion_por_id(self, recepcion_id: int) -> Optional[RecepcionCompraRecord]:
        with self._lock:
            r = self.recepciones.get(recepcion_id)
            return copy.deepcopy(r) if r else None

    def listar_recepciones_por_orden(self, orden_id: int) -> list[RecepcionCompraRecord]:
        with self._lock:
            return [copy.deepcopy(r) for r in self.recepciones.values() if r.orden_compra_id == orden_id]

    def listar_movimientos_por_recepcion(self, recepcion_id: int) -> list[MovimientoInventarioRecord]:
        with self._lock:
            return [copy.deepcopy(m) for m in self.movimientos.values() if m.referencia_id == recepcion_id]

    def registrar_evento(self, evento: EventoTrazabilidadCompra) -> None:
        with self._lock:
            ped_id = evento.pedido_compra_id or int(evento.detalle.get("pedido_compra_id") or 0)
            self.bitacora_sql.setdefault(ped_id, []).append(evento)

    def listar_eventos_expediente(self, pedido_id: int) -> list[EventoTrazabilidadCompra]:
        with self._lock:
            return list(self.bitacora_sql.get(pedido_id, []))


# Actores segregados con permisos nativos diferenciados (sin permisos de facturacion COMPRAS_FACT_*)
USER_SOLICITANTE = {"_sql_usuario_id": 10, "email": "solicitante@edarsa.local"}
USER_AUDITOR = {"_sql_usuario_id": 15, "email": "auditor@edarsa.local"}
USER_AUTORIZADOR = {"_sql_usuario_id": 20, "email": "autorizador@edarsa.local"}
USER_COMPRADOR = {"_sql_usuario_id": 30, "email": "comprador@edarsa.local"}
USER_ALMACENISTA = {"_sql_usuario_id": 40, "email": "almacenista@edarsa.local"}
USER_FACTURACION_ONLY = {"_sql_usuario_id": 50, "email": "facturacion@edarsa.local"}
USER_OTRA_EMPRESA = {"_sql_usuario_id": 60, "email": "otra_empresa@edarsa.local"}

ROLE_PERMS: dict[int, set[str]] = {
    10: {COMPRAS_NATIVO_VER, COMPRAS_PEDIDO_SOLICITAR},
    15: {COMPRAS_NATIVO_VER, COMPRAS_PEDIDO_AUDITAR},
    20: {COMPRAS_NATIVO_VER, COMPRAS_PEDIDO_AUTORIZAR},
    30: {COMPRAS_NATIVO_VER, COMPRAS_OC_EMITIR, COMPRAS_OC_ENVIAR},
    40: {COMPRAS_NATIVO_VER, COMPRAS_RECEPCION_REGISTRAR},
    50: {COMPRAS_GESTIONAR, COMPRAS_EJECUTAR},  # Solo facturacion -> DEBE ser rechazado
    60: {COMPRAS_NATIVO_VER, COMPRAS_PEDIDO_SOLICITAR, COMPRAS_OC_EMITIR},
}


def _perm_resolver(uid: int, code: str) -> Optional[dict[str, Any]]:
    if code in ROLE_PERMS.get(uid, set()):
        return {"permitido": True, "restriccion_sucursal": True}
    return None


def _scope_checker(uid: int, empresa_id: int, unidad_pk: str) -> bool:
    if uid == 60:
        return empresa_id == 2 and unidad_pk.casefold() == UNIDAD_OTRA_PK.casefold()
    return empresa_id == 1 and unidad_pk.casefold() == UNIDAD_PK.casefold()


def _consumo_estandar(_unidad: str, prod_id: int) -> ConsumoDiarioResuelto:
    return ConsumoDiarioResuelto(
        producto_id=prod_id,
        dato_disponible=True,
        consumo_diario_base=Decimal("25.0000"),
        fuente="CONSUMO_RECETA_SERVICE",
        detalle="Consumo promedio 15 dias acreditado",
    )


def _build_service(
    repo: Optional[_RepoTransaccionalComprasPersistenteDouble] = None,
    *,
    consumo_resolver: Optional[Callable[[str, int], Optional[ConsumoDiarioResuelto]]] = _consumo_estandar,
) -> tuple[ComprasNativoE2EService, _RepoTransaccionalComprasPersistenteDouble]:
    r = repo or _RepoTransaccionalComprasPersistenteDouble()
    svc = ComprasNativoE2EService(
        repositorio=r,
        permission_resolver=_perm_resolver,
        scope_checker=_scope_checker,
        consumo_diario_resolver=consumo_resolver,
    )
    return svc, r


def _pedido_canonico_100kg(idemp: str = "PED-E2E-100KG-001", **overrides: Any) -> PedidoCompraCreate:
    base: dict[str, Any] = {
        "empresa_id": 1,
        "unidad_negocio_pk": UNIDAD_PK,
        "sucursal_id": 1,
        "almacen_id": 10,
        "proveedor_sugerido_id": 301,
        "motivo_compra": "Compra estandar mercancia 100 kg a 300 MXN",
        "prioridad": "MEDIA",
        "categoria_presupuesto": "INSUMOS",
        "moneda_id": 1,
        "idempotency_key": idemp,
        "lineas": [
            LineaPedidoCreate(
                producto_id=101,
                presentacion_producto_id=201,
                unidad_medida="KG",
                cantidad=Decimal("100"),
                precio_estimado=Decimal("300"),
                descuento_porcentaje=Decimal("0"),
                tasa_impuesto=Decimal("0"),
            )
        ],
    }
    base.update(overrides)
    return PedidoCompraCreate(**base)


# ---------------------------------------------------------------------------
# 1. FLUJO E2E CANONICO P0 (100 kg x $300 = $30,000 -> 98 kg = $29,400 -> 2 kg = $600)
# ---------------------------------------------------------------------------


def test_flujo_completo_e2e_100kg_recepcion_parcial_98kg_portal_e_inventario():
    svc, repo = _build_service()

    # 1. Solicitante crea pedido
    ped, reut = svc.crear_pedido(_pedido_canonico_100kg(), USER_SOLICITANTE)
    assert reut is False
    assert ped.total == Decimal("30000.00")
    assert ped.estatus_id == EstatusPedidoCompra.BORRADOR

    # 2. Auditor ejecuta auditoria + presupuesto jerarquico
    aud = svc.auditar_y_evaluar_presupuesto(
        ped.pedido_compra_id,
        AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver, dias_cobertura_objetivo=10, lead_time_dias=2),
        USER_AUDITOR,
    )
    assert aud.cobertura_ok is True
    assert aud.presupuesto_ok is True
    assert aud.pedido.estatus_id == EstatusPedidoCompra.POR_AUTORIZAR
    assert aud.pedido.autorizacion_id is not None

    # 3. Autorizador aprueba (segregado del solicitante)
    ped_aut = svc.resolver_autorizacion_pedido(
        ped.pedido_compra_id,
        ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=True, comentario="OK"),
        USER_AUTORIZADOR,
    )
    assert ped_aut.estatus_id == EstatusPedidoCompra.AUTORIZADO

    # 4. Comprador emite OC -> inicia AUTORIZADA (NUNCA ENVIADA sin evidencia Portal)
    oc, reut_oc = svc.emitir_orden_compra(
        EmitirOrdenCompraRequest(
            pedido_compra_id=ped_aut.pedido_compra_id,
            row_ver_pedido_esperado=ped_aut.row_ver,
            idempotency_key="OC-E2E-100KG-001",
        ),
        USER_COMPRADOR,
    )
    assert reut_oc is False
    assert oc.estatus_id == EstatusOrdenCompra.AUTORIZADA
    assert oc.evidencia_envio_portal is None
    assert oc.total == Decimal("30000.00")

    # 5. Envio a Portal de Proveedores con acuse real verificado -> ENVIADA
    repo.registrar_acuse_portal(
        orden=oc,
        acuse_referencia="PORTAL-ACUSE-20261205-001",
        destino_notificacion="ventas@proveedor.mx",
    )
    oc_env = svc.confirmar_envio_portal_proveedor(
        oc.orden_compra_id,
        EnviarOrdenPortalProveedorRequest(
            row_ver_esperado=oc.row_ver,
            canal_envio="PORTAL_PROVEEDORES",
            acuse_portal_referencia="PORTAL-ACUSE-20261205-001",
            destino_notificacion="ventas@proveedor.mx",
        ),
        USER_COMPRADOR,
    )
    assert oc_env.estatus_id == EstatusOrdenCompra.ENVIADA
    assert oc_env.evidencia_envio_portal["acuse_portal_referencia"] == "PORTAL-ACUSE-20261205-001"
    assert len(oc_env.evidencia_envio_portal["acuse_sha256"]) == 64

    # 6. Almacenista registra recepcion parcial: 98 kg = $29,400 MXN; pendiente 2 kg = $600 MXN
    rec = svc.registrar_recepcion_parcial(
        RegistrarRecepcionParcialRequest(
            orden_compra_id=oc_env.orden_compra_id,
            row_ver_orden_esperado=oc_env.row_ver,
            documento_proveedor="REM-98KG",
            idempotency_key="REC-E2E-98KG-001",
            lineas=[LineaRecepcionInput(orden_detalle_id=oc_env.lineas[0].detalle_orden_compra_id, cantidad_recibida=Decimal("98"))],
        ),
        USER_ALMACENISTA,
    )
    assert rec.recepcion.total == Decimal("29400.00")
    assert rec.recepcion.folio_recepcion != "REC-E2E-98KG-001"  # Folio operativo separado de idempotency_key
    assert rec.orden.estatus_id == EstatusOrdenCompra.SURTIDO_PARCIAL
    assert rec.orden.lineas[0].cantidad_pendiente == Decimal("2.0000")
    assert rec.orden.compromiso_pendiente_total == Decimal("600.00")
    assert rec.existencias_actualizadas[0].existencia_actual == Decimal("98.0000")
    assert rec.existencias_actualizadas[0].costo_promedio == Decimal("300.0000")

    # 7. Cancelar saldo pendiente (2 kg) libera $600 sin tocar los 98 kg recibidos
    oc_cerr = svc.cancelar_orden_pendiente(
        oc_env.orden_compra_id,
        CancelarDocumentoRequest(row_ver_esperado=rec.orden.row_ver, motivo="Cierre por faltante del proveedor"),
        USER_COMPRADOR,
    )
    assert oc_cerr.estatus_id == EstatusOrdenCompra.CERRADA
    assert oc_cerr.compromiso_pendiente_total == Decimal("0.00")
    assert oc_cerr.valor_recibido_total == Decimal("29400.00")


# ---------------------------------------------------------------------------
# 2. CATALOGOS CANONICOS (CERO HARDCODES) Y BANDEJAS POR ROL
# ---------------------------------------------------------------------------


def test_catalogos_filtrados_y_bandejas_ocultan_acciones_no_autorizadas():
    svc, _ = _build_service()
    cats = svc.obtener_catalogos(empresa_id=1, unidad_negocio_pk=UNIDAD_PK, current_user=USER_SOLICITANTE)
    assert len(cats["almacenes"]) == 1  # Solo almacen comprable de empresa 1
    assert cats["almacenes"][0]["AlmacenID"] == 10
    assert all(p["ProveedorID"] != 399 for p in cats["proveedores"])
    assert all(pr["ProductoID"] != 199 for pr in cats["productos"])
    assert cats["permisos_efectivos"]["solicitante"] is True
    assert cats["permisos_efectivos"]["autorizador"] is False
    assert "no acreditan" in cats["certification_disclaimer"].lower()

    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-BANDEJA-001"), USER_SOLICITANTE)
    band_sol = svc.listar_bandejas(empresa_id=1, unidad_negocio_pk=UNIDAD_PK, current_user=USER_SOLICITANTE)
    item_sol = band_sol["bandejas"]["expedientes"][0]
    assert "AUDITAR_PRESUPUESTO" not in item_sol["acciones_permitidas"]
    assert "AUTORIZAR_PEDIDO" not in item_sol["acciones_permitidas"]
    assert "CANCELAR_PEDIDO" in item_sol["acciones_permitidas"]

    # Otra sesion con rol Auditor ve el expediente en bandeja de auditoria
    band_aud = svc.listar_bandejas(empresa_id=1, unidad_negocio_pk=UNIDAD_PK, current_user=USER_AUDITOR)
    assert len(band_aud["bandejas"]["auditoria"]) == 1
    assert "AUDITAR_PRESUPUESTO" in band_aud["bandejas"]["auditoria"][0]["acciones_permitidas"]


# ---------------------------------------------------------------------------
# 3. PRESUPUESTO JERARQUICO (PADRE EXCEDIDO, MONEDA, PERIODO, CONCURRENCIA)
# ---------------------------------------------------------------------------


def test_presupuesto_padre_excedido_bloquea_aunque_hijo_tenga_saldo():
    now = datetime.now(timezone.utc)
    repo = _RepoTransaccionalComprasPersistenteDouble(
        nodos_presupuesto=[
            NodoPresupuestoJerarquico(
                nivel="PRODUCTO",
                clave_nivel="INS-RES-001",
                unidad_negocio_pk=UNIDAD_PK,
                empresa_id=1,
                anio=now.year,
                mes=now.month,
                moneda_id=1,
                moneda_codigo="MXN",
                categoria="INSUMOS",
                subcategoria="INS-RES-001",
                monto_presupuestado_mensual=Decimal("100000.00"),
                monto_ejecutado_mensual=Decimal("0.00"),
            ),
            NodoPresupuestoJerarquico(
                nivel="EMPRESA",
                clave_nivel="EMPRESA:1",
                unidad_negocio_pk=None,
                empresa_id=1,
                anio=now.year,
                mes=now.month,
                moneda_id=1,
                moneda_codigo="MXN",
                categoria="EMPRESA",
                subcategoria=None,
                monto_presupuestado_mensual=Decimal("40000.00"),  # Quincenal 20,000 < 30,000!
                monto_ejecutado_mensual=Decimal("0.00"),
            ),
        ]
    )
    svc, _ = _build_service(repo)
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-PADRE-001"), USER_SOLICITANTE)
    with pytest.raises(ErrorPoliticaComprasNativo) as exc:
        svc.auditar_y_evaluar_presupuesto(
            ped.pedido_compra_id,
            AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver),
            USER_AUDITOR,
        )
    assert "PRESUPUESTO_JERARQUICO_EXCEDIDO:EMPRESA" in str(exc.value)


def test_sobrecompromiso_concurrente_dos_compras_simultaneas():
    now = datetime.now(timezone.utc)
    # Disponible quincenal = 35,000; cada pedido = 30,000 -> solo 1 puede aprobarse!
    repo = _RepoTransaccionalComprasPersistenteDouble(
        nodos_presupuesto=[
            NodoPresupuestoJerarquico(
                nivel="UNIDAD",
                clave_nivel="INSUMOS",
                unidad_negocio_pk=UNIDAD_PK,
                empresa_id=1,
                anio=now.year,
                mes=now.month,
                moneda_id=1,
                moneda_codigo="MXN",
                categoria="INSUMOS",
                subcategoria=None,
                monto_presupuestado_mensual=Decimal("70000.00"),
                monto_ejecutado_mensual=Decimal("0.00"),
                monto_presupuestado_quincenal=Decimal("35000.00"),
                monto_ejecutado_quincenal=Decimal("0.00"),
            )
        ]
    )
    svc, _ = _build_service(repo)
    p1, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-CONC-1"), USER_SOLICITANTE)
    p2, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-CONC-2"), USER_SOLICITANTE)

    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def _run(ped: PedidoCompraRecord):
        barrier.wait()
        try:
            svc.auditar_y_evaluar_presupuesto(
                ped.pedido_compra_id,
                AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver),
                USER_AUDITOR,
            )
            outcomes.append("OK")
        except ErrorPoliticaComprasNativo:
            outcomes.append("BLOCKED")

    t1 = threading.Thread(target=_run, args=(p1,))
    t2 = threading.Thread(target=_run, args=(p2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert sorted(outcomes) == ["BLOCKED", "OK"]


def test_moneda_y_periodo_inconsistentes_bloquean_fail_closed():
    svc, _ = _build_service()
    # Moneda USD contra presupuesto MXN
    ped_usd, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-USD-001", moneda_id=2), USER_SOLICITANTE)
    with pytest.raises(ErrorPoliticaComprasNativo) as exc:
        svc.auditar_y_evaluar_presupuesto(
            ped_usd.pedido_compra_id,
            AuditoriaPresupuestoRequest(row_ver_esperado=ped_usd.row_ver),
            USER_AUDITOR,
        )
    assert "MONEDA_PRESUPUESTO_INCONSISTENTE" in str(exc.value)

    # Periodo inconsistente en auditoria respecto al pedido
    ped_p, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-PER-001", periodo_anio=2026, periodo_mes=12), USER_SOLICITANTE)
    with pytest.raises(ErrorDominioComprasNativo) as exc2:
        svc.auditar_y_evaluar_presupuesto(
            ped_p.pedido_compra_id,
            AuditoriaPresupuestoRequest(row_ver_esperado=ped_p.row_ver, periodo_anio=2026, periodo_mes=11),
            USER_AUDITOR,
        )
    assert exc2.value.codigo == "PERIODO_PRESUPUESTO_INCONSISTENTE"


# ---------------------------------------------------------------------------
# 4. IDEMPOTENCIA PERSISTENTE TRAS REINICIO Y PAYLOAD DISTINTO
# ---------------------------------------------------------------------------


def test_idempotencia_persiste_tras_reinicio_y_rechaza_payload_distinto():
    repo = _RepoTransaccionalComprasPersistenteDouble()
    svc_antes, _ = _build_service(repo)
    ped1, reut1 = svc_antes.crear_pedido(_pedido_canonico_100kg("KEY-PERSIST-001"), USER_SOLICITANTE)
    assert reut1 is False

    # Reiniciar servicio (nueva instancia sobre mismo repositorio persistente)
    svc_despues, _ = _build_service(repo)
    ped2, reut2 = svc_despues.crear_pedido(_pedido_canonico_100kg("KEY-PERSIST-001"), USER_SOLICITANTE)
    assert reut2 is True
    assert ped2.pedido_compra_id == ped1.pedido_compra_id

    # Misma clave con payload diferente tras reinicio -> conflicto 409
    with pytest.raises(ErrorIdempotenciaComprasNativo) as exc:
        svc_despues.crear_pedido(
            _pedido_canonico_100kg("KEY-PERSIST-001", motivo_compra="Payload distinto no permitido"),
            USER_SOLICITANTE,
        )
    assert exc.value.codigo == "IDEMPOTENCY_PAYLOAD_CONFLICT"


# ---------------------------------------------------------------------------
# 5. TRAZABILIDAD SQL PERSISTENTE TRAS REINICIO Y OTRA SESION
# ---------------------------------------------------------------------------


def test_trazabilidad_persiste_tras_reinicio_y_sin_eventos_en_memoria():
    # Verificar que el repositorio SQL real ya no mantiene _eventos_memoria
    sql_repo = ComprasNativoSQLRepository()
    assert not hasattr(sql_repo, "_eventos_memoria")

    repo = _RepoTransaccionalComprasPersistenteDouble()
    svc1, _ = _build_service(repo)
    ped, _ = svc1.crear_pedido(_pedido_canonico_100kg("PED-TRAZ-001"), USER_SOLICITANTE)

    # Reiniciar servicio y consultar desde otra sesion (Auditor)
    svc2, _ = _build_service(repo)
    traz = svc2.consultar_trazabilidad_expediente(
        pedido_compra_id=ped.pedido_compra_id,
        orden_compra_id=None,
        current_user=USER_AUDITOR,
    )
    assert traz["fuente_bitacora"] == "dbo.Operativo_BitacoraCompras"
    assert len(traz["eventos"]) >= 1
    assert traz["eventos"][0]["accion"] == "CREAR_PEDIDO"


# ---------------------------------------------------------------------------
# 6. RBAC DIFERENCIADO, AISLAMIENTO CRUZADO Y OC AJENA AL PEDIDO
# ---------------------------------------------------------------------------


def test_rbac_facturacion_no_otorga_compras_nativo_y_acceso_cruzado_bloqueado():
    assert is_invoicing_only_permission("COMPRAS_FACT_GESTIONAR") is True
    assert is_invoicing_only_permission(COMPRAS_PEDIDO_SOLICITAR) is False

    svc, _ = _build_service()
    # Usuario con solo permisos de facturacion COMPRAS_FACT_* es rechazado
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_fact:
        svc.crear_pedido(_pedido_canonico_100kg("PED-FACT-DENY"), USER_FACTURACION_ONLY)
    assert exc_fact.value.codigo == "PERMISO_DENEGADO"

    # Usuario de otra empresa es rechazado al crear o consultar
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-EMP1-001"), USER_SOLICITANTE)
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_cross:
        svc.consultar_trazabilidad_expediente(
            pedido_compra_id=ped.pedido_compra_id,
            orden_compra_id=None,
            current_user=USER_OTRA_EMPRESA,
        )
    assert exc_cross.value.codigo == "ALCANCE_EMPRESA_UNIDAD_DENEGADO"


def test_oc_no_perteneciente_al_pedido_bloqueada_en_trazabilidad():
    svc, _ = _build_service()
    p1, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-A-001"), USER_SOLICITANTE)
    p2, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-B-001"), USER_SOLICITANTE)
    aud1 = svc.auditar_y_evaluar_presupuesto(p1.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=p1.row_ver), USER_AUDITOR)
    aut1 = svc.resolver_autorizacion_pedido(p1.pedido_compra_id, ResolverAutorizacionPedidoRequest(row_ver_esperado=aud1.pedido.row_ver, aprobar=True), USER_AUTORIZADOR)
    oc1, _ = svc.emitir_orden_compra(
        EmitirOrdenCompraRequest(pedido_compra_id=aut1.pedido_compra_id, row_ver_pedido_esperado=aut1.row_ver, idempotency_key="OC-A-001"),
        USER_COMPRADOR,
    )
    with pytest.raises(ErrorPoliticaComprasNativo) as exc:
        svc.consultar_trazabilidad_expediente(
            pedido_compra_id=p2.pedido_compra_id,
            orden_compra_id=oc1.orden_compra_id,
            current_user=USER_COMPRADOR,
        )
    assert exc.value.codigo == "ORDEN_NO_PERTENECE_AL_PEDIDO"


# ---------------------------------------------------------------------------
# 7. AUDITORIA FAIL-CLOSED: CONSUMO NO RESOLUBLE VS CERO REAL ACREDITADO
# ---------------------------------------------------------------------------


def test_consumo_no_resoluble_falla_cerrado_distinto_de_cero_acreditado():
    # Sin resolver / dato no disponible -> CONSUMO_NO_RESOLUBLE
    svc_nodata, _ = _build_service(consumo_resolver=None)
    ped1, _ = svc_nodata.crear_pedido(_pedido_canonico_100kg("PED-NOCONS-001"), USER_SOLICITANTE)
    with pytest.raises(ErrorPoliticaComprasNativo) as exc1:
        svc_nodata.auditar_y_evaluar_presupuesto(
            ped1.pedido_compra_id,
            AuditoriaPresupuestoRequest(row_ver_esperado=ped1.row_ver),
            USER_AUDITOR,
        )
    assert "CONSUMO_NO_RESOLUBLE" in str(exc1.value)

    # Cero real acreditado -> CONSUMO_CERO_ACREDITADO_SIN_EXCEPCION (y permite con excepcion explicita)
    def _cero_real(_u: str, pid: int) -> ConsumoDiarioResuelto:
        return ConsumoDiarioResuelto(producto_id=pid, dato_disponible=True, consumo_diario_base=Decimal("0"), fuente="CONSUMO_ACREDITADO_CERO")

    svc_cero, repo_cero = _build_service(consumo_resolver=_cero_real)
    ped2, _ = svc_cero.crear_pedido(_pedido_canonico_100kg("PED-CERO-001"), USER_SOLICITANTE)
    with pytest.raises(ErrorPoliticaComprasNativo) as exc2:
        svc_cero.auditar_y_evaluar_presupuesto(
            ped2.pedido_compra_id,
            AuditoriaPresupuestoRequest(row_ver_esperado=ped2.row_ver),
            USER_AUDITOR,
        )
    assert "CONSUMO_CERO_ACREDITADO_SIN_EXCEPCION" in str(exc2.value)

    reg_f3_cero = _build_frente3_autorizacion_sql(
        autorizacion_id=8801,
        pedido=ped2,
        tipo_excepcion="COBERTURA_MAYOR_10_DIAS",
        dias_cobertura_autorizados=15,
    )
    repo_cero.autorizaciones_frente3[8801] = reg_f3_cero
    aud_ok = svc_cero.auditar_y_evaluar_presupuesto(
        ped2.pedido_compra_id,
        AuditoriaPresupuestoRequest(row_ver_esperado=ped2.row_ver),
        USER_AUDITOR,
        excepciones=[
            ExcepcionPoliticaCompra(
                autorizacion_ref="AUT-F3-8801",
                tipo="CERO_CONSUMO_EXCEPCIONAL",
                solicitante_usuario_id=10,
                autorizador_usuario_id=20,
                motivo="Lanzamiento de nuevo platillo en menu",
                autorizacion_id=8801,
            )
        ],
    )
    assert aud_ok.cobertura_ok is True


# ---------------------------------------------------------------------------
# 8. UNIDADES CAJA->KG Y RECEPCION CON DESCUENTO E IMPUESTOS EXACTOS
# ---------------------------------------------------------------------------


def test_unidades_caja_a_kg_y_recepcion_con_descuento_e_iva():
    svc, _ = _build_service()
    # 4 CAJAS (25 KG/CAJA = 100 KG base) x $1000/CAJA con 10% descuento y 16% IVA
    # Bruto = 4000, Desc = 400, Subtotal = 3600 ($900 neto/caja = $36/KG), IVA = 576, Total = 4176
    ped, _ = svc.crear_pedido(
        _pedido_canonico_100kg(
            "PED-CAJA-DESC-001",
            lineas=[
                LineaPedidoCreate(
                    producto_id=102,
                    presentacion_producto_id=202,
                    unidad_medida="CAJA",
                    cantidad=Decimal("4"),
                    precio_estimado=Decimal("1000"),
                    descuento_porcentaje=Decimal("10"),
                    tasa_impuesto=Decimal("16"),
                )
            ],
        ),
        USER_SOLICITANTE,
    )
    assert ped.subtotal == Decimal("3600.00")
    assert ped.descuento_total == Decimal("400.00")
    assert ped.impuesto_total == Decimal("576.00")
    assert ped.total == Decimal("4176.00")

    aud = svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)
    aut = svc.resolver_autorizacion_pedido(ped.pedido_compra_id, ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=True), USER_AUTORIZADOR)
    oc, _ = svc.emitir_orden_compra(
        EmitirOrdenCompraRequest(pedido_compra_id=aut.pedido_compra_id, row_ver_pedido_esperado=aut.row_ver, idempotency_key="OC-CAJA-DESC-001"),
        USER_COMPRADOR,
    )
    # Recibir 2 CAJAS (= 50 KG base): subtotal neto = 1800, desc = 200, IVA = 288, total = 2088; costo inventario = 36.0000 / KG
    rec = svc.registrar_recepcion_parcial(
        RegistrarRecepcionParcialRequest(
            orden_compra_id=oc.orden_compra_id,
            row_ver_orden_esperado=oc.row_ver,
            idempotency_key="REC-CAJA-DESC-001",
            lineas=[LineaRecepcionInput(orden_detalle_id=oc.lineas[0].detalle_orden_compra_id, cantidad_recibida=Decimal("2"))],
        ),
        USER_ALMACENISTA,
    )
    assert rec.recepcion.subtotal == Decimal("1800.00")
    assert rec.recepcion.descuento_total == Decimal("200.00")
    assert rec.recepcion.impuesto_total == Decimal("288.00")
    assert rec.recepcion.total == Decimal("2088.00")
    assert rec.existencias_actualizadas[0].existencia_actual == Decimal("50.0000")
    assert rec.existencias_actualizadas[0].costo_promedio == Decimal("36.0000")
    assert rec.orden.compromiso_pendiente_total == Decimal("2088.00")


# ---------------------------------------------------------------------------
# 9. TRANSACCIONES ATOMICAS, CAMBIO DE PROVEEDOR Y RECUPERACION PERSISTIDA
# ---------------------------------------------------------------------------


def test_cambio_proveedor_post_autorizacion_bloqueado_y_autorizacion_interrumpida_rollback():
    repo = _RepoTransaccionalComprasPersistenteDouble(fallar_en_autorizacion=True)
    svc, _ = _build_service(repo)
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-TX-001"), USER_SOLICITANTE)
    aud = svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)

    # Interrupcion durante autorizacion -> rollback atomico: ni Usuario_Autorizaciones ni pedido cambian
    with pytest.raises(RuntimeError):
        svc.resolver_autorizacion_pedido(
            ped.pedido_compra_id,
            ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=True),
            USER_AUTORIZADOR,
        )
    ped_tras_falla = repo.obtener_pedido_por_id(ped.pedido_compra_id)
    assert ped_tras_falla.estatus_id == EstatusPedidoCompra.POR_AUTORIZAR
    assert repo.autorizaciones[ped_tras_falla.autorizacion_id]["estatus"] == "PENDIENTE"

    # Recuperar sin falla, aprobar, e intentar cambiar proveedor a 302 -> bloqueado
    repo.fallar_en_autorizacion = False
    ped_aut = svc.resolver_autorizacion_pedido(
        ped.pedido_compra_id,
        ResolverAutorizacionPedidoRequest(row_ver_esperado=ped_tras_falla.row_ver, aprobar=True),
        USER_AUTORIZADOR,
    )
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_prov:
        svc.emitir_orden_compra(
            EmitirOrdenCompraRequest(
                pedido_compra_id=ped_aut.pedido_compra_id,
                row_ver_pedido_esperado=ped_aut.row_ver,
                proveedor_id=302,
                idempotency_key="OC-PROV-CHANGE-001",
            ),
            USER_COMPRADOR,
        )
    assert exc_prov.value.codigo == "CAMBIO_PROVEEDOR_POST_AUTORIZACION_PROHIBIDO"


def test_recuperar_pedido_rechazado_persiste_detalles_modificados():
    repo = _RepoTransaccionalComprasPersistenteDouble()
    svc, _ = _build_service(repo)
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-RECUP-001"), USER_SOLICITANTE)
    aud = svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)
    rech = svc.resolver_autorizacion_pedido(
        ped.pedido_compra_id,
        ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=False, comentario="Ajustar cantidad a 60 kg"),
        USER_AUTORIZADOR,
    )
    assert rech.estatus_id == EstatusPedidoCompra.RECHAZADO

    det_id = rech.lineas[0].detalle_pedido_compra_id
    recup = svc.recuperar_pedido_rechazado(
        ped.pedido_compra_id,
        RecuperarPedidoRechazadoRequest(
            row_ver_esperado=rech.row_ver,
            motivo_ajuste="Reducido a 60 kg y precio negociado a 280",
            ajustes_lineas=[AjusteLineaPedidoInput(detalle_pedido_compra_id=det_id, cantidad=Decimal("60"), precio_estimado=Decimal("280"))],
        ),
        USER_SOLICITANTE,
    )
    assert recup.estatus_id == EstatusPedidoCompra.BORRADOR
    assert recup.total == Decimal("16800.00")

    # Recargar desde repositorio (simulando otra sesion / reinicio): el detalle modificado PERSISTE
    recargado = repo.obtener_pedido_por_id(ped.pedido_compra_id)
    assert recargado.lineas[0].cantidad == Decimal("60.0000")
    assert recargado.lineas[0].precio_estimado == Decimal("280.0000")
    assert recargado.total == Decimal("16800.00")


# ---------------------------------------------------------------------------
# 10. CONTRATO HTTP FASTAPI + OC SIN EVIDENCIA PORTAL
# ---------------------------------------------------------------------------


def test_contrato_http_catalogos_bandejas_y_envio_portal_exige_evidencia():
    svc, repo = _build_service()
    active_user = {"user": USER_SOLICITANTE}

    app = FastAPI()
    app.include_router(native_compras_router, prefix="/api/v2")
    from core.security import get_current_user

    app.dependency_overrides[get_current_user] = lambda: active_user["user"]
    app.dependency_overrides[get_compras_nativo_service] = lambda: svc
    client = TestClient(app)

    rc = client.get(f"/api/v2/compras-nativas/catalogos?empresa_id=1&unidad_negocio_pk={UNIDAD_PK}")
    assert rc.status_code == 200
    assert rc.json()["almacenes"][0]["NombreAlmacen"] == "Almacen Central"

    rp = client.post(
        "/api/v2/compras-nativas/pedidos",
        json={
            "empresa_id": 1,
            "unidad_negocio_pk": UNIDAD_PK,
            "sucursal_id": 1,
            "almacen_id": 10,
            "proveedor_sugerido_id": 301,
            "motivo_compra": "Prueba HTTP R2",
            "prioridad": "MEDIA",
            "categoria_presupuesto": "INSUMOS",
            "moneda_id": 1,
            "idempotency_key": "HTTP-PED-R2-001",
            "lineas": [
                {
                    "producto_id": 101,
                    "presentacion_producto_id": 201,
                    "unidad_medida": "KG",
                    "cantidad": 100,
                    "precio_estimado": 300,
                }
            ],
        },
    )
    assert rp.status_code == 201
    ped_data = rp.json()

    active_user["user"] = USER_AUDITOR
    ra = client.post(
        f"/api/v2/compras-nativas/pedidos/{ped_data['pedido_compra_id']}/auditar-presupuesto",
        json={"row_ver_esperado": ped_data["row_ver"]},
    )
    assert ra.status_code == 200

    active_user["user"] = USER_AUTORIZADOR
    raut = client.post(
        f"/api/v2/compras-nativas/pedidos/{ped_data['pedido_compra_id']}/autorizacion",
        json={"row_ver_esperado": ra.json()["row_ver"], "aprobar": True, "comentario": "Aprobado HTTP"},
    )
    assert raut.status_code == 200

    active_user["user"] = USER_COMPRADOR
    roc = client.post(
        "/api/v2/compras-nativas/ordenes",
        json={
            "pedido_compra_id": ped_data["pedido_compra_id"],
            "row_ver_pedido_esperado": raut.json()["row_ver"],
            "idempotency_key": "HTTP-OC-R2-001",
        },
    )
    assert roc.status_code == 201
    assert roc.json()["estatus"] == "AUTORIZADA"

    # Enviar sin evidencia valida -> 422
    rbad = client.post(
        f"/api/v2/compras-nativas/ordenes/{roc.json()['orden_compra_id']}/enviar-portal",
        json={
            "row_ver_esperado": roc.json()["row_ver"],
            "canal_envio": "PORTAL_PROVEEDORES",
            "acuse_portal_referencia": "123",
            "destino_notificacion": "a",
        },
    )
    assert rbad.status_code == 422

    # Enviar con acuse verificado en Portal de Proveedores -> 200 ENVIADA
    oc_obj = repo.obtener_orden_por_id(roc.json()["orden_compra_id"])
    assert oc_obj is not None
    repo.registrar_acuse_portal(
        orden=oc_obj,
        acuse_referencia="ACUSE-PORTAL-HTTP-001",
        destino_notificacion="portal@proveedor.mx",
    )
    rok = client.post(
        f"/api/v2/compras-nativas/ordenes/{roc.json()['orden_compra_id']}/enviar-portal",
        json={
            "row_ver_esperado": roc.json()["row_ver"],
            "canal_envio": "PORTAL_PROVEEDORES",
            "acuse_portal_referencia": "ACUSE-PORTAL-HTTP-001",
            "destino_notificacion": "portal@proveedor.mx",
        },
    )
    assert rok.status_code == 200
    assert rok.json()["estatus"] == "ENVIADA"

    # Disclaimer explicito presente
    assert "SQL DEV aislado" in CERTIFICACION_ALCANCE_DISCLAIMER


# ---------------------------------------------------------------------------
# 11. REGRESIONES CRITICAS: SoD, ROWVER, ROLLBACK INVENTARIO, REPLAY RECEPCION
# ---------------------------------------------------------------------------


def test_sod_autoautorizacion_y_autorizador_almacenista_bloqueados():
    # Otorgar temporalmente permisos combinados a usuario 10 y 20 para verificar SoD independiente de RBAC
    orig_10 = set(ROLE_PERMS[10])
    orig_20 = set(ROLE_PERMS[20])
    try:
        ROLE_PERMS[10].add(COMPRAS_PEDIDO_AUTORIZAR)
        ROLE_PERMS[20].add(COMPRAS_RECEPCION_REGISTRAR)
        svc, _ = _build_service()
        ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-SOD-001"), USER_SOLICITANTE)
        aud = svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)

        # Solicitante intenta autoautorizar -> bloqueado
        with pytest.raises(ErrorPoliticaComprasNativo) as exc_auto:
            svc.resolver_autorizacion_pedido(
                ped.pedido_compra_id,
                ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=True),
                USER_SOLICITANTE,
            )
        assert exc_auto.value.codigo == "AUTOAUTORIZACION_PROHIBIDA"

        # Autorizador aprueba -> Comprador emite OC -> mismo Autorizador intenta recibir -> bloqueado
        aut = svc.resolver_autorizacion_pedido(
            ped.pedido_compra_id,
            ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=True),
            USER_AUTORIZADOR,
        )
        oc, _ = svc.emitir_orden_compra(
            EmitirOrdenCompraRequest(pedido_compra_id=aut.pedido_compra_id, row_ver_pedido_esperado=aut.row_ver, idempotency_key="OC-SOD-001"),
            USER_COMPRADOR,
        )
        with pytest.raises(ErrorPoliticaComprasNativo) as exc_alm:
            svc.registrar_recepcion_parcial(
                RegistrarRecepcionParcialRequest(
                    orden_compra_id=oc.orden_compra_id,
                    row_ver_orden_esperado=oc.row_ver,
                    idempotency_key="REC-SOD-001",
                    lineas=[LineaRecepcionInput(orden_detalle_id=oc.lineas[0].detalle_orden_compra_id, cantidad_recibida=Decimal("10"))],
                ),
                USER_AUTORIZADOR,
            )
        assert exc_alm.value.codigo == "SEGREGACION_AUTORIZADOR_ALMACENISTA_VIOLADA"
    finally:
        ROLE_PERMS[10] = orig_10
        ROLE_PERMS[20] = orig_20


def test_rowver_obsoleto_y_rollback_atomico_recepcion_sin_duplicar_inventario():
    repo = _RepoTransaccionalComprasPersistenteDouble(fallar_en_recepcion=True)
    svc, _ = _build_service(repo)
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-RB-001"), USER_SOLICITANTE)
    aud = svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)

    # RowVer obsoleto en autorizacion -> conflicto 409
    with pytest.raises(ConflictoConcurrenciaRowVerError):
        svc.resolver_autorizacion_pedido(
            ped.pedido_compra_id,
            ResolverAutorizacionPedidoRequest(row_ver_esperado=ped.row_ver, aprobar=True),
            USER_AUTORIZADOR,
        )

    aut = svc.resolver_autorizacion_pedido(
        ped.pedido_compra_id,
        ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=True),
        USER_AUTORIZADOR,
    )
    oc, _ = svc.emitir_orden_compra(
        EmitirOrdenCompraRequest(pedido_compra_id=aut.pedido_compra_id, row_ver_pedido_esperado=aut.row_ver, idempotency_key="OC-RB-001"),
        USER_COMPRADOR,
    )

    # Falla a mitad de recepcion -> rollback completo (0 recepciones, 0 movimientos, 0 existencias)
    req_rec = RegistrarRecepcionParcialRequest(
        orden_compra_id=oc.orden_compra_id,
        row_ver_orden_esperado=oc.row_ver,
        idempotency_key="REC-RB-001",
        lineas=[LineaRecepcionInput(orden_detalle_id=oc.lineas[0].detalle_orden_compra_id, cantidad_recibida=Decimal("50"))],
    )
    with pytest.raises(RuntimeError):
        svc.registrar_recepcion_parcial(req_rec, USER_ALMACENISTA)
    assert len(repo.recepciones) == 0
    assert len(repo.movimientos) == 0
    assert len(repo.existencias) == 0

    # Reintento exitoso + segundo reintento idempotente tras reinicio -> 1 sola recepcion y 1 solo movimiento
    repo.fallar_en_recepcion = False
    res1 = svc.registrar_recepcion_parcial(req_rec, USER_ALMACENISTA)
    assert res1.idempotente_reutilizada is False

    svc_restarted, _ = _build_service(repo)
    res2 = svc_restarted.registrar_recepcion_parcial(req_rec, USER_ALMACENISTA)
    assert res2.idempotente_reutilizada is True
    assert res2.recepcion.recepcion_compra_id == res1.recepcion.recepcion_compra_id
    assert len(repo.recepciones) == 1
    assert len(repo.movimientos) == 1


# ---------------------------------------------------------------------------
# 12. R3 DIFFERENTIAL: 9 CORRECCIONES OBLIGATORIAS (NEGATIVAS Y CONCURRENCIA)
# ---------------------------------------------------------------------------


def _build_frente3_autorizacion_sql(
    *,
    autorizacion_id: int,
    pedido: PedidoCompraRecord,
    tipo_excepcion: str = "SOBREPRESUPUESTO",
    autorizador_id: int = 20,
    permisos_autorizador: tuple[str, ...] = ("COMPRAS_OC_AUTORIZAR",),
    monto_adicional_autorizado: Optional[Decimal] = None,
    dias_cobertura_autorizados: Optional[int] = None,
    vigente_delta_hours: int = 24,
    estatus: str = "AUTORIZADA",
) -> RegistroAutorizacionCanonicaSQL:
    now = datetime.now(timezone.utc)
    return RegistroAutorizacionCanonicaSQL(
        autorizacion_id=autorizacion_id,
        folio_autorizacion=f"AUT-F3-{autorizacion_id}",
        codigo_tipo_autorizacion="AUT_COMPRA_OC",
        entidad_nombre="Compras_Pedidos",
        entidad_id=f"PEDIDO:{pedido.pedido_compra_id}",
        usuario_solicitante_id=pedido.solicitante_usuario_id,
        usuario_resolucion_final_id=autorizador_id,
        estatus_autorizacion=estatus,
        nivel_actual=2,
        nivel_final_requerido=2,
        activo=True,
        fecha_solicitud_utc=now - timedelta(hours=2),
        fecha_resolucion_final_utc=now - timedelta(minutes=10),
        empresa_id=str(pedido.empresa_id),
        unidad_negocio_pk=str(pedido.unidad_negocio_pk),
        tipo_excepcion=tipo_excepcion,
        justificacion="Autorizacion canonica verificada SQL para excepcion operativa",
        vigente_hasta_utc=now + timedelta(hours=vigente_delta_hours),
        autorizador=AutorizadorCanonicoVerificado(
            usuario_id=autorizador_id,
            email="autorizador@edarsa.local",
            activo=True,
            permisos_efectivos=permisos_autorizador,
            empresas_autorizadas=(str(pedido.empresa_id),),
            unidades_autorizadas=(str(pedido.unidad_negocio_pk),),
            acceso_global_unidades=False,
        ),
        detalles_aprobados=(
            {
                "AutorizacionDetalleID": autorizacion_id * 10 + 1,
                "NivelAutorizacion": 2,
                "UsuarioAutorizadorID": autorizador_id,
                "Resultado": "AUTORIZADA",
                "Activo": True,
            },
        ),
        monto=pedido.total,
        dias_cobertura_autorizados=dias_cobertura_autorizados,
        monto_adicional_autorizado=monto_adicional_autorizado,
    )


def test_r3_presupuesto_multiempresa_consolidacion_y_flexibilidad_controlada():
    """R3-1: Consolidacion multiempresa real (Unidad 2 impacta techo EMPRESA) y flexibilidad controlada."""
    now = datetime.now(timezone.utc)
    unidad2_pk = "33333333-3333-3333-3333-333333333333"
    nodos = [
        # Nivel inferior flexible (PRODUCTO) con limite bajo pero techos superiores holgados
        NodoPresupuestoJerarquico(
            nivel="PRODUCTO", clave_nivel="INS-RES-001", unidad_negocio_pk=UNIDAD_PK, empresa_id=1,
            anio=now.year, mes=now.month, moneda_id=1, moneda_codigo="MXN",
            categoria="INSUMOS", subcategoria="INS-RES-001",
            monto_presupuestado_mensual=Decimal("20000.00"), monto_ejecutado_mensual=Decimal("0.00"),
            monto_presupuestado_quincenal=Decimal("20000.00"),
            es_obligatorio=False, permite_flexibilidad=True,
        ),
        NodoPresupuestoJerarquico(
            nivel="UNIDAD", clave_nivel="INSUMOS", unidad_negocio_pk=UNIDAD_PK, empresa_id=1,
            anio=now.year, mes=now.month, moneda_id=1, moneda_codigo="MXN",
            categoria="INSUMOS", subcategoria=None,
            monto_presupuestado_mensual=Decimal("100000.00"), monto_ejecutado_mensual=Decimal("0.00"),
            monto_presupuestado_quincenal=Decimal("50000.00"),
        ),
        NodoPresupuestoJerarquico(
            nivel="UNIDAD", clave_nivel="INSUMOS", unidad_negocio_pk=unidad2_pk, empresa_id=1,
            anio=now.year, mes=now.month, moneda_id=1, moneda_codigo="MXN",
            categoria="INSUMOS", subcategoria=None,
            monto_presupuestado_mensual=Decimal("100000.00"), monto_ejecutado_mensual=Decimal("0.00"),
            monto_presupuestado_quincenal=Decimal("50000.00"),
        ),
        # Techo EMPRESA 1 compartido: $55,000 quincenal -> caben 1 compra de $30,000, NO caben 2 entre U1+U2
        NodoPresupuestoJerarquico(
            nivel="EMPRESA", clave_nivel="EMPRESA:1", unidad_negocio_pk=None, empresa_id=1,
            anio=now.year, mes=now.month, moneda_id=1, moneda_codigo="MXN",
            categoria="EMPRESA", subcategoria=None,
            monto_presupuestado_mensual=Decimal("110000.00"), monto_ejecutado_mensual=Decimal("0.00"),
            monto_presupuestado_quincenal=Decimal("55000.00"),
        ),
        # Empresa 2 aislada (no debe contaminar Empresa 1)
        NodoPresupuestoJerarquico(
            nivel="EMPRESA", clave_nivel="EMPRESA:2", unidad_negocio_pk=None, empresa_id=2,
            anio=now.year, mes=now.month, moneda_id=1, moneda_codigo="MXN",
            categoria="EMPRESA", subcategoria=None,
            monto_presupuestado_mensual=Decimal("1000.00"), monto_ejecutado_mensual=Decimal("1000.00"),
            monto_presupuestado_quincenal=Decimal("500.00"),
        ),
    ]
    repo = _RepoTransaccionalComprasPersistenteDouble(nodos_presupuesto=nodos)
    svc = ComprasNativoE2EService(
        repositorio=repo,
        permission_resolver=_perm_resolver,
        scope_checker=lambda uid, emp, unid: emp == 1 and unid.casefold() in {UNIDAD_PK.casefold(), unidad2_pk.casefold()},
        consumo_diario_resolver=_consumo_estandar,
    )

    # Pedido 1 en Unidad 1 ($30,000): excede PRODUCTO flexible ($20k), pero UNIDAD ($50k) y EMPRESA ($55k) cubren -> APROBADO con flexibilidad
    ped1, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-R3-MULTI-U1"), USER_SOLICITANTE)
    aud1 = svc.auditar_y_evaluar_presupuesto(ped1.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped1.row_ver), USER_AUDITOR)
    assert aud1.presupuesto_ok is True
    assert aud1.evaluacion_presupuesto is not None
    assert any("FLEX:PRODUCTO" in f for f in aud1.evaluacion_presupuesto.flexibilidades_aplicadas)

    # Pedido 2 en Unidad 2 de la MISMA Empresa 1 ($30,000): consolidacion EMPRESA suma $30k de U1 + $30k de U2 = $60k > $55k -> BLOQUEADO
    ped2, _ = svc.crear_pedido(
        _pedido_canonico_100kg("PED-R3-MULTI-U2", unidad_negocio_pk=unidad2_pk, sucursal_id=3, almacen_id=12),
        USER_SOLICITANTE,
    )
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_emp:
        svc.auditar_y_evaluar_presupuesto(ped2.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped2.row_ver), USER_AUDITOR)
    assert "PRESUPUESTO_JERARQUICO_EXCEDIDO:EMPRESA" in str(exc_emp.value)

    # Excepcion canonica insuficiente ($2,000 < $5,000 exceso) -> BLOQUEADO
    exc_insuf = _build_frente3_autorizacion_sql(
        autorizacion_id=9101, pedido=ped2, tipo_excepcion="SOBREPRESUPUESTO", monto_adicional_autorizado=Decimal("2000.00")
    )
    with pytest.raises(ErrorPoliticaComprasNativo):
        svc.auditar_y_evaluar_presupuesto(
            ped2.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped2.row_ver), USER_AUDITOR, excepciones=[exc_insuf]
        )

    # Excepcion canonica suficiente ($5,000 >= $5,000 exceso) -> APROBADO con traza
    exc_suf = _build_frente3_autorizacion_sql(
        autorizacion_id=9102, pedido=ped2, tipo_excepcion="SOBREPRESUPUESTO", monto_adicional_autorizado=Decimal("5000.00")
    )
    aud2 = svc.auditar_y_evaluar_presupuesto(
        ped2.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped2.row_ver), USER_AUDITOR, excepciones=[exc_suf]
    )
    assert aud2.presupuesto_ok is True
    assert "AUT-F3-9102" in aud2.evaluacion_presupuesto.excepciones_aplicadas


def test_r3_sin_hardcodes_moneda_y_tipo_movimiento_fail_closed():
    """R3-2: Catalogo DB-driven sin hardcodes de moneda ni TipoMovimientoID."""
    svc, repo = _build_service()
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-R3-TM-001"), USER_SOLICITANTE)
    aud = svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)
    aut = svc.resolver_autorizacion_pedido(ped.pedido_compra_id, ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=True), USER_AUTORIZADOR)
    oc, _ = svc.emitir_orden_compra(EmitirOrdenCompraRequest(pedido_compra_id=aut.pedido_compra_id, row_ver_pedido_esperado=aut.row_ver, idempotency_key="OC-R3-TM-001"), USER_COMPRADOR)

    # Desactivar ENTRADA_COMPRA en catalogo -> recepcion DEBE fallar cerrado (sin usar ID=1 hardcodeado)
    repo.tipos_movimiento.clear()
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_tm:
        svc.registrar_recepcion_parcial(
            RegistrarRecepcionParcialRequest(
                orden_compra_id=oc.orden_compra_id,
                row_ver_orden_esperado=oc.row_ver,
                idempotency_key="REC-R3-TM-FAIL",
                lineas=[LineaRecepcionInput(orden_detalle_id=oc.lineas[0].detalle_orden_compra_id, cantidad_recibida=Decimal("10"))],
            ),
            USER_ALMACENISTA,
        )
    assert exc_tm.value.codigo == "TIPO_MOVIMIENTO_NO_CONFIGURADO"

    # Verificar que SQLRepository falla cerrado si Finanzas_Presupuestos no resuelve moneda desde Proveedor_Monedas
    class _FakeCursorMonedaAmbigua:
        def __init__(self):
            self._step = 0
            self.description = None

        def execute(self, sql, params=()):
            self._step += 1
            if "FROM dbo.Finanzas_Presupuestos" in sql:
                self.description = [(c,) for c in ("PresupuestoID", "UnidadNegocioID", "Categoria", "SubCategoria", "Monto_Presupuestado", "Monto_Ejecutado", "Anio", "Mes", "Notas", "UnidadEmpresaID")]
                self._data = [(1, UNIDAD_PK, "INSUMOS", None, Decimal("100000"), Decimal("0"), 2026, 12, "SIN_TAG_MONEDA", 1)]
            elif "FROM dbo.Proveedor_Monedas" in sql:
                self.description = [("MonedaID",), ("Codigo",)]
                self._data = [(1, "MXN"), (2, "USD")]  # Multiples monedas activas y fila sin MONEDA_ID
            else:
                self.description = [("m",)]
                self._data = [(Decimal("0"),)]

        def fetchall(self):
            return self._data

    sql_repo = ComprasNativoSQLRepository()
    with pytest.raises(RuntimeError, match="MONEDA_PRESUPUESTO_NO_RESUELTA"):
        sql_repo._query_presupuesto_jerarquico_cursor(
            _FakeCursorMonedaAmbigua(),
            empresa_id=1, unidad_negocio_pk=UNIDAD_PK, anio=2026, mes=12, categoria="INSUMOS", subcategoria=None,
        )


def test_r3_autorizacion_sql_fail_closed_y_revalidacion_oc():
    """R3-3: Autorizacion SQL fail-closed sin fallback a resultado y bloqueo por revocacion/monto en OC."""
    # 1. Probar en ComprasNativoSQLRepository real que 0 filas en Usuario_Autorizaciones falla cerrado (NO cae a resultado)
    class _FakeCursorEmptyAuth:
        def __init__(self):
            self.description = None
            self.rowcount = 1
            self._data = []

        def execute(self, sql, params=()):
            if "FROM dbo.Compras_Pedidos WITH (UPDLOCK" in sql:
                self.description = [("PedidoCompraID",), ("EstatusPedidoCompraID",), ("AutorizacionID",), ("RowVer",)]
                self._data = [(1, int(EstatusPedidoCompra.POR_AUTORIZAR), 501, b"\x00\x00\x00\x00\x00\x00\x00\x02")]
            elif "FROM dbo.Usuario_Autorizaciones" in sql:
                self.description = [("EstatusAutorizacion",), ("Activo",), ("NivelActual",), ("NivelFinalRequerido",)]
                self._data = []  # Vacio -> DEBE fallar cerrado
            else:
                self.description = None
                self._data = []

        def fetchall(self):
            return self._data

        def close(self):
            pass

    class _FakeConn:
        def __init__(self):
            self.rolled_back = False
            self.committed = False
            self._cur = _FakeCursorEmptyAuth()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return self._cur

        def commit(self):
            self.committed = True

        def rollback(self):
            self.rolled_back = True

    import modules.compras.native_e2e_repository as repo_mod
    fake_conn = _FakeConn()
    orig_conn = repo_mod.sql_connection
    repo_mod.sql_connection = lambda profile="default": fake_conn
    try:
        sql_repo = ComprasNativoSQLRepository()
        ped_dummy = PedidoCompraRecord(
            pedido_compra_id=1, folio_pedido="PED-1", empresa_id=1, unidad_negocio_pk=UNIDAD_PK,
            sucursal_id=1, almacen_id=10, solicitante_usuario_id=10, proveedor_sugerido_id=301,
            motivo_compra="Test fail closed", prioridad="MEDIA", categoria_presupuesto="INSUMOS",
            subcategoria_presupuesto=None, periodo_anio=2026, periodo_mes=12,
            estatus_id=EstatusPedidoCompra.POR_AUTORIZAR, requiere_autorizacion=True, autorizacion_id=501,
            subtotal=Decimal("100"), descuento_total=Decimal("0"), impuesto_total=Decimal("0"),
            total=Decimal("100"), moneda_id=1, tipo_cambio=Decimal("1"),
            idempotency_key="K-1", payload_fingerprint="f" * 64, row_ver="0x0000000000000002",
            created_at_utc=datetime.now(timezone.utc),
        )
        ev_dummy = EventoTrazabilidadCompra(
            timestamp_utc=datetime.now(timezone.utc), etapa="AUTORIZACION", accion="AUTORIZAR_PEDIDO",
            actor_usuario_id=20, entidad_tipo="Compras_Pedidos", entidad_id="1", folio="PED-1", pedido_compra_id=1,
        )
        with pytest.raises(RuntimeError, match="AUTORIZACION_SQL_NO_ENCONTRADA"):
            sql_repo.resolver_autorizacion_pedido_atomico(
                pedido=ped_dummy, row_ver_esperado="0x0000000000000002", actor_usuario_id=20,
                aprobar=True, comentario="ok", validar_presupuesto_en_lock=None, productos=(), evento=ev_dummy,
            )
        assert fake_conn.rolled_back is True
        assert fake_conn.committed is False
    finally:
        repo_mod.sql_connection = orig_conn

    # 2. Autorizacion con monto alterado o revocada bloquea emision de OC
    svc, repo = _build_service()
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-R3-AUTH-001"), USER_SOLICITANTE)
    aud = svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)
    aut = svc.resolver_autorizacion_pedido(ped.pedido_compra_id, ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=True), USER_AUTORIZADOR)
    repo.autorizaciones[aut.autorizacion_id]["monto"] = Decimal("999.00")
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_oc:
        svc.emitir_orden_compra(
            EmitirOrdenCompraRequest(pedido_compra_id=aut.pedido_compra_id, row_ver_pedido_esperado=aut.row_ver, idempotency_key="OC-R3-AUTH-FAIL"),
            USER_COMPRADOR,
        )
    assert exc_oc.value.codigo == "PEDIDO_SIN_AUTORIZACION_VIGENTE"


def test_r3_validacion_real_acuses_portal_proveedores():
    """R3-4: Texto libre de 6+ chars es rechazado fail-closed; solo acuse verificado marca ENVIADA."""
    svc, repo = _build_service()
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-R3-PORTAL-001"), USER_SOLICITANTE)
    aud = svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)
    aut = svc.resolver_autorizacion_pedido(ped.pedido_compra_id, ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=True), USER_AUTORIZADOR)
    oc, _ = svc.emitir_orden_compra(
        EmitirOrdenCompraRequest(pedido_compra_id=aut.pedido_compra_id, row_ver_pedido_esperado=aut.row_ver, idempotency_key="OC-R3-PORTAL-001"),
        USER_COMPRADOR,
    )

    # Texto libre NO registrado en Portal -> rechazado fail-closed
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_fake:
        svc.confirmar_envio_portal_proveedor(
            oc.orden_compra_id,
            EnviarOrdenPortalProveedorRequest(
                row_ver_esperado=oc.row_ver,
                canal_envio="PORTAL_PROVEEDORES",
                acuse_portal_referencia="TEXTO-LIBRE-NO-VERIFICADO",
                destino_notificacion="falso@proveedor.mx",
            ),
            USER_COMPRADOR,
        )
    assert exc_fake.value.codigo == "ACUSE_PORTAL_NO_VERIFICADO"
    assert repo.obtener_orden_por_id(oc.orden_compra_id).estatus_id == EstatusOrdenCompra.AUTORIZADA

    # Acuse registrado con destino distinto -> rechazado fail-closed
    repo.registrar_acuse_portal(orden=oc, acuse_referencia="PORTAL-REAL-991", destino_notificacion="portal@proveedor.mx")
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_dest:
        svc.confirmar_envio_portal_proveedor(
            oc.orden_compra_id,
            EnviarOrdenPortalProveedorRequest(
                row_ver_esperado=oc.row_ver,
                canal_envio="PORTAL_PROVEEDORES",
                acuse_portal_referencia="PORTAL-REAL-991",
                destino_notificacion="otro@proveedor.mx",
            ),
            USER_COMPRADOR,
        )
    assert exc_dest.value.codigo == "ACUSE_PORTAL_NO_VERIFICADO"

    # Acuse verificado exacto -> ENVIADA con SHA-256 persistido
    oc_env = svc.confirmar_envio_portal_proveedor(
        oc.orden_compra_id,
        EnviarOrdenPortalProveedorRequest(
            row_ver_esperado=oc.row_ver,
            canal_envio="PORTAL_PROVEEDORES",
            acuse_portal_referencia="PORTAL-REAL-991",
            destino_notificacion="portal@proveedor.mx",
        ),
        USER_COMPRADOR,
    )
    assert oc_env.estatus_id == EstatusOrdenCompra.ENVIADA
    assert oc_env.evidencia_envio_portal["estado_entrega"] == "ENTREGADO"
    assert oc_env.evidencia_envio_portal["usuario_portal_id"] == 901
    assert len(oc_env.evidencia_envio_portal["acuse_sha256"]) == 64


def test_r3_rbac_efectivo_empresa_unidad_y_almacen_por_defecto():
    """R3-5: Alcance de almacen se exige por defecto sin inyectar mock y filtra bandejas."""
    svc, repo = _build_service()  # Sin almacen_scope_checker inyectado!
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-R3-ALM-001"), USER_SOLICITANTE)

    # Revocar acceso del auditor (15) y del solicitante (10) al almacen 10 en el repositorio canonico
    repo.almacenes_denegados_por_usuario.add((15, 10))
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_alm:
        svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)
    assert exc_alm.value.codigo == "ALCANCE_ALMACEN_DENEGADO"

    # Bandejas filtran expedientes de almacenes fuera del alcance del usuario
    band_aud = svc.listar_bandejas(empresa_id=1, unidad_negocio_pk=UNIDAD_PK, current_user=USER_AUDITOR)
    assert len(band_aud["bandejas"]["expedientes"]) == 0

    # Almacen de Empresa 2 usado en Empresa 1 -> rechazado incluso sin restriccion_sucursal
    svc_global = ComprasNativoE2EService(
        repositorio=repo,
        permission_resolver=lambda uid, code: {"permitido": True, "restriccion_sucursal": False},
        consumo_diario_resolver=_consumo_estandar,
    )
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_cross:
        svc_global.crear_pedido(_pedido_canonico_100kg("PED-R3-ALM-CROSS", almacen_id=20), USER_SOLICITANTE)
    assert exc_cross.value.codigo == "ALCANCE_ALMACEN_INCONSISTENTE"


def test_r3_valuacion_canonica_y_conversiones_historicas_congeladas():
    """R3-6: Conversion historica congelada ante cambio de catalogo + USD tipo_cambio + stock negativo + AfectaCostoPromedio."""
    now = datetime.now(timezone.utc)
    nodos_usd = [
        NodoPresupuestoJerarquico(
            nivel="UNIDAD", clave_nivel="INSUMOS", unidad_negocio_pk=UNIDAD_PK, empresa_id=1,
            anio=now.year, mes=now.month, moneda_id=2, moneda_codigo="USD",
            categoria="INSUMOS", subcategoria=None,
            monto_presupuestado_mensual=Decimal("50000.00"), monto_ejecutado_mensual=Decimal("0.00"),
            monto_presupuestado_quincenal=Decimal("25000.00"),
        ),
    ]
    repo = _RepoTransaccionalComprasPersistenteDouble(nodos_presupuesto=nodos_usd)
    svc, _ = _build_service(repo)

    # Stock previo negativo (-10 KG a $999) NO debe corromper el nuevo costo promedio
    repo.existencias[(1, 10, 102, 202)] = ExistenciaInventarioRecord(
        empresa_id=1, sucursal_id=1, almacen_id=10, producto_id=102, presentacion_producto_id=202,
        existencia_actual=Decimal("-10.0000"), costo_promedio=Decimal("999.0000"), ultimo_movimiento_detalle_id=None,
    )

    # 2 CAJAS (factor historico 25 KG/CAJA) x $50 USD con tipo_cambio=20.00 -> $2 USD/KG = $40.00 MXN/KG base
    ped, _ = svc.crear_pedido(
        _pedido_canonico_100kg(
            "PED-R3-USD-CONV",
            moneda_id=2,
            tipo_cambio=Decimal("20.0000"),
            lineas=[
                LineaPedidoCreate(
                    producto_id=102, presentacion_producto_id=202, unidad_medida="CAJA",
                    cantidad=Decimal("2"), precio_estimado=Decimal("50"),
                )
            ],
        ),
        USER_SOLICITANTE,
    )
    aud = svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)
    aut = svc.resolver_autorizacion_pedido(ped.pedido_compra_id, ResolverAutorizacionPedidoRequest(row_ver_esperado=aud.pedido.row_ver, aprobar=True), USER_AUTORIZADOR)
    oc, _ = svc.emitir_orden_compra(
        EmitirOrdenCompraRequest(pedido_compra_id=aut.pedido_compra_id, row_ver_pedido_esperado=aut.row_ver, idempotency_key="OC-R3-USD-CONV"),
        USER_COMPRADOR,
    )

    # Mutar el catalogo maestro de presentaciones (25 -> 50 KG/CAJA) DESPUES de emitir la OC
    repo.presentaciones[202] = PresentacionProductoInfo(
        presentacion_producto_id=202, producto_id=102, codigo_presentacion="CAJA-50KG",
        nombre_presentacion="Caja Editada 50 KG", unidad_presentacion="CAJA",
        factor_conversion_inventario=Decimal("50.0000"), es_presentacion_compra=True, activo=True,
    )

    # Recepcion parcial de 1 CAJA conserva factor historico 25 KG y valua en moneda base ($40.00/KG)
    res1 = svc.registrar_recepcion_parcial(
        RegistrarRecepcionParcialRequest(
            orden_compra_id=oc.orden_compra_id, row_ver_orden_esperado=oc.row_ver,
            idempotency_key="REC-R3-USD-1",
            lineas=[LineaRecepcionInput(orden_detalle_id=oc.lineas[0].detalle_orden_compra_id, cantidad_recibida=Decimal("1"))],
        ),
        USER_ALMACENISTA,
    )
    assert res1.movimiento_inventario.detalles[0]["cantidad"] == Decimal("25.0000")
    assert res1.movimiento_inventario.detalles[0]["costo_unitario"] == Decimal("40.0000")
    assert res1.existencias_actualizadas[0].existencia_actual == Decimal("15.0000")
    assert res1.existencias_actualizadas[0].costo_promedio == Decimal("40.0000")

    # Si AfectaCostoPromedio=False, la segunda recepcion suma existencia pero conserva costo promedio anterior
    repo.tipos_movimiento[TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO] = TipoMovimientoCatalogInfo(
        tipo_movimiento_id=1, codigo=TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO,
        descripcion="Entrada sin recalculo", naturaleza="ENTRADA", afecta_costo_promedio=False, activo=True,
    )
    res2 = svc.registrar_recepcion_parcial(
        RegistrarRecepcionParcialRequest(
            orden_compra_id=res1.orden.orden_compra_id, row_ver_orden_esperado=res1.orden.row_ver,
            idempotency_key="REC-R3-USD-2",
            lineas=[LineaRecepcionInput(orden_detalle_id=res1.orden.lineas[0].detalle_orden_compra_id, cantidad_recibida=Decimal("1"))],
        ),
        USER_ALMACENISTA,
    )
    assert res2.existencias_actualizadas[0].existencia_actual == Decimal("40.0000")
    assert res2.existencias_actualizadas[0].costo_promedio == Decimal("40.0000")


def test_reposicion_canonica_informativa_reutiliza_motor_frente3(monkeypatch):
    svc, repo = _build_service()
    monkeypatch.setattr(repo, "obtener_en_transito", lambda **_: Decimal("30"))
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-REPOSICION-001"), USER_SOLICITANTE)
    aud = svc.auditar_y_evaluar_presupuesto(
        ped.pedido_compra_id,
        AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver, dias_cobertura_objetivo=10, lead_time_dias=2),
        USER_AUDITOR,
    )
    reposicion = aud.pedido.auditoria_detalle["cobertura"][0]["reposicion_canonica"]
    assert reposicion["fuente"] == "policy_rules.evaluar_politica_compra"
    assert reposicion["alcance"] == "INFORMATIVA_POR_LINEA_NO_AUTORIZA"
    assert Decimal(reposicion["cantidad_sugerida_base"]) == Decimal("270")
    assert Decimal(reposicion["punto_reorden_base"]) == Decimal("50")
    assert Decimal(reposicion["demanda_objetivo_base"]) == Decimal("300")
    assert reposicion["lead_time_dias"] == 2
    assert reposicion["dias_cobertura"] == 10
    assert aud.pedido.estatus_id == EstatusPedidoCompra.POR_AUTORIZAR
    assert aud.pedido.lineas[0].cantidad == Decimal("100")
    assert not repo.ordenes


def test_r3_integracion_efectiva_frente3_fail_closed():
    """R3-7: Integracion efectiva FRENTE3 rechaza justificacion libre, autoaprobacion, wildcard y expiradas."""
    svc, repo = _build_service()
    ped, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-R3-F3-001"), USER_SOLICITANTE)

    # 1. Justificacion textual libre (>= 8 chars) -> rechazada fail-closed por FRENTE3
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_str:
        svc.auditar_y_evaluar_presupuesto(
            ped.pedido_compra_id,
            AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver, dias_cobertura_objetivo=15),
            USER_AUDITOR,
            excepciones=["Justificacion libre de mas de ocho caracteres"],
        )
    assert exc_str.value.codigo == "EXCEPCION_JUSTIFICACION_NO_ES_AUTORIZACION"

    # 2. ExcepcionPoliticaCompra sin RegistroAutorizacionCanonicaSQL -> rechazada fail-closed
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_noreg:
        svc.auditar_y_evaluar_presupuesto(
            ped.pedido_compra_id,
            AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver, dias_cobertura_objetivo=15),
            USER_AUDITOR,
            excepciones=[
                ExcepcionPoliticaCompra(
                    autorizacion_ref="FAKE-001", tipo="COBERTURA_MAYOR_10_DIAS",
                    solicitante_usuario_id=10, autorizador_usuario_id=20, motivo="Sin respaldo SQL",
                )
            ],
        )
    assert exc_noreg.value.codigo == "EXCEPCION_AUTORIZACION_CANONICA_REQUERIDA"

    # 3. Autoaprobacion y permiso wildcard '*' -> rechazados por FRENTE3
    reg_auto = _build_frente3_autorizacion_sql(
        autorizacion_id=9201, pedido=ped, tipo_excepcion="COBERTURA_MAYOR_10_DIAS",
        autorizador_id=10, dias_cobertura_autorizados=15,
    )
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_auto:
        svc.auditar_y_evaluar_presupuesto(
            ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver, dias_cobertura_objetivo=15),
            USER_AUDITOR, excepciones=[reg_auto],
        )
    assert exc_auto.value.codigo == "EXCEPCION_AUTOAPROBACION_PROHIBIDA"

    reg_wild = _build_frente3_autorizacion_sql(
        autorizacion_id=9202, pedido=ped, tipo_excepcion="COBERTURA_MAYOR_10_DIAS",
        permisos_autorizador=("*",), dias_cobertura_autorizados=15,
    )
    with pytest.raises(ErrorPoliticaComprasNativo) as exc_wild:
        svc.auditar_y_evaluar_presupuesto(
            ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver, dias_cobertura_objetivo=15),
            USER_AUDITOR, excepciones=[reg_wild],
        )
    assert exc_wild.value.codigo == "AUTORIZADOR_WILDCARD_PROHIBIDO"

    # 4. Autorizacion canonica FRENTE3 valida -> aprobada con traza SHA-256 determinista
    reg_ok = _build_frente3_autorizacion_sql(
        autorizacion_id=9203, pedido=ped, tipo_excepcion="COBERTURA_MAYOR_10_DIAS", dias_cobertura_autorizados=15,
    )
    aud = svc.auditar_y_evaluar_presupuesto(
        ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver, dias_cobertura_objetivo=15),
        USER_AUDITOR, excepciones=[reg_ok],
    )
    assert aud.cobertura_ok is True
    assert "FRENTE3:policy_rules.evaluar_politica_compra" in aud.servicios_integrados
    trazas = aud.pedido.auditoria_detalle["frente3_trazas_autorizacion"]
    assert len(trazas) == 1
    assert trazas[0]["folio_autorizacion"] == "AUT-F3-9203"
    assert len(trazas[0]["traza_sha256"]) == 64


def test_r3_concurrencia_multihilo_presupuesto_multiempresa_y_recepciones():
    """R3-8: Dos unidades compitiendo concurrentemente por techo EMPRESA + recepciones parciales simultaneas."""
    now = datetime.now(timezone.utc)
    unidad2_pk = "33333333-3333-3333-3333-333333333333"
    nodos = [
        NodoPresupuestoJerarquico(
            nivel="UNIDAD", clave_nivel="INSUMOS", unidad_negocio_pk=UNIDAD_PK, empresa_id=1,
            anio=now.year, mes=now.month, moneda_id=1, moneda_codigo="MXN",
            categoria="INSUMOS", subcategoria=None,
            monto_presupuestado_mensual=Decimal("100000.00"), monto_ejecutado_mensual=Decimal("0.00"),
            monto_presupuestado_quincenal=Decimal("50000.00"),
        ),
        NodoPresupuestoJerarquico(
            nivel="UNIDAD", clave_nivel="INSUMOS", unidad_negocio_pk=unidad2_pk, empresa_id=1,
            anio=now.year, mes=now.month, moneda_id=1, moneda_codigo="MXN",
            categoria="INSUMOS", subcategoria=None,
            monto_presupuestado_mensual=Decimal("100000.00"), monto_ejecutado_mensual=Decimal("0.00"),
            monto_presupuestado_quincenal=Decimal("50000.00"),
        ),
        NodoPresupuestoJerarquico(
            nivel="EMPRESA", clave_nivel="EMPRESA:1", unidad_negocio_pk=None, empresa_id=1,
            anio=now.year, mes=now.month, moneda_id=1, moneda_codigo="MXN",
            categoria="EMPRESA", subcategoria=None,
            monto_presupuestado_mensual=Decimal("90000.00"), monto_ejecutado_mensual=Decimal("0.00"),
            monto_presupuestado_quincenal=Decimal("45000.00"),
        ),
    ]
    repo = _RepoTransaccionalComprasPersistenteDouble(nodos_presupuesto=nodos)
    svc = ComprasNativoE2EService(
        repositorio=repo,
        permission_resolver=_perm_resolver,
        scope_checker=lambda uid, emp, unid: emp == 1 and unid.casefold() in {UNIDAD_PK.casefold(), unidad2_pk.casefold()},
        consumo_diario_resolver=_consumo_estandar,
    )
    p1, _ = svc.crear_pedido(_pedido_canonico_100kg("PED-R3-CONC-U1"), USER_SOLICITANTE)
    p2, _ = svc.crear_pedido(
        _pedido_canonico_100kg("PED-R3-CONC-U2", unidad_negocio_pk=unidad2_pk, sucursal_id=3, almacen_id=12),
        USER_SOLICITANTE,
    )

    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def _run_aud(ped: PedidoCompraRecord):
        barrier.wait()
        try:
            svc.auditar_y_evaluar_presupuesto(ped.pedido_compra_id, AuditoriaPresupuestoRequest(row_ver_esperado=ped.row_ver), USER_AUDITOR)
            outcomes.append("OK")
        except ErrorPoliticaComprasNativo:
            outcomes.append("BLOCKED")

    t1 = threading.Thread(target=_run_aud, args=(p1,))
    t2 = threading.Thread(target=_run_aud, args=(p2,))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert sorted(outcomes) == ["BLOCKED", "OK"]

    # Ahora probar 2 hilos compitiendo simultaneamente por recepcion parcial sobre la misma OC (row_ver identico)
    ganador = repo.obtener_pedido_por_id(p1.pedido_compra_id)
    if ganador.estatus_id != EstatusPedidoCompra.POR_AUTORIZAR:
        ganador = repo.obtener_pedido_por_id(p2.pedido_compra_id)
    aut = svc.resolver_autorizacion_pedido(ganador.pedido_compra_id, ResolverAutorizacionPedidoRequest(row_ver_esperado=ganador.row_ver, aprobar=True), USER_AUTORIZADOR)
    oc, _ = svc.emitir_orden_compra(
        EmitirOrdenCompraRequest(pedido_compra_id=aut.pedido_compra_id, row_ver_pedido_esperado=aut.row_ver, idempotency_key="OC-R3-CONC-REC"),
        USER_COMPRADOR,
    )

    barrier_rec = threading.Barrier(2)
    rec_outcomes: list[str] = []

    def _run_rec(key_suffix: str):
        barrier_rec.wait()
        try:
            svc.registrar_recepcion_parcial(
                RegistrarRecepcionParcialRequest(
                    orden_compra_id=oc.orden_compra_id,
                    row_ver_orden_esperado=oc.row_ver,
                    idempotency_key=f"REC-R3-CONC-{key_suffix}",
                    lineas=[LineaRecepcionInput(orden_detalle_id=oc.lineas[0].detalle_orden_compra_id, cantidad_recibida=Decimal("60"))],
                ),
                USER_ALMACENISTA,
            )
            rec_outcomes.append("OK")
        except (ConflictoConcurrenciaRowVerError, ErrorDominioComprasNativo):
            rec_outcomes.append("CONFLICT")

    r1 = threading.Thread(target=_run_rec, args=("A",))
    r2 = threading.Thread(target=_run_rec, args=("B",))
    r1.start(); r2.start(); r1.join(); r2.join()
    assert sorted(rec_outcomes) == ["CONFLICT", "OK"]
    assert len(repo.recepciones) == 1
    assert len(repo.movimientos) == 1
