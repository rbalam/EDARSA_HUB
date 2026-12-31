"""Servicio de dominio para Existencias de Inventario — M6 Ola 2C (SQL-First, NO-LIVE).

Calcula KPIs autoritativos en backend (frontend solo presenta), preserva SKUs con existencia 0
y mantiene separación estricta entre existencias sincronizadas y sesiones provisionales M5-C/Ola 2B.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional

from ..repositories.existencias_repository import ExistenciasRepository


def _format_ts(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


class ExistenciasService:
    """Orquestador autoritativo de consulta y KPIs de existencias."""

    def __init__(self, repository: Optional[ExistenciasRepository] = None) -> None:
        self.repo = repository or ExistenciasRepository()

    async def listar_almacenes(
        self,
        *,
        sucursal_id: Optional[int],
        server_id: str,
        sucursal_codigo: Optional[str],
        shared_server: bool = False,
    ) -> List[Dict[str, Any]]:
        return await self.repo.listar_almacenes(
            sucursal_id=sucursal_id,
            server_id=server_id,
            sucursal_codigo=sucursal_codigo,
            shared_server=shared_server,
        )

    async def obtener_existencias(
        self,
        *,
        unidad_meta: Mapping[str, Any],
        sucursal_id: Optional[int] = None,
        shared_server: bool = False,
        almacen_id: Optional[str] = None,
        query: Optional[str] = None,
        incluir_cero: bool = True,
        solo_cero: bool = False,
        solo_negativas: bool = False,
        limit: int = 200,
        offset: int = 0,
    ) -> Dict[str, Any]:
        unidad_pk = str(unidad_meta.get("unidad_negocio_pk") or unidad_meta.get("id") or "").strip()
        server_id = str(unidad_meta.get("server_id") or "").strip()
        sucursal_codigo = str(unidad_meta.get("sucursal_origen_id") or "").strip() or None

        raw = await self.repo.consultar_existencias(
            server_id=server_id,
            unidad_negocio_pk=unidad_pk,
            sucursal_id=sucursal_id,
            sucursal_codigo=sucursal_codigo,
            shared_server=shared_server,
            almacen_id=almacen_id,
            query=query,
            limit=2000,
        )
        rows = raw.get("items") or []
        fuente_tabla = raw.get("fuente_tabla") or "dbo.Inventario_Existencias"

        normalized: List[Dict[str, Any]] = []
        for row in rows:
            existencia = round(float(row.get("existencia_actual") or 0.0), 6)
            costo = round(float(row.get("costo_promedio") or 0.0), 4)
            valor = round(existencia * costo, 2)
            normalized.append(
                {
                    "codigo_producto": str(row.get("codigo_producto") or "").strip(),
                    "nombre_producto": str(row.get("nombre_producto") or "").strip(),
                    "almacen_id": str(row.get("almacen_id") or "").strip(),
                    "almacen_nombre": str(row.get("almacen_nombre") or "").strip(),
                    "unidad_base": str(row.get("unidad_base") or "PZA").strip() or "PZA",
                    "existencia_actual": existencia,
                    "costo_promedio": costo,
                    "valor_total_mxn": valor,
                    "es_cero": existencia == 0.0,
                    "es_negativa": existencia < 0.0,
                    "sync_status": str(row.get("sync_status") or "ACTIVE").upper(),
                    "fecha_actualizacion": _format_ts(row.get("fecha_actualizacion")),
                }
            )

        # KPIs autoritativos sobre el universo completo de la consulta (antes de paginar)
        total_skus = len(normalized)
        skus_en_cero = sum(1 for item in normalized if item["es_cero"])
        skus_negativos = sum(1 for item in normalized if item["es_negativa"])
        skus_con_existencia = sum(1 for item in normalized if item["existencia_actual"] > 0.0)
        valor_total_mxn = round(sum(item["valor_total_mxn"] for item in normalized), 2)
        sesiones_provisionales = await self.repo.contar_sesiones_provisionales_activas(
            unidad_negocio_pk=unidad_pk,
        )

        filtered = normalized
        if solo_negativas:
            filtered = [item for item in filtered if item["es_negativa"]]
        elif solo_cero:
            filtered = [item for item in filtered if item["es_cero"]]
        elif not incluir_cero:
            filtered = [item for item in filtered if not item["es_cero"]]

        safe_offset = max(0, int(offset))
        safe_limit = max(1, min(int(limit), 500))
        paged = filtered[safe_offset : safe_offset + safe_limit]

        return {
            "success": True,
            "unidad_negocio_pk": unidad_pk,
            "unidad_nombre": str(unidad_meta.get("nombre") or unidad_meta.get("unidad_negocio_nombre") or unidad_pk),
            "almacen_id": almacen_id,
            "source": "EDARSAHUB_SQL_CANONICAL_NO_LIVE",
            "fuente_tabla": fuente_tabla,
            "contract": {
                "sql_first": True,
                "live_pos_used": False,
                "mongo_used": False,
                "shared_server_isolated": bool(shared_server),
                "preserves_zero_quantity_skus": True,
                "ola_2b_dependency_respected": True,
            },
            "resumen": {
                "total_skus": total_skus,
                "skus_con_existencia": skus_con_existencia,
                "skus_en_cero": skus_en_cero,
                "skus_negativos": skus_negativos,
                "valor_total_mxn": valor_total_mxn,
                "sesiones_provisionales_activas": sesiones_provisionales,
            },
            "total": len(filtered),
            "limit": safe_limit,
            "offset": safe_offset,
            "items": paged,
        }
