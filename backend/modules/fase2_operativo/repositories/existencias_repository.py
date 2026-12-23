"""Repositorio SQL-First (READ-ONLY, NO-LIVE) para Existencias de Inventario — M6 Ola 2C.

Contratos canónicos respetados:
- SQL EDARSAHUB como única fuente de verdad (cero MongoDB, cero POS LIVE).
- Solo lectura: nunca modifica dbo.Inventario_Existencias ni dbo.Compras_Inventarios_Fisicos_*.
- Preserva SKUs con existencia = 0 (regla #6: cantidad cero es SKU operativo válido).
- MPRO shared-server fail-closed: exige sucursal_id o sucursal_codigo/unidad_negocio_pk.
- SoftRestaurant single-tenant: server_id delimita la unidad sin filtro literal ficticio.
- Deduplicación de fotografía física prefiriendo ACTIVE con respaldo REPLACED.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from core.sql_first.connection_factory import get_edarsahub_pymssql_connection

logger = logging.getLogger(__name__)

CANONICAL_EXISTENCIAS_TABLE = "dbo.Inventario_Existencias"
CANONICAL_FISICO_DETALLE_TABLE = "dbo.Compras_Inventarios_Fisicos_Detalle_Sync"
CANONICAL_ALMACENES_TABLE = "dbo.Inventario_Almacenes"
CANONICAL_PROVISIONAL_TABLE = "dbo.Auditoria_Inventario_Provisional"


class ExistenciasRepository:
    """Acceso SQL-First de solo lectura a existencias canónicas de inventario."""

    def __init__(self, connection_factory=None) -> None:
        self._connection_factory = connection_factory or (
            lambda: get_edarsahub_pymssql_connection(timeout=20, login_timeout=10)
        )

    def _open_connection(self):
        return self._connection_factory()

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
                        a.SucursalID AS sucursal_id
                    FROM dbo.Inventario_Almacenes a
                    WHERE a.SucursalID = %s AND ISNULL(a.Activo, 1) = 1
                    ORDER BY a.NombreAlmacen, a.CodigoAlmacen
                    """,
                    (sucursal_id,),
                )
                rows = list(cursor.fetchall() or [])
                if rows:
                    return rows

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
                    CAST(NULL AS INT) AS sucursal_id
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

    async def listar_almacenes(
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

    def _query_existencias_sync(
        self,
        *,
        server_id: str,
        unidad_negocio_pk: str,
        sucursal_id: Optional[int] = None,
        sucursal_codigo: Optional[str] = None,
        shared_server: bool = False,
        almacen_id: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 500,
    ) -> Dict[str, Any]:
        clean_server = str(server_id or "").strip()
        clean_unit = str(unidad_negocio_pk or "").strip()
        clean_branch = str(sucursal_codigo or "").strip()
        if not clean_server:
            return {"items": [], "fuente_tabla": CANONICAL_EXISTENCIAS_TABLE}
        if shared_server and sucursal_id is None and not clean_unit and not clean_branch:
            logger.warning(
                "[EXISTENCIAS] Fail-closed: shared_server=%s sin alcance de unidad/sucursal.",
                clean_server,
            )
            return {"items": [], "fuente_tabla": CANONICAL_EXISTENCIAS_TABLE}

        safe_limit = int(max(1, min(limit, 2000)))
        conn = self._open_connection()
        try:
            cursor = conn.cursor(as_dict=True)

            # 1) Fuente primaria SQL: dbo.Inventario_Existencias (preservando ExistenciaActual = 0)
            if sucursal_id is not None:
                ex_where = ["e.SucursalID = %s"]
                ex_params: List[Any] = [int(sucursal_id)]
                if almacen_id:
                    ex_where.append(
                        "(CAST(e.AlmacenID AS VARCHAR(50)) = %s OR a.CodigoAlmacen = %s OR a.NombreAlmacen = %s)"
                    )
                    ex_params.extend([almacen_id, almacen_id, almacen_id])
                if query:
                    like_q = f"%{query.strip()}%"
                    ex_where.append(
                        "(CAST(e.ProductoID AS VARCHAR(50)) LIKE %s OR ISNULL(p.CodigoProducto, '') LIKE %s OR ISNULL(p.NombreProducto, '') LIKE %s)"
                    )
                    ex_params.extend([like_q, like_q, like_q])
                try:
                    cursor.execute(
                        f"""
                        SELECT TOP ({safe_limit})
                            COALESCE(NULLIF(LTRIM(RTRIM(p.CodigoProducto)), ''), CAST(e.ProductoID AS VARCHAR(50))) AS codigo_producto,
                            COALESCE(NULLIF(LTRIM(RTRIM(p.NombreProducto)), ''), CONCAT('SKU ', CAST(e.ProductoID AS VARCHAR(50)))) AS nombre_producto,
                            CAST(e.AlmacenID AS VARCHAR(50)) AS almacen_id,
                            COALESCE(NULLIF(LTRIM(RTRIM(a.NombreAlmacen)), ''), CAST(e.AlmacenID AS VARCHAR(50))) AS almacen_nombre,
                            COALESCE(NULLIF(LTRIM(RTRIM(p.UnidadMedidaBase)), ''), 'PZA') AS unidad_base,
                            CAST(ISNULL(e.ExistenciaActual, 0) AS FLOAT) AS existencia_actual,
                            CAST(ISNULL(e.CostoPromedio, 0) AS FLOAT) AS costo_promedio,
                            COALESCE(e.FechaModificacion, e.FechaAlta) AS fecha_actualizacion,
                            'ACTIVE' AS sync_status
                        FROM dbo.Inventario_Existencias e
                        LEFT JOIN dbo.Inventario_Almacenes a ON a.AlmacenID = e.AlmacenID
                        LEFT JOIN dbo.Productos p ON p.ProductoID = e.ProductoID
                        WHERE {' AND '.join(ex_where)}
                        ORDER BY nombre_producto, codigo_producto
                        """,
                        tuple(ex_params),
                    )
                    rows = list(cursor.fetchall() or [])
                    if rows:
                        return {
                            "items": rows,
                            "fuente_tabla": CANONICAL_EXISTENCIAS_TABLE,
                        }
                except Exception as exc:
                    logger.info("[EXISTENCIAS] Fallback a snapshot físico canónico tras consulta primaria: %s", exc)

            # 2) Fuente canónica física sincronizada (NO-LIVE, ACTIVE preferido con respaldo REPLACED, preserva cantidad 0)
            if shared_server and not clean_unit and not clean_branch:
                return {"items": [], "fuente_tabla": CANONICAL_FISICO_DETALLE_TABLE}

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
            if query:
                like_q = f"%{query.strip()}%"
                where_parts.append("(d.codigo_producto LIKE %s OR d.nombre_producto LIKE %s)")
                params.extend([like_q, like_q])

            cursor.execute(
                f"""
                SELECT TOP ({safe_limit})
                    t.codigo_producto,
                    COALESCE(NULLIF(LTRIM(RTRIM(t.nombre_producto)), ''), t.codigo_producto) AS nombre_producto,
                    COALESCE(NULLIF(LTRIM(RTRIM(t.almacen_id)), ''), t.almacen, '') AS almacen_id,
                    COALESCE(NULLIF(LTRIM(RTRIM(t.almacen)), ''), t.almacen_id, '') AS almacen_nombre,
                    COALESCE(NULLIF(LTRIM(RTRIM(t.unidad)), ''), 'PZA') AS unidad_base,
                    CAST(ISNULL(t.existencia_fisica, 0) AS FLOAT) AS existencia_actual,
                    CAST(ISNULL(t.costo_unitario, 0) AS FLOAT) AS costo_promedio,
                    t.sync_timestamp AS fecha_actualizacion,
                    t.sync_status
                FROM (
                    SELECT
                        d.*,
                        ROW_NUMBER() OVER (
                            PARTITION BY d.server_id, COALESCE(CAST(d.unidad_negocio_id AS VARCHAR(100)), d.sucursal_id, d.sucursal, ''), d.almacen_id, d.codigo_producto
                            ORDER BY CASE WHEN d.sync_status = 'ACTIVE' THEN 0 ELSE 1 END, d.sync_timestamp DESC
                        ) AS _rn
                    FROM dbo.Compras_Inventarios_Fisicos_Detalle_Sync d
                    WHERE {' AND '.join(where_parts)}
                ) t
                WHERE t._rn = 1
                ORDER BY t.nombre_producto, t.codigo_producto
                """,
                tuple(params),
            )
            return {
                "items": list(cursor.fetchall() or []),
                "fuente_tabla": CANONICAL_FISICO_DETALLE_TABLE,
            }
        finally:
            conn.close()

    async def consultar_existencias(
        self,
        *,
        server_id: str,
        unidad_negocio_pk: str,
        sucursal_id: Optional[int] = None,
        sucursal_codigo: Optional[str] = None,
        shared_server: bool = False,
        almacen_id: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 500,
    ) -> Dict[str, Any]:
        return await asyncio.to_thread(
            self._query_existencias_sync,
            server_id=server_id,
            unidad_negocio_pk=unidad_negocio_pk,
            sucursal_id=sucursal_id,
            sucursal_codigo=sucursal_codigo,
            shared_server=shared_server,
            almacen_id=almacen_id,
            query=query,
            limit=limit,
        )

    def _count_provisional_sessions_sync(self, *, unidad_negocio_pk: str) -> int:
        if not unidad_negocio_pk:
            return 0
        conn = self._open_connection()
        try:
            cursor = conn.cursor(as_dict=True)
            cursor.execute(
                """
                SELECT COUNT(*) AS total
                FROM dbo.Auditoria_Inventario_Provisional
                WHERE codigo_producto = '__M5C_SESION_META__'
                  AND unidad_negocio_id = %s
                  AND estado IN ('ABIERTA', 'EN_CAPTURA', 'EN_RECONTEO', 'PENDIENTE_CIERRE')
                """,
                (str(unidad_negocio_pk),),
            )
            row = cursor.fetchone() or {}
            return int(row.get("total") or 0)
        except Exception:
            return 0
        finally:
            conn.close()

    async def contar_sesiones_provisionales_activas(self, *, unidad_negocio_pk: str) -> int:
        return await asyncio.to_thread(
            self._count_provisional_sessions_sync,
            unidad_negocio_pk=unidad_negocio_pk,
        )
