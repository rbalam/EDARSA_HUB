"""Esquemas contractuales Pydantic v2 para Inventarios Físicos M5-C (Captura Móvil y Sesiones Recuperables)."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EstadoSesionCaptura(str, Enum):
    """Estados canónicos de una sesión humana de captura móvil (todos <= 20 chars para VARCHAR(20))."""

    ABIERTA = "ABIERTA"
    EN_CAPTURA = "EN_CAPTURA"
    EN_RECONTEO = "EN_RECONTEO"
    PENDIENTE_CIERRE = "PENDIENTE_CIERRE"
    CERRADA = "CERRADA"
    CONCILIADA = "CONCILIADA"
    CANCELADA = "CANCELADA"


class OrigenCaptura(str, Enum):
    """Origen explícito de captura (regla #15: siempre separado del inventario sincronizado POS)."""

    CAPTURA_MOVIL_PROVISIONAL = "CAPTURA_MOVIL_PROVISIONAL"


class CrearSesionCapturaRequest(BaseModel):
    """Solicitud de apertura o recuperación de sesión de captura móvil por almacén."""

    model_config = ConfigDict(extra="forbid")

    unidad_ref: str = Field(..., min_length=1, max_length=100, description="Unidad canónica (PK o código)")
    almacen_id: str = Field(..., min_length=1, max_length=100, description="Almacén canónico de Inventario_Almacenes")
    almacen_nombre: Optional[str] = Field(default=None, max_length=200)
    fecha_auditoria: Optional[str] = Field(default=None, max_length=32, description="YYYY-MM-DD")
    folio_referencia: Optional[str] = Field(default=None, max_length=100)
    notas: Optional[str] = Field(default=None, max_length=500)
    idempotency_key: str = Field(..., min_length=6, max_length=120)
    recuperar_activa: bool = Field(
        default=True,
        description="Si existe una sesión abierta para la misma unidad+almacén, la recupera en lugar de duplicarla.",
    )
    dispositivo_id: Optional[str] = Field(default=None, max_length=120)

    @field_validator("unidad_ref", "almacen_id", "idempotency_key")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise ValueError("El campo es obligatorio y no puede estar vacío.")
        return clean


class CapturaItemRequest(BaseModel):
    """Captura provisional individual de un SKU con soporte de cantidad cero y conversión de unidad."""

    model_config = ConfigDict(extra="forbid")

    client_event_id: str = Field(..., min_length=6, max_length=120)
    codigo_producto: str = Field(..., min_length=1, max_length=50)
    codigo_barras: Optional[str] = Field(default=None, max_length=100)
    nombre_producto: Optional[str] = Field(default=None, max_length=200)
    cantidad: float = Field(..., ge=0.0, description="Cantidad contada (>= 0; cero es SKU válido)")
    unidad_captura: str = Field(..., min_length=1, max_length=50)
    unidad_base: str = Field(..., min_length=1, max_length=50)
    factor_conversion: float = Field(default=1.0, gt=0.0, description="Factor unidad_captura -> unidad_base")
    es_presentacion: bool = Field(default=False)
    costo_unitario: float = Field(default=0.0, ge=0.0)
    ubicacion: Optional[str] = Field(default=None, max_length=100)
    notas: Optional[str] = Field(default=None, max_length=400)
    requiere_reconteo: bool = Field(default=False)
    expected_version: Optional[int] = Field(default=None, ge=1)
    capturado_en_utc: Optional[str] = Field(default=None, max_length=64)

    @field_validator("client_event_id", "codigo_producto", "unidad_captura", "unidad_base")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise ValueError("Campo obligatorio vacío.")
        return clean


class CapturaLoteRequest(BaseModel):
    """Captura provisional de uno o varios renglones (útil para sincronización offline por lote)."""

    model_config = ConfigDict(extra="forbid")

    expected_version: Optional[int] = Field(default=None, ge=1)
    items: List[CapturaItemRequest] = Field(..., min_length=1, max_length=250)


class ReconteoItemRequest(BaseModel):
    """Registro auditable de reconteo para un SKU previamente capturado o marcado para verificación."""

    model_config = ConfigDict(extra="forbid")

    client_event_id: str = Field(..., min_length=6, max_length=120)
    codigo_producto: str = Field(..., min_length=1, max_length=50)
    cantidad_reconteo: float = Field(..., ge=0.0)
    unidad_captura: str = Field(..., min_length=1, max_length=50)
    unidad_base: str = Field(..., min_length=1, max_length=50)
    factor_conversion: float = Field(default=1.0, gt=0.0)
    motivo: str = Field(..., min_length=8, max_length=400)
    expected_version: int = Field(..., ge=1)
    resolver_alerta_reconteo: bool = Field(default=True)

    @field_validator("client_event_id", "codigo_producto", "unidad_captura", "unidad_base", "motivo")
    @classmethod
    def _strip_recount_text(cls, value: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise ValueError("Campo obligatorio vacío.")
        return clean


class CerrarSesionCapturaRequest(BaseModel):
    """Solicitud de cierre autorizado de sesión con validación de concurrencia y SoD."""

    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1)
    comentario_cierre: str = Field(..., min_length=8, max_length=500)
    idempotency_key: str = Field(..., min_length=6, max_length=120)

    @field_validator("comentario_cierre", "idempotency_key")
    @classmethod
    def _strip_close_text(cls, value: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise ValueError("Campo obligatorio vacío.")
        return clean


class CancelarSesionCapturaRequest(BaseModel):
    """Cancelación / rollback controlado de una sesión provisional no conciliada."""

    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1)
    motivo: str = Field(..., min_length=8, max_length=400)


class LineaTeoricaM4(BaseModel):
    """Línea de referencia M4 (ya normalizada en unidad base) para conciliación no destructiva."""

    model_config = ConfigDict(extra="forbid")

    codigo_producto: str = Field(..., min_length=1, max_length=50)
    nombre_producto: Optional[str] = Field(default=None, max_length=200)
    unidad_base: str = Field(..., min_length=1, max_length=50)
    inv_inicial: float = Field(default=0.0)
    entradas: float = Field(default=0.0)
    salidas: float = Field(default=0.0)
    consumo: float = Field(default=0.0)
    costo_unitario: float = Field(default=0.0, ge=0.0)


class ConciliarM4Request(BaseModel):
    """Conciliación de una sesión cerrada contra líneas teóricas M4 sin mutar Compras_Inventarios_Fisicos_Sync."""

    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1)
    workflow_id: Optional[str] = Field(default=None, max_length=120)
    lineas_teoricas: List[LineaTeoricaM4] = Field(default_factory=list, max_length=20000)


class SesionCapturaResponse(BaseModel):
    """Respuesta estándar de operación sobre captura móvil."""

    success: bool = True
    message: str
    idempotent_replay: bool = False
    recovered: bool = False
    data: Dict[str, Any]
