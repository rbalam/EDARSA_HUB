"""Fail-closed RBAC SQL, Authorization Matrix, Corporate Governance & Director General Policy (R3).

Aligned with parallel SEC_RBAC handoff HO-INTEGRACIONES-SECRBAC-26DA0A4611E88272
and certified evidence SEM-REQUEST-092E897B533760A1524B78D9:
1. Definitive authorization of Proveedores MANDATORILY belongs to the accredited Director General.
2. NEVER equates role DIRECCION (or ADMIN/SUPERADMIN) to Director General.
3. NEVER creates roles or grants permissions automatically or by inference.
4. Enforces strict separation of duties: Solicitante != Auditor != Autorizador.
5. Joins dbo.Gobierno_PersonaEmpresaRol canonically through dbo.Gobierno_PersonaVinculo (UsuarioID -> PersonaID).
6. Re-validates live SQL authorization, exact payload_version_hash & live DG appointment before EVERY execution.
7. Protects access to unmasked fiscal & banking documentation fail-closed by RBAC + empresa scope.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Mapping, Protocol, Sequence

from .contracts import EstadoSolicitudAlta, ExpedienteAltaCanonico, TipoAltaMaestra

DG_FACULTAD_HANDOFF_REF = "HO-INTEGRACIONES-SECRBAC-26DA0A4611E88272"
DG_EVIDENCE_JOB_REF = "SEM-REQUEST-092E897B533760A1524B78D9"

_SYNTHETIC_EMAILS: frozenset[str] = frozenset({
    "worker@edarsahub.local",
    "worker-publisher@edarsahub.local",
    "universal-worker-v4@edarsa.local",
    "system@edarsahub.local",
    "noreply@edarsahub.local",
})

TIPO_AUTORIZACION_CLIENTE_ALTA = "AUT_CLIENTE_ALTA"
TIPO_AUTORIZACION_PROVEEDOR_ALTA = "AUT_PROVEEDOR_ALTA"

PERMISO_CLIENTE_SOLICITAR = "CLIENTE_ALTA_SOLICITAR"
PERMISO_PROVEEDOR_SOLICITAR = "PROVEEDOR_ALTA_SOLICITAR"
PERMISO_ALTA_AUDITAR = "ALTA_MAESTRA_AUDITAR"
PERMISO_CLIENTE_AUTORIZAR = "CLIENTE_ALTA_AUTORIZAR"
PERMISO_PROVEEDOR_AUTORIZAR_DG = "PROVEEDOR_ALTA_AUTORIZAR_DG"
PERMISO_DOCUMENTOS_SENSIBLES_VER = "ALTA_MAESTRA_DOCUMENTOS_VER"

ROL_CORPORATIVO_DIRECTOR_GENERAL = "DIRECTOR_GENERAL"
ROLES_AUDITOR_PERMITIDOS: frozenset[str] = frozenset({"AUDITOR", "CRM_AUDIT"})

_UUID_NAMESPACE_EDARSA_USER = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")


class AuthorityPolicyError(PermissionError):
    """Fail-closed RBAC, separation-of-duties, document protection, or Director General failure."""


@dataclass(frozen=True)
class ActorAutenticadoSQL:
    usuario_id: int
    email: str
    auth_source: str = "SQL_CANONICAL_RBAC"
    activo: bool = True
    empresas_autorizadas: tuple[str, ...] = ()
    roles_codigos: tuple[str, ...] = ()
    permisos_sql: tuple[str, ...] = ()
    public_uuid: str | None = None

    @property
    def normalized_email(self) -> str:
        return str(self.email or "").strip().lower()

    @property
    def roles_set(self) -> frozenset[str]:
        return frozenset(str(r).strip().upper() for r in self.roles_codigos if str(r).strip())

    @property
    def permisos_set(self) -> frozenset[str]:
        return frozenset(str(p).strip().upper() for p in self.permisos_sql if str(p).strip())

    @property
    def empresas_set(self) -> frozenset[str]:
        return frozenset(str(e).strip() for e in self.empresas_autorizadas if str(e).strip())

    @property
    def sql_user_uuid_ref(self) -> str:
        """Canonical UNIQUEIDENTIFIER representation for CRM_ClientesSolicitudesAlta user columns."""
        if self.public_uuid:
            return str(uuid.UUID(str(self.public_uuid).strip()))
        return str(uuid.uuid5(_UUID_NAMESPACE_EDARSA_USER, f"edarsahub-usuario-{int(self.usuario_id)}"))


@dataclass(frozen=True)
class RegistroMatrizAutorizacion:
    matriz_autorizacion_id: int
    codigo_tipo_autorizacion: str
    nivel_autorizacion: int
    rol_id: int | None
    rol_codigo: str | None
    usuario_id: int | None
    empresa_id: str | None = None
    activo: bool = True
    facultad_director_general_acreditada: bool = False


@dataclass(frozen=True)
class NombramientoGobiernoCorporativo:
    persona_empresa_rol_id: int
    usuario_id: int
    empresa_id: str
    rol_corporativo_codigo: str
    facultades: str
    vigente_desde: str | None = None
    vigente_hasta: str | None = None
    activo: bool = True
    requiere_facultades: bool = True


@dataclass(frozen=True)
class EvidenciaAutorizacionDefinitiva:
    tipo_alta: str
    tipo_autorizacion_codigo: str
    empresa_id: str
    actor_usuario_id: int
    actor_email: str
    matriz_autorizacion_id: int
    director_general_verificado: bool
    gobierno_persona_empresa_rol_id: int | None
    payload_version_hash: str
    version_numero: int
    autorizado_en_utc: str
    handoff_acreditacion_ref: str = DG_FACULTAD_HANDOFF_REF
    evidencia_rbac_ref: str = DG_EVIDENCE_JOB_REF

    def to_dict(self) -> dict[str, Any]:
        return {
            "tipo_alta": self.tipo_alta,
            "tipo_autorizacion_codigo": self.tipo_autorizacion_codigo,
            "empresa_id": self.empresa_id,
            "actor_usuario_id": self.actor_usuario_id,
            "actor_email": self.actor_email,
            "matriz_autorizacion_id": self.matriz_autorizacion_id,
            "director_general_verificado": self.director_general_verificado,
            "gobierno_persona_empresa_rol_id": self.gobierno_persona_empresa_rol_id,
            "payload_version_hash": self.payload_version_hash,
            "version_numero": self.version_numero,
            "autorizado_en_utc": self.autorizado_en_utc,
            "handoff_acreditacion_ref": self.handoff_acreditacion_ref,
            "evidencia_rbac_ref": self.evidencia_rbac_ref,
        }


class ProveedorAutoridadSQL(Protocol):
    def obtener_registros_matriz(
        self,
        *,
        codigo_tipo_autorizacion: str,
        empresa_id: str,
    ) -> Sequence[RegistroMatrizAutorizacion]:
        ...

    def obtener_nombramientos_gobierno(
        self,
        *,
        usuario_id: int,
        empresa_id: str,
    ) -> Sequence[NombramientoGobiernoCorporativo]:
        ...


class CanonicalSQLAuthorityProvider:
    """Read-only provider over canonical EDARSAHUB tables (never creates roles or grants permissions)."""

    def __init__(self, fetch_all_fn: Any = None) -> None:
        self._fetch_all = fetch_all_fn

    def _run_readonly(self, sql: str, params: tuple[Any, ...]) -> list[Mapping[str, Any]]:
        if self._fetch_all is None:
            from core.sql_first.db import fetch_all_dict
            return list(fetch_all_dict(sql, list(params)))
        return list(self._fetch_all(sql, params))

    def obtener_registros_matriz(
        self,
        *,
        codigo_tipo_autorizacion: str,
        empresa_id: str,
    ) -> list[RegistroMatrizAutorizacion]:
        sql = (
            "SELECT m.MatrizAutorizacionID, t.CodigoTipoAutorizacion, m.NivelAutorizacion, "
            "m.RolID, r.CodigoRol, m.UsuarioID, m.Activo "
            "FROM dbo.Usuario_MatrizAutorizacion m "
            "INNER JOIN dbo.Usuario_TiposAutorizacion t ON t.TipoAutorizacionID = m.TipoAutorizacionID "
            "LEFT JOIN dbo.Usuario_Roles r ON r.RolID = m.RolID "
            "WHERE m.Activo = 1 AND t.Activo = 1 AND t.CodigoTipoAutorizacion = %s"
        )
        rows = self._run_readonly(sql, (str(codigo_tipo_autorizacion).strip().upper(),))
        out: list[RegistroMatrizAutorizacion] = []
        for row in rows:
            rol_cod = str(row.get("CodigoRol") or "").strip().upper() or None
            out.append(
                RegistroMatrizAutorizacion(
                    matriz_autorizacion_id=int(row["MatrizAutorizacionID"]),
                    codigo_tipo_autorizacion=str(row["CodigoTipoAutorizacion"]).strip().upper(),
                    nivel_autorizacion=int(row.get("NivelAutorizacion") or 1),
                    rol_id=int(row["RolID"]) if row.get("RolID") is not None else None,
                    rol_codigo=rol_cod,
                    usuario_id=int(row["UsuarioID"]) if row.get("UsuarioID") is not None else None,
                    empresa_id=empresa_id,
                    activo=bool(row.get("Activo", False)),
                    # DIRECCION or SUPERADMIN alone is NEVER inferred as Director General
                    facultad_director_general_acreditada=(
                        rol_cod == ROL_CORPORATIVO_DIRECTOR_GENERAL
                        or bool(row.get("FacultadDirectorGeneralAcreditada", False))
                    ),
                )
            )
        return out

    def obtener_nombramientos_gobierno(
        self,
        *,
        usuario_id: int,
        empresa_id: str,
    ) -> list[NombramientoGobiernoCorporativo]:
        """Canonically links authenticated UsuarioID -> Gobierno_PersonaVinculo -> Gobierno_PersonaEmpresaRol."""
        sql = (
            "SELECT per.PersonaEmpresaRolID, pv.UsuarioID, per.EmpresaID, rc.Codigo AS RolCodigo, "
            "per.Facultades, per.VigenteDesde, per.VigenteHasta, per.Activo, rc.RequiereFacultades "
            "FROM dbo.Gobierno_PersonaEmpresaRol per "
            "INNER JOIN dbo.Gobierno_PersonaVinculo pv ON pv.PersonaID = per.PersonaID AND pv.Activo = 1 "
            "INNER JOIN dbo.Gobierno_RolCorporativoCatalogo rc ON rc.RolCorporativoID = per.RolCorporativoID "
            "WHERE per.Activo = 1 AND rc.Activo = 1 "
            "AND CAST(per.EmpresaID AS VARCHAR(64)) = %s "
            "AND pv.UsuarioID = %s"
        )
        rows = self._run_readonly(sql, (str(empresa_id).strip(), int(usuario_id)))
        return [
            NombramientoGobiernoCorporativo(
                persona_empresa_rol_id=int(row["PersonaEmpresaRolID"]),
                usuario_id=int(row.get("UsuarioID") or usuario_id),
                empresa_id=str(row["EmpresaID"]).strip(),
                rol_corporativo_codigo=str(row.get("RolCodigo") or "").strip().upper(),
                facultades=str(row.get("Facultades") or "").strip(),
                vigente_desde=str(row["VigenteDesde"])[:10] if row.get("VigenteDesde") else None,
                vigente_hasta=str(row["VigenteHasta"])[:10] if row.get("VigenteHasta") else None,
                activo=bool(row.get("Activo", False)),
                requiere_facultades=bool(row.get("RequiereFacultades", True)),
            )
            for row in rows
        ]


def _assert_authenticated_human_actor(actor: ActorAutenticadoSQL, empresa_id: str) -> None:
    if not isinstance(actor, ActorAutenticadoSQL):
        raise AuthorityPolicyError("ACTOR_NO_AUTENTICADO")
    if not actor.activo:
        raise AuthorityPolicyError("ACTOR_INACTIVO")
    if str(actor.auth_source or "").strip().upper() != "SQL_CANONICAL_RBAC":
        raise AuthorityPolicyError("ACTOR_AUTH_SOURCE_NO_CANONICO")
    if not isinstance(actor.usuario_id, int) or isinstance(actor.usuario_id, bool) or actor.usuario_id <= 0:
        raise AuthorityPolicyError("ACTOR_USUARIO_ID_INVALIDO")
    if not actor.normalized_email or actor.normalized_email in _SYNTHETIC_EMAILS:
        raise AuthorityPolicyError("ACTOR_IDENTIDAD_SINTETICA_PROHIBIDA")
    emp = str(empresa_id or "").strip()
    if not emp:
        raise AuthorityPolicyError("EMPRESA_ID_REQUERIDA")
    if emp not in actor.empresas_set:
        raise AuthorityPolicyError(f"EMPRESA_SCOPE_FORBIDDEN:{emp}")


def verificar_solicitante(
    actor: ActorAutenticadoSQL,
    *,
    empresa_id: str,
    tipo_alta: TipoAltaMaestra,
) -> None:
    _assert_authenticated_human_actor(actor, empresa_id)
    required_perm = (
        PERMISO_CLIENTE_SOLICITAR if tipo_alta == TipoAltaMaestra.CLIENTE else PERMISO_PROVEEDOR_SOLICITAR
    )
    if required_perm not in actor.permisos_set:
        raise AuthorityPolicyError(f"SOLICITANTE_PERMISO_SQL_FALTANTE:{required_perm}")


def verificar_auditor(
    actor: ActorAutenticadoSQL,
    *,
    empresa_id: str,
    expediente: ExpedienteAltaCanonico,
) -> None:
    _assert_authenticated_human_actor(actor, empresa_id)
    if str(expediente.empresa_id) != str(empresa_id):
        raise AuthorityPolicyError("SOLICITUD_EMPRESA_MISMATCH")
    if actor.usuario_id == expediente.solicitante_id:
        raise AuthorityPolicyError("SEPARACION_FUNCIONES_VIOLADA:SOLICITANTE_NO_PUEDE_AUDITAR")
    if PERMISO_ALTA_AUDITAR not in actor.permisos_set and not (actor.roles_set & ROLES_AUDITOR_PERMITIDOS):
        raise AuthorityPolicyError("AUDITOR_FACULTAD_SQL_NO_ACREDITADA")


def verificar_ejecutor(
    actor: ActorAutenticadoSQL,
    *,
    empresa_id: str,
) -> None:
    """Fail-closed identity & company-scope verification for external destination execution."""
    _assert_authenticated_human_actor(actor, empresa_id)


def verificar_acceso_documentacion_sensible(
    actor: ActorAutenticadoSQL,
    *,
    expediente: ExpedienteAltaCanonico,
) -> None:
    """Fail-closed RBAC guard controlling access to unmasked fiscal & banking documents."""
    _assert_authenticated_human_actor(actor, expediente.empresa_id)
    if actor.usuario_id == expediente.solicitante_id:
        return
    if PERMISO_DOCUMENTOS_SENSIBLES_VER in actor.permisos_set:
        return
    if PERMISO_ALTA_AUDITAR in actor.permisos_set or (actor.roles_set & ROLES_AUDITOR_PERMITIDOS):
        return
    if expediente.tipo_alta == TipoAltaMaestra.CLIENTE and PERMISO_CLIENTE_AUTORIZAR in actor.permisos_set:
        return
    if expediente.tipo_alta == TipoAltaMaestra.PROVEEDOR and PERMISO_PROVEEDOR_AUTORIZAR_DG in actor.permisos_set:
        return
    raise AuthorityPolicyError("DOCUMENTACION_FISCAL_BANCARIA_ACCESO_DENEGADO")


def _parse_iso_date(raw: str | None) -> date | None:
    if not raw:
        return None
    return date.fromisoformat(str(raw).strip()[:10])


def _matches_matrix_entry(actor: ActorAutenticadoSQL, reg: RegistroMatrizAutorizacion, empresa_id: str) -> bool:
    if not reg.activo:
        return False
    if reg.empresa_id is not None and str(reg.empresa_id).strip() != str(empresa_id).strip():
        return False
    if reg.usuario_id is not None and reg.usuario_id == actor.usuario_id:
        return True
    if reg.rol_codigo and reg.rol_codigo.strip().upper() in actor.roles_set:
        return True
    return False


def _verify_active_dg_nombramiento(
    *,
    usuario_id: int,
    empresa_id: str,
    authority_provider: ProveedorAutoridadSQL,
    today: date,
    has_direccion_role: bool = False,
) -> NombramientoGobiernoCorporativo:
    nombramientos = authority_provider.obtener_nombramientos_gobierno(
        usuario_id=usuario_id,
        empresa_id=empresa_id,
    )
    dg_candidates = [
        n for n in nombramientos
        if n.activo
        and str(n.empresa_id).strip() == str(empresa_id).strip()
        and n.usuario_id == usuario_id
        and str(n.rol_corporativo_codigo or "").strip().upper() == ROL_CORPORATIVO_DIRECTOR_GENERAL
    ]
    if not dg_candidates:
        if has_direccion_role:
            raise AuthorityPolicyError("DIRECCION_ROLE_NOT_EQUIVALENT_TO_DIRECTOR_GENERAL")
        raise AuthorityPolicyError("PROVEEDOR_DIRECTOR_GENERAL_FACULTAD_NO_ACREDITADA:GOBIERNO")

    expired_seen = False
    for cand in dg_candidates:
        desde = _parse_iso_date(cand.vigente_desde)
        hasta = _parse_iso_date(cand.vigente_hasta)
        if desde is not None and today < desde:
            continue
        if hasta is not None and today > hasta:
            expired_seen = True
            continue
        if cand.requiere_facultades and not str(cand.facultades or "").strip():
            continue
        return cand

    if expired_seen:
        raise AuthorityPolicyError("DIRECTOR_GENERAL_NOMBRAMIENTO_VENCIDO")
    raise AuthorityPolicyError("PROVEEDOR_DIRECTOR_GENERAL_FACULTAD_NO_ACREDITADA:FACULTADES_O_VIGENCIA")


def verificar_autoridad_definitiva(
    actor: ActorAutenticadoSQL,
    *,
    empresa_id: str,
    expediente: ExpedienteAltaCanonico,
    authority_provider: ProveedorAutoridadSQL,
    now_utc: datetime | None = None,
) -> EvidenciaAutorizacionDefinitiva:
    """Verify definitive authority fail-closed; mandatory accredited Director General for Proveedores."""
    _assert_authenticated_human_actor(actor, empresa_id)
    if str(expediente.empresa_id) != str(empresa_id):
        raise AuthorityPolicyError("SOLICITUD_EMPRESA_MISMATCH")
    if expediente.estado != EstadoSolicitudAlta.VALIDADA_AUDITOR:
        raise AuthorityPolicyError(f"SOLICITUD_NO_VALIDADA_POR_AUDITOR:{expediente.estado.value}")
    if (
        not expediente.validacion_auditor_version_hash
        or expediente.validacion_auditor_version_hash != expediente.payload_version_hash
    ):
        raise AuthorityPolicyError("VERSION_HASH_INVALIDADA:REQUIERE_REVALIDACION_AUDITOR")
    if actor.usuario_id == expediente.solicitante_id:
        raise AuthorityPolicyError("SEPARACION_FUNCIONES_VIOLADA:SOLICITANTE_NO_PUEDE_AUTORIZAR")
    if expediente.auditor_id is not None and actor.usuario_id == expediente.auditor_id:
        raise AuthorityPolicyError("SEPARACION_FUNCIONES_VIOLADA:AUDITOR_NO_PUEDE_AUTORIZAR")

    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    today = now.date()

    if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
        if PERMISO_CLIENTE_AUTORIZAR not in actor.permisos_set:
            raise AuthorityPolicyError("CLIENTE_AUTORIDAD_COMPETENTE_NO_ACREDITADA:PERMISO_SQL")
        entries = authority_provider.obtener_registros_matriz(
            codigo_tipo_autorizacion=TIPO_AUTORIZACION_CLIENTE_ALTA,
            empresa_id=empresa_id,
        )
        matched = next(
            (e for e in entries if e.codigo_tipo_autorizacion == TIPO_AUTORIZACION_CLIENTE_ALTA and _matches_matrix_entry(actor, e, empresa_id)),
            None,
        )
        if matched is None:
            raise AuthorityPolicyError("CLIENTE_AUTORIDAD_COMPETENTE_NO_ACREDITADA:MATRIZ")
        return EvidenciaAutorizacionDefinitiva(
            tipo_alta=expediente.tipo_alta.value,
            tipo_autorizacion_codigo=TIPO_AUTORIZACION_CLIENTE_ALTA,
            empresa_id=empresa_id,
            actor_usuario_id=actor.usuario_id,
            actor_email=actor.normalized_email,
            matriz_autorizacion_id=matched.matriz_autorizacion_id,
            director_general_verificado=False,
            gobierno_persona_empresa_rol_id=None,
            payload_version_hash=expediente.payload_version_hash,
            version_numero=expediente.version_numero,
            autorizado_en_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )

    # PROVEEDOR: DIRECTOR GENERAL MANDATORY — NEVER EQUATE DIRECCION OR SUPERADMIN
    has_direccion_role = "DIRECCION" in actor.roles_set
    valid_dg = _verify_active_dg_nombramiento(
        usuario_id=actor.usuario_id,
        empresa_id=empresa_id,
        authority_provider=authority_provider,
        today=today,
        has_direccion_role=has_direccion_role,
    )
    if PERMISO_PROVEEDOR_AUTORIZAR_DG not in actor.permisos_set:
        if has_direccion_role:
            raise AuthorityPolicyError("DIRECCION_ROLE_NOT_EQUIVALENT_TO_DIRECTOR_GENERAL")
        raise AuthorityPolicyError("PROVEEDOR_DIRECTOR_GENERAL_FACULTAD_NO_ACREDITADA:PERMISO_SQL")

    matrix_entries = authority_provider.obtener_registros_matriz(
        codigo_tipo_autorizacion=TIPO_AUTORIZACION_PROVEEDOR_ALTA,
        empresa_id=empresa_id,
    )
    matched_dg_matrix = next(
        (
            e for e in matrix_entries
            if e.codigo_tipo_autorizacion == TIPO_AUTORIZACION_PROVEEDOR_ALTA
            and e.facultad_director_general_acreditada is True
            and _matches_matrix_entry(actor, e, empresa_id)
        ),
        None,
    )
    if matched_dg_matrix is None:
        if has_direccion_role:
            raise AuthorityPolicyError("DIRECCION_ROLE_NOT_EQUIVALENT_TO_DIRECTOR_GENERAL")
        raise AuthorityPolicyError("PROVEEDOR_DIRECTOR_GENERAL_FACULTAD_NO_ACREDITADA:MATRIZ")

    return EvidenciaAutorizacionDefinitiva(
        tipo_alta=expediente.tipo_alta.value,
        tipo_autorizacion_codigo=TIPO_AUTORIZACION_PROVEEDOR_ALTA,
        empresa_id=empresa_id,
        actor_usuario_id=actor.usuario_id,
        actor_email=actor.normalized_email,
        matriz_autorizacion_id=matched_dg_matrix.matriz_autorizacion_id,
        director_general_verificado=True,
        gobierno_persona_empresa_rol_id=valid_dg.persona_empresa_rol_id,
        payload_version_hash=expediente.payload_version_hash,
        version_numero=expediente.version_numero,
        autorizado_en_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def revalidar_vigencia_autorizacion_pre_ejecucion(
    *,
    expediente: ExpedienteAltaCanonico,
    snapshot_autorizacion_sql: Mapping[str, Any] | None,
    authority_provider: ProveedorAutoridadSQL,
    now_utc: datetime | None = None,
) -> None:
    """Re-verify exact version hash, live SQL authorization validity, and live DG status before EVERY execution."""
    if not expediente.autorizacion_evidencia or not expediente.autorizacion_sql_id:
        raise AuthorityPolicyError("AUTORIZACION_SQL_OFICIAL_REQUERIDA")
    if (
        expediente.autorizacion_version_hash != expediente.payload_version_hash
        or expediente.validacion_auditor_version_hash != expediente.payload_version_hash
    ):
        raise AuthorityPolicyError("AUTORIZACION_VERSION_HASH_NO_VIGENTE")
    if int(expediente.autorizacion_evidencia.get("version_numero") or 0) != expediente.version_numero:
        raise AuthorityPolicyError("AUTORIZACION_VERSION_NUMERO_MISMATCH")

    if not isinstance(snapshot_autorizacion_sql, Mapping):
        raise AuthorityPolicyError("AUTORIZACION_SQL_NO_ENCONTRADA")
    if snapshot_autorizacion_sql.get("Activo") not in (True, 1):
        raise AuthorityPolicyError("AUTORIZACION_SQL_INACTIVA_O_REVOCADA")
    est = str(snapshot_autorizacion_sql.get("EstatusAutorizacion") or "").strip().upper()
    if est != "AUTORIZADA":
        raise AuthorityPolicyError(f"AUTORIZACION_SQL_NO_VIGENTE:{est}")
    if int(snapshot_autorizacion_sql.get("AutorizacionID") or 0) != int(expediente.autorizacion_sql_id):
        raise AuthorityPolicyError("AUTORIZACION_SQL_ID_MISMATCH")
    justificacion = str(snapshot_autorizacion_sql.get("Justificacion") or "")
    if expediente.payload_version_hash not in justificacion:
        raise AuthorityPolicyError("AUTORIZACION_SQL_HASH_EXPEDIENTE_NO_COINCIDE")

    if expediente.tipo_alta == TipoAltaMaestra.PROVEEDOR:
        if expediente.autorizacion_evidencia.get("director_general_verificado") is not True:
            raise AuthorityPolicyError("PROVEEDOR_DIRECTOR_GENERAL_FACULTAD_NO_ACREDITADA:EJECUCION")
        dg_uid = int(expediente.autorizacion_evidencia.get("actor_usuario_id") or 0)
        if dg_uid <= 0:
            raise AuthorityPolicyError("PROVEEDOR_DIRECTOR_GENERAL_ACTOR_INVALIDO")
        today = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
        _verify_active_dg_nombramiento(
            usuario_id=dg_uid,
            empresa_id=expediente.empresa_id,
            authority_provider=authority_provider,
            today=today,
        )
