"""Contratos tipados P0-R3 para el flujo nativo E2E de COMPRAS.

Flujo canonico soportado sobre tablas SQL fisicas verificadas (0 DDL):
  CATALOGOS -> PEDIDO -> AUDITORIA (ConsumoRecetaService + AutomatizacionComprasService + FRENTE3)
  -> PRESUPUESTO JERARQUICO MULTIEMPRESA -> AUTORIZACION SQL FAIL-CLOSED (Usuario_Autorizaciones)
  -> ORDEN DE COMPRA -> ENVIO PORTAL PROVEEDORES (con acuse verificado)
  -> RECEPCION PARCIAL -> MOVIMIENTO DE INVENTARIO + VALUACION CANONICA (+ CANCELACION / RECUPERACION / TRAZABILIDAD SQL)

Invariantes R3:
- Cero identificadores tecnicos, monedas, estatus ni tipos de movimiento hardcodeados (resolucion canonica DB-driven).
- Jerarquia presupuestal completa con consolidacion multiempresa y flexibilidad controlada bajo techos obligatorios.
- Idempotencia persistente con fingerprint SHA-256 completo y alcance empresa/unidad/usuario/operacion;
  el folio de recepcion NUNCA se confunde con idempotency_key.
- Trazabilidad persistida en SQL (dbo.Operativo_BitacoraCompras), sin estado en memoria como fuente operativa.
- Autorizaciones SQL fail-closed e integracion efectiva de FRENTE3 (policy_rules).
- Validacion real de acuses del Portal de Proveedores (dbo.Proveedor_UsuariosPortal + dbo.Operativo_Notificaciones_Queue).
- RBAC diferenciado y efectivo por empresa, unidad y almacen (nunca inferido desde permisos COMPRAS_FACT_*).
- Valuacion canonica en moneda base (AfectaCostoPromedio, tipo_cambio, stock <= 0) y conversiones historicas congeladas.
- NO toca Tablajeria (delegada via HO-COMPRAS-TABLAJERIA-34B9E128B526AB35).
- NO usa MongoDB ni conexiones LIVE operativas.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from enum import IntEnum
from typing import Any, Mapping, Optional

from pydantic import BaseModel, Field, field_validator


CERTIFICACION_ALCANCE_DISCLAIMER = (
    "Las pruebas unitarias, de contrato o con dobles en memoria no acreditan "
    "persistencia SQL real ni certificacion funcional o UX final. "
    "La certificacion efectiva requiere ambiente SQL DEV aislado, RBAC real, "
    "navegador real multiusuario y consentimiento especifico."
)


def q2(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("NUMERIC_BOOL_NOT_ALLOWED")
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def q4(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("NUMERIC_BOOL_NOT_ALLOWED")
    return Decimal(str(value)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


class EstatusPedidoCompra(IntEnum):
    """Catalogo exacto dbo.Compras_PedidosEstatus."""

    BORRADOR = 1
    POR_AUTORIZAR = 2
    AUTORIZADO = 3
    RECHAZADO = 4
    ATENDIDO_PARCIAL = 5
    ATENDIDO_TOTAL = 6
    CANCELADO = 7
    CERRADO = 8


class EstatusOrdenCompra(IntEnum):
    """Catalogo exacto dbo.Compras_OrdenesEstatus."""

    BORRADOR = 1
    POR_AUTORIZAR = 2
    AUTORIZADA = 3
    ENVIADA = 4
    SURTIDO_PARCIAL = 5
    SURTIDA_TOTAL = 6
    CANCELADA = 7
    CERRADA = 8


class EstatusRecepcionCompra(IntEnum):
    """Catalogo exacto dbo.Compras_RecepcionesEstatus."""

    BORRADOR = 1
    RECIBIDA = 2
    PARCIAL = 3
    CONCLUIDA = 4
    CANCELADA = 5
    CON_INCIDENTES = 6


TIPO_MOVIMIENTO_ENTRADA_COMPRA_CODIGO = "ENTRADA_COMPRA"
TIPO_MOVIMIENTO_ENTRADA_COMPRA_ID = 1  # dbo.Inventario_TipoMovimiento Codigo='ENTRADA_COMPRA'
AUTORIZACION_TIPO_COMPRAS_OC = "AUT_COMPRA_OC"
PRIORIDADES_VALIDAS = frozenset({"URGENTE", "ALTA", "MEDIA", "BAJA"})
CANALES_ENVIO_PORTAL_VALIDOS = frozenset({"PORTAL_PROVEEDORES"})
DEFAULT_DIAS_COBERTURA_MAX = 10
DEFAULT_LEAD_TIME_DIAS = 2

NIVELES_JERARQUIA_PRESUPUESTO: tuple[str, ...] = (
    "PRODUCTO",
    "SUBFAMILIA",
    "FAMILIA",
    "GRUPO",
    "UNIDAD",
    "EMPRESA",
    "GENERAL",
)


# ---------------------------------------------------------------------------
# Catalogos maestros verificados desde SQL (solo lectura)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProductoCatalogoInfo:
    producto_id: int
    codigo_producto: str
    nombre_producto: str
    permite_compra: bool
    es_inventariable: bool
    unidad_compra: str
    unidad_inventario: str
    activo: bool
    familia_id: Optional[int] = None
    familia_nombre: Optional[str] = None
    subfamilia_id: Optional[int] = None
    subfamilia_nombre: Optional[str] = None
    grupo_id: Optional[int] = None
    grupo_nombre: Optional[str] = None


@dataclass(frozen=True)
class PresentacionProductoInfo:
    presentacion_producto_id: int
    producto_id: int
    codigo_presentacion: str
    nombre_presentacion: str
    unidad_presentacion: str
    factor_conversion_inventario: Decimal
    es_presentacion_compra: bool
    activo: bool


@dataclass(frozen=True)
class AlmacenInfo:
    almacen_id: int
    empresa_id: int
    sucursal_id: int
    unidad_negocio_pk: str
    codigo_almacen: str
    nombre_almacen: str
    permite_compras: bool
    activo: bool


@dataclass(frozen=True)
class ProveedorInfo:
    proveedor_id: int
    codigo_proveedor: str
    razon_social: str
    rfc: str
    estatus_proveedor_id: int
    dias_credito: int
    limite_credito: Optional[Decimal]
    activo: bool
    empresa_id: Optional[int] = None


@dataclass(frozen=True)
class MonedaCatalogInfo:
    moneda_id: int
    codigo: str
    descripcion: str
    activo: bool


@dataclass(frozen=True)
class EstatusCatalogInfo:
    estatus_id: int
    descripcion: str
    activo: bool


@dataclass(frozen=True)
class TipoMovimientoCatalogInfo:
    tipo_movimiento_id: int
    codigo: str
    descripcion: str
    naturaleza: str
    afecta_costo_promedio: bool
    activo: bool


@dataclass(frozen=True)
class CategoriaPresupuestoCatalogInfo:
    categoria: str
    subcategoria: Optional[str]
    moneda_id: int
    moneda_codigo: str
    anio: int
    mes: int
    nivel: str = "UNIDAD"


# ---------------------------------------------------------------------------
# Presupuesto jerarquico (dbo.Finanzas_Presupuestos + reservas + compromisos)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NodoPresupuestoJerarquico:
    """Nodo evaluado dentro de la jerarquia presupuestal de Finanzas."""

    nivel: str  # PRODUCTO | SUBFAMILIA | FAMILIA | GRUPO | UNIDAD | EMPRESA | GENERAL
    clave_nivel: str
    unidad_negocio_pk: Optional[str]
    empresa_id: Optional[int]
    anio: int
    mes: int
    moneda_id: int
    moneda_codigo: str
    categoria: str
    subcategoria: Optional[str]
    monto_presupuestado_mensual: Decimal
    monto_ejecutado_mensual: Decimal
    monto_reservado_pedidos: Decimal = Decimal("0.00")
    monto_comprometido_ordenes: Decimal = Decimal("0.00")
    monto_presupuestado_quincenal: Optional[Decimal] = None
    monto_ejecutado_quincenal: Decimal = Decimal("0.00")
    es_obligatorio: bool = True
    permite_flexibilidad: bool = False
    fuente: str = "dbo.Finanzas_Presupuestos"

    @property
    def limite_quincenal(self) -> Decimal:
        if self.monto_presupuestado_quincenal is not None:
            return q2(self.monto_presupuestado_quincenal)
        return q2(self.monto_presupuestado_mensual / Decimal("2"))

    @property
    def monto_comprometido_total(self) -> Decimal:
        return q2(self.monto_reservado_pedidos + self.monto_comprometido_ordenes)

    @property
    def disponible_mensual(self) -> Decimal:
        return q2(
            self.monto_presupuestado_mensual
            - self.monto_ejecutado_mensual
            - self.monto_comprometido_total
        )

    @property
    def disponible_quincenal(self) -> Decimal:
        return q2(
            self.limite_quincenal
            - self.monto_ejecutado_quincenal
            - self.monto_comprometido_total
        )

    def semaforo_para_monto(self, monto_nuevo: Decimal) -> str:
        """Semaforo de sobrecompromiso al incorporar `monto_nuevo`."""
        nuevo = q2(monto_nuevo)
        if nuevo > self.disponible_mensual or nuevo > self.disponible_quincenal:
            return "ROJO"
        restante_m = self.disponible_mensual - nuevo
        umbral_alerta = q2(self.monto_presupuestado_mensual * Decimal("0.15"))
        if self.monto_presupuestado_mensual > 0 and restante_m <= umbral_alerta:
            return "AMARILLO"
        return "VERDE"


@dataclass(frozen=True)
class EvaluacionPresupuestoJerarquico:
    """Resultado consolidado de evaluar todos los niveles jerarquicos aplicables."""

    aprobado: bool
    anio: int
    mes: int
    moneda_id: int
    monto_evaluado: Decimal
    semaforo: str
    nodos: tuple[NodoPresupuestoJerarquico, ...]
    bloqueos: tuple[str, ...] = ()
    nivel_bloqueante: Optional[str] = None
    flexibilidades_aplicadas: tuple[str, ...] = ()
    excepciones_aplicadas: tuple[str, ...] = ()

    @property
    def disponible_mensual_efectivo(self) -> Optional[Decimal]:
        if not self.nodos:
            return None
        return min(n.disponible_mensual for n in self.nodos)

    @property
    def disponible_quincenal_efectivo(self) -> Optional[Decimal]:
        if not self.nodos:
            return None
        return min(n.disponible_quincenal for n in self.nodos)


# Alias de compatibilidad contractual sobre el snapshot principal
PresupuestoJerarquicoSnapshot = NodoPresupuestoJerarquico


# ---------------------------------------------------------------------------
# Consumo canonico y cobertura (fail-closed ante ausencia de datos)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConsumoDiarioResuelto:
    """Resultado canonico de consumo diario: distingue cero real vs dato no disponible."""

    producto_id: int
    dato_disponible: bool
    consumo_diario_base: Optional[Decimal]
    fuente: str  # CONSUMO_RECETA_SERVICE | AUTOMATIZACION_COMPRAS_SERVICE | CONSUMO_ACREDITADO_CERO | NO_DISPONIBLE
    detalle: str = ""


@dataclass(frozen=True)
class CoberturaInventarioInput:
    """Datos de inventario y consumo canonico (ConsumoRecetaService + Inventario_Existencias)."""

    producto_id: int
    existencia_actual_base: Decimal
    en_transito_base: Decimal
    consumo: ConsumoDiarioResuelto
    dias_cobertura_objetivo: int = DEFAULT_DIAS_COBERTURA_MAX
    lead_time_dias: int = DEFAULT_LEAD_TIME_DIAS


@dataclass(frozen=True)
class ExcepcionPoliticaCompra:
    autorizacion_ref: str
    tipo: str  # COBERTURA_EXCEDIDA | COBERTURA_MAYOR_10_DIAS | SOBREPRESUPUESTO | CERO_CONSUMO_EXCEPCIONAL | FLETE_EXTRAORDINARIO
    solicitante_usuario_id: int
    autorizador_usuario_id: int
    motivo: str
    vigente_hasta_utc: Optional[datetime] = None
    monto_adicional_autorizado: Optional[Decimal] = None
    dias_cobertura_autorizados: Optional[int] = None
    autorizacion_id: Optional[int] = None
    registro_sql: Optional[Any] = None


@dataclass(frozen=True)
class AcusePortalProveedorVerificado:
    """Acuse verificable de entrega al Portal de Proveedores (fail-closed)."""

    acuse_referencia: str
    orden_compra_id: int
    folio_orden: str
    proveedor_id: int
    usuario_portal_id: int
    destino_notificacion: str
    canal_envio: str
    estado_entrega: str
    acuse_sha256: str
    verificado_en_utc: datetime
    fuente: str = "dbo.Operativo_Notificaciones_Queue+dbo.Proveedor_UsuariosPortal"


# ---------------------------------------------------------------------------
# Idempotencia persistente (separada de folios operativos)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RegistroIdempotenciaCompra:
    operacion: str  # CREAR_PEDIDO | EMITIR_ORDEN | REGISTRAR_RECEPCION
    idempotency_key: str
    empresa_id: int
    unidad_negocio_pk: str
    actor_usuario_id: int
    payload_fingerprint: str  # SHA-256 hex completo (64 chars)
    entidad_tipo: str
    entidad_id: int
    folio: str
    created_at_utc: datetime
    response_snapshot: Mapping[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Payloads de entrada (API / Servicio) — sin IDs ni unidades hardcodeadas
# ---------------------------------------------------------------------------


class LineaPedidoCreate(BaseModel):
    producto_id: int = Field(gt=0)
    presentacion_producto_id: Optional[int] = Field(default=None, gt=0)
    unidad_medida: str = Field(min_length=1, max_length=32)
    cantidad: Decimal = Field(gt=0)
    precio_estimado: Decimal = Field(ge=0)
    descuento_porcentaje: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    tasa_impuesto: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    fecha_necesaria: Optional[date] = None
    observaciones: Optional[str] = Field(default=None, max_length=500)


class PedidoCompraCreate(BaseModel):
    empresa_id: int = Field(gt=0)
    unidad_negocio_pk: str = Field(min_length=1, max_length=64)
    sucursal_id: int = Field(gt=0)
    almacen_id: int = Field(gt=0)
    proveedor_sugerido_id: int = Field(gt=0)
    motivo_compra: str = Field(min_length=5, max_length=500)
    prioridad: str = Field(default="MEDIA")
    categoria_presupuesto: str = Field(min_length=2, max_length=100)
    subcategoria_presupuesto: Optional[str] = Field(default=None, max_length=100)
    fecha_requerida: Optional[date] = None
    periodo_anio: Optional[int] = Field(default=None, ge=2020, le=2100)
    periodo_mes: Optional[int] = Field(default=None, ge=1, le=12)
    centro_costo: Optional[str] = Field(default=None, max_length=50)
    proyecto: Optional[str] = Field(default=None, max_length=100)
    observaciones: Optional[str] = Field(default=None, max_length=1000)
    moneda_id: int = Field(gt=0)
    tipo_cambio: Decimal = Field(default=Decimal("1.0000"), gt=0)
    idempotency_key: str = Field(min_length=8, max_length=120)
    lineas: list[LineaPedidoCreate] = Field(min_length=1)

    @field_validator("prioridad")
    @classmethod
    def _val_prioridad(cls, value: str) -> str:
        clean = str(value or "").strip().upper()
        if clean not in PRIORIDADES_VALIDAS:
            raise ValueError(f"PRIORIDAD_INVALIDA:{clean}")
        return clean

    @field_validator("categoria_presupuesto")
    @classmethod
    def _val_categoria(cls, value: str) -> str:
        clean = str(value or "").strip().upper()
        if not clean:
            raise ValueError("CATEGORIA_PRESUPUESTO_REQUERIDA")
        return clean


class AuditoriaPresupuestoRequest(BaseModel):
    row_ver_esperado: str = Field(min_length=2, max_length=32)
    dias_cobertura_objetivo: int = Field(default=DEFAULT_DIAS_COBERTURA_MAX, gt=0, le=90)
    lead_time_dias: int = Field(default=DEFAULT_LEAD_TIME_DIAS, ge=0, le=60)
    periodo_anio: Optional[int] = Field(default=None, ge=2020, le=2100)
    periodo_mes: Optional[int] = Field(default=None, ge=1, le=12)
    enviar_a_autorizacion: bool = True


class ResolverAutorizacionPedidoRequest(BaseModel):
    row_ver_esperado: str = Field(min_length=2, max_length=32)
    aprobar: bool
    comentario: str = Field(default="", max_length=1000)


class EmitirOrdenCompraRequest(BaseModel):
    pedido_compra_id: int = Field(gt=0)
    row_ver_pedido_esperado: str = Field(min_length=2, max_length=32)
    proveedor_id: Optional[int] = Field(default=None, gt=0)
    fecha_entrega_prometida: Optional[date] = None
    observaciones: Optional[str] = Field(default=None, max_length=1000)
    idempotency_key: str = Field(min_length=8, max_length=120)


class EnviarOrdenPortalProveedorRequest(BaseModel):
    row_ver_esperado: str = Field(min_length=2, max_length=32)
    canal_envio: str = Field(default="PORTAL_PROVEEDORES")
    acuse_portal_referencia: str = Field(min_length=6, max_length=120)
    destino_notificacion: str = Field(min_length=3, max_length=160)
    observaciones: Optional[str] = Field(default=None, max_length=500)

    @field_validator("canal_envio")
    @classmethod
    def _val_canal(cls, value: str) -> str:
        clean = str(value or "").strip().upper()
        if clean not in CANALES_ENVIO_PORTAL_VALIDOS:
            raise ValueError(f"CANAL_ENVIO_NO_AUTORIZADO:{clean}")
        return clean


class LineaRecepcionInput(BaseModel):
    orden_detalle_id: int = Field(gt=0)
    cantidad_recibida: Decimal = Field(gt=0)
    cantidad_rechazada: Decimal = Field(default=Decimal("0"), ge=0)
    lote: Optional[str] = Field(default=None, max_length=64)
    fecha_caducidad: Optional[date] = None
    observaciones: Optional[str] = Field(default=None, max_length=500)


class RegistrarRecepcionParcialRequest(BaseModel):
    orden_compra_id: int = Field(gt=0)
    row_ver_orden_esperado: str = Field(min_length=2, max_length=32)
    documento_proveedor: Optional[str] = Field(default=None, max_length=50)
    fecha_documento_proveedor: Optional[date] = None
    observaciones: Optional[str] = Field(default=None, max_length=1000)
    idempotency_key: str = Field(min_length=8, max_length=120)
    lineas: list[LineaRecepcionInput] = Field(min_length=1)


class CancelarDocumentoRequest(BaseModel):
    row_ver_esperado: str = Field(min_length=2, max_length=32)
    motivo: str = Field(min_length=5, max_length=500)


class AjusteLineaPedidoInput(BaseModel):
    detalle_pedido_compra_id: int = Field(gt=0)
    cantidad: Optional[Decimal] = Field(default=None, gt=0)
    precio_estimado: Optional[Decimal] = Field(default=None, ge=0)
    descuento_porcentaje: Optional[Decimal] = Field(default=None, ge=0, le=100)
    observaciones: Optional[str] = Field(default=None, max_length=500)


class RecuperarPedidoRechazadoRequest(BaseModel):
    row_ver_esperado: str = Field(min_length=2, max_length=32)
    motivo_ajuste: str = Field(min_length=5, max_length=500)
    nueva_cantidad_por_detalle: dict[int, Decimal] = Field(default_factory=dict)
    ajustes_lineas: list[AjusteLineaPedidoInput] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Entidades de dominio persistidas
# ---------------------------------------------------------------------------


@dataclass
class LineaPedidoRecord:
    detalle_pedido_compra_id: int
    pedido_compra_id: int
    renglon: int
    producto_id: int
    presentacion_producto_id: Optional[int]
    unidad_medida: str
    factor_conversion_inventario: Decimal
    cantidad: Decimal
    cantidad_atendida: Decimal
    cantidad_cancelada: Decimal
    precio_estimado: Decimal
    descuento_porcentaje: Decimal = Decimal("0")
    tasa_impuesto: Decimal = Decimal("0")
    observaciones: Optional[str] = None
    row_ver: str = "0x0000000000000001"
    codigo_producto: str = ""
    nombre_producto: str = ""
    unidad_inventario: str = ""

    @property
    def cantidad_pendiente(self) -> Decimal:
        return q4(self.cantidad - self.cantidad_atendida - self.cantidad_cancelada)

    @property
    def precio_unitario_neto(self) -> Decimal:
        return q4(self.precio_estimado * (Decimal("1") - self.descuento_porcentaje / Decimal("100")))

    @property
    def subtotal_linea(self) -> Decimal:
        bruto = self.cantidad * self.precio_estimado
        desc = bruto * (self.descuento_porcentaje / Decimal("100"))
        return q2(bruto - desc)

    @property
    def impuesto_importe(self) -> Decimal:
        return q2(self.subtotal_linea * (self.tasa_impuesto / Decimal("100")))

    @property
    def total_linea(self) -> Decimal:
        return q2(self.subtotal_linea + self.impuesto_importe)


@dataclass
class PedidoCompraRecord:
    pedido_compra_id: int
    folio_pedido: str
    empresa_id: int
    unidad_negocio_pk: str
    sucursal_id: int
    almacen_id: int
    solicitante_usuario_id: int
    proveedor_sugerido_id: int
    motivo_compra: str
    prioridad: str
    categoria_presupuesto: str
    subcategoria_presupuesto: Optional[str]
    estatus_id: EstatusPedidoCompra
    requiere_autorizacion: bool
    autorizacion_id: Optional[int]
    subtotal: Decimal
    descuento_total: Decimal
    impuesto_total: Decimal
    total: Decimal
    moneda_id: int
    tipo_cambio: Decimal
    idempotency_key: str
    payload_fingerprint: str
    row_ver: str
    created_at_utc: datetime
    periodo_anio: Optional[int] = None
    periodo_mes: Optional[int] = None
    comprador_usuario_id: Optional[int] = None
    autorizador_usuario_id: Optional[int] = None
    auditor_usuario_id: Optional[int] = None
    observaciones: Optional[str] = None
    almacen_nombre: str = ""
    proveedor_nombre: str = ""
    moneda_codigo: str = ""
    auditoria_cobertura_ok: bool = False
    auditoria_presupuesto_ok: bool = False
    auditoria_detalle: dict[str, Any] = field(default_factory=dict)
    lineas: list[LineaPedidoRecord] = field(default_factory=list)


@dataclass
class LineaOrdenRecord:
    detalle_orden_compra_id: int
    orden_compra_id: int
    pedido_detalle_compra_id: Optional[int]
    renglon: int
    producto_id: int
    presentacion_producto_id: Optional[int]
    unidad_medida: str
    factor_conversion_inventario: Decimal
    cantidad: Decimal
    cantidad_recibida: Decimal
    cantidad_cancelada: Decimal
    precio_unitario: Decimal
    descuento_porcentaje: Decimal = Decimal("0")
    tasa_impuesto: Decimal = Decimal("0")
    row_ver: str = "0x0000000000000001"
    codigo_producto: str = ""
    nombre_producto: str = ""
    unidad_inventario: str = ""

    @property
    def cantidad_pendiente(self) -> Decimal:
        return q4(self.cantidad - self.cantidad_recibida - self.cantidad_cancelada)

    @property
    def precio_unitario_neto(self) -> Decimal:
        return q4(self.precio_unitario * (Decimal("1") - self.descuento_porcentaje / Decimal("100")))

    @property
    def subtotal_linea(self) -> Decimal:
        bruto = self.cantidad * self.precio_unitario
        desc = bruto * (self.descuento_porcentaje / Decimal("100"))
        return q2(bruto - desc)

    @property
    def impuesto_linea(self) -> Decimal:
        return q2(self.subtotal_linea * (self.tasa_impuesto / Decimal("100")))

    @property
    def total_linea(self) -> Decimal:
        return q2(self.subtotal_linea + self.impuesto_linea)

    @property
    def valor_recibido(self) -> Decimal:
        sub_rec = q2(self.cantidad_recibida * self.precio_unitario_neto)
        imp_rec = q2(sub_rec * (self.tasa_impuesto / Decimal("100")))
        return q2(sub_rec + imp_rec)

    @property
    def compromiso_pendiente(self) -> Decimal:
        sub_pend = q2(self.cantidad_pendiente * self.precio_unitario_neto)
        imp_pend = q2(sub_pend * (self.tasa_impuesto / Decimal("100")))
        return q2(sub_pend + imp_pend)


@dataclass
class OrdenCompraRecord:
    orden_compra_id: int
    folio_orden: str
    pedido_compra_id: int
    empresa_id: int
    unidad_negocio_pk: str
    sucursal_id: int
    almacen_id: int
    proveedor_id: int
    comprador_usuario_id: int
    solicitante_usuario_id: int
    autorizacion_id: Optional[int]
    estatus_id: EstatusOrdenCompra
    subtotal: Decimal
    descuento_total: Decimal
    impuesto_total: Decimal
    total: Decimal
    moneda_id: int
    tipo_cambio: Decimal
    idempotency_key: str
    payload_fingerprint: str
    row_ver: str
    created_at_utc: datetime
    observaciones: Optional[str] = None
    almacen_nombre: str = ""
    proveedor_nombre: str = ""
    moneda_codigo: str = ""
    evidencia_envio_portal: Optional[dict[str, Any]] = None
    fecha_envio_portal_utc: Optional[datetime] = None
    lineas: list[LineaOrdenRecord] = field(default_factory=list)

    @property
    def valor_recibido_total(self) -> Decimal:
        return q2(sum((ln.valor_recibido for ln in self.lineas), Decimal("0")))

    @property
    def compromiso_pendiente_total(self) -> Decimal:
        return q2(sum((ln.compromiso_pendiente for ln in self.lineas), Decimal("0")))


@dataclass
class LineaRecepcionRecord:
    recepcion_detalle_id: int
    recepcion_compra_id: int
    orden_detalle_id: int
    renglon: int
    producto_id: int
    presentacion_producto_id: Optional[int]
    cantidad_esperada: Decimal
    cantidad_recibida: Decimal
    cantidad_rechazada: Decimal
    costo_unitario: Decimal  # Costo unitario neto (descuento aplicado, sin impuesto)
    descuento_porcentaje: Decimal = Decimal("0")
    tasa_impuesto: Decimal = Decimal("0")
    costo_unitario_bruto: Optional[Decimal] = None
    unidad_medida: str = ""
    factor_conversion_inventario: Decimal = Decimal("1.0000")
    tipo_cambio: Decimal = Decimal("1.0000")
    movimiento_detalle_id: Optional[int] = None
    lote: Optional[str] = None
    fecha_caducidad: Optional[date] = None

    @property
    def cantidad_aceptada(self) -> Decimal:
        return q4(self.cantidad_recibida - self.cantidad_rechazada)

    @property
    def cantidad_base_inventario(self) -> Decimal:
        return q4(self.cantidad_aceptada * self.factor_conversion_inventario)

    @property
    def costo_unitario_base(self) -> Decimal:
        if self.factor_conversion_inventario <= 0:
            raise ValueError("FACTOR_CONVERSION_INVALIDO")
        return q4(self.costo_unitario / self.factor_conversion_inventario)

    @property
    def costo_unitario_base_moneda_local(self) -> Decimal:
        if self.tipo_cambio <= 0:
            raise ValueError("TIPO_CAMBIO_INVALIDO")
        return q4(self.costo_unitario_base * self.tipo_cambio)

    @property
    def subtotal_linea(self) -> Decimal:
        return q2(self.cantidad_aceptada * self.costo_unitario)

    @property
    def impuesto_linea(self) -> Decimal:
        return q2(self.subtotal_linea * (self.tasa_impuesto / Decimal("100")))

    @property
    def total_linea(self) -> Decimal:
        return q2(self.subtotal_linea + self.impuesto_linea)


@dataclass
class RecepcionCompraRecord:
    recepcion_compra_id: int
    folio_recepcion: str
    orden_compra_id: int
    empresa_id: int
    unidad_negocio_pk: str
    sucursal_id: int
    almacen_id: int
    proveedor_id: int
    recibio_usuario_id: int
    estatus_id: EstatusRecepcionCompra
    movimiento_inventario_id: Optional[int]
    subtotal: Decimal
    impuesto_total: Decimal
    total: Decimal
    tiene_incidencias: bool
    idempotency_key: str
    payload_fingerprint: str
    created_at_utc: datetime
    descuento_total: Decimal = Decimal("0.00")
    documento_proveedor: Optional[str] = None
    observaciones: Optional[str] = None
    lineas: list[LineaRecepcionRecord] = field(default_factory=list)


@dataclass
class MovimientoInventarioRecord:
    movimiento_id: int
    tipo_movimiento_id: int
    empresa_id: int
    sucursal_id: int
    almacen_id: int
    referencia_tipo: str
    referencia_id: int
    folio_referencia: str
    usuario_id: int
    created_at_utc: datetime
    detalles: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ExistenciaInventarioRecord:
    empresa_id: int
    sucursal_id: int
    almacen_id: int
    producto_id: int
    presentacion_producto_id: Optional[int]
    existencia_actual: Decimal
    costo_promedio: Decimal
    ultimo_movimiento_detalle_id: Optional[int]


@dataclass(frozen=True)
class EventoTrazabilidadCompra:
    timestamp_utc: datetime
    etapa: str
    accion: str
    actor_usuario_id: int
    entidad_tipo: str
    entidad_id: str
    folio: str
    detalle: Mapping[str, Any] = field(default_factory=dict)
    evento_id: Optional[str] = None
    pedido_compra_id: Optional[int] = None
    orden_compra_id: Optional[int] = None
    recepcion_compra_id: Optional[int] = None
    empresa_id: Optional[int] = None
    unidad_negocio_pk: Optional[str] = None
    fuente_bitacora: str = "dbo.Operativo_BitacoraCompras"
