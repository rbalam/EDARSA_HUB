from datetime import date
import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

_SHA256_RE = re.compile(r'^[0-9a-fA-F]{64}$')


def _strip_required(value: str) -> str:
    cleaned = str(value or '').strip()
    if not cleaned:
        raise ValueError('El campo no puede estar vacio')
    return cleaned


class EmpresaConfiguracionUpdate(BaseModel):
    catalogo_legal_ampliado_activo: bool
    dias_alerta_default: Optional[int] = Field(default=None, ge=0, le=3650)


class PersonaCreate(BaseModel):
    nombre: str = Field(min_length=1, max_length=150)
    apellido_paterno: Optional[str] = Field(default=None, max_length=100)
    apellido_materno: Optional[str] = Field(default=None, max_length=100)
    rfc: Optional[str] = Field(default=None, max_length=13)
    curp: Optional[str] = Field(default=None, max_length=18)
    fecha_nacimiento: Optional[date] = None
    nacionalidad: Optional[str] = Field(default=None, max_length=80)

    @field_validator('nombre')
    @classmethod
    def _validate_nombre(cls, v: str) -> str:
        return _strip_required(v)


class PersonaUpdate(BaseModel):
    nombre: str = Field(min_length=1, max_length=150)
    apellido_paterno: Optional[str] = Field(default=None, max_length=100)
    apellido_materno: Optional[str] = Field(default=None, max_length=100)
    rfc: Optional[str] = Field(default=None, max_length=13)
    curp: Optional[str] = Field(default=None, max_length=18)
    fecha_nacimiento: Optional[date] = None
    nacionalidad: Optional[str] = Field(default=None, max_length=80)
    activo: bool = True

    @field_validator('nombre')
    @classmethod
    def _validate_nombre(cls, v: str) -> str:
        return _strip_required(v)


class PersonaVinculoCreate(BaseModel):
    usuario_id: Optional[int] = None
    cliente_id: Optional[int] = None
    proveedor_id: Optional[int] = None
    contacto_cliente_id: Optional[int] = None
    contacto_proveedor_id: Optional[int] = None
    es_principal: bool = False


class RolCorporativoCreate(BaseModel):
    codigo: str = Field(min_length=2, max_length=60)
    nombre: str = Field(min_length=2, max_length=120)
    requiere_participacion: bool = False
    requiere_facultades: bool = False

    @field_validator('codigo', 'nombre')
    @classmethod
    def _validate_non_empty(cls, v: str) -> str:
        cleaned = _strip_required(v)
        if len(cleaned) < 2:
            raise ValueError('Longitud minima de 2 caracteres')
        return cleaned


class RolCorporativoUpdate(BaseModel):
    nombre: str = Field(min_length=2, max_length=120)
    requiere_participacion: bool = False
    requiere_facultades: bool = False
    activo: bool = True

    @field_validator('nombre')
    @classmethod
    def _validate_nombre(cls, v: str) -> str:
        cleaned = _strip_required(v)
        if len(cleaned) < 2:
            raise ValueError('Longitud minima de 2 caracteres')
        return cleaned


class PersonaEmpresaRolCreate(BaseModel):
    persona_id: int = Field(gt=0)
    rol_corporativo_id: int = Field(gt=0)
    cargo_detalle: Optional[str] = Field(default=None, max_length=200)
    participacion_pct: Optional[float] = Field(default=None, ge=0, le=100)
    facultades: Optional[str] = None
    vigente_desde: Optional[date] = None
    vigente_hasta: Optional[date] = None


class PersonaEmpresaRolUpdate(BaseModel):
    rol_corporativo_id: int = Field(gt=0)
    cargo_detalle: Optional[str] = Field(default=None, max_length=200)
    participacion_pct: Optional[float] = Field(default=None, ge=0, le=100)
    facultades: Optional[str] = None
    vigente_desde: Optional[date] = None
    vigente_hasta: Optional[date] = None
    activo: bool = True


class TipoDocumentoCreate(BaseModel):
    codigo: str = Field(min_length=2, max_length=80)
    nombre: str = Field(min_length=2, max_length=160)
    propietario_permitido: Literal['PERSONA', 'EMPRESA', 'RELACION', 'CUALQUIERA'] = 'CUALQUIERA'
    requiere_vigencia: bool = False
    sensibilidad: Literal['INTERNO', 'CONFIDENCIAL', 'RESTRINGIDO'] = 'CONFIDENCIAL'

    @field_validator('codigo', 'nombre')
    @classmethod
    def _validate_non_empty(cls, v: str) -> str:
        cleaned = _strip_required(v)
        if len(cleaned) < 2:
            raise ValueError('Longitud minima de 2 caracteres')
        return cleaned


class TipoDocumentoUpdate(BaseModel):
    nombre: str = Field(min_length=2, max_length=160)
    propietario_permitido: Literal['PERSONA', 'EMPRESA', 'RELACION', 'CUALQUIERA'] = 'CUALQUIERA'
    requiere_vigencia: bool = False
    sensibilidad: Literal['INTERNO', 'CONFIDENCIAL', 'RESTRINGIDO'] = 'CONFIDENCIAL'
    activo: bool = True

    @field_validator('nombre')
    @classmethod
    def _validate_nombre(cls, v: str) -> str:
        cleaned = _strip_required(v)
        if len(cleaned) < 2:
            raise ValueError('Longitud minima de 2 caracteres')
        return cleaned


class DocumentoCreate(BaseModel):
    tipo_documento_id: int = Field(gt=0)
    propietario_tipo: Literal['PERSONA', 'EMPRESA', 'RELACION']
    persona_id: Optional[int] = None
    persona_empresa_rol_id: Optional[int] = None
    titulo: str = Field(min_length=1, max_length=250)

    @field_validator('titulo')
    @classmethod
    def _validate_titulo(cls, v: str) -> str:
        return _strip_required(v)


class DocumentoUpdate(BaseModel):
    titulo: str = Field(min_length=1, max_length=250)
    estado: Literal['VIGENTE', 'POR_REVISAR', 'SUSTITUIDO', 'VENCIDO', 'INACTIVO'] = 'VIGENTE'
    activo: bool = True

    @field_validator('titulo')
    @classmethod
    def _validate_titulo(cls, v: str) -> str:
        return _strip_required(v)


class DocumentoVersionCreate(BaseModel):
    nombre_archivo: str = Field(min_length=1, max_length=260)
    storage_key: str = Field(min_length=1, max_length=900)
    mime_type: Optional[str] = Field(default=None, max_length=120)
    tamanio_bytes: Optional[int] = Field(default=None, ge=0)
    sha256: str = Field(min_length=64, max_length=64)
    fecha_emision: Optional[date] = None
    fecha_vencimiento: Optional[date] = None
    fecha_vencimiento_fuente: Optional[Literal['CAPTURA', 'OCR', 'SISTEMA']] = None
    ocr_texto: Optional[str] = None
    ocr_metadata_json: Optional[str] = None
    ocr_confianza: Optional[float] = Field(default=None, ge=0, le=1)

    @field_validator('nombre_archivo', 'storage_key')
    @classmethod
    def _validate_non_empty(cls, v: str) -> str:
        return _strip_required(v)

    @field_validator('sha256')
    @classmethod
    def _validate_sha256(cls, v: str) -> str:
        cleaned = str(v or '').strip().lower()
        if not _SHA256_RE.fullmatch(cleaned):
            raise ValueError('SHA256 debe ser hexadecimal de 64 caracteres')
        return cleaned


class DocumentoVersionRevisionUpdate(BaseModel):
    estado_revision: Literal['VALIDADO', 'RECHAZADO']
    motivo: Optional[str] = Field(default=None, max_length=500)


class AlertaReglaCreate(BaseModel):
    tipo_documento_id: Optional[int] = None
    usuario_objetivo_id: Optional[int] = None
    dias_antes: int = Field(ge=0, le=3650)
    canal: Literal['TAREA', 'EMAIL', 'WHATSAPP', 'APP']


class AlertaReglaUpdate(BaseModel):
    tipo_documento_id: Optional[int] = None
    usuario_objetivo_id: Optional[int] = None
    dias_antes: int = Field(ge=0, le=3650)
    canal: Literal['TAREA', 'EMAIL', 'WHATSAPP', 'APP']
    activo: bool = True
