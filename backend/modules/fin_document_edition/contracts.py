"""Contratos G3A-R2 — Motor Universal de Edicion Documental (FIN_DOCUMENT_EDITION).

Diseno desacoplado:
- El motor central es universal (SoftRestaurant, MPro, EDARSAHUB nativo y futuros ERP,
  cualquier tipo documental y campo autorizable via RegistroCapacidadesEdicion).
- La restriccion V1.0 (ENTRADAS POR COMPRAS SoftRestaurant, 5 campos) vive como
  politica de capacidad habilitada (construir_registro_capacidades_v1), nunca como
  limitacion permanente hardcodeada en el motor central.
- Identidad documental canonica completa (empresa, unidad, sucursal, servidor,
  sistema origen, almacen cuando aplique, tipo documental, documento fisico, campo).
- Contratos tipados para autorizacion SQL efectiva, reclamo atomico de ejecucion,
  contexto contable resuelto en servidor e identidad verificada del entorno destino.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Callable, Mapping, Optional, Tuple

from pydantic import BaseModel, Field, field_validator


class SistemaOrigenDocumento(str, Enum):
    """Codigos canonicos conocidos de sistemas origen (extensible por registro)."""

    SOFTRESTAURANT = "SOFTRESTAURANT"
    MPRO = "MPRO"
    EDARSAHUB_NATIVO = "EDARSAHUB_NATIVO"


class TipoDocumentoEditable(str, Enum):
    """Tipos documentales canonicos (extensible por registro de capacidades)."""

    ENTRADA_COMPRA = "ENTRADA_COMPRA"
    ORDEN_COMPRA = "ORDEN_COMPRA"
    FACTURA_PROVEEDOR = "FACTURA_PROVEEDOR"


class CampoEditableEntradaCompra(str, Enum):
    """Exactamente cinco campos autorizables en V1.0 para ENTRADA_COMPRA."""

    FOLIO_FACTURA = "FOLIO_FACTURA"
    OBSERVACIONES = "OBSERVACIONES"
    FECHA_DOCUMENTO = "FECHA_DOCUMENTO"
    FECHA_VENCIMIENTO = "FECHA_VENCIMIENTO"
    CUENTA_CONTABLE = "CUENTA_CONTABLE"


CAMPOS_EDITABLES_PERMITIDOS: frozenset[str] = frozenset(
    campo.value for campo in CampoEditableEntradaCompra
)

_CUENTA_CONTABLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,49}$")
_FOLIO_FACTURA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_-]{0,63}$")


class EstadoSolicitudEdicion(str, Enum):
    BORRADOR = "BORRADOR"
    PENDIENTE_AUTORIZACION = "PENDIENTE_AUTORIZACION"
    INFO_ADICIONAL_REQUERIDA = "INFO_ADICIONAL_REQUERIDA"
    RECHAZADA = "RECHAZADA"
    AUTORIZADA = "AUTORIZADA"
    PENDIENTE_EJECUCION = "PENDIENTE_EJECUCION"
    EN_EJECUCION = "EN_EJECUCION"
    PENDIENTE_RECONCILIACION_ORIGEN = "PENDIENTE_RECONCILIACION_ORIGEN"
    EJECUTADA = "EJECUTADA"
    PENDIENTE_SINCRONIZACION = "PENDIENTE_SINCRONIZACION"
    CONCILIADA = "CONCILIADA"
    ERROR_EJECUCION = "ERROR_EJECUCION"
    CANCELADA = "CANCELADA"


ESTADOS_SOLICITUD_ACTIVOS: frozenset[EstadoSolicitudEdicion] = frozenset({
    EstadoSolicitudEdicion.BORRADOR,
    EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION,
    EstadoSolicitudEdicion.INFO_ADICIONAL_REQUERIDA,
    EstadoSolicitudEdicion.AUTORIZADA,
    EstadoSolicitudEdicion.PENDIENTE_EJECUCION,
    EstadoSolicitudEdicion.EN_EJECUCION,
    EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN,
    EstadoSolicitudEdicion.EJECUTADA,
    EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION,
})

TRANSICIONES_VALIDAS: Mapping[EstadoSolicitudEdicion, frozenset[EstadoSolicitudEdicion]] = {
    EstadoSolicitudEdicion.BORRADOR: frozenset({
        EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION,
        EstadoSolicitudEdicion.CANCELADA,
    }),
    EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION: frozenset({
        EstadoSolicitudEdicion.INFO_ADICIONAL_REQUERIDA,
        EstadoSolicitudEdicion.AUTORIZADA,
        EstadoSolicitudEdicion.RECHAZADA,
        EstadoSolicitudEdicion.CANCELADA,
    }),
    EstadoSolicitudEdicion.INFO_ADICIONAL_REQUERIDA: frozenset({
        EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION,
        EstadoSolicitudEdicion.CANCELADA,
    }),
    EstadoSolicitudEdicion.RECHAZADA: frozenset(),
    EstadoSolicitudEdicion.AUTORIZADA: frozenset({
        EstadoSolicitudEdicion.PENDIENTE_EJECUCION,
        EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION,  # Invalidacion por cambio posterior
        EstadoSolicitudEdicion.CANCELADA,
    }),
    EstadoSolicitudEdicion.PENDIENTE_EJECUCION: frozenset({
        EstadoSolicitudEdicion.EN_EJECUCION,
        EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION,  # Invalidacion por cambio posterior
        EstadoSolicitudEdicion.CANCELADA,
    }),
    EstadoSolicitudEdicion.EN_EJECUCION: frozenset({
        EstadoSolicitudEdicion.EJECUTADA,
        EstadoSolicitudEdicion.ERROR_EJECUCION,
        EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN,
    }),
    EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN: frozenset({
        EstadoSolicitudEdicion.EJECUTADA,
        EstadoSolicitudEdicion.ERROR_EJECUCION,
    }),
    EstadoSolicitudEdicion.EJECUTADA: frozenset({
        EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION,
    }),
    EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION: frozenset({
        EstadoSolicitudEdicion.CONCILIADA,
    }),
    EstadoSolicitudEdicion.ERROR_EJECUCION: frozenset({
        EstadoSolicitudEdicion.PENDIENTE_EJECUCION,
        EstadoSolicitudEdicion.CANCELADA,
    }),
    EstadoSolicitudEdicion.CONCILIADA: frozenset(),
    EstadoSolicitudEdicion.CANCELADA: frozenset(),
}


def validar_folio_factura(nuevo_valor: str) -> str:
    clean = str(nuevo_valor if nuevo_valor is not None else "").strip()
    if not clean:
        raise ValueError("NUEVO_VALOR_VACIO")
    if not _FOLIO_FACTURA_RE.fullmatch(clean):
        raise ValueError("FOLIO_FACTURA_FORMATO_INVALIDO")
    return clean


def validar_observaciones(nuevo_valor: str) -> str:
    clean = str(nuevo_valor if nuevo_valor is not None else "").strip()
    if not clean:
        raise ValueError("NUEVO_VALOR_VACIO")
    if len(clean) > 1000:
        raise ValueError("OBSERVACIONES_EXCEDE_LONGITUD")
    return clean


def validar_fecha_iso(campo_codigo: str) -> Callable[[str], str]:
    code = str(campo_codigo or "").strip().upper()

    def _validate(nuevo_valor: str) -> str:
        clean = str(nuevo_valor if nuevo_valor is not None else "").strip()
        if not clean:
            raise ValueError("NUEVO_VALOR_VACIO")
        try:
            parsed = date.fromisoformat(clean)
        except ValueError as exc:
            raise ValueError(f"{code}_FECHA_ISO_INVALIDA") from exc
        return parsed.isoformat()

    return _validate


def validar_cuenta_contable(nuevo_valor: str) -> str:
    clean = str(nuevo_valor if nuevo_valor is not None else "").strip()
    if not clean:
        raise ValueError("NUEVO_VALOR_VACIO")
    if not _CUENTA_CONTABLE_RE.fullmatch(clean):
        raise ValueError("CUENTA_CONTABLE_FORMATO_INVALIDO")
    return clean


def validar_texto_generico(max_len: int = 250) -> Callable[[str], str]:
    def _validate(nuevo_valor: str) -> str:
        clean = str(nuevo_valor if nuevo_valor is not None else "").strip()
        if not clean:
            raise ValueError("NUEVO_VALOR_VACIO")
        if len(clean) > max_len:
            raise ValueError("VALOR_EXCEDE_LONGITUD")
        return clean

    return _validate


ValidadorCampoFn = Callable[[str], str]


@dataclass(frozen=True)
class PoliticaCapacidadEdicion:
    """Declaracion de capacidad editable por (sistema_origen, tipo_documento)."""

    sistema_origen: str
    tipo_documento: str
    entidad_nombre_canonica: str
    campos_permitidos: frozenset[str]
    validadores_campo: Mapping[str, ValidadorCampoFn]
    escritura_habilitada: bool = False
    motivo_deshabilitado: str = "CAPACIDAD_NO_HABILITADA"
    requiere_almacen: bool = True
    requiere_proveedor: bool = True
    campos_requieren_validacion_contable_siempre: frozenset[str] = frozenset({"CUENTA_CONTABLE"})
    campos_sensibles_financieros: frozenset[str] = frozenset({
        "FOLIO_FACTURA",
        "FECHA_DOCUMENTO",
        "FECHA_VENCIMIENTO",
        "CUENTA_CONTABLE",
    })


class RegistroCapacidadesEdicion:
    """Registro extensible de capacidades del motor universal (fail-closed por defecto)."""

    def __init__(self, politicas: Tuple[PoliticaCapacidadEdicion, ...] = ()):
        self._por_clave: dict[tuple[str, str], PoliticaCapacidadEdicion] = {}
        self._sistemas_registrados: set[str] = set()
        for pol in politicas:
            self.registrar(pol)

    def registrar(self, politica: PoliticaCapacidadEdicion) -> None:
        sistema = str(politica.sistema_origen or "").strip().upper()
        tipo = str(politica.tipo_documento or "").strip().upper()
        if not sistema or not tipo:
            raise ValueError("CAPACIDAD_SISTEMA_O_TIPO_VACIO")
        clave = (sistema, tipo)
        self._por_clave[clave] = politica
        self._sistemas_registrados.add(sistema)

    def obtener(self, sistema_origen: str, tipo_documento: str) -> Optional[PoliticaCapacidadEdicion]:
        return self._por_clave.get(
            (str(sistema_origen or "").strip().upper(), str(tipo_documento or "").strip().upper())
        )

    def sistema_registrado(self, sistema_origen: str) -> bool:
        return str(sistema_origen or "").strip().upper() in self._sistemas_registrados

    def tipos_registrados_para_sistema(self, sistema_origen: str) -> frozenset[str]:
        sis = str(sistema_origen or "").strip().upper()
        return frozenset(tipo for (s, tipo) in self._por_clave if s == sis)

    def capacidades_habilitadas(self) -> tuple[PoliticaCapacidadEdicion, ...]:
        return tuple(p for p in self._por_clave.values() if p.escritura_habilitada)


VALIDADORES_ENTRADA_COMPRA_V1: Mapping[str, ValidadorCampoFn] = {
    CampoEditableEntradaCompra.FOLIO_FACTURA.value: validar_folio_factura,
    CampoEditableEntradaCompra.OBSERVACIONES.value: validar_observaciones,
    CampoEditableEntradaCompra.FECHA_DOCUMENTO.value: validar_fecha_iso("FECHA_DOCUMENTO"),
    CampoEditableEntradaCompra.FECHA_VENCIMIENTO.value: validar_fecha_iso("FECHA_VENCIMIENTO"),
    CampoEditableEntradaCompra.CUENTA_CONTABLE.value: validar_cuenta_contable,
}


def construir_registro_capacidades_v1() -> RegistroCapacidadesEdicion:
    """Politica de capacidad V1.0: solo SoftRestaurant ENTRADA_COMPRA (5 campos) habilitado.

    MPro se declara compatible arquitectonicamente pero con escritura_habilitada=False
    en V1.0 (fail-closed) sin afectar consultas, reportes ni sincronizaciones existentes.
    """
    return RegistroCapacidadesEdicion(
        politicas=(
            PoliticaCapacidadEdicion(
                sistema_origen=SistemaOrigenDocumento.SOFTRESTAURANT.value,
                tipo_documento=TipoDocumentoEditable.ENTRADA_COMPRA.value,
                entidad_nombre_canonica="Compras_Recepciones",
                campos_permitidos=CAMPOS_EDITABLES_PERMITIDOS,
                validadores_campo=VALIDADORES_ENTRADA_COMPRA_V1,
                escritura_habilitada=True,
                motivo_deshabilitado="",
                requiere_almacen=True,
                requiere_proveedor=True,
            ),
            PoliticaCapacidadEdicion(
                sistema_origen=SistemaOrigenDocumento.MPRO.value,
                tipo_documento=TipoDocumentoEditable.ENTRADA_COMPRA.value,
                entidad_nombre_canonica="Compras_Recepciones",
                campos_permitidos=CAMPOS_EDITABLES_PERMITIDOS,
                validadores_campo=VALIDADORES_ENTRADA_COMPRA_V1,
                escritura_habilitada=False,
                motivo_deshabilitado="DOCUMENTO_MPRO_PROHIBIDO",
                requiere_almacen=True,
                requiere_proveedor=True,
            ),
        )
    )


def validar_nuevo_valor_por_campo(
    campo: str | CampoEditableEntradaCompra,
    nuevo_valor: str,
    *,
    politica_capacidad: Optional[PoliticaCapacidadEdicion] = None,
) -> str:
    """Valida formato estricto del nuevo valor segun el validador registrado para el campo."""
    campo_code = campo.value if isinstance(campo, Enum) else str(campo or "").strip().upper()
    validadores = (
        politica_capacidad.validadores_campo
        if politica_capacidad is not None
        else VALIDADORES_ENTRADA_COMPRA_V1
    )
    fn = validadores.get(campo_code)
    if fn is None:
        raise ValueError("CAMPO_NO_AUTORIZADO")
    return fn(nuevo_valor)


class IdentidadDocumentoCanonico(BaseModel):
    """Identidad documental completa y no ambigua (nunca solo documento_id + campo)."""

    empresa_id: str = Field(min_length=1, max_length=64)
    unidad_negocio_pk: str = Field(min_length=1, max_length=64)
    sucursal_id: str = Field(min_length=1, max_length=64)
    servidor_origen_id: str = Field(min_length=1, max_length=64)
    sistema_origen: str = Field(min_length=1, max_length=32)
    tipo_documento: str = Field(min_length=1, max_length=64)
    documento_id: str = Field(min_length=1, max_length=100)
    folio_actual: str = Field(min_length=1, max_length=64)
    almacen_id: Optional[str] = Field(default=None, max_length=64)
    proveedor_id: Optional[str] = Field(default=None, max_length=64)

    @field_validator("sistema_origen", "tipo_documento")
    @classmethod
    def _upper_clean(cls, value: str) -> str:
        return str(value or "").strip().upper()

    @field_validator(
        "empresa_id",
        "unidad_negocio_pk",
        "sucursal_id",
        "servidor_origen_id",
        "documento_id",
        "folio_actual",
    )
    @classmethod
    def _strip_required(cls, value: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise ValueError("IDENTIDAD_CAMPO_VACIO")
        return clean

    @field_validator("almacen_id", "proveedor_id")
    @classmethod
    def _strip_optional(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        clean = str(value).strip()
        return clean or None

    @property
    def clave_compuesta(self) -> tuple[str, ...]:
        """Clave canonica global que distingue el mismo documento_id en contextos distintos."""
        return (
            self.empresa_id.casefold(),
            self.unidad_negocio_pk.casefold(),
            self.sucursal_id.casefold(),
            self.servidor_origen_id.casefold(),
            self.sistema_origen.upper(),
            (self.almacen_id or "").casefold(),
            self.tipo_documento.upper(),
            self.documento_id.casefold(),
        )

    @property
    def huella_documento(self) -> str:
        payload = {
            "empresa_id": self.empresa_id,
            "unidad_negocio_pk": self.unidad_negocio_pk,
            "sucursal_id": self.sucursal_id,
            "servidor_origen_id": self.servidor_origen_id,
            "sistema_origen": self.sistema_origen,
            "almacen_id": self.almacen_id or "",
            "tipo_documento": self.tipo_documento,
            "documento_id": self.documento_id,
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:24]

    def entidad_id_autorizacion(self, solicitud_id: str) -> str:
        """Identificador polimorfico canonico para Usuario_Autorizaciones.EntidadID.

        Liga solicitud + huella completa de identidad documental para impedir
        reutilizacion de autorizaciones entre documentos o empresas distintas.
        """
        return f"{self.huella_documento}:{solicitud_id}"


# Alias compatible con G3A-R1
IdentidadDocumentoEntradaCompra = IdentidadDocumentoCanonico


class SolicitudCorreccionCreate(BaseModel):
    """Payload de alta contextual de solicitud de correccion.

    Nota de seguridad (Hallazgo F): el cliente NO controla la necesidad de
    validacion contable. Si envia requiere_validacion_contabilidad, el servidor
    SIEMPRE determina la obligatoriedad mediante la politica contable canonica.
    """

    identidad_documento: IdentidadDocumentoCanonico
    campo: str = Field(min_length=1, max_length=64)
    valor_original_esperado: str = Field(max_length=1000)
    nuevo_valor: str = Field(min_length=1, max_length=1000)
    motivo: str = Field(min_length=5, max_length=1000)
    evidencia_refs: Tuple[str, ...] = Field(default=())
    idempotency_key: str = Field(min_length=8, max_length=128)
    requiere_validacion_contabilidad: Optional[bool] = None
    canal_origen: str = Field(default="WEB", min_length=2, max_length=32)
    tipo_autorizacion_codigo: str = Field(default="AUT_FIN_DOC_EDICION", min_length=3, max_length=64)
    enviar_a_autorizacion: bool = True

    @field_validator("campo", "canal_origen", "tipo_autorizacion_codigo")
    @classmethod
    def _normalize_code(cls, value: str) -> str:
        return str(value or "").strip().upper()


@dataclass(frozen=True)
class ContextoContableDocumento:
    """Hechos contables y fiscales verificados en servidor desde SQL canonico."""

    periodo_contable_abierto: bool
    impacto_fiscal: bool = False
    documento_conciliado: bool = False
    documento_pagado: bool = False
    tiene_poliza_contable: bool = False
    cuenta_contable_existe: Optional[bool] = None
    cuenta_contable_autorizada: Optional[bool] = None
    catalogo_empresa_coincide: Optional[bool] = None
    restricciones_financieras: Tuple[str, ...] = ()
    detalle_fuente: str = "SQL_CANONICO"


@dataclass(frozen=True)
class IdentidadEntornoDestino:
    """Evidencia verificable del entorno destino (nunca confiar en una cadena 'DESARROLLO')."""

    perfil_conexion: str
    servidor_sql: str
    base_datos: str
    entorno_canonico: str
    es_produccion: bool
    separacion_produccion_verificada: bool
    evidencia_identidad: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SnapshotAutorizacionSQL:
    """Snapshot vigente leido directamente de dbo.Usuario_Autorizaciones y Detalle."""

    autorizacion_id: int
    tipo_autorizacion_codigo: str
    entidad_nombre: str
    entidad_id: str
    empresa_id: str
    unidad_negocio_pk: str
    campo: str
    valor_original_autorizado: str
    nuevo_valor_autorizado: str
    version_solicitud_autorizada: int
    estatus_canonico: str
    activo: bool
    revocada: bool
    usuario_solicitante_id: int
    autorizadores_ids: Tuple[int, ...]
    nivel_actual: int = 1
    nivel_final_requerido: int = 1
    politica_aplicable: str = "AUT_FIN_DOC_EDICION"
    politica_activa: bool = True


class ResultadoConsultaOrigen(str, Enum):
    """Resultado autoritativo de verificacion de efecto externo (patron payment_executor)."""

    EJECUTADO_CONFIRMADO = "EJECUTADO_CONFIRMADO"
    CONFIRMADO_NO_EJECUTADO = "CONFIRMADO_NO_EJECUTADO"
    DESCONOCIDO = "DESCONOCIDO"


@dataclass(frozen=True)
class ReclamoEjecucionAtomico:
    """Derecho atomico persistido (EN_EJECUCION) adquirido antes de llamar al adaptador."""

    claim_id: str
    solicitud_id: str
    version_reclamada: int
    ejecutor_usuario_id: int
    autorizacion_canonica_id: str
    idempotency_key_externa: str
    adquirido_at_utc: datetime


@dataclass(frozen=True)
class EvidenciaReconciliacionOrigen:
    """Evidencia de consulta en sistema origen para evitar doble ejecucion y recuperar caidas."""

    idempotency_key_externa: str
    resultado: ResultadoConsultaOrigen
    autoritativo: bool
    referencia_externa: Optional[str] = None
    detalle: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EventoHistorialCorreccion:
    evento_id: str
    solicitud_id: str
    estado_anterior: Optional[str]
    estado_nuevo: str
    accion: str
    actor_usuario_id: int
    canal: str
    timestamp_utc: datetime
    detalle: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class SolicitudCorreccionDocumento:
    solicitud_id: str
    folio_solicitud: str
    idempotency_key: str
    payload_fingerprint: str
    identidad_documento: IdentidadDocumentoCanonico
    campo: str | CampoEditableEntradaCompra
    valor_original_verificado: str
    nuevo_valor: str
    motivo: str
    evidencia_refs: Tuple[str, ...]
    solicitante_usuario_id: int
    estado: EstadoSolicitudEdicion
    version: int
    requiere_validacion_contabilidad: bool
    tipo_autorizacion_codigo: str
    canal_origen: str
    created_at_utc: datetime
    updated_at_utc: datetime
    entidad_nombre_canonica: str = "Compras_Recepciones"
    autorizacion_canonica_id: Optional[str] = None
    version_autorizada: Optional[int] = None
    autorizaciones_invalidadas_ids: Tuple[str, ...] = ()
    autorizadores_usuario_ids: Tuple[int, ...] = ()
    contabilidad_validador_usuario_id: Optional[int] = None
    ejecutor_usuario_id: Optional[int] = None
    sello_valores_autorizados: Optional[str] = None
    tarea_sistema_ref: Optional[str] = None
    reclamo_ejecucion_activo: Optional[ReclamoEjecucionAtomico] = None
    evidencia_ejecucion_origen: Optional[Mapping[str, Any]] = None
    evidencia_conciliacion_edarsahub: Optional[Mapping[str, Any]] = None
    motivos_validacion_contable: Tuple[str, ...] = ()
    historial: list[EventoHistorialCorreccion] = field(default_factory=list)

    @property
    def campo_codigo(self) -> str:
        return self.campo.value if isinstance(self.campo, Enum) else str(self.campo).strip().upper()

    @property
    def entidad_id_canonica(self) -> str:
        return self.identidad_documento.entidad_id_autorizacion(self.solicitud_id)
