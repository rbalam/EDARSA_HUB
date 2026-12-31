"""Canonical V1.0 R3 contracts, SQL status mappings & fiscal/banking document security guards.

All catalog IDs (document types, currencies, banks, regimes, supplier types, integration systems,
and supplier/sync statuses) are resolved dynamically from SQL catalogs — ZERO hardcoded IDs.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import PurePosixPath
from typing import Any, Mapping

RFC_RE = re.compile(r"^[A-Z&Ñ]{3,4}[0-9]{6}[A-Z0-9]{3}$")
CLABE_RE = re.compile(r"^[0-9]{18}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

ALLOWED_DOCUMENT_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".xml", ".png", ".jpg", ".jpeg"})
ALLOWED_VAULT_PREFIXES: tuple[str, ...] = ("/vault/", "vault://", "edarsahub-vault://")
_CLABE_WEIGHTS: tuple[int, ...] = (3, 7, 1) * 6

CANONICAL_TABLES_REUSED: Mapping[str, tuple[str, ...]] = {
    "CLIENTE": (
        "dbo.CRM_ClientesSolicitudesAlta",
        "dbo.CRM_ClientesSolicitudesAltaHistorial",
        "dbo.CRM_Cuentas",
        "dbo.Cliente_Catalogo",
    ),
    "PROVEEDOR": (
        "dbo.Proveedor_Catalogo",
        "dbo.Proveedor_Documentos",
        "dbo.Proveedor_CuentasBancarias",
        "dbo.Proveedor_Bancos",
        "dbo.Proveedor_Integracion",
        "dbo.Proveedor_SistemasIntegracion",
        "dbo.Proveedor_TipoDocumento",
        "dbo.Proveedor_EstatusProveedor",
        "dbo.Proveedor_EstatusSincronizacion",
        "dbo.Proveedor_Monedas",
        "dbo.Proveedor_RegimenFiscal",
        "dbo.Proveedor_TipoProveedor",
    ),
    "AUTORIZACIONES_TAREAS_GOBIERNO": (
        "dbo.Usuario_Autorizaciones",
        "dbo.Usuario_AutorizacionesDetalle",
        "dbo.Usuario_TiposAutorizacion",
        "dbo.Usuario_MatrizAutorizacion",
        "dbo.Sistema_Tareas",
        "dbo.Gobierno_PersonaVinculo",
        "dbo.Gobierno_PersonaEmpresaRol",
        "dbo.Gobierno_RolCorporativoCatalogo",
    ),
}


class TipoAltaMaestra(str, Enum):
    CLIENTE = "CLIENTE"
    PROVEEDOR = "PROVEEDOR"


V1_ALLOWED_ONBOARDING_TYPES: frozenset[str] = frozenset(t.value for t in TipoAltaMaestra)


class SistemaDestinoAlta(str, Enum):
    SOFTRESTAURANT = "SOFTRESTAURANT"
    MPRO = "MPRO"


class EstadoSolicitudAlta(str, Enum):
    """Canonical semantic statuses aligned with CRM_ClientesSolicitudesAlta & Proveedor onboarding."""

    BORRADOR = "BORRADOR"
    ENVIADA = "ENVIADA"
    EN_REVISION_AUDITOR = "EN_REVISION_AUDITOR"
    DEVUELTA_CORRECCION = "DEVUELTA_CORRECCION"
    VALIDADA_AUDITOR = "VALIDADA_AUDITOR"
    RECHAZADA = "RECHAZADA"
    APROBADA = "APROBADA"
    RECONCILIACION_PARCIAL = "RECONCILIACION_PARCIAL"
    BLOQUEADA_ACREDITACION_EXTERNA = "BLOQUEADA_ACREDITACION_EXTERNA"
    CONCILIADA = "CONCILIADA"
    ERROR_EJECUCION = "ERROR_EJECUCION"
    CANCELADA = "CANCELADA"


# Exact <= 20 char mapping for dbo.CRM_ClientesSolicitudesAlta.EstatusSolicitud (NVARCHAR(20))
# and dbo.CRM_ClientesSolicitudesAltaHistorial.EstatusAnterior/EstatusNuevo (NVARCHAR(20)).
ESTADO_TO_CRM_SQL_ESTATUS: Mapping[EstadoSolicitudAlta, str] = {
    EstadoSolicitudAlta.BORRADOR: "BORRADOR",
    EstadoSolicitudAlta.ENVIADA: "ENVIADA",
    EstadoSolicitudAlta.EN_REVISION_AUDITOR: "EN_REVISION_AUDITOR",
    EstadoSolicitudAlta.DEVUELTA_CORRECCION: "DEVUELTA_CORRECCION",
    EstadoSolicitudAlta.VALIDADA_AUDITOR: "VALIDADA_AUDITOR",
    EstadoSolicitudAlta.RECHAZADA: "RECHAZADA",
    EstadoSolicitudAlta.APROBADA: "APROBADA",
    EstadoSolicitudAlta.RECONCILIACION_PARCIAL: "PARCIAL_EXTERNA",
    EstadoSolicitudAlta.BLOQUEADA_ACREDITACION_EXTERNA: "BLOQUEADA_EXTERNA",
    EstadoSolicitudAlta.CONCILIADA: "CONCILIADA",
    EstadoSolicitudAlta.ERROR_EJECUCION: "ERROR_EJECUCION",
    EstadoSolicitudAlta.CANCELADA: "CANCELADA",
}

CRM_SQL_ESTATUS_TO_ESTADO: Mapping[str, EstadoSolicitudAlta] = {
    sql_val: enum_val for enum_val, sql_val in ESTADO_TO_CRM_SQL_ESTATUS.items()
}


TRANSICIONES_ALTA_VALIDAS: Mapping[EstadoSolicitudAlta, frozenset[EstadoSolicitudAlta]] = {
    EstadoSolicitudAlta.BORRADOR: frozenset({
        EstadoSolicitudAlta.ENVIADA,
        EstadoSolicitudAlta.CANCELADA,
    }),
    EstadoSolicitudAlta.ENVIADA: frozenset({
        EstadoSolicitudAlta.EN_REVISION_AUDITOR,
        EstadoSolicitudAlta.CANCELADA,
    }),
    EstadoSolicitudAlta.EN_REVISION_AUDITOR: frozenset({
        EstadoSolicitudAlta.VALIDADA_AUDITOR,
        EstadoSolicitudAlta.DEVUELTA_CORRECCION,
        EstadoSolicitudAlta.RECHAZADA,
    }),
    EstadoSolicitudAlta.DEVUELTA_CORRECCION: frozenset({
        EstadoSolicitudAlta.ENVIADA,
        EstadoSolicitudAlta.CANCELADA,
    }),
    EstadoSolicitudAlta.VALIDADA_AUDITOR: frozenset({
        EstadoSolicitudAlta.APROBADA,
        EstadoSolicitudAlta.DEVUELTA_CORRECCION,
        EstadoSolicitudAlta.ENVIADA,  # Material modification invalidates auditor validation & restarts audit
        EstadoSolicitudAlta.RECHAZADA,
    }),
    EstadoSolicitudAlta.APROBADA: frozenset({
        EstadoSolicitudAlta.CONCILIADA,
        EstadoSolicitudAlta.RECONCILIACION_PARCIAL,
        EstadoSolicitudAlta.BLOQUEADA_ACREDITACION_EXTERNA,
        EstadoSolicitudAlta.ERROR_EJECUCION,
        EstadoSolicitudAlta.ENVIADA,  # Material modification invalidates prior approval & restarts audit
    }),
    EstadoSolicitudAlta.RECONCILIACION_PARCIAL: frozenset({
        EstadoSolicitudAlta.CONCILIADA,
        EstadoSolicitudAlta.RECONCILIACION_PARCIAL,
        EstadoSolicitudAlta.BLOQUEADA_ACREDITACION_EXTERNA,
        EstadoSolicitudAlta.ERROR_EJECUCION,
    }),
    EstadoSolicitudAlta.BLOQUEADA_ACREDITACION_EXTERNA: frozenset({
        EstadoSolicitudAlta.CONCILIADA,
        EstadoSolicitudAlta.RECONCILIACION_PARCIAL,
        EstadoSolicitudAlta.BLOQUEADA_ACREDITACION_EXTERNA,
        EstadoSolicitudAlta.ERROR_EJECUCION,
        EstadoSolicitudAlta.ENVIADA,  # Material modification invalidates prior approval & restarts audit
        EstadoSolicitudAlta.CANCELADA,
    }),
    EstadoSolicitudAlta.ERROR_EJECUCION: frozenset({
        EstadoSolicitudAlta.CONCILIADA,
        EstadoSolicitudAlta.RECONCILIACION_PARCIAL,
        EstadoSolicitudAlta.BLOQUEADA_ACREDITACION_EXTERNA,
        EstadoSolicitudAlta.ERROR_EJECUCION,
        EstadoSolicitudAlta.ENVIADA,
        EstadoSolicitudAlta.CANCELADA,
    }),
    EstadoSolicitudAlta.CONCILIADA: frozenset(),
    EstadoSolicitudAlta.RECHAZADA: frozenset(),
    EstadoSolicitudAlta.CANCELADA: frozenset(),
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validar_clabe_banxico(clabe: str) -> bool:
    """Validate 18-digit Mexican CLABE format and Banxico weighted mod-10 control digit."""
    clean = str(clabe or "").strip()
    if not CLABE_RE.fullmatch(clean):
        return False
    total = sum((int(clean[i]) * _CLABE_WEIGHTS[i]) % 10 for i in range(17))
    expected_check = (10 - (total % 10)) % 10
    return int(clean[17]) == expected_check


def validar_ruta_documento_segura(ruta_archivo: str, nombre_archivo: str) -> str:
    """Fail-closed vault path, traversal, scheme, and extension validation for fiscal/banking documents."""
    ruta = str(ruta_archivo or "").strip()
    nombre = str(nombre_archivo or "").strip()
    if not ruta or not nombre:
        raise ValueError("DOCUMENTO_METADATOS_INCOMPLETOS")
    if "\x00" in ruta or "\x00" in nombre or "\\" in ruta or "\\" in nombre:
        raise ValueError("DOCUMENTO_RUTA_CARACTERES_PROHIBIDOS")
    lower_ruta = ruta.lower()
    if lower_ruta.startswith(("http://", "https://", "file://", "ftp://", "smb://")):
        raise ValueError("DOCUMENTO_RUTA_EXTERNA_PROHIBIDA")
    if not any(lower_ruta.startswith(prefix) for prefix in ALLOWED_VAULT_PREFIXES):
        raise ValueError("DOCUMENTO_RUTA_FUERA_DE_BOVEDA_AUTORIZADA")
    stripped = ruta
    for prefix in ALLOWED_VAULT_PREFIXES:
        if lower_ruta.startswith(prefix):
            stripped = ruta[len(prefix):]
            break
    parts = PurePosixPath(stripped).parts
    if not parts or any(p in {"..", "."} for p in parts):
        raise ValueError("DOCUMENTO_RUTA_TRAVERSAL_PROHIBIDO")
    if "/" in nombre or ".." in nombre:
        raise ValueError("DOCUMENTO_NOMBRE_ARCHIVO_INVALIDO")
    ext_ruta = PurePosixPath(stripped).suffix.lower()
    ext_nombre = PurePosixPath(nombre).suffix.lower()
    if ext_ruta not in ALLOWED_DOCUMENT_EXTENSIONS or ext_nombre not in ALLOWED_DOCUMENT_EXTENSIONS:
        raise ValueError(f"DOCUMENTO_EXTENSION_NO_PERMITIDA:{ext_nombre or ext_ruta}")
    if ext_ruta != ext_nombre:
        raise ValueError("DOCUMENTO_EXTENSION_MISMATCH")
    return ext_nombre


def enmascarar_clabe(clabe: str | None) -> str:
    clean = str(clabe or "").strip()
    if len(clean) < 4:
        return "****"
    return f"{'*' * (len(clean) - 4)}{clean[-4:]}"


def enmascarar_cuenta(cuenta: str | None) -> str:
    clean = str(cuenta or "").strip()
    if len(clean) < 4:
        return "****"
    return f"{'*' * max(4, len(clean) - 4)}{clean[-4:]}"


def enmascarar_ruta_documento(ruta: str | None, hash_archivo: str | None = None) -> str:
    digest = str(hash_archivo or "").strip().lower()
    if SHA256_RE.fullmatch(digest):
        return f"vault-ref://{digest[:16]}"
    raw = str(ruta or "").strip()
    if not raw:
        return "vault-ref://redacted"
    return f"vault-ref://{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"


@dataclass(frozen=True)
class CatalogoDinamicoSnapshot:
    """Dynamically resolved SQL catalog codes -> primary keys (fail-closed if any entry missing)."""

    sistemas_integracion: Mapping[str, int]  # {"MPRO": <id>, "SOFTRESTAURANT": <id>}
    estatus_proveedor: Mapping[str, int]  # {"ACTIVO": <id>, "EN REVISION": <id>, ...}
    estatus_sincronizacion: Mapping[str, int]  # {"PENDIENTE": <id>, "OK": <id>, "ERROR": <id>}
    monedas_por_clave: Mapping[str, int]  # {"MXN": <id>, "USD": <id>}
    regimenes_por_clave_sat: Mapping[str, int]  # {"601": <id>}
    tipos_proveedor_por_desc: Mapping[str, int]  # {"INSUMOS": <id>, "SERVICIOS": <id>}
    tipos_documento_por_desc: Mapping[str, int]  # {"CONSTANCIA DE SITUACION FISCAL": <id>, ...}
    documentos_obligatorios_proveedor: frozenset[str]  # descriptions with EsObligatorio=1 from SQL
    bancos_por_clave: Mapping[str, int] = field(default_factory=dict)  # {"012": <BancoID>, ...}
    bancos_clave_por_id: Mapping[int, str] = field(default_factory=dict)  # {<BancoID>: "012"}

    def require_sistema_id(self, sistema: SistemaDestinoAlta) -> int:
        val = self.sistemas_integracion.get(sistema.value)
        if val is None:
            raise ValueError(f"CATALOGO_SISTEMA_INTEGRACION_NO_RESUELTO:{sistema.value}")
        return int(val)

    def require_estatus_proveedor_id(self, descripcion: str) -> int:
        key = str(descripcion or "").strip().upper()
        val = self.estatus_proveedor.get(key)
        if val is None:
            raise ValueError(f"CATALOGO_ESTATUS_PROVEEDOR_NO_RESUELTO:{key}")
        return int(val)

    def require_estatus_sync_id(self, descripcion: str) -> int:
        key = str(descripcion or "").strip().upper()
        val = self.estatus_sincronizacion.get(key)
        if val is None:
            raise ValueError(f"CATALOGO_ESTATUS_SYNC_NO_RESUELTO:{key}")
        return int(val)

    def require_moneda_id(self, clave_moneda: str) -> int:
        key = str(clave_moneda or "").strip().upper()
        val = self.monedas_por_clave.get(key)
        if val is None:
            raise ValueError(f"CATALOGO_MONEDA_NO_RESUELTA:{key}")
        return int(val)

    def require_regimen_fiscal_id(self, clave_sat: str) -> int:
        key = str(clave_sat or "").strip().upper()
        val = self.regimenes_por_clave_sat.get(key)
        if val is None:
            raise ValueError(f"CATALOGO_REGIMEN_FISCAL_NO_RESUELTO:{key}")
        return int(val)

    def require_tipo_proveedor_id(self, descripcion: str) -> int:
        key = str(descripcion or "").strip().upper()
        val = self.tipos_proveedor_por_desc.get(key)
        if val is None:
            raise ValueError(f"CATALOGO_TIPO_PROVEEDOR_NO_RESUELTO:{key}")
        return int(val)

    def require_tipo_documento_id(self, descripcion: str) -> int:
        key = str(descripcion or "").strip().upper()
        val = self.tipos_documento_por_desc.get(key)
        if val is None:
            raise ValueError(f"CATALOGO_TIPO_DOCUMENTO_NO_RESUELTO:{key}")
        return int(val)

    def resolve_banco_id(self, *, clave_banco: str | None = None, banco_id: int | None = None) -> tuple[int, str | None]:
        """Dynamically resolve bank against dbo.Proveedor_Bancos without hardcoding numeric IDs."""
        clean_clave = str(clave_banco or "").strip().upper()
        if clean_clave:
            resolved_id = self.bancos_por_clave.get(clean_clave)
            if resolved_id is None:
                raise ValueError(f"CATALOGO_BANCO_NO_RESUELTO:{clean_clave}")
            return int(resolved_id), clean_clave
        if banco_id is not None and int(banco_id) in self.bancos_clave_por_id:
            return int(banco_id), self.bancos_clave_por_id[int(banco_id)]
        raise ValueError(f"CATALOGO_BANCO_NO_RESUELTO:{banco_id or 'EMPTY'}")


@dataclass(frozen=True)
class DocumentoAdjuntoAlta:
    """Document attached by Solicitante referencing canonical document description (resolved via SQL)."""

    tipo_documento_descripcion: str
    nombre_archivo: str
    ruta_archivo: str
    hash_archivo: str
    fecha_emision: str | None = None
    fecha_vencimiento: str | None = None
    validado: bool = False
    observaciones_validacion: str = ""
    tamano_bytes: int | None = None

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "tipo_documento_descripcion": str(self.tipo_documento_descripcion or "").strip().upper(),
            "nombre_archivo": str(self.nombre_archivo or "").strip(),
            "ruta_archivo": str(self.ruta_archivo or "").strip(),
            "hash_archivo": str(self.hash_archivo or "").strip().lower(),
            "fecha_emision": self.fecha_emision,
            "fecha_vencimiento": self.fecha_vencimiento,
            "tamano_bytes": int(self.tamano_bytes) if self.tamano_bytes is not None else None,
        }


@dataclass(frozen=True)
class CuentaBancariaProveedorAlta:
    """Supplier bank account referencing dynamic SQL bank & currency catalogs (zero hardcoded IDs)."""

    clave_moneda: str
    titular_cuenta: str
    rfc_titular: str
    cuenta: str
    clabe: str
    clave_banco: str = ""
    banco_id: int | None = None
    es_principal: bool = True

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "clave_banco": str(self.clave_banco or "").strip().upper(),
            "banco_id": int(self.banco_id) if self.banco_id is not None else None,
            "clave_moneda": str(self.clave_moneda or "").strip().upper(),
            "titular_cuenta": str(self.titular_cuenta or "").strip(),
            "rfc_titular": str(self.rfc_titular or "").strip().upper(),
            "cuenta": str(self.cuenta or "").strip(),
            "clabe": str(self.clabe or "").strip(),
            "es_principal": bool(self.es_principal),
        }


@dataclass(frozen=True)
class ObservacionAuditoria:
    campo_o_documento: str
    observacion: str
    severidad: str = "BLOQUEANTE"

    def to_dict(self) -> dict[str, str]:
        return {
            "campo_o_documento": str(self.campo_o_documento or "").strip(),
            "observacion": str(self.observacion or "").strip(),
            "severidad": str(self.severidad or "BLOQUEANTE").strip().upper(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ObservacionAuditoria":
        return cls(
            campo_o_documento=str(data.get("campo_o_documento") or "").strip(),
            observacion=str(data.get("observacion") or "").strip(),
            severidad=str(data.get("severidad") or "BLOQUEANTE").strip().upper(),
        )


@dataclass(frozen=True)
class PayloadAltaCliente:
    """Client payload aligned with dbo.CRM_ClientesSolicitudesAlta & dbo.Cliente_Catalogo."""

    rfc: str
    razon_social: str
    nombre_comercial: str
    clave_moneda: str = "MXN"
    tipo_persona: str = "M"
    regimen_fiscal: str = ""
    uso_cfdi: str = ""
    email_facturacion: str = ""
    telefono_facturacion: str = ""
    calle: str = ""
    numero_exterior: str = ""
    numero_interior: str = ""
    colonia: str = ""
    municipio: str = ""
    ciudad: str = ""
    estado: str = ""
    pais: str = "MEXICO"
    codigo_postal: str = ""
    contacto_principal_nombre: str = ""
    contacto_principal_email: str = ""
    contacto_principal_telefono: str = ""
    contacto_principal_puesto: str = ""
    cuenta_crm_id: str | None = None
    requiere_credito: bool = False
    limite_credito_solicitado: float = 0.0
    dias_credito_solicitados: int = 0
    condiciones_pago_solicitadas: str = ""
    observaciones_solicitante: str = ""
    documentos: tuple[DocumentoAdjuntoAlta, ...] = ()
    sistemas_destino: tuple[SistemaDestinoAlta, ...] = (
        SistemaDestinoAlta.SOFTRESTAURANT,
        SistemaDestinoAlta.MPRO,
    )

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "rfc": str(self.rfc or "").strip().upper(),
            "razon_social": str(self.razon_social or "").strip(),
            "nombre_comercial": str(self.nombre_comercial or "").strip(),
            "clave_moneda": str(self.clave_moneda or "MXN").strip().upper(),
            "tipo_persona": str(self.tipo_persona or "M").strip().upper()[:1],
            "regimen_fiscal": str(self.regimen_fiscal or "").strip(),
            "uso_cfdi": str(self.uso_cfdi or "").strip().upper(),
            "email_facturacion": str(self.email_facturacion or "").strip().lower(),
            "telefono_facturacion": str(self.telefono_facturacion or "").strip(),
            "calle": str(self.calle or "").strip(),
            "numero_exterior": str(self.numero_exterior or "").strip(),
            "numero_interior": str(self.numero_interior or "").strip(),
            "colonia": str(self.colonia or "").strip(),
            "municipio": str(self.municipio or "").strip(),
            "ciudad": str(self.ciudad or "").strip(),
            "estado": str(self.estado or "").strip(),
            "pais": str(self.pais or "MEXICO").strip(),
            "codigo_postal": str(self.codigo_postal or "").strip(),
            "contacto_principal_nombre": str(self.contacto_principal_nombre or "").strip(),
            "contacto_principal_email": str(self.contacto_principal_email or "").strip().lower(),
            "contacto_principal_telefono": str(self.contacto_principal_telefono or "").strip(),
            "contacto_principal_puesto": str(self.contacto_principal_puesto or "").strip(),
            "cuenta_crm_id": str(self.cuenta_crm_id).strip() if self.cuenta_crm_id else None,
            "requiere_credito": bool(self.requiere_credito),
            "limite_credito_solicitado": round(float(self.limite_credito_solicitado or 0.0), 2),
            "dias_credito_solicitados": int(self.dias_credito_solicitados or 0),
            "condiciones_pago_solicitadas": str(self.condiciones_pago_solicitadas or "").strip(),
            "observaciones_solicitante": str(self.observaciones_solicitante or "").strip(),
            "documentos": [d.to_canonical_dict() for d in self.documentos],
            "sistemas_destino": sorted({s.value for s in self.sistemas_destino}),
        }


@dataclass(frozen=True)
class PayloadAltaProveedor:
    """Supplier payload using semantic catalog codes (resolved dynamically from SQL catalogs)."""

    rfc: str
    razon_social: str
    nombre_comercial: str
    clave_regimen_fiscal_sat: str
    tipo_proveedor_descripcion: str
    clave_moneda: str
    tipo_persona: str = "M"
    dias_credito: int = 0
    limite_credito: float = 0.0
    email_principal: str = ""
    telefono_principal: str = ""
    ciudad: str = ""
    estado: str = ""
    pais: str = "MEXICO"
    codigo_postal: str = ""
    curp: str = ""
    cuentas_bancarias: tuple[CuentaBancariaProveedorAlta, ...] = ()
    documentos: tuple[DocumentoAdjuntoAlta, ...] = ()
    sistemas_destino: tuple[SistemaDestinoAlta, ...] = (
        SistemaDestinoAlta.SOFTRESTAURANT,
        SistemaDestinoAlta.MPRO,
    )
    observaciones_solicitante: str = ""

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "rfc": str(self.rfc or "").strip().upper(),
            "curp": str(self.curp or "").strip().upper(),
            "razon_social": str(self.razon_social or "").strip(),
            "nombre_comercial": str(self.nombre_comercial or "").strip(),
            "tipo_persona": str(self.tipo_persona or "M").strip().upper()[:1],
            "clave_regimen_fiscal_sat": str(self.clave_regimen_fiscal_sat or "").strip().upper(),
            "tipo_proveedor_descripcion": str(self.tipo_proveedor_descripcion or "").strip().upper(),
            "clave_moneda": str(self.clave_moneda or "").strip().upper(),
            "dias_credito": int(self.dias_credito or 0),
            "limite_credito": round(float(self.limite_credito or 0.0), 2),
            "email_principal": str(self.email_principal or "").strip().lower(),
            "telefono_principal": str(self.telefono_principal or "").strip(),
            "ciudad": str(self.ciudad or "").strip(),
            "estado": str(self.estado or "").strip(),
            "pais": str(self.pais or "MEXICO").strip(),
            "codigo_postal": str(self.codigo_postal or "").strip(),
            "cuentas_bancarias": [c.to_canonical_dict() for c in self.cuentas_bancarias],
            "documentos": [d.to_canonical_dict() for d in self.documentos],
            "sistemas_destino": sorted({s.value for s in self.sistemas_destino}),
            "observaciones_solicitante": str(self.observaciones_solicitante or "").strip(),
        }


def compute_payload_version_hash(
    *,
    tipo_alta: TipoAltaMaestra,
    empresa_id: str,
    unidad_negocio_pk: str | None,
    version_numero: int,
    payload_dict: Mapping[str, Any],
) -> str:
    canonical = {
        "tipo_alta": tipo_alta.value,
        "empresa_id": str(empresa_id or "").strip(),
        "unidad_negocio_pk": str(unidad_negocio_pk or "").strip() or None,
        "version_numero": int(version_numero),
        "payload": dict(payload_dict),
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class EstadoIntegracionDestino:
    """Persistent per-destination reconciliation & idempotency record (EDARSAHUB authoritative)."""

    sistema_destino: str
    sistema_integracion_id: int
    tabla_destino: str
    estatus_sincronizacion_desc: str  # PENDIENTE | OK | ERROR
    estatus_sincronizacion_id: int
    idempotency_key: str
    clave_externa: str | None = None
    verificado_post_escritura: bool = False
    codigo_bloqueo: str | None = None
    mensaje_error: str | None = None
    actualizado_en_utc: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "sistema_destino": self.sistema_destino,
            "sistema_integracion_id": int(self.sistema_integracion_id),
            "tabla_destino": self.tabla_destino,
            "estatus_sincronizacion_desc": self.estatus_sincronizacion_desc,
            "estatus_sincronizacion_id": int(self.estatus_sincronizacion_id),
            "idempotency_key": self.idempotency_key,
            "clave_externa": self.clave_externa,
            "verificado_post_escritura": bool(self.verificado_post_escritura),
            "codigo_bloqueo": self.codigo_bloqueo,
            "mensaje_error": self.mensaje_error,
            "actualizado_en_utc": self.actualizado_en_utc,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EstadoIntegracionDestino":
        return cls(
            sistema_destino=str(data["sistema_destino"]).strip().upper(),
            sistema_integracion_id=int(data["sistema_integracion_id"]),
            tabla_destino=str(data.get("tabla_destino") or ""),
            estatus_sincronizacion_desc=str(data.get("estatus_sincronizacion_desc") or "PENDIENTE").strip().upper(),
            estatus_sincronizacion_id=int(data.get("estatus_sincronizacion_id") or 0),
            idempotency_key=str(data.get("idempotency_key") or ""),
            clave_externa=str(data["clave_externa"]).strip() if data.get("clave_externa") else None,
            verificado_post_escritura=bool(data.get("verificado_post_escritura", False)),
            codigo_bloqueo=str(data["codigo_bloqueo"]).strip() if data.get("codigo_bloqueo") else None,
            mensaje_error=str(data["mensaje_error"]).strip() if data.get("mensaje_error") else None,
            actualizado_en_utc=str(data.get("actualizado_en_utc") or ""),
        )


@dataclass(frozen=True)
class ResultadoIntegracionExterna:
    sistema_destino: str
    sistema_integracion_id: int
    tabla_destino: str
    estatus: str  # EJECUTADO_VERIFICADO | OMITIDO_IDEMPOTENTE | BLOQUEADO_ACREDITACION | ERROR
    clave_externa: str | None = None
    verificado_post_escritura: bool = False
    estatus_sincronizacion_desc: str = "PENDIENTE"
    estatus_sincronizacion_id: int = 0
    codigo_bloqueo: str | None = None
    detalle: str = ""
    evidencia_before_after: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class IntencionNotificacionAlta:
    """Notification intent compatible with core.communications (deduplicated, server-resolved, PII/CLABE-safe)."""

    modulo: str
    evento: str
    canal: str
    modo_envio: str
    entidad_id: str
    folio: str
    destinatario_usuario_id: int
    rol_destinatario: str
    deduplication_key: str
    resumen_seguro: str


@dataclass(frozen=True)
class ExpedienteAltaCanonico:
    """Read-model projection hydrated strictly from canonical SQL persistence (never in-memory engine)."""

    expediente_id: str  # SolicitudID (CRM_ClientesSolicitudesAlta) or str(ProveedorID) (Proveedor_Catalogo)
    folio: str  # FolioSolicitud (SOL-######) or CodigoProveedor (PROV-######)
    tipo_alta: TipoAltaMaestra
    empresa_id: str
    unidad_negocio_pk: str | None
    solicitante_id: int
    solicitante_email: str
    estado: EstadoSolicitudAlta
    version_numero: int
    payload: dict[str, Any]
    payload_version_hash: str
    sistemas_destino: tuple[SistemaDestinoAlta, ...]
    creado_en_utc: str
    actualizado_en_utc: str
    auditor_id: int | None = None
    auditor_email: str | None = None
    validacion_auditor_version_hash: str | None = None
    observaciones_auditoria: tuple[ObservacionAuditoria, ...] = ()
    autorizacion_sql_id: int | None = None
    autorizacion_sql_folio: str | None = None
    autorizador_id: int | None = None
    autorizador_email: str | None = None
    autorizacion_version_hash: str | None = None
    autorizacion_evidencia: Mapping[str, Any] | None = None
    entidad_canonica_id: int | None = None  # ClienteIDGenerado or ProveedorID in EDARSAHUB
    tarea_activa_ref: str | None = None
    estados_destinos: Mapping[str, EstadoIntegracionDestino] = field(default_factory=dict)


def sanitizar_payload_para_auditoria(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return a masked copy of payload suitable for logs, task metadata, and non-privileged views."""
    clean = dict(payload)
    if "documentos" in clean and isinstance(clean["documentos"], list):
        clean["documentos"] = [
            {
                "tipo_documento_descripcion": d.get("tipo_documento_descripcion"),
                "nombre_archivo": d.get("nombre_archivo"),
                "ruta_protegida": enmascarar_ruta_documento(d.get("ruta_archivo"), d.get("hash_archivo")),
                "hash_archivo": d.get("hash_archivo"),
                "fecha_emision": d.get("fecha_emision"),
                "fecha_vencimiento": d.get("fecha_vencimiento"),
            }
            for d in clean["documentos"]
            if isinstance(d, Mapping)
        ]
    if "cuentas_bancarias" in clean and isinstance(clean["cuentas_bancarias"], list):
        clean["cuentas_bancarias"] = [
            {
                "clave_banco": c.get("clave_banco"),
                "banco_id": c.get("banco_id"),
                "clave_moneda": c.get("clave_moneda"),
                "titular_cuenta": c.get("titular_cuenta"),
                "rfc_titular": c.get("rfc_titular"),
                "cuenta_enmascarada": enmascarar_cuenta(c.get("cuenta")),
                "clabe_enmascarada": enmascarar_clabe(c.get("clabe")),
                "es_principal": bool(c.get("es_principal", True)),
            }
            for c in clean["cuentas_bancarias"]
            if isinstance(c, Mapping)
        ]
    return clean


def proyectar_expediente_seguro(
    expediente: ExpedienteAltaCanonico,
    *,
    incluir_datos_sensibles: bool = False,
) -> dict[str, Any]:
    """Project expediente for API/audit consumers, masking fiscal paths & CLABE/account by default."""
    payload_view = dict(expediente.payload) if incluir_datos_sensibles else sanitizar_payload_para_auditoria(expediente.payload)
    return {
        "expediente_id": expediente.expediente_id,
        "folio": expediente.folio,
        "tipo_alta": expediente.tipo_alta.value,
        "empresa_id": expediente.empresa_id,
        "unidad_negocio_pk": expediente.unidad_negocio_pk,
        "estado": expediente.estado.value,
        "version_numero": expediente.version_numero,
        "payload_version_hash": expediente.payload_version_hash,
        "sistemas_destino": [s.value for s in expediente.sistemas_destino],
        "entidad_canonica_id": expediente.entidad_canonica_id,
        "autorizacion_sql_id": expediente.autorizacion_sql_id,
        "autorizacion_sql_folio": expediente.autorizacion_sql_folio,
        "tarea_activa_ref": expediente.tarea_activa_ref,
        "estados_destinos": {k: v.to_dict() for k, v in expediente.estados_destinos.items()},
        "payload": payload_view,
    }
