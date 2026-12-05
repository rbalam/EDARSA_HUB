"""Acceso RBAC contextual G3B-R2 para FIN_DOCUMENT_EDITION.

Reutiliza exclusivamente core.rbac_sql.service.RBACSQLService y core.rbac_sql.runtime:
- get_permission_scope_by_code_sql
- get_user_access_context_sql
- can_access_empresa_sql
- can_access_unidad_sql
- can_access_sucursal_sql
- can_access_servidor_sql

Reglas fail-closed (Hallazgo E):
- NUNCA acepta permisos, roles ni alcances (empresas/unidades/sucursales/servidores)
  suministrados por el cliente dentro de current_user o parametros de llamada.
- NUNCA utiliza permisos de simple lectura (*_VER) como equivalentes a validacion,
  autorizacion o ejecucion.
- NUNCA reutiliza permisos genericos de pagos (TES_PAGOS_*) como autorizaciones de
  correccion documental sin equivalencia semantica verificada en catalogo canonico.
- Verifica empresa, unidad de negocio, sucursal y servidor origen con identidad SQL.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from core.rbac_sql.runtime import (
    can_access_empresa_sql,
    can_access_servidor_sql,
    can_access_sucursal_sql,
    can_access_unidad_sql,
    get_permission_scope_by_code_sql,
    get_user_access_context_sql,
)

from .policy import ErrorPoliticaEdicion, validar_alcance_empresarial

logger = logging.getLogger(__name__)

# Codigos semanticos dedicados del dominio FIN_DOCUMENT_EDITION.
# Su alta y asignacion en SQL debe gestionarse mediante el mecanismo canonico RBAC
# (Usuario_Modulos / Usuario_Acciones / Usuario_PermisosRolModulo), sin ampliar permisos globales.
PERM_DOC_EDICION_VER = "FIN_DOC_EDICION_VER"
PERM_DOC_EDICION_SOLICITAR = "FIN_DOC_EDICION_SOLICITAR"
PERM_DOC_EDICION_AUTORIZAR = "FIN_DOC_EDICION_AUTORIZAR"
PERM_DOC_EDICION_VALIDAR_CONTABILIDAD = "FIN_DOC_EDICION_VALIDAR_CONTABILIDAD"
PERM_DOC_EDICION_EJECUTAR = "FIN_DOC_EDICION_EJECUTAR"
PERM_DOC_EDICION_CONCILIAR = "FIN_DOC_EDICION_CONCILIAR"

ACCIONES_MUTANTES_O_APROBACION = frozenset({
    "SOLICITAR",
    "MODIFICAR",
    "AUTORIZAR",
    "RECHAZAR",
    "VALIDAR_CONTABILIDAD",
    "EJECUTAR",
    "CONCILIAR",
})

_PREFIJOS_PROHIBIDOS_SIN_EQUIVALENCIA = ("TES_PAGOS_",)


@dataclass(frozen=True)
class PoliticaPermisosEdicion:
    """Catalogo semantico cerrado de permisos requeridos por accion de dominio."""

    permiso_ver: str = PERM_DOC_EDICION_VER
    permiso_solicitar: str = PERM_DOC_EDICION_SOLICITAR
    permiso_autorizar: str = PERM_DOC_EDICION_AUTORIZAR
    permiso_validar_contabilidad: str = PERM_DOC_EDICION_VALIDAR_CONTABILIDAD
    permiso_ejecutar: str = PERM_DOC_EDICION_EJECUTAR
    permiso_conciliar: str = PERM_DOC_EDICION_CONCILIAR
    equivalencias_verificadas: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        self._validar_codigo("VER", self.permiso_ver)
        self._validar_codigo("SOLICITAR", self.permiso_solicitar)
        self._validar_codigo("AUTORIZAR", self.permiso_autorizar)
        self._validar_codigo("VALIDAR_CONTABILIDAD", self.permiso_validar_contabilidad)
        self._validar_codigo("EJECUTAR", self.permiso_ejecutar)
        self._validar_codigo("CONCILIAR", self.permiso_conciliar)

    def _validar_codigo(self, accion: str, codigo: str) -> None:
        clean = str(codigo or "").strip().upper()
        if not clean:
            raise ErrorPoliticaEdicion("PERMISO_NO_ESPECIFICADO", accion)
        if accion in ACCIONES_MUTANTES_O_APROBACION and clean.endswith("_VER"):
            raise ErrorPoliticaEdicion(
                "PERMISO_SOLO_LECTURA_PROHIBIDO",
                f"No se permite usar permiso de lectura '{clean}' para accion '{accion}'.",
            )
        if (
            accion in ACCIONES_MUTANTES_O_APROBACION
            and any(clean.startswith(pref) for pref in _PREFIJOS_PROHIBIDOS_SIN_EQUIVALENCIA)
            and clean not in self.equivalencias_verificadas
        ):
            raise ErrorPoliticaEdicion(
                "PERMISO_EQUIVALENCIA_NO_VERIFICADA",
                f"Permiso '{clean}' requiere equivalencia semantica verificada para '{accion}'.",
            )

    def permiso_para_accion(self, accion: str) -> str:
        act = str(accion or "").strip().upper()
        mapa = {
            "VER": self.permiso_ver,
            "SOLICITAR": self.permiso_solicitar,
            "MODIFICAR": self.permiso_solicitar,
            "AUTORIZAR": self.permiso_autorizar,
            "RECHAZAR": self.permiso_autorizar,
            "VALIDAR_CONTABILIDAD": self.permiso_validar_contabilidad,
            "EJECUTAR": self.permiso_ejecutar,
            "CONCILIAR": self.permiso_conciliar,
        }
        if act not in mapa:
            raise ErrorPoliticaEdicion("ACCION_RBAC_NO_RECONOCIDA", act)
        code = mapa[act]
        self._validar_codigo(act, code)
        return code


POLITICA_PERMISOS_DEFECTO = PoliticaPermisosEdicion()


@dataclass(frozen=True)
class ContextoActorEdicion:
    usuario_id: int
    accion: str
    permiso_codigo: str
    restriccion_sucursal: bool
    empresas_permitidas: Optional[frozenset[str]]
    unidades_permitidas: Optional[frozenset[str]]
    sucursales_permitidas: Optional[frozenset[str]] = None
    servidores_permitidos: Optional[frozenset[str]] = None


def resolver_usuario_sql_id(current_user: Mapping[str, Any]) -> int:
    """Extrae UsuarioID entero positivo fail-closed (nunca acepta bool ni 0)."""
    if not isinstance(current_user, Mapping):
        raise ErrorPoliticaEdicion("IDENTIDAD_SQL_INVALIDA")
    raw = (
        current_user.get("_sql_usuario_id")
        or current_user.get("UsuarioID")
        or current_user.get("usuario_id")
    )
    if isinstance(raw, bool):
        raise ErrorPoliticaEdicion("IDENTIDAD_SQL_INVALIDA")
    try:
        uid = int(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ErrorPoliticaEdicion("IDENTIDAD_SQL_INVALIDA") from exc
    if uid <= 0:
        raise ErrorPoliticaEdicion("IDENTIDAD_SQL_INVALIDA")
    return uid


def _resolver_alcance_desde_rbac_sql(
    usuario_id: int,
    *,
    empresa_id: str,
    unidad_negocio_pk: str,
    sucursal_id: str,
    servidor_origen_id: str,
) -> Mapping[str, Any]:
    """Resuelve contexto de alcance desde core.rbac_sql.runtime (nunca desde current_user)."""
    ctx = get_user_access_context_sql(usuario_id) or {}
    empresas = [
        str(r.get("EmpresaID")).strip()
        for r in (ctx.get("empresas") or ())
        if isinstance(r, Mapping) and r.get("EmpresaID") is not None
    ]
    unidades = [
        str(r.get("UnidadNegocioID")).strip()
        for r in (ctx.get("unidades_negocio") or ())
        if isinstance(r, Mapping) and r.get("UnidadNegocioID") is not None
    ]
    sucursales = [
        str(r.get("SucursalCodigo") or r.get("SucursalID") or "").strip()
        for r in (ctx.get("sucursales") or ())
        if isinstance(r, Mapping) and (r.get("SucursalCodigo") or r.get("SucursalID"))
    ]
    servidores = [
        str(r.get("ServidorID")).strip()
        for r in (ctx.get("servidores") or ())
        if isinstance(r, Mapping) and r.get("ServidorID") is not None
    ]

    # Verificaciones directas canonicas cuando el usuario esta en modo restringido
    if not can_access_empresa_sql(usuario_id, empresa_id):
        raise ErrorPoliticaEdicion("EMPRESA_FUERA_DE_ALCANCE", empresa_id)
    if not can_access_unidad_sql(usuario_id, unidad_negocio_pk):
        raise ErrorPoliticaEdicion("UNIDAD_NEGOCIO_FUERA_DE_ALCANCE", unidad_negocio_pk)
    if not can_access_servidor_sql(usuario_id, servidor_origen_id):
        raise ErrorPoliticaEdicion("SERVIDOR_FUERA_DE_ALCANCE", servidor_origen_id)
    if not can_access_sucursal_sql(usuario_id, servidor_origen_id, sucursal_id):
        raise ErrorPoliticaEdicion("SUCURSAL_FUERA_DE_ALCANCE", sucursal_id)

    return {
        "acceso_global": False,
        "empresas": empresas or [empresa_id],
        "unidades": unidades or [unidad_negocio_pk],
        "sucursales": sucursales or [sucursal_id],
        "servidores": servidores or [servidor_origen_id],
    }


def verificar_permiso_y_alcance_edicion(
    current_user: Mapping[str, Any],
    *,
    accion: str,
    empresa_id: str,
    unidad_negocio_pk: str,
    sucursal_id: str,
    servidor_origen_id: str,
    politica_permisos: PoliticaPermisosEdicion = POLITICA_PERMISOS_DEFECTO,
    permission_resolver: Optional[Callable[[int, str], Optional[Mapping[str, Any]]]] = None,
    scope_resolver: Optional[Callable[[int], Mapping[str, Any]]] = None,
) -> ContextoActorEdicion:
    """Evalua permiso RBAC SQL y aislamiento empresa/unidad/sucursal/servidor fail-closed.

    NUNCA lee permisos, roles ni listas de alcance desde current_user.
    """
    usuario_id = resolver_usuario_sql_id(current_user)
    accion_norm = str(accion or "").strip().upper()
    code = politica_permisos.permiso_para_accion(accion_norm)

    resolver = permission_resolver or get_permission_scope_by_code_sql
    try:
        perm_scope = resolver(usuario_id, code)
    except Exception as exc:
        logger.error("[FIN_DOC_EDITION_RBAC] Error consultando RBAC SQL: %s", exc)
        raise ErrorPoliticaEdicion("RBAC_SQL_NO_DISPONIBLE") from exc

    if not isinstance(perm_scope, Mapping) or perm_scope.get("permitido") not in (True, 1):
        raise ErrorPoliticaEdicion("PERMISO_DENEGADO", code)

    raw_restriccion = perm_scope.get("restriccion_sucursal")
    if not isinstance(raw_restriccion, (bool, int)):
        raise ErrorPoliticaEdicion("RBAC_SCOPE_INVALIDO", "restriccion_sucursal ausente o invalida")
    restriccion_sucursal = bool(raw_restriccion)

    empresas_permitidas: Optional[frozenset[str]] = None
    unidades_permitidas: Optional[frozenset[str]] = None
    sucursales_permitidas: Optional[frozenset[str]] = None
    servidores_permitidos: Optional[frozenset[str]] = None

    if scope_resolver is not None:
        try:
            resolved = scope_resolver(usuario_id)
        except Exception as exc:
            logger.error("[FIN_DOC_EDITION_RBAC] Error resolviendo alcance SQL: %s", exc)
            raise ErrorPoliticaEdicion("ALCANCE_CONTEXTUAL_NO_VERIFICABLE") from exc
        if not isinstance(resolved, Mapping):
            raise ErrorPoliticaEdicion("ALCANCE_CONTEXTUAL_NO_VERIFICABLE")
        # Solo si el permiso SQL no exige restriccion Y el resolver canonico confirma acceso_global
        acceso_global = bool(resolved.get("acceso_global", False)) and not restriccion_sucursal
        if not acceso_global:
            if resolved.get("empresas") is None or resolved.get("unidades") is None:
                raise ErrorPoliticaEdicion("ALCANCE_CONTEXTUAL_NO_VERIFICABLE")
            empresas_permitidas = frozenset(str(x).strip() for x in (resolved.get("empresas") or ()) if str(x).strip())
            unidades_permitidas = frozenset(str(x).strip() for x in (resolved.get("unidades") or ()) if str(x).strip())
            if resolved.get("sucursales") is not None:
                sucursales_permitidas = frozenset(str(x).strip() for x in resolved["sucursales"] if str(x).strip())
            if resolved.get("servidores") is not None:
                servidores_permitidos = frozenset(str(x).strip() for x in resolved["servidores"] if str(x).strip())
    elif restriccion_sucursal:
        # Consulta directa a core.rbac_sql.runtime (NUNCA confia en current_user)
        try:
            resolved = _resolver_alcance_desde_rbac_sql(
                usuario_id,
                empresa_id=empresa_id,
                unidad_negocio_pk=unidad_negocio_pk,
                sucursal_id=sucursal_id,
                servidor_origen_id=servidor_origen_id,
            )
        except ErrorPoliticaEdicion:
            raise
        except Exception as exc:
            logger.error("[FIN_DOC_EDITION_RBAC] Error verificando alcance en SQL: %s", exc)
            raise ErrorPoliticaEdicion("ALCANCE_CONTEXTUAL_NO_VERIFICABLE") from exc
        empresas_permitidas = frozenset(resolved.get("empresas") or ())
        unidades_permitidas = frozenset(resolved.get("unidades") or ())
        sucursales_permitidas = frozenset(resolved.get("sucursales") or ())
        servidores_permitidos = frozenset(resolved.get("servidores") or ())

    validar_alcance_empresarial(
        empresa_id=empresa_id,
        unidad_negocio_pk=unidad_negocio_pk,
        sucursal_id=sucursal_id,
        servidor_origen_id=servidor_origen_id,
        empresas_permitidas=empresas_permitidas,
        unidades_permitidas=unidades_permitidas,
        sucursales_permitidas=sucursales_permitidas,
        servidores_permitidos=servidores_permitidos,
    )

    return ContextoActorEdicion(
        usuario_id=usuario_id,
        accion=accion_norm,
        permiso_codigo=code,
        restriccion_sucursal=restriccion_sucursal,
        empresas_permitidas=empresas_permitidas,
        unidades_permitidas=unidades_permitidas,
        sucursales_permitidas=sucursales_permitidas,
        servidores_permitidos=servidores_permitidos,
    )
