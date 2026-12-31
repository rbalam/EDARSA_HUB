"""Reglas canónicas de política operativa de Compras (Frente 3 — Prioridad A).

Reutiliza sin duplicar el motor canónico de EDARSAHUB:
- Parámetros de compra (`modules.compras.schemas.ParametrosCompra`: dias_inventario=10,
  dias_transito_proveedor=lead_time).
- Presupuesto canónico (`dbo.Finanzas_Presupuestos` mensual / derivado quincenal).
- Consumo normalizado por recetas/ventas (`consumo_diario_receta_venta`).
- Motor canónico de autorizaciones (`dbo.Usuario_Autorizaciones`,
  `dbo.Usuario_AutorizacionesDetalle`, `dbo.Usuario_TiposAutorizacion` con códigos
  `AUT_COMPRA_OC`, `AUT_COMPRA_FACT`, `AUT_COMPRA_COT`) y RBAC SQL efectivo
  (`dbo.Usuario_Catalogo`, `dbo.Usuario_PermisosRolModulo`,
  `dbo.Usuario_EmpresasAsignacion`, `dbo.Usuario_RolesContexto`).

Invariantes de seguridad (fail-closed):
- Una justificación textual (de 8 o más caracteres) JAMÁS constituye una excepción
  autorizada por sí sola.
- Toda excepción exige autorización canónica verificada con:
  1. Identidad del autorizador (UsuarioID entero positivo activo en Usuario_Catalogo).
  2. Permiso efectivo explícito (sin wildcards `*`).
  3. Coincidencia estricta de Empresa y Unidad de Negocio (autorizador y registro).
  4. Vigencia (Activo=1, EstatusAutorizacion='AUTORIZADA', nivel final completado,
     resolución no futura y `vigente_hasta_utc` obligatorio y no vencido).
  5. Alcance vinculado al tipo canónico (`AUT_COMPRA_*`), entidad y entidad_id exactos,
     y límites de cobertura/monto autorizados.
  6. Anti-autoaprobación (solicitante != autorizador final y ausente de detalles aprobados).
  7. Trazabilidad inmutable con digest SHA-256 determinista.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

MAX_DIAS_COBERTURA_CANONICO = 10
DEFAULT_LEAD_TIME_DIAS = 2
DEFAULT_MAX_FLETE_PCT = Decimal("15.00")

TIPOS_AUTORIZACION_COMPRA_CANONICOS = frozenset({
    "AUT_COMPRA_COT",
    "AUT_COMPRA_OC",
    "AUT_COMPRA_FACT",
})

PERMISOS_AUTORIZACION_COMPRA_CANONICOS = frozenset({
    "COMPRAS_FACT_AUTORIZAR",
    "COMPRAS_FACT_APROBAR",
    "COMPRAS_OC_AUTORIZAR",
    "COMPRAS_COT_AUTORIZAR",
})

TIPOS_EXCEPCION_COMPRA = frozenset({
    "COBERTURA_MAYOR_10_DIAS",
    "SOBREPRESUPUESTO",
    "FLETE_EXTRAORDINARIO",
})

ESTADOS_DETALLE_APROBADO = frozenset({"APROBADA", "AUTORIZADA"})


class ErrorAutorizacionCompra(PermissionError):
    """Error fail-closed cuando una excepción de compra no supera validación canónica."""


def _dec(value: Any, default: str = "0") -> Decimal:
    if value is None or value == "":
        return Decimal(default)
    if isinstance(value, bool):
        raise ValueError("NUMERIC_BOOL_NOT_ALLOWED")
    return Decimal(str(value))


def _q2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _positive_int(value: Any, error_code: str) -> int:
    if isinstance(value, bool) or value is None:
        raise ErrorAutorizacionCompra(error_code)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ErrorAutorizacionCompra(error_code) from None
    if parsed <= 0 or str(value).strip() != str(parsed):
        raise ErrorAutorizacionCompra(error_code)
    return parsed


def _as_utc(value: Any, error_code: str) -> datetime:
    if isinstance(value, str):
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            value = datetime.fromisoformat(raw)
        except ValueError:
            raise ErrorAutorizacionCompra(error_code) from None
    if not isinstance(value, datetime):
        raise ErrorAutorizacionCompra(error_code)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _norm_token(value: Any) -> str:
    return str(value or "").strip().upper()


@dataclass(frozen=True)
class ContextoOperativoCompra:
    """Alcance operativo real del pedido u orden de compra a evaluar/autorizar."""

    empresa_id: str
    unidad_negocio_pk: str
    entidad_nombre: str
    entidad_id: str
    solicitado_por_usuario_id: int


@dataclass(frozen=True)
class AutorizadorCanonicoVerificado:
    """Identidad, permisos efectivos y alcance empresa/unidad resueltos desde RBAC SQL."""

    usuario_id: int
    email: str
    activo: bool
    permisos_efectivos: tuple[str, ...]
    empresas_autorizadas: tuple[str, ...]
    unidades_autorizadas: tuple[str, ...]
    acceso_global_unidades: bool = False
    fuente: str = "SQL_CANONICAL_RBAC"


@dataclass(frozen=True)
class RegistroAutorizacionCanonicaSQL:
    """Proyección verificable de dbo.Usuario_Autorizaciones + Detalle + Tipo + Autorizador."""

    autorizacion_id: int
    folio_autorizacion: str
    codigo_tipo_autorizacion: str
    entidad_nombre: str
    entidad_id: str
    usuario_solicitante_id: int
    usuario_resolucion_final_id: int
    estatus_autorizacion: str
    nivel_actual: int
    nivel_final_requerido: int
    activo: bool
    fecha_solicitud_utc: datetime
    fecha_resolucion_final_utc: datetime
    empresa_id: str
    unidad_negocio_pk: str
    tipo_excepcion: str
    justificacion: str
    vigente_hasta_utc: Optional[datetime]
    autorizador: AutorizadorCanonicoVerificado
    detalles_aprobados: tuple[Mapping[str, Any], ...] = ()
    monto: Optional[Decimal] = None
    dias_cobertura_autorizados: Optional[int] = None
    monto_adicional_autorizado: Optional[Decimal] = None


@dataclass(frozen=True)
class TrazabilidadAutorizacionCompra:
    """Evidencia determinista y trazable de una excepción canónica validada."""

    autorizacion_id: int
    folio_autorizacion: str
    codigo_tipo_autorizacion: str
    tipo_excepcion: str
    entidad_nombre: str
    entidad_id: str
    empresa_id: str
    unidad_negocio_pk: str
    usuario_solicitante_id: int
    usuario_autorizador_id: int
    autorizador_email: str
    permisos_verificados: tuple[str, ...]
    detalle_ids_aprobados: tuple[int, ...]
    fecha_resolucion_final_utc: str
    vigente_hasta_utc: str
    traza_sha256: str


def validar_autorizacion_canonica_compra(
    registro: Any,
    *,
    contexto: ContextoOperativoCompra,
    now_utc: Optional[datetime] = None,
) -> TrazabilidadAutorizacionCompra:
    """Valida fail-closed una excepción contra el motor canónico de autorizaciones.

    Una justificación textual (aunque tenga >= 8 caracteres) NUNCA sustituye un
    registro canónico verificado de `dbo.Usuario_Autorizaciones`.
    """
    if isinstance(registro, str):
        raise ErrorAutorizacionCompra("EXCEPCION_JUSTIFICACION_NO_ES_AUTORIZACION")
    if not isinstance(registro, RegistroAutorizacionCanonicaSQL):
        raise ErrorAutorizacionCompra("EXCEPCION_AUTORIZACION_CANONICA_REQUERIDA")

    now = _as_utc(now_utc or datetime.now(timezone.utc), "EXCEPCION_NOW_UTC_INVALIDO")

    # Contexto operativo obligatorio
    ctx_empresa = _norm_token(contexto.empresa_id)
    ctx_unidad = _norm_token(contexto.unidad_negocio_pk)
    ctx_entidad = str(contexto.entidad_nombre or "").strip()
    ctx_entidad_id = str(contexto.entidad_id or "").strip()
    ctx_solicitante_id = _positive_int(
        contexto.solicitado_por_usuario_id, "CONTEXTO_SOLICITANTE_INVALIDO"
    )
    if not ctx_empresa or not ctx_unidad or not ctx_entidad or not ctx_entidad_id:
        raise ErrorAutorizacionCompra("CONTEXTO_OPERATIVO_COMPRA_INCOMPLETO")

    # 1. Integridad del registro canónico
    autorizacion_id = _positive_int(registro.autorizacion_id, "AUTORIZACION_ID_INVALIDA")
    folio = str(registro.folio_autorizacion or "").strip()
    if not folio:
        raise ErrorAutorizacionCompra("AUTORIZACION_FOLIO_REQUERIDO")

    tipo_aut = _norm_token(registro.codigo_tipo_autorizacion)
    if tipo_aut not in TIPOS_AUTORIZACION_COMPRA_CANONICOS:
        raise ErrorAutorizacionCompra(f"AUTORIZACION_TIPO_NO_PERMITIDO:{tipo_aut}")

    tipo_exc = _norm_token(registro.tipo_excepcion)
    if tipo_exc not in TIPOS_EXCEPCION_COMPRA:
        raise ErrorAutorizacionCompra(f"EXCEPCION_TIPO_INVALIDO:{tipo_exc}")

    if registro.activo is not True:
        raise ErrorAutorizacionCompra("AUTORIZACION_NO_ACTIVA")

    estatus = _norm_token(registro.estatus_autorizacion)
    if estatus != "AUTORIZADA":
        raise ErrorAutorizacionCompra(f"AUTORIZACION_NO_AUTORIZADA:{estatus}")

    nivel_actual = _positive_int(registro.nivel_actual, "AUTORIZACION_NIVEL_INVALIDO")
    nivel_final = _positive_int(registro.nivel_final_requerido, "AUTORIZACION_NIVEL_FINAL_INVALIDO")
    if nivel_actual < nivel_final:
        raise ErrorAutorizacionCompra("AUTORIZACION_NIVELES_INCOMPLETOS")

    # 2. Vigencia y fechas (fail-closed: vigencia explícita obligatoria)
    fecha_sol = _as_utc(registro.fecha_solicitud_utc, "AUTORIZACION_FECHA_SOLICITUD_INVALIDA")
    fecha_res = _as_utc(registro.fecha_resolucion_final_utc, "AUTORIZACION_FECHA_RESOLUCION_INVALIDA")
    if fecha_res < fecha_sol:
        raise ErrorAutorizacionCompra("AUTORIZACION_CRONOLOGIA_INVALIDA")
    if fecha_res > now:
        raise ErrorAutorizacionCompra("AUTORIZACION_RESOLUCION_FUTURA_INVALIDA")
    if registro.vigente_hasta_utc is None:
        raise ErrorAutorizacionCompra("EXCEPCION_VIGENCIA_REQUERIDA")
    vigente_hasta = _as_utc(registro.vigente_hasta_utc, "EXCEPCION_VIGENCIA_INVALIDA")
    if vigente_hasta < fecha_res:
        raise ErrorAutorizacionCompra("EXCEPCION_VIGENCIA_ANTERIOR_A_RESOLUCION")
    if vigente_hasta < now:
        raise ErrorAutorizacionCompra("EXCEPCION_EXPIRADA")

    # 3. Identidad del autorizador y solicitante + anti-autoaprobación
    solicitante_id = _positive_int(registro.usuario_solicitante_id, "AUTORIZACION_SOLICITANTE_INVALIDO")
    resolucion_uid = _positive_int(
        registro.usuario_resolucion_final_id, "AUTORIZACION_RESOLUTOR_INVALIDO"
    )
    if not isinstance(registro.autorizador, AutorizadorCanonicoVerificado):
        raise ErrorAutorizacionCompra("AUTORIZADOR_CANONICO_REQUERIDO")
    autorizador_uid = _positive_int(registro.autorizador.usuario_id, "AUTORIZADOR_ID_INVALIDO")
    autorizador_email = str(registro.autorizador.email or "").strip().lower()
    if not registro.autorizador.activo:
        raise ErrorAutorizacionCompra("AUTORIZADOR_INACTIVO")
    if not autorizador_email or "@" not in autorizador_email:
        raise ErrorAutorizacionCompra("AUTORIZADOR_EMAIL_INVALIDO")
    if autorizador_uid != resolucion_uid:
        raise ErrorAutorizacionCompra("AUTORIZADOR_NO_COINCIDE_CON_RESOLUCION_FINAL")
    if solicitante_id != ctx_solicitante_id:
        raise ErrorAutorizacionCompra("AUTORIZACION_SOLICITANTE_NO_COINCIDE_CON_PEDIDO")
    if solicitante_id == autorizador_uid or ctx_solicitante_id == autorizador_uid:
        raise ErrorAutorizacionCompra("EXCEPCION_AUTOAPROBACION_PROHIBIDA")

    # 4. Evidencia de detalle aprobado en Usuario_AutorizacionesDetalle
    if not registro.detalles_aprobados:
        raise ErrorAutorizacionCompra("AUTORIZACION_DETALLE_APROBADO_REQUERIDO")
    detalle_ids: List[int] = []
    autorizador_en_nivel_final = False
    for det in registro.detalles_aprobados:
        if not isinstance(det, Mapping):
            raise ErrorAutorizacionCompra("AUTORIZACION_DETALLE_INVALIDO")
        if det.get("Activo") is not True and det.get("Activo") != 1:
            continue
        det_uid = _positive_int(det.get("UsuarioAutorizadorID"), "AUTORIZACION_DETALLE_AUTORIZADOR_INVALIDO")
        if det_uid == solicitante_id or det_uid == ctx_solicitante_id:
            raise ErrorAutorizacionCompra("EXCEPCION_AUTOAPROBACION_PROHIBIDA")
        det_res = _norm_token(det.get("Resultado"))
        if det_res not in ESTADOS_DETALLE_APROBADO:
            continue
        det_nivel = _positive_int(det.get("NivelAutorizacion"), "AUTORIZACION_DETALLE_NIVEL_INVALIDO")
        det_id = _positive_int(det.get("AutorizacionDetalleID"), "AUTORIZACION_DETALLE_ID_INVALIDO")
        detalle_ids.append(det_id)
        if det_uid == autorizador_uid and det_nivel == nivel_final:
            autorizador_en_nivel_final = True
    if not detalle_ids or not autorizador_en_nivel_final:
        raise ErrorAutorizacionCompra("AUTORIZACION_DETALLE_NIVEL_FINAL_NO_VERIFICADO")

    # 5. Permiso efectivo del autorizador (sin wildcards)
    raw_perms = [str(p or "").strip().upper() for p in registro.autorizador.permisos_efectivos if str(p or "").strip()]
    if "*" in raw_perms or "ALL" in raw_perms:
        raise ErrorAutorizacionCompra("AUTORIZADOR_WILDCARD_PROHIBIDO")
    matched_perms = tuple(sorted(set(raw_perms) & PERMISOS_AUTORIZACION_COMPRA_CANONICOS))
    if not matched_perms:
        raise ErrorAutorizacionCompra("AUTORIZADOR_SIN_PERMISO_EFECTIVO")

    # 6. Alcance Empresa y Unidad de Negocio (registro + autorizador)
    reg_empresa = _norm_token(registro.empresa_id)
    reg_unidad = _norm_token(registro.unidad_negocio_pk)
    if reg_empresa != ctx_empresa:
        raise ErrorAutorizacionCompra("EXCEPCION_EMPRESA_NO_COINCIDE")
    if reg_unidad != ctx_unidad:
        raise ErrorAutorizacionCompra("EXCEPCION_UNIDAD_NO_COINCIDE")

    auth_empresas = {_norm_token(e) for e in registro.autorizador.empresas_autorizadas if _norm_token(e)}
    if ctx_empresa not in auth_empresas:
        raise ErrorAutorizacionCompra("AUTORIZADOR_FUERA_DE_EMPRESA")

    if not registro.autorizador.acceso_global_unidades:
        auth_unidades = {_norm_token(u) for u in registro.autorizador.unidades_autorizadas if _norm_token(u)}
        if ctx_unidad not in auth_unidades:
            raise ErrorAutorizacionCompra("AUTORIZADOR_FUERA_DE_UNIDAD")

    # 7. Alcance de entidad (evita reutilizar una autorización de otro pedido/OC)
    if str(registro.entidad_nombre or "").strip() != ctx_entidad or str(registro.entidad_id or "").strip() != ctx_entidad_id:
        raise ErrorAutorizacionCompra("EXCEPCION_ALCANCE_ENTIDAD_NO_COINCIDE")

    # Metadato de justificación de auditoría (nunca suficiente por sí solo)
    if not str(registro.justificacion or "").strip():
        raise ErrorAutorizacionCompra("AUTORIZACION_JUSTIFICACION_AUDITORIA_REQUERIDA")

    # 8. Trazabilidad determinista
    trace_payload = {
        "autorizacion_id": autorizacion_id,
        "folio_autorizacion": folio,
        "codigo_tipo_autorizacion": tipo_aut,
        "tipo_excepcion": tipo_exc,
        "entidad_nombre": ctx_entidad,
        "entidad_id": ctx_entidad_id,
        "empresa_id": ctx_empresa,
        "unidad_negocio_pk": ctx_unidad,
        "usuario_solicitante_id": solicitante_id,
        "usuario_autorizador_id": autorizador_uid,
        "detalle_ids_aprobados": sorted(set(detalle_ids)),
        "fecha_resolucion_final_utc": fecha_res.isoformat(),
        "vigente_hasta_utc": vigente_hasta.isoformat(),
    }
    traza_sha256 = hashlib.sha256(
        json.dumps(trace_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return TrazabilidadAutorizacionCompra(
        autorizacion_id=autorizacion_id,
        folio_autorizacion=folio,
        codigo_tipo_autorizacion=tipo_aut,
        tipo_excepcion=tipo_exc,
        entidad_nombre=ctx_entidad,
        entidad_id=ctx_entidad_id,
        empresa_id=ctx_empresa,
        unidad_negocio_pk=ctx_unidad,
        usuario_solicitante_id=solicitante_id,
        usuario_autorizador_id=autorizador_uid,
        autorizador_email=autorizador_email,
        permisos_verificados=matched_perms,
        detalle_ids_aprobados=tuple(sorted(set(detalle_ids))),
        fecha_resolucion_final_utc=fecha_res.isoformat(),
        vigente_hasta_utc=vigente_hasta.isoformat(),
        traza_sha256=traza_sha256,
    )


def cargar_autorizacion_canonica_sql(
    autorizacion_id: int,
    *,
    fetch_all_fn: Optional[Callable[[str, tuple], List[Dict[str, Any]]]] = None,
) -> Optional[RegistroAutorizacionCanonicaSQL]:
    """Carga una autorización desde dbo.Usuario_Autorizaciones usando SQL parametrizado.

    Reutiliza exclusivamente las tablas canónicas de autorización y RBAC SQL.
    No inventa tablas ni servicios paralelos.
    """
    clean_id = _positive_int(autorizacion_id, "AUTORIZACION_ID_INVALIDA")
    if fetch_all_fn is None:
        from core.db import fetch_all_dict as _default_fetch_all
        fetch_all_fn = _default_fetch_all

    header_rows = fetch_all_fn(
        """
        SELECT TOP 1
            A.AutorizacionID,
            A.FolioAutorizacion,
            TA.CodigoTipoAutorizacion,
            A.EntidadNombre,
            A.EntidadID,
            A.UsuarioSolicitanteID,
            A.UsuarioResolucionFinalID,
            A.EstatusAutorizacion,
            A.NivelActual,
            A.NivelFinalRequerido,
            A.Activo,
            A.FechaSolicitud,
            A.FechaResolucionFinal,
            A.Monto,
            A.Justificacion,
            A.ComentariosResolucionFinal,
            U.Email AS AutorizadorEmail,
            U.Activo AS AutorizadorActivo
        FROM dbo.Usuario_Autorizaciones AS A
        INNER JOIN dbo.Usuario_TiposAutorizacion AS TA
            ON TA.TipoAutorizacionID = A.TipoAutorizacionID
           AND TA.Activo = 1
        LEFT JOIN dbo.Usuario_Catalogo AS U
            ON U.UsuarioID = A.UsuarioResolucionFinalID
        WHERE A.AutorizacionID = %s
        """,
        (clean_id,),
    )
    if not header_rows:
        return None
    row = header_rows[0]

    detail_rows = fetch_all_fn(
        """
        SELECT
            D.AutorizacionDetalleID,
            D.NivelAutorizacion,
            D.UsuarioAutorizadorID,
            D.Resultado,
            D.Activo
        FROM dbo.Usuario_AutorizacionesDetalle AS D
        WHERE D.AutorizacionID = %s
          AND D.Activo = 1
        ORDER BY D.NivelAutorizacion ASC, D.AutorizacionDetalleID ASC
        """,
        (clean_id,),
    )

    resolutor_uid = row.get("UsuarioResolucionFinalID")
    permisos: List[str] = []
    empresas: List[str] = []
    unidades: List[str] = []
    acceso_global = False

    if resolutor_uid is not None and not isinstance(resolutor_uid, bool):
        perm_rows = fetch_all_fn(
            """
            SELECT DISTINCT
                UPPER(LTRIM(RTRIM(M.CodigoModulo))) + '_' + UPPER(LTRIM(RTRIM(AC.CodigoAccion))) AS CodigoPermiso
            FROM dbo.Usuario_RolesAsignacion AS URA
            INNER JOIN dbo.Usuario_PermisosRolModulo AS PRM
                ON PRM.RolID = URA.RolID
               AND PRM.Activo = 1
               AND PRM.Permitido = 1
            INNER JOIN dbo.Usuario_Modulos AS M
                ON M.ModuloID = PRM.ModuloID
               AND M.Activo = 1
            INNER JOIN dbo.Usuario_Acciones AS AC
                ON AC.AccionID = PRM.AccionID
               AND AC.Activo = 1
            WHERE URA.UsuarioID = %s
              AND URA.Activo = 1
            """,
            (int(resolutor_uid),),
        )
        permisos = [str(r.get("CodigoPermiso") or "").strip().upper() for r in perm_rows if r.get("CodigoPermiso")]

        emp_rows = fetch_all_fn(
            """
            SELECT DISTINCT CAST(EmpresaID AS VARCHAR(64)) AS EmpresaID
            FROM dbo.Usuario_EmpresasAsignacion
            WHERE UsuarioID = %s
              AND Activo = 1
            """,
            (int(resolutor_uid),),
        )
        empresas = [str(r.get("EmpresaID") or "").strip() for r in emp_rows if r.get("EmpresaID")]

        unit_rows = fetch_all_fn(
            """
            SELECT DISTINCT CAST(UnidadNegocioID AS VARCHAR(64)) AS UnidadNegocioID
            FROM dbo.Usuario_RolesContexto
            WHERE UsuarioID = %s
              AND Activo = 1
              AND (FechaBaja IS NULL OR FechaBaja > SYSDATETIME())
            """,
            (int(resolutor_uid),),
        )
        for urow in unit_rows:
            uid_val = urow.get("UnidadNegocioID")
            if uid_val is None or str(uid_val).strip() == "":
                acceso_global = True
            else:
                unidades.append(str(uid_val).strip())

    # Metadatos estructurados de alcance de excepción en ComentariosResolucionFinal (JSON)
    meta: Dict[str, Any] = {}
    raw_meta = row.get("ComentariosResolucionFinal")
    if isinstance(raw_meta, str) and raw_meta.strip().startswith("{"):
        try:
            parsed_meta = json.loads(raw_meta)
            if isinstance(parsed_meta, dict):
                meta = parsed_meta
        except ValueError:
            meta = {}

    autorizador = AutorizadorCanonicoVerificado(
        usuario_id=int(resolutor_uid or 0),
        email=str(row.get("AutorizadorEmail") or "").strip().lower(),
        activo=bool(row.get("AutorizadorActivo")),
        permisos_efectivos=tuple(sorted(set(permisos))),
        empresas_autorizadas=tuple(sorted(set(empresas))),
        unidades_autorizadas=tuple(sorted(set(unidades))),
        acceso_global_unidades=acceso_global,
        fuente="SQL_CANONICAL_RBAC",
    )

    return RegistroAutorizacionCanonicaSQL(
        autorizacion_id=int(row["AutorizacionID"]),
        folio_autorizacion=str(row.get("FolioAutorizacion") or ""),
        codigo_tipo_autorizacion=str(row.get("CodigoTipoAutorizacion") or ""),
        entidad_nombre=str(row.get("EntidadNombre") or ""),
        entidad_id=str(row.get("EntidadID") or ""),
        usuario_solicitante_id=int(row.get("UsuarioSolicitanteID") or 0),
        usuario_resolucion_final_id=int(resolutor_uid or 0),
        estatus_autorizacion=str(row.get("EstatusAutorizacion") or ""),
        nivel_actual=int(row.get("NivelActual") or 0),
        nivel_final_requerido=int(row.get("NivelFinalRequerido") or 0),
        activo=bool(row.get("Activo")),
        fecha_solicitud_utc=_as_utc(row.get("FechaSolicitud"), "AUTORIZACION_FECHA_SOLICITUD_INVALIDA"),
        fecha_resolucion_final_utc=_as_utc(
            row.get("FechaResolucionFinal"), "AUTORIZACION_FECHA_RESOLUCION_INVALIDA"
        ),
        empresa_id=str(meta.get("empresa_id") or ""),
        unidad_negocio_pk=str(meta.get("unidad_negocio_pk") or ""),
        tipo_excepcion=str(meta.get("tipo_excepcion") or ""),
        justificacion=str(row.get("Justificacion") or ""),
        vigente_hasta_utc=(
            _as_utc(meta.get("vigente_hasta_utc"), "EXCEPCION_VIGENCIA_INVALIDA")
            if meta.get("vigente_hasta_utc") is not None
            else None
        ),
        autorizador=autorizador,
        detalles_aprobados=tuple(detail_rows),
        monto=_dec(row.get("Monto")) if row.get("Monto") is not None else None,
        dias_cobertura_autorizados=(
            int(meta["dias_cobertura_autorizados"])
            if meta.get("dias_cobertura_autorizados") is not None
            else None
        ),
        monto_adicional_autorizado=(
            _dec(meta["monto_adicional_autorizado"])
            if meta.get("monto_adicional_autorizado") is not None
            else None
        ),
    )


@dataclass(frozen=True)
class PresupuestoCanonicoContexto:
    """Snapshot de solo lectura proveniente de dbo.Finanzas_Presupuestos."""

    unidad_negocio_pk: str
    periodo_anio: int
    periodo_mes: int
    presupuesto_mensual: Decimal
    ejercido_mensual: Decimal
    presupuesto_quincenal: Optional[Decimal] = None
    ejercido_quincenal: Decimal = Decimal("0")
    fuente: str = "dbo.Finanzas_Presupuestos"

    @property
    def limite_quincenal(self) -> Decimal:
        if self.presupuesto_quincenal is not None:
            return _q2(_dec(self.presupuesto_quincenal))
        return _q2(_dec(self.presupuesto_mensual) / Decimal("2"))

    @property
    def disponible_mensual(self) -> Decimal:
        return _q2(_dec(self.presupuesto_mensual) - _dec(self.ejercido_mensual))

    @property
    def disponible_quincenal(self) -> Decimal:
        return _q2(self.limite_quincenal - _dec(self.ejercido_quincenal))


@dataclass(frozen=True)
class LineaEvaluacionCompra:
    """Línea de SKU normalizada a unidad base (consumo por recetas/ventas)."""

    sku_codigo: str
    descripcion: str
    inventario_disponible: Decimal
    consumo_diario_receta_venta: Decimal
    costo_unitario: Decimal
    lead_time_dias: int = DEFAULT_LEAD_TIME_DIAS
    dias_cobertura_solicitados: int = MAX_DIAS_COBERTURA_CANONICO
    en_transito: Decimal = Decimal("0")


@dataclass
class ResultadoLineaCompra:
    sku_codigo: str
    dias_cobertura_aplicados: int
    lead_time_dias: int
    punto_reorden: Decimal
    demanda_objetivo: Decimal
    cantidad_sugerida: Decimal
    subtotal_mxn: Decimal
    flete_asignado_mxn: Decimal
    costo_total_aterrizado_mxn: Decimal
    excede_limite_10_dias: bool
    requiere_autorizacion_cobertura: bool


@dataclass
class ResultadoPoliticaCompra:
    aprobado_automaticamente: bool
    bloqueos: List[str] = field(default_factory=list)
    alertas: List[str] = field(default_factory=list)
    subtotal_mxn: Decimal = Decimal("0.00")
    costo_flete_mxn: Decimal = Decimal("0.00")
    costo_total_aterrizado_mxn: Decimal = Decimal("0.00")
    porcentaje_flete: Decimal = Decimal("0.00")
    excede_presupuesto_mensual: bool = False
    excede_presupuesto_quincenal: bool = False
    excepciones_aplicadas: List[str] = field(default_factory=list)
    trazas_autorizacion: List[TrazabilidadAutorizacionCompra] = field(default_factory=list)
    lineas: List[ResultadoLineaCompra] = field(default_factory=list)


def evaluar_politica_compra(
    *,
    lineas: Sequence[LineaEvaluacionCompra],
    contexto: Optional[ContextoOperativoCompra] = None,
    presupuesto: Optional[PresupuestoCanonicoContexto] = None,
    costo_flete_mxn: Any = Decimal("0"),
    max_flete_pct: Decimal = DEFAULT_MAX_FLETE_PCT,
    excepciones: Sequence[Any] = (),
    now_utc: Optional[datetime] = None,
) -> ResultadoPoliticaCompra:
    """Evalúa un pedido/orden de compra contra todas las reglas canónicas de Compras.

    Invariantes:
    - Cobertura > 10 días exige autorización canónica verificada (COBERTURA_MAYOR_10_DIAS).
    - Lead time de proveedor suma demanda de tránsito al punto de reorden y objetivo.
    - Fletes se prorratean por valor de línea y se suman al costo total aterrizado.
    - Presupuesto mensual y quincenal se valida contra el costo total aterrizado;
      exceder cualquiera de ambos bloquea salvo autorización canónica SOBREPRESUPUESTO.
    - Ninguna justificación libre (sin RegistroAutorizacionCanonicaSQL validado) puede
      desbloquear una regla.
    """
    if not lineas:
        raise ValueError("COMPRAS_LINEAS_REQUERIDAS")

    flete_total = _q2(_dec(costo_flete_mxn))
    if flete_total < Decimal("0"):
        raise ValueError("COMPRAS_FLETE_NEGATIVO_INVALIDO")

    excepciones_validadas: Dict[str, tuple[RegistroAutorizacionCanonicaSQL, TrazabilidadAutorizacionCompra]] = {}
    for exc in excepciones:
        if contexto is None:
            raise ErrorAutorizacionCompra("CONTEXTO_OPERATIVO_COMPRA_REQUERIDO_PARA_EXCEPCION")
        traza = validar_autorizacion_canonica_compra(exc, contexto=contexto, now_utc=now_utc)
        excepciones_validadas[traza.tipo_excepcion] = (exc, traza)

    bloqueos: List[str] = []
    alertas: List[str] = []
    excepciones_aplicadas: List[str] = []
    trazas_aplicadas: List[TrazabilidadAutorizacionCompra] = []

    def _registrar_traza(traza: TrazabilidadAutorizacionCompra) -> None:
        if traza.folio_autorizacion not in excepciones_aplicadas:
            excepciones_aplicadas.append(traza.folio_autorizacion)
            trazas_aplicadas.append(traza)

    pre_lineas: List[Dict[str, Any]] = []
    subtotal_total = Decimal("0")

    for linea in lineas:
        inv = _dec(linea.inventario_disponible)
        transito = _dec(linea.en_transito)
        consumo_diario = _dec(linea.consumo_diario_receta_venta)
        costo_unit = _dec(linea.costo_unitario)
        lead_time = int(linea.lead_time_dias)
        dias_sol = int(linea.dias_cobertura_solicitados)

        if consumo_diario < 0 or costo_unit < 0 or lead_time < 0 or dias_sol <= 0:
            raise ValueError(f"COMPRAS_PARAMETROS_INVALIDOS:{linea.sku_codigo}")

        excede_10 = dias_sol > MAX_DIAS_COBERTURA_CANONICO
        req_aut_cob = False
        if excede_10:
            pair = excepciones_validadas.get("COBERTURA_MAYOR_10_DIAS")
            if (
                pair is not None
                and pair[0].dias_cobertura_autorizados is not None
                and pair[0].dias_cobertura_autorizados >= dias_sol
            ):
                _registrar_traza(pair[1])
            else:
                req_aut_cob = True
                bloqueos.append(
                    f"COBERTURA_EXCEDE_10_DIAS:{linea.sku_codigo}:{dias_sol}"
                )

        punto_reorden = _q2(consumo_diario * Decimal(lead_time))
        demanda_objetivo = _q2(consumo_diario * Decimal(dias_sol + lead_time))
        cantidad_sug = max(Decimal("0"), _q2(demanda_objetivo - (inv + transito)))
        subtotal = _q2(cantidad_sug * costo_unit)
        subtotal_total += subtotal

        pre_lineas.append(
            {
                "sku_codigo": linea.sku_codigo,
                "dias_cobertura_aplicados": dias_sol,
                "lead_time_dias": lead_time,
                "punto_reorden": punto_reorden,
                "demanda_objetivo": demanda_objetivo,
                "cantidad_sugerida": cantidad_sug,
                "subtotal_mxn": subtotal,
                "excede_limite_10_dias": excede_10,
                "requiere_autorizacion_cobertura": req_aut_cob,
            }
        )

    subtotal_total = _q2(subtotal_total)
    total_aterrizado = _q2(subtotal_total + flete_total)
    pct_flete = (
        _q2((flete_total / subtotal_total) * Decimal("100"))
        if subtotal_total > Decimal("0")
        else (Decimal("100.00") if flete_total > Decimal("0") else Decimal("0.00"))
    )

    if flete_total > Decimal("0") and pct_flete > max_flete_pct:
        pair_flete = excepciones_validadas.get("FLETE_EXTRAORDINARIO")
        if pair_flete is not None and (
            pair_flete[0].monto is None or _dec(pair_flete[0].monto) >= flete_total
        ):
            _registrar_traza(pair_flete[1])
            alertas.append(f"FLETE_EXTRAORDINARIO_AUTORIZADO:{pct_flete}%")
        else:
            bloqueos.append(f"FLETE_EXCEDE_UMBRAL:{pct_flete}%>{max_flete_pct}%")

    resultados_lineas: List[ResultadoLineaCompra] = []
    flete_restante = flete_total
    for idx, item in enumerate(pre_lineas):
        if subtotal_total > Decimal("0"):
            if idx == len(pre_lineas) - 1:
                flete_linea = _q2(flete_restante)
            else:
                flete_linea = _q2(flete_total * (item["subtotal_mxn"] / subtotal_total))
                flete_restante -= flete_linea
        else:
            flete_linea = Decimal("0.00")
        resultados_lineas.append(
            ResultadoLineaCompra(
                sku_codigo=item["sku_codigo"],
                dias_cobertura_aplicados=item["dias_cobertura_aplicados"],
                lead_time_dias=item["lead_time_dias"],
                punto_reorden=item["punto_reorden"],
                demanda_objetivo=item["demanda_objetivo"],
                cantidad_sugerida=item["cantidad_sugerida"],
                subtotal_mxn=item["subtotal_mxn"],
                flete_asignado_mxn=flete_linea,
                costo_total_aterrizado_mxn=_q2(item["subtotal_mxn"] + flete_linea),
                excede_limite_10_dias=item["excede_limite_10_dias"],
                requiere_autorizacion_cobertura=item["requiere_autorizacion_cobertura"],
            )
        )

    excede_mensual = False
    excede_quincenal = False
    if presupuesto is not None:
        if presupuesto.presupuesto_mensual < Decimal("0"):
            raise ValueError("PRESUPUESTO_MENSUAL_INVALIDO")
        if contexto is not None and _norm_token(presupuesto.unidad_negocio_pk) != _norm_token(
            contexto.unidad_negocio_pk
        ):
            raise ErrorAutorizacionCompra("PRESUPUESTO_UNIDAD_NO_COINCIDE")

        excede_mensual = total_aterrizado > presupuesto.disponible_mensual
        excede_quincenal = total_aterrizado > presupuesto.disponible_quincenal

        if excede_mensual or excede_quincenal:
            exceso = max(
                total_aterrizado - presupuesto.disponible_mensual if excede_mensual else Decimal("0"),
                total_aterrizado - presupuesto.disponible_quincenal if excede_quincenal else Decimal("0"),
            )
            pair_pres = excepciones_validadas.get("SOBREPRESUPUESTO")
            monto_cubierto = (
                pair_pres[0].monto_adicional_autorizado
                if pair_pres is not None and pair_pres[0].monto_adicional_autorizado is not None
                else (pair_pres[0].monto if pair_pres is not None else None)
            )
            if pair_pres is not None and monto_cubierto is not None and _dec(monto_cubierto) >= exceso:
                _registrar_traza(pair_pres[1])
                alertas.append(f"SOBREPRESUPUESTO_AUTORIZADO:{_q2(exceso)}")
            else:
                if excede_mensual:
                    bloqueos.append(
                        f"PRESUPUESTO_MENSUAL_EXCEDIDO:{total_aterrizado}>{presupuesto.disponible_mensual}"
                    )
                if excede_quincenal:
                    bloqueos.append(
                        f"PRESUPUESTO_QUINCENAL_EXCEDIDO:{total_aterrizado}>{presupuesto.disponible_quincenal}"
                    )

    return ResultadoPoliticaCompra(
        aprobado_automaticamente=len(bloqueos) == 0,
        bloqueos=bloqueos,
        alertas=alertas,
        subtotal_mxn=subtotal_total,
        costo_flete_mxn=flete_total,
        costo_total_aterrizado_mxn=total_aterrizado,
        porcentaje_flete=pct_flete,
        excede_presupuesto_mensual=excede_mensual,
        excede_presupuesto_quincenal=excede_quincenal,
        excepciones_aplicadas=excepciones_aplicadas,
        trazas_autorizacion=trazas_aplicadas,
        lineas=resultados_lineas,
    )
