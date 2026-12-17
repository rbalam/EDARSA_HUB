"""Repositorio SQL-First para Inventarios Físicos M5-C (Captura Móvil y Sesiones Recuperables).

Reglas de arquitectura y seguridad verificadas:
- SQL EDARSAHUB es la única fuente canónica (cero MongoDB, cero POS LIVE).
- dbo.Compras_Inventarios_Fisicos_SyncRuns, dbo.Compras_Inventarios_Fisicos_Stage y
  dbo.Compras_Inventarios_Fisicos_Detalle_Stage pertenecen EXCLUSIVAMENTE a sincronización POS
  (migración 20260817_030) y están explícitamente PROHIBIDAS para escritura humana.
- dbo.Compras_Inventarios_Fisicos_Sync y dbo.Compras_Inventarios_Fisicos_Detalle_Sync son
  de solo lectura para catálogo/referencia (regla #15: la captura provisional nunca sobrescribe
  el inventario físico sincronizado canónico).
- La persistencia provisional humana reutiliza dbo.Auditoria_Inventario_Provisional con un
  contrato JSON versionado en el campo notas y estados <= 20 caracteres, sin ejecutar DDL
  sobre la base SQL compartida.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from core.sql_first.connection_factory import get_edarsahub_pymssql_connection

logger = logging.getLogger(__name__)

# Tablas reservadas exclusivamente para sincronización POS -> EDARSAHUB (nunca escritura humana).
FORBIDDEN_HUMAN_WRITE_TABLES = frozenset({
    "Compras_Inventarios_Fisicos_SyncRuns",
    "Compras_Inventarios_Fisicos_Stage",
    "Compras_Inventarios_Fisicos_Detalle_Stage",
    "Compras_Inventarios_Fisicos_Sync",
    "Compras_Inventarios_Fisicos_Detalle_Sync",
})

CANONICAL_PROVISIONAL_TABLE = "dbo.Auditoria_Inventario_Provisional"
SESSION_META_PRODUCT_CODE = "__M5C_SESION_META__"
ENVELOPE_SCHEMA_VERSION = "edarsahub.m5c.captura-movil.v1"

# Referencia de coordinación con handoffs SEC_RBAC existentes (sin duplicar handoffs).
LINKED_SEC_RBAC_HANDOFFS = (
    "HO-INVENTARIOSFIS-SECRBAC-197B30B799696967",
    "HO-INVENTARIOSFIS-SECRBAC-E61B83B9ABB01467",
)


class CapturaRepositoryError(RuntimeError):
    """Error controlado del repositorio SQL-First de captura móvil."""


class CapturaCASConflictError(CapturaRepositoryError):
    """Conflicto atómico Compare-And-Swap (CAS) detectado bajo UPDLOCK/HOLDLOCK en SQL."""

    def __init__(
        self,
        *,
        sesion_id: str,
        expected_version: int,
        server_version: int,
        server_doc: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            f"CAS_VERSION_CONFLICT:{sesion_id}:expected={expected_version}:actual={server_version}"
        )
        self.sesion_id = sesion_id
        self.expected_version = int(expected_version)
        self.server_version = int(server_version)
        self.server_doc = server_doc


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def assert_not_sync_staging_table(table_name: str) -> None:
    """Falla cerrado si algún consumidor intenta escribir sobre tablas exclusivas de sincronización."""
    clean = str(table_name or "").strip().split(".")[-1].strip("[]")
    if clean in FORBIDDEN_HUMAN_WRITE_TABLES:
        raise CapturaRepositoryError(
            f"FORBIDDEN_SYNC_TABLE_WRITE:{clean}:Las tablas *_Stage/*_SyncRuns/*_Sync son exclusivas de sincronización POS."
        )


class CapturaMovilRepository:
    """Acceso de datos SQL-First para sesiones recuperables, almacenes y catálogo de captura móvil."""

    def __init__(
        self,
        connection_factory: Optional[Callable[[], Any]] = None,
        rbac_cursor_verifier: Optional[Callable[[Any, Mapping[str, Any]], None]] = None,
    ) -> None:
        self._connection_factory = connection_factory or (
            lambda: get_edarsahub_pymssql_connection(timeout=20, login_timeout=10)
        )
        # Hook para integrar el contrato transaccional de SEC_RBAC (HO-INVENTARIOSFIS-SECRBAC-197B30B799696967)
        # sin duplicar handoffs ni políticas de autorización.
        self._rbac_cursor_verifier = rbac_cursor_verifier

    def _open_connection(self):
        return self._connection_factory()

    def _run_rbac_cursor_hook(self, cursor: Any, auth_context: Optional[Mapping[str, Any]]) -> None:
        if self._rbac_cursor_verifier and auth_context is not None:
            self._rbac_cursor_verifier(cursor, auth_context)

    def _list_almacenes_sync(
        self,
        *,
        sucursal_id: Optional[int],
        server_id: str,
        sucursal_codigo: Optional[str],
        shared_server: bool = False,
    ) -> List[Dict[str, Any]]:
        clean_server = str(server_id or "").strip()
        clean_branch = str(sucursal_codigo or "").strip()
        if not clean_server:
            return []
        if shared_server and sucursal_id is None and not clean_branch:
            logger.warning(
                "[CAPTURA_MOVIL] Fail-closed: shared_server=%s sin sucursal_id ni sucursal_codigo.",
                clean_server,
            )
            return []
        conn = self._open_connection()
        try:
            cursor = conn.cursor(as_dict=True)
            if sucursal_id is not None:
                cursor.execute(
                    """
                    SELECT
                        CAST(a.AlmacenID AS VARCHAR(50)) AS almacen_id,
                        a.CodigoAlmacen AS codigo_almacen,
                        a.NombreAlmacen AS nombre_almacen,
                        a.TipoAlmacen AS tipo_almacen,
                        a.SucursalID AS sucursal_id,
                        a.Activo AS activo
                    FROM dbo.Inventario_Almacenes a
                    WHERE a.SucursalID = %s AND ISNULL(a.Activo, 1) = 1
                    ORDER BY a.NombreAlmacen, a.CodigoAlmacen
                    """,
                    (sucursal_id,),
                )
                rows = list(cursor.fetchall() or [])
                if rows:
                    return rows

            # Respaldo read-only sobre encabezados canónicos sincronizados (NO-LIVE, scope unidad/sucursal)
            if shared_server and not clean_branch:
                return []
            params: List[Any] = [clean_server]
            branch_sql = ""
            if clean_branch:
                branch_sql = " AND (sucursal_id = %s OR sucursal = %s)"
                params.extend([clean_branch, clean_branch])
            cursor.execute(
                f"""
                SELECT DISTINCT
                    COALESCE(NULLIF(LTRIM(RTRIM(almacen_id)), ''), almacen) AS almacen_id,
                    COALESCE(NULLIF(LTRIM(RTRIM(almacen_id)), ''), almacen) AS codigo_almacen,
                    COALESCE(NULLIF(LTRIM(RTRIM(almacen)), ''), almacen_id) AS nombre_almacen,
                    'OPERATIVO' AS tipo_almacen,
                    CAST(NULL AS INT) AS sucursal_id,
                    CAST(1 AS BIT) AS activo
                FROM dbo.Compras_Inventarios_Fisicos_Sync
                WHERE LOWER(server_id) = LOWER(%s)
                  AND sync_status IN ('ACTIVE', 'REPLACED')
                  AND (almacen_id IS NOT NULL OR almacen IS NOT NULL)
                  {branch_sql}
                ORDER BY nombre_almacen
                """,
                tuple(params),
            )
            return list(cursor.fetchall() or [])
        finally:
            conn.close()

    async def listar_almacenes_canonicos(
        self,
        *,
        sucursal_id: Optional[int],
        server_id: str,
        sucursal_codigo: Optional[str],
        shared_server: bool = False,
    ) -> List[Dict[str, Any]]:
        return await asyncio.to_thread(
            self._list_almacenes_sync,
            sucursal_id=sucursal_id,
            server_id=server_id,
            sucursal_codigo=sucursal_codigo,
            shared_server=shared_server,
        )

    def _search_productos_sync(
        self,
        *,
        server_id: str,
        unidad_negocio_pk: str,
        almacen_id: Optional[str],
        query: Optional[str],
        codigo_barras: Optional[str],
        limit: int,
        shared_server: bool = False,
        sucursal_codigo: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clean_server = str(server_id or "").strip()
        clean_unit = str(unidad_negocio_pk or "").strip()
        clean_branch = str(sucursal_codigo or "").strip()
        if not clean_server:
            return []
        if shared_server and (not clean_unit and not clean_branch):
            logger.warning(
                "[CAPTURA_MOVIL] Fail-closed catálogo productos: shared_server=%s sin unidad/sucursal.",
                clean_server,
            )
            return []
        conn = self._open_connection()
        try:
            cursor = conn.cursor(as_dict=True)
            where_parts = [
                "LOWER(d.server_id) = LOWER(%s)",
                "d.sync_status IN ('ACTIVE', 'REPLACED')",
            ]
            params: List[Any] = [clean_server]
            if shared_server:
                if clean_unit and clean_branch:
                    where_parts.append(
                        "(d.unidad_negocio_id = %s OR (d.unidad_negocio_id IS NULL AND (d.sucursal_id = %s OR d.sucursal = %s)))"
                    )
                    params.extend([clean_unit, clean_branch, clean_branch])
                elif clean_unit:
                    where_parts.append("d.unidad_negocio_id = %s")
                    params.append(clean_unit)
                else:
                    where_parts.append("(d.sucursal_id = %s OR d.sucursal = %s)")
                    params.extend([clean_branch, clean_branch])
            elif clean_unit:
                where_parts.append("(d.unidad_negocio_id = %s OR d.unidad_negocio_id IS NULL)")
                params.append(clean_unit)
            if almacen_id:
                where_parts.append("(d.almacen_id = %s OR d.almacen = %s)")
                params.extend([almacen_id, almacen_id])
            if codigo_barras:
                where_parts.append("LOWER(LTRIM(RTRIM(d.codigo_producto))) = LOWER(%s)")
                params.append(codigo_barras.strip())
            elif query:
                like_q = f"%{query.strip()}%"
                where_parts.append("(d.codigo_producto LIKE %s OR d.nombre_producto LIKE %s)")
                params.extend([like_q, like_q])

            where_sql = " AND ".join(where_parts)
            sql = f"""
                SELECT TOP ({int(max(1, min(limit, 500)))})
                    t.codigo_producto,
                    t.nombre_producto,
                    COALESCE(NULLIF(LTRIM(RTRIM(t.unidad)), ''), 'PZA') AS unidad_base,
                    CASE WHEN ISNULL(t.rendimiento, 0) > 0 THEN CAST(t.rendimiento AS FLOAT) ELSE 1.0 END AS factor_conversion_default,
                    CAST(ISNULL(t.costo_unitario, 0) AS FLOAT) AS costo_unitario,
                    CAST(ISNULL(t.existencia_fisica, 0) AS FLOAT) AS ultima_existencia_sync,
                    t.almacen_id,
                    t.almacen,
                    t.sync_status
                FROM (
                    SELECT
                        d.*,
                        ROW_NUMBER() OVER (
                            PARTITION BY d.server_id, COALESCE(CAST(d.unidad_negocio_id AS VARCHAR(100)), d.sucursal_id, d.sucursal, ''), d.almacen_id, d.codigo_producto
                            ORDER BY CASE WHEN d.sync_status = 'ACTIVE' THEN 0 ELSE 1 END, d.sync_timestamp DESC
                        ) AS _rn
                    FROM dbo.Compras_Inventarios_Fisicos_Detalle_Sync d
                    WHERE {where_sql}
                ) t
                WHERE t._rn = 1
                ORDER BY t.nombre_producto, t.codigo_producto
            """
            cursor.execute(sql, tuple(params))
            rows = list(cursor.fetchall() or [])
            enriched: List[Dict[str, Any]] = []
            for row in rows:
                unidad_base = str(row.get("unidad_base") or "PZA").strip() or "PZA"
                factor = float(row.get("factor_conversion_default") or 1.0)
                unidades = [{"unidad": unidad_base, "factor_conversion": 1.0, "es_presentacion": False}]
                if factor != 1.0:
                    unidades.append(
                        {
                            "unidad": f"PRESENTACION({unidad_base}x{factor:g})",
                            "factor_conversion": factor,
                            "es_presentacion": True,
                        }
                    )
                enriched.append(
                    {
                        "codigo_producto": str(row.get("codigo_producto") or "").strip(),
                        "codigo_barras": str(row.get("codigo_producto") or "").strip(),
                        "nombre_producto": str(row.get("nombre_producto") or "").strip()
                        or f"SKU {row.get('codigo_producto')}",
                        "unidad_base": unidad_base,
                        "unidades_disponibles": unidades,
                        "costo_unitario": float(row.get("costo_unitario") or 0.0),
                        "ultima_existencia_sync": float(row.get("ultima_existencia_sync") or 0.0),
                        "almacen_id": str(row.get("almacen_id") or almacen_id or "").strip(),
                        "almacen_nombre": str(row.get("almacen") or "").strip(),
                        "source": "dbo.Compras_Inventarios_Fisicos_Detalle_Sync",
                    }
                )
            return enriched
        finally:
            conn.close()

    async def buscar_productos_catalogo(
        self,
        *,
        server_id: str,
        unidad_negocio_pk: str,
        almacen_id: Optional[str] = None,
        query: Optional[str] = None,
        codigo_barras: Optional[str] = None,
        limit: int = 100,
        shared_server: bool = False,
        sucursal_codigo: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        return await asyncio.to_thread(
            self._search_productos_sync,
            server_id=server_id,
            unidad_negocio_pk=unidad_negocio_pk,
            almacen_id=almacen_id,
            query=query,
            codigo_barras=codigo_barras,
            limit=limit,
            shared_server=shared_server,
            sucursal_codigo=sucursal_codigo,
        )

    def _save_session_document_sync(
        self,
        session_doc: Dict[str, Any],
        *,
        auth_context: Optional[Mapping[str, Any]] = None,
        expected_version: Optional[int] = None,
    ) -> Dict[str, Any]:
        assert_not_sync_staging_table(CANONICAL_PROVISIONAL_TABLE)
        sesion_id = str(session_doc["sesion_id"])
        estado = str(session_doc["estado"])[:20]
        eff_expected = expected_version
        if eff_expected is None and isinstance(auth_context, Mapping) and auth_context.get("expected_version") is not None:
            eff_expected = int(auth_context["expected_version"])
        payload_json = json.dumps(session_doc, ensure_ascii=False, sort_keys=True)
        conn = self._open_connection()
        try:
            cursor = conn.cursor(as_dict=True)
            self._run_rbac_cursor_hook(cursor, auth_context)
            # Bloqueo pesimista + Compare-And-Swap (CAS) atómico sobre la cabecera de sesión
            cursor.execute(
                """
                SELECT TOP 1 id, notas
                FROM dbo.Auditoria_Inventario_Provisional WITH (UPDLOCK, HOLDLOCK)
                WHERE codigo_producto = %s
                  AND unidad_negocio_id = %s
                  AND almacen = %s
                  AND CAST(notas AS NVARCHAR(MAX)) LIKE %s
                """,
                (
                    SESSION_META_PRODUCT_CODE,
                    str(session_doc["unidad_negocio_pk"]),
                    str(session_doc["almacen_id"]),
                    f'%"sesion_id": "{sesion_id}"%',
                ),
            )
            existing = cursor.fetchone()
            if existing:
                if eff_expected is not None:
                    live_doc: Optional[Dict[str, Any]] = None
                    raw_live = existing.get("notas")
                    if raw_live:
                        try:
                            parsed_live = json.loads(str(raw_live))
                            if isinstance(parsed_live, dict):
                                live_doc = parsed_live
                        except Exception:
                            live_doc = None
                    live_version = int((live_doc or {}).get("version") or 1)
                    if live_version != int(eff_expected):
                        raise CapturaCASConflictError(
                            sesion_id=sesion_id,
                            expected_version=int(eff_expected),
                            server_version=live_version,
                            server_doc=live_doc,
                        )
                cursor.execute(
                    """
                    UPDATE dbo.Auditoria_Inventario_Provisional
                    SET estado = %s,
                        notas = %s,
                        auditoria_ejecutada = %s,
                        actualizado_en = GETUTCDATE()
                    WHERE id = %s
                    """,
                    (
                        estado,
                        payload_json,
                        1 if estado == "CONCILIADA" else 0,
                        existing["id"],
                    ),
                )
            else:
                cursor.execute(
                    """
                    INSERT INTO dbo.Auditoria_Inventario_Provisional (
                        unidad_negocio_id,
                        unidad_negocio_nombre,
                        server_id,
                        sucursal,
                        fecha_auditoria,
                        usuario_id,
                        usuario_email,
                        codigo_producto,
                        nombre_producto,
                        cantidad,
                        costo_unitario,
                        total,
                        almacen,
                        notas,
                        estado,
                        auditoria_ejecutada
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        str(session_doc["unidad_negocio_pk"]),
                        str(session_doc.get("unidad_nombre") or "")[:100],
                        str(session_doc["server_id"])[:50],
                        str(session_doc.get("sucursal_codigo") or "")[:100],
                        session_doc.get("fecha_auditoria"),
                        session_doc.get("usuario_creador_sql_id"),
                        str(session_doc.get("usuario_creador_email") or "")[:100],
                        SESSION_META_PRODUCT_CODE,
                        f"SESION:{sesion_id}"[:200],
                        0.0,
                        0.0,
                        0.0,
                        str(session_doc["almacen_id"])[:100],
                        payload_json,
                        estado,
                        1 if estado == "CONCILIADA" else 0,
                    ),
                )
            conn.commit()
            return dict(session_doc)
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()

    async def guardar_sesion(
        self,
        session_doc: Dict[str, Any],
        *,
        auth_context: Optional[Mapping[str, Any]] = None,
        expected_version: Optional[int] = None,
    ) -> Dict[str, Any]:
        return await asyncio.to_thread(
            self._save_session_document_sync,
            session_doc,
            auth_context=auth_context,
            expected_version=expected_version,
        )

    def _load_sessions_sync(
        self,
        *,
        unidad_negocio_pks: Optional[Sequence[str]] = None,
        almacen_id: Optional[str] = None,
        sesion_id: Optional[str] = None,
        estados: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        conn = self._open_connection()
        try:
            cursor = conn.cursor(as_dict=True)
            where_parts = ["codigo_producto = %s"]
            params: List[Any] = [SESSION_META_PRODUCT_CODE]
            if unidad_negocio_pks is not None:
                clean_pks = [str(pk).strip() for pk in unidad_negocio_pks if str(pk).strip()]
                if not clean_pks:
                    return []
                placeholders = ", ".join(["%s"] * len(clean_pks))
                where_parts.append(f"unidad_negocio_id IN ({placeholders})")
                params.extend(clean_pks)
            if almacen_id:
                where_parts.append("almacen = %s")
                params.append(almacen_id.strip())
            if sesion_id:
                where_parts.append("CAST(notas AS NVARCHAR(MAX)) LIKE %s")
                params.append(f'%"sesion_id": "{sesion_id.strip()}"%')
            if estados:
                clean_states = [str(st).strip().upper()[:20] for st in estados if str(st).strip()]
                if clean_states:
                    placeholders = ", ".join(["%s"] * len(clean_states))
                    where_parts.append(f"estado IN ({placeholders})")
                    params.extend(clean_states)

            sql = f"""
                SELECT id, unidad_negocio_id, server_id, sucursal, almacen, estado, notas, creado_en, actualizado_en
                FROM dbo.Auditoria_Inventario_Provisional
                WHERE {' AND '.join(where_parts)}
                ORDER BY actualizado_en DESC, id DESC
            """
            cursor.execute(sql, tuple(params))
            sessions: List[Dict[str, Any]] = []
            for row in cursor.fetchall() or []:
                raw_notas = row.get("notas")
                if not raw_notas:
                    continue
                try:
                    parsed = json.loads(str(raw_notas))
                except Exception:
                    continue
                if isinstance(parsed, dict) and parsed.get("schema") == ENVELOPE_SCHEMA_VERSION:
                    if sesion_id and parsed.get("sesion_id") != sesion_id:
                        continue
                    sessions.append(parsed)
            return sessions
        finally:
            conn.close()

    async def obtener_sesion(self, sesion_id: str) -> Optional[Dict[str, Any]]:
        rows = await asyncio.to_thread(self._load_sessions_sync, sesion_id=sesion_id)
        return rows[0] if rows else None

    async def listar_sesiones(
        self,
        *,
        unidad_negocio_pks: Optional[Sequence[str]] = None,
        almacen_id: Optional[str] = None,
        estados: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        return await asyncio.to_thread(
            self._load_sessions_sync,
            unidad_negocio_pks=unidad_negocio_pks,
            almacen_id=almacen_id,
            estados=estados,
        )
