from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
EDARSAHUB SQL-FIRST Repository - Compras / Inventarios

Regla:
- Este repositorio SOLO puede leer EDARSAHUB SQL.
- Prohibido conectar SoftRestaurant/MPRO aquí.
- Soft/MPRO solo deben usarse desde jobs de sincronización.
"""

from typing import Any, Dict, List, Optional
import logging

logger = logging.getLogger(__name__)


class ComprasSQLFirstRepository:
    def __init__(self, db_connection):
        self.db = db_connection

    def _fetch_all(self, query: str, params: Optional[List[Any]] = None) -> List[Dict[str, Any]]:
        cursor = self.db.cursor()
        cursor.execute(query, params or [])
        columns = [col[0] for col in cursor.description]
        rows = cursor.fetchall()
        return [dict(zip(columns, row)) for row in rows]

    def productos_para_captura(self, server_id: str, folios_requisiciones: List[str]) -> List[Dict[str, Any]]:
        if not folios_requisiciones:
            return []

        placeholders = ",".join(["?"] * len(folios_requisiciones))

        query = f"""
        SELECT
            pr.CodigoProducto,
            pr.NombreProducto,
            SUM(ISNULL(d.Cantidad, 0)) AS CantidadSolicitada,
            MAX(ISNULL(pp.UnidadPresentacion, pr.UnidadCompra)) AS Unidad,
            MAX(ISNULL(pp.FactorConversionInventario, 1)) AS FactorConversionInventario,
            MAX(p.FolioPedido) AS FolioOrigen,
            MAX(p.FechaPedido) AS FechaOrigen,
            MAX(CONVERT(VARCHAR(64), p.unidad_negocio_pk)) AS UnidadNegocioPK
        FROM dbo.Compras_PedidosDetalle d
        INNER JOIN dbo.Compras_Pedidos p
            ON p.PedidoCompraID = d.PedidoCompraID
        INNER JOIN dbo.Producto_Catalogo pr
            ON pr.ProductoID = d.ProductoID
        LEFT JOIN dbo.Producto_Presentaciones pp
            ON pp.PresentacionProductoID = d.PresentacionProductoID
        WHERE CONVERT(VARCHAR(64), p.unidad_negocio_pk) = ?
          AND p.FolioPedido IN ({placeholders})
          AND p.Activo = 1 AND d.Activo = 1
        GROUP BY pr.CodigoProducto, pr.NombreProducto
        ORDER BY pr.NombreProducto;
        """

        return self._fetch_all(query, [server_id] + folios_requisiciones)

    def detalle_movimientos(self, server_id: str, codigo_producto: str, fecha_inicio: str, fecha_fin: str) -> List[Dict[str, Any]]:
        query = """
        SELECT
            m.MovimientoID,
            m.FechaMovimiento,
            m.TipoMovimiento,
            m.Folio,
            m.AlmacenID,
            a.NombreAlmacen,
            d.CodigoProducto,
            d.NombreProducto,
            d.Cantidad,
            d.Unidad,
            d.CostoUnitario,
            d.Importe
        FROM dbo.Inventario_MovimientosDetalle d
        INNER JOIN dbo.Inventario_Movimientos m
            ON m.MovimientoID = d.MovimientoID
        LEFT JOIN dbo.Inventario_Almacenes a
            ON a.AlmacenID = m.AlmacenID
        WHERE m.ServerID = ?
          AND d.CodigoProducto = ?
          AND m.FechaMovimiento >= ?
          AND m.FechaMovimiento < DATEADD(DAY, 1, ?)
        ORDER BY m.FechaMovimiento DESC, m.Folio DESC;
        """

        return self._fetch_all(query, [server_id, codigo_producto, fecha_inicio, fecha_fin])

    def table_counts(self) -> List[Dict[str, Any]]:
        query = """
        SELECT 'Compras_Pedidos' AS Tabla, COUNT(*) AS Registros FROM dbo.Compras_Pedidos
        UNION ALL SELECT 'Compras_PedidosDetalle', COUNT(*) FROM dbo.Compras_PedidosDetalle
        UNION ALL SELECT 'Compras_Ordenes', COUNT(*) FROM dbo.Compras_Ordenes
        UNION ALL SELECT 'Compras_OrdenesDetalle', COUNT(*) FROM dbo.Compras_OrdenesDetalle
        UNION ALL SELECT 'Compras_Recepciones', COUNT(*) FROM dbo.Compras_Recepciones
        UNION ALL SELECT 'Compras_RecepcionesDetalle', COUNT(*) FROM dbo.Compras_RecepcionesDetalle
        UNION ALL SELECT 'Compras_Requisiciones_Sync', COUNT(*) FROM dbo.Compras_Requisiciones_Sync
        UNION ALL SELECT 'Inventario_Almacenes', COUNT(*) FROM dbo.Inventario_Almacenes
        UNION ALL SELECT 'Inventario_Existencias', COUNT(*) FROM dbo.Inventario_Existencias
        UNION ALL SELECT 'Inventario_Movimientos', COUNT(*) FROM dbo.Inventario_Movimientos
        UNION ALL SELECT 'Inventario_MovimientosDetalle', COUNT(*) FROM dbo.Inventario_MovimientosDetalle;
        """
        return self._fetch_all(query)
