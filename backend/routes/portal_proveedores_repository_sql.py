"""
Repositorio SQL-only para Portal de Proveedores.

Usa tablas canónicas:
- Proveedor_Catalogo
- Proveedor_UsuariosPortal
- Proveedor_RolUsuarioPortal
- Proveedor_Contactos
- Proveedor_CuentasBancarias
- Compras_DocumentosFiscales
- Finanzas_CxP_Sync
"""

from typing import Optional, Dict, List, Any
import hashlib
import logging
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException, UploadFile
from lxml import etree as ET

logger = logging.getLogger(__name__)


def _fetch_all(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    from core.sql_first.db import fetch_all_dict
    return fetch_all_dict(sql, list(params))


def _fetch_one(sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    rows = _fetch_all(sql, params)
    return rows[0] if rows else None


def _execute(sql: str, params: tuple = ()) -> int:
    from core.sql_first.db import execute_sql
    return execute_sql(sql, list(params))


def _supplier_row_to_portal(row: Dict[str, Any], include_password: bool = False) -> Dict[str, Any]:
    if not row:
        return {}

    has_portal_user = bool(row.get("UsuarioPortalID")) and bool(row.get("UsuarioPortalActivo"))
    role_active = row.get("RolPortalID") is None or bool(row.get("RolPortalActivo"))
    is_enabled = bool(row.get("Activo")) and bool(row.get("PortalHabilitado"))
    is_blocked = bool(row.get("Bloqueado"))

    if is_enabled and has_portal_user and role_active and not is_blocked:
        status = "approved"
    elif bool(row.get("Activo")) and not bool(row.get("PortalHabilitado")):
        status = "pending"
    else:
        status = "suspended"

    contacto_nombre = " ".join(
        str(part or "").strip()
        for part in (row.get("NombreContacto"), row.get("ApellidosContacto"))
        if str(part or "").strip()
    )

    data = {
        "id": str(row.get("ProveedorID")),
        "proveedor_id": row.get("ProveedorID"),
        "usuario_portal_id": row.get("UsuarioPortalID"),
        "rfc": row.get("RFC"),
        "razon_social": row.get("RazonSocial") or "",
        "nombre_contacto": row.get("NombreUsuario") or contacto_nombre or "",
        "email": row.get("Email") or row.get("EmailContacto") or row.get("EmailPrincipal") or "",
        "telefono": row.get("TelefonoContacto") or row.get("CelularContacto") or row.get("TelefonoPrincipal") or "",
        "status": status,
        "rol_portal_id": row.get("RolPortalID"),
        "rol_portal": row.get("RolPortalDescripcion") or "",
        "sucursales_asignadas": [],
        "created_at": row.get("FechaAlta"),
        "approved_at": row.get("FechaAlta") if is_enabled else None,
        "approved_by": None,
        "approval_notes": "",
        "cuenta_bancaria_id": row.get("CuentaBancariaID"),
        "banco": row.get("NombreBanco") or "",
        "clabe": row.get("CLABE") or "",
        "cuenta": row.get("Cuenta") or "",
        "titular_cuenta": row.get("TitularCuenta") or "",
        "cuenta_bancaria_validada": bool(row.get("CuentaValidada")) if row.get("CuentaValidada") is not None else False,
        "cuenta_moneda": row.get("CuentaMoneda") or "",
    }

    if include_password:
        data["password"] = row.get("PasswordHash") or ""

    return data


_SUPPLIER_COLUMNS = """
            p.ProveedorID, p.RFC, p.RazonSocial, p.NombreComercial,
            p.EmailPrincipal, p.TelefonoPrincipal, p.PortalHabilitado,
            p.Activo, p.FechaAlta,
            u.UsuarioPortalID, u.RolPortalID, u.NombreUsuario,
            u.Email, u.PasswordHash, u.Bloqueado,
            u.Activo AS UsuarioPortalActivo,
            rp.Descripcion AS RolPortalDescripcion,
            rp.Activo AS RolPortalActivo,
            pc.Nombre AS NombreContacto,
            pc.Apellidos AS ApellidosContacto,
            pc.Email AS EmailContacto,
            pc.Telefono AS TelefonoContacto,
            pc.Celular AS CelularContacto,
            cb.CuentaBancariaID,
            cb.Cuenta,
            cb.CLABE,
            cb.TitularCuenta,
            cb.Validada AS CuentaValidada,
            cb.NombreBanco,
            cb.ClaveMoneda AS CuentaMoneda
"""

_SUPPLIER_FROM = """
        FROM dbo.Proveedor_Catalogo p
        OUTER APPLY (
            SELECT TOP 1
                up.UsuarioPortalID,
                up.RolPortalID,
                up.NombreUsuario,
                up.Email,
                up.PasswordHash,
                up.Bloqueado,
                up.Activo
            FROM dbo.Proveedor_UsuariosPortal up
            WHERE up.ProveedorID = p.ProveedorID
              AND ISNULL(up.Activo, 1) = 1
            ORDER BY ISNULL(up.Bloqueado, 0) ASC, up.UsuarioPortalID ASC
        ) u
        LEFT JOIN dbo.Proveedor_RolUsuarioPortal rp
            ON rp.RolPortalID = u.RolPortalID
        OUTER APPLY (
            SELECT TOP 1
                c.Nombre,
                c.Apellidos,
                c.Email,
                c.Telefono,
                c.Celular
            FROM dbo.Proveedor_Contactos c
            WHERE c.ProveedorID = p.ProveedorID
              AND ISNULL(c.Activo, 1) = 1
            ORDER BY ISNULL(c.EsPrincipal, 0) DESC, c.ContactoID ASC
        ) pc
        OUTER APPLY (
            SELECT TOP 1
                cuenta.CuentaBancariaID,
                cuenta.Cuenta,
                cuenta.CLABE,
                cuenta.TitularCuenta,
                cuenta.Validada,
                banco.NombreBanco,
                moneda.ClaveMoneda
            FROM dbo.Proveedor_CuentasBancarias cuenta
            LEFT JOIN dbo.Proveedor_Bancos banco
                ON banco.BancoID = cuenta.BancoID
               AND ISNULL(banco.Activo, 1) = 1
            LEFT JOIN dbo.Proveedor_Monedas moneda
                ON moneda.MonedaID = cuenta.MonedaID
               AND ISNULL(moneda.Activo, 1) = 1
            WHERE cuenta.ProveedorID = p.ProveedorID
              AND ISNULL(cuenta.Activa, 1) = 1
            ORDER BY ISNULL(cuenta.EsPrincipal, 0) DESC, cuenta.CuentaBancariaID ASC
        ) cb
"""


def _supplier_sql(where_sql: str, limit: int = 1, order_by: str = "p.FechaAlta DESC") -> str:
    return f"""
        SELECT TOP {int(limit)}
{_SUPPLIER_COLUMNS}
{_SUPPLIER_FROM}
        WHERE {where_sql}
        ORDER BY {order_by}
    """


async def get_supplier_by_id(supplier_id: str, include_password: bool = False) -> Optional[Dict[str, Any]]:
    row = _fetch_one(
        _supplier_sql("CAST(p.ProveedorID AS VARCHAR(50)) = %s"),
        (str(supplier_id),),
    )
    return _supplier_row_to_portal(row, include_password) if row else None


async def get_supplier_by_rfc(rfc: str, include_password: bool = False) -> Optional[Dict[str, Any]]:
    row = _fetch_one(
        _supplier_sql("UPPER(p.RFC) = UPPER(%s)"),
        (str(rfc),),
    )
    return _supplier_row_to_portal(row, include_password) if row else None


async def get_supplier_by_portal_user(
    usuario_portal_id: str,
    supplier_id: Optional[str] = None,
    include_password: bool = False,
) -> Optional[Dict[str, Any]]:
    where = ["CAST(u.UsuarioPortalID AS VARCHAR(50)) = %s"]
    params: List[str] = [str(usuario_portal_id)]

    if supplier_id:
        where.append("CAST(p.ProveedorID AS VARCHAR(50)) = %s")
        params.append(str(supplier_id))

    row = _fetch_one(_supplier_sql(" AND ".join(where)), tuple(params))
    return _supplier_row_to_portal(row, include_password) if row else None


async def list_suppliers(status: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    where = ["p.Activo = 1"]
    if status == "pending":
        where.append("(p.PortalHabilitado = 0 OR p.PortalHabilitado IS NULL)")
    elif status == "approved":
        where.append("p.PortalHabilitado = 1")

    sql = _supplier_sql(" AND ".join(where), limit=limit, order_by="p.FechaAlta DESC")
    return [_supplier_row_to_portal(r, include_password=False) for r in _fetch_all(sql)]



async def update_supplier_portal_status(supplier_id: str, approved: bool) -> bool:
    affected = _execute("""
        UPDATE dbo.Proveedor_Catalogo
        SET PortalHabilitado = %s,
            FechaModificacion = SYSDATETIME()
        WHERE CAST(ProveedorID AS VARCHAR(50)) = %s
    """, (1 if approved else 0, str(supplier_id)))
    return affected > 0


async def update_supplier_password(
    supplier_id: str,
    password_hash: str,
    usuario_portal_id: Optional[str] = None,
) -> bool:
    where = ["CAST(ProveedorID AS VARCHAR(50)) = %s", "Activo = 1"]
    params: List[str] = [password_hash, str(supplier_id)]

    if usuario_portal_id:
        where.append("CAST(UsuarioPortalID AS VARCHAR(50)) = %s")
        params.append(str(usuario_portal_id))

    affected = _execute(f"""
        UPDATE dbo.Proveedor_UsuariosPortal
        SET PasswordHash = %s,
            FechaModificacion = SYSDATETIME()
        WHERE {' AND '.join(where)}
    """, tuple(params))
    return affected > 0


async def list_supplier_invoices(supplier_id: str, status: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    where = ["CAST(df.ProveedorID AS VARCHAR(50)) = %s", "df.Activo = 1"]
    params = [str(supplier_id)]

    if status:
        where.append("e.Descripcion = %s")
        params.append(status)

    sql = f"""
        SELECT TOP {int(limit)}
            df.DocumentoFiscalID,
            df.ProveedorID,
            df.UUID,
            df.Serie,
            df.Folio,
            df.FechaEmision,
            df.RFCEmisor,
            df.NombreEmisor,
            df.RFCReceptor,
            df.NombreReceptor,
            df.Subtotal,
            df.ImpuestoTrasladado,
            df.Total,
            df.Moneda,
            df.TipoComprobante,
            df.RutaXML,
            df.RutaPDF,
            e.Descripcion AS Estatus
        FROM dbo.Compras_DocumentosFiscales df
        LEFT JOIN dbo.Compras_DocumentosFiscalesEstatus e
            ON e.EstatusDocumentoFiscalID = df.EstatusDocumentoFiscalID
        WHERE {' AND '.join(where)}
        ORDER BY df.CreatedAt DESC
    """
    rows = _fetch_all(sql, tuple(params))
    return [
        {
            "id": str(r.get("DocumentoFiscalID")),
            "supplier_id": str(r.get("ProveedorID")),
            "uuid": r.get("UUID"),
            "serie": r.get("Serie") or "",
            "folio": r.get("Folio") or "",
            "fecha_emision": r.get("FechaEmision"),
            "subtotal": float(r.get("Subtotal") or 0),
            "iva": float(r.get("ImpuestoTrasladado") or 0),
            "total": float(r.get("Total") or 0),
            "moneda": r.get("Moneda") or "MXN",
            "tipo_comprobante": r.get("TipoComprobante"),
            "receptor_rfc": r.get("RFCReceptor"),
            "receptor_nombre": r.get("NombreReceptor"),
            "status": r.get("Estatus") or "",
        }
        for r in rows
    ]


async def get_supplier_invoice(invoice_id: str, supplier_id: str) -> Optional[Dict[str, Any]]:
    rows = await list_supplier_invoices(str(supplier_id), limit=500)
    return next((i for i in rows if str(i.get("id")) == str(invoice_id)), None)


def _xml_decimal(value: Optional[str], field: str) -> Decimal:
    try:
        result = Decimal(str(value or "0").strip())
        if not result.is_finite():
            raise InvalidOperation
        return result
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"CFDI {field} monetario inválido") from exc


def parse_cfdi_xml(xml_bytes: bytes) -> Dict[str, Any]:
    if not isinstance(xml_bytes, bytes) or not xml_bytes:
        raise HTTPException(status_code=400, detail="XML vacío")
    if len(xml_bytes) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="XML excede el límite permitido")

    xml_payload = xml_bytes[3:] if xml_bytes.startswith(b"\xef\xbb\xbf") else xml_bytes
    parser = ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, recover=False, huge_tree=False)
    try:
        root = ET.fromstring(xml_payload, parser=parser)
    except (ET.XMLSyntaxError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="XML CFDI inválido") from exc

    tree = root.getroottree()
    if tree.docinfo.doctype:
        raise HTTPException(status_code=422, detail="CFDI no permite declaraciones DTD")
    namespace = str(ET.QName(root).namespace or "")
    if namespace not in {"http://www.sat.gob.mx/cfd/3", "http://www.sat.gob.mx/cfd/4"}:
        raise HTTPException(status_code=422, detail="Versión o namespace CFDI no soportado")
    expected_version = "3.3" if namespace.endswith("/cfd/3") else "4.0"
    if str(root.get("Version") or "").strip() != expected_version:
        raise HTTPException(status_code=422, detail="Versión CFDI no coincide con su namespace")

    comprobante_type = str(root.get("TipoDeComprobante") or root.get("tipoDeComprobante") or "").upper()
    if comprobante_type not in {"I", "E"}:
        raise HTTPException(status_code=422, detail="Solo se aceptan CFDI de ingreso o egreso")

    uuid_values = root.xpath("./*[local-name()='Complemento']//*[local-name()='TimbreFiscalDigital']/@UUID")
    if len(uuid_values) != 1:
        raise HTTPException(status_code=422, detail="CFDI requiere exactamente un TimbreFiscalDigital con UUID válido")
    uuid_value = str(uuid_values[0] or "").strip().upper()
    try:
        UUID(uuid_value)
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=422, detail="UUID del CFDI inválido") from exc

    raw_fecha = str(root.get("Fecha") or "").strip()
    if not raw_fecha:
        raise HTTPException(status_code=422, detail="CFDI requiere fecha de emisión")
    try:
        datetime.fromisoformat(raw_fecha.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Fecha de emisión CFDI inválida") from exc

    issuer = root.xpath("./*[local-name()='Emisor']")
    receiver = root.xpath("./*[local-name()='Receptor']")
    if not issuer or not receiver:
        raise HTTPException(status_code=422, detail="CFDI sin emisor o receptor")

    rfc_emisor = str(issuer[0].get("Rfc") or issuer[0].get("RFC") or "").strip().upper()
    rfc_receptor = str(receiver[0].get("Rfc") or receiver[0].get("RFC") or "").strip().upper()
    rfc_pattern = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")
    if not rfc_pattern.fullmatch(rfc_emisor) or not rfc_pattern.fullmatch(rfc_receptor):
        raise HTTPException(status_code=422, detail="RFC emisor o receptor inválido")

    subtotal = _xml_decimal(root.get("SubTotal") or root.get("subtotal"), "subtotal")
    discount = _xml_decimal(root.get("Descuento") or root.get("descuento"), "descuento")
    total = _xml_decimal(root.get("Total") or root.get("total"), "total")
    exchange = _xml_decimal(root.get("TipoCambio") or root.get("tipoCambio") or "1", "tipo de cambio")
    if min(subtotal, discount, total) < 0 or exchange <= 0:
        raise HTTPException(status_code=422, detail="CFDI contiene importes o tipo de cambio inválidos")
    moneda = str(root.get("Moneda") or "").strip().upper()
    if not moneda:
        raise HTTPException(status_code=422, detail="CFDI requiere moneda explícita")

    transferred = Decimal("0")
    retained = Decimal("0")
    root_taxes = root.xpath("./*[local-name()='Impuestos']")
    if root_taxes:
        tax_node = root_taxes[0]
        total_tras = tax_node.get("TotalImpuestosTrasladados")
        if total_tras is not None:
            transferred = _xml_decimal(total_tras, "impuesto trasladado")
        else:
            for traslado in tax_node.xpath("./*[local-name()='Traslados']/*[local-name()='Traslado']"):
                transferred += _xml_decimal(traslado.get("Importe"), "impuesto trasladado")
        total_ret = tax_node.get("TotalImpuestosRetenidos")
        if total_ret is not None:
            retained = _xml_decimal(total_ret, "impuesto retenido")
        else:
            for retencion in tax_node.xpath("./*[local-name()='Retenciones']/*[local-name()='Retencion']"):
                retained += _xml_decimal(retencion.get("Importe"), "impuesto retenido")
    if transferred < 0 or retained < 0:
        raise HTTPException(status_code=422, detail="CFDI contiene impuestos negativos")

    return {
        "uuid": uuid_value,
        "tipo_comprobante": comprobante_type,
        "serie": str(root.get("Serie") or "")[:25],
        "folio": str(root.get("Folio") or "")[:40],
        "fecha_emision": raw_fecha[:30],
        "rfc_emisor": rfc_emisor,
        "nombre_emisor": str(issuer[0].get("Nombre") or "")[:200],
        "rfc_receptor": rfc_receptor,
        "nombre_receptor": str(receiver[0].get("Nombre") or "")[:200],
        "moneda": moneda[:10],
        "tipo_cambio": str(exchange),
        "subtotal": str(subtotal),
        "descuento": str(discount),
        "impuesto_trasladado": str(transferred),
        "impuesto_retenido": str(retained),
        "total": str(total),
        "metodo_pago": str(root.get("MetodoPago") or "")[:10],
        "forma_pago": str(root.get("FormaPago") or "")[:10],
        "uso_cfdi": str(receiver[0].get("UsoCFDI") or "")[:10],
        "version_cfdi": str(root.get("Version") or "")[:10],
    }


def _cursor_rows(cursor: Any) -> List[Dict[str, Any]]:
    if not cursor.description:
        return []
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


async def list_supplier_invoice_contexts(supplier_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    recepciones = _fetch_all(
        f"""
        SELECT TOP {int(limit)}
            N'RECEPCION' AS TipoContexto,
            r.RecepcionCompraID,
            r.FolioRecepcion,
            r.CompraID,
            r.OrdenCompraID,
            CAST(NULL AS VARCHAR(40)) AS FolioOrden,
            r.EmpresaID,
            r.SucursalID,
            r.AlmacenID,
            r.FechaRecepcion AS FechaContexto,
            r.FechaRecepcion,
            CONVERT(VARCHAR(36), u.id) AS UnidadNegocioID,
            u.codigo AS UnidadNegocioCodigo,
            u.nombre AS UnidadNegocioNombre
        FROM dbo.Compras_Recepciones r
        INNER JOIN dbo.Unidades_Negocio u
          ON CONVERT(VARCHAR(36), u.id) = CONVERT(VARCHAR(36), r.unidad_negocio_pk)
         AND ISNULL(u.activo, 1) = 1
        WHERE r.ProveedorID = %s
          AND ISNULL(r.Activo, 1) = 1
          AND r.EmpresaID IS NOT NULL
          AND r.unidad_negocio_pk IS NOT NULL
        ORDER BY r.FechaRecepcion DESC, r.RecepcionCompraID DESC
        """,
        (str(supplier_id),),
    )
    ordenes = _fetch_all(
        f"""
        SELECT TOP {int(limit)}
            N'ORDEN_COMPRA' AS TipoContexto,
            CAST(NULL AS BIGINT) AS RecepcionCompraID,
            CAST(NULL AS VARCHAR(30)) AS FolioRecepcion,
            CAST(NULL AS BIGINT) AS CompraID,
            o.OrdenCompraID,
            o.FolioOrden,
            o.EmpresaID,
            o.SucursalID,
            o.AlmacenID,
            o.FechaOrden AS FechaContexto,
            CAST(NULL AS DATETIME2) AS FechaRecepcion,
            CONVERT(VARCHAR(36), u.id) AS UnidadNegocioID,
            u.codigo AS UnidadNegocioCodigo,
            u.nombre AS UnidadNegocioNombre
        FROM dbo.Compras_Ordenes o
        INNER JOIN dbo.Unidades_Negocio u
          ON CONVERT(VARCHAR(36), u.id) = CONVERT(VARCHAR(36), o.unidad_negocio_pk)
         AND ISNULL(u.activo, 1) = 1
        WHERE o.ProveedorID = %s
          AND ISNULL(o.Activo, 1) = 1
          AND o.EmpresaID IS NOT NULL
          AND o.unidad_negocio_pk IS NOT NULL
        ORDER BY o.FechaOrden DESC, o.OrdenCompraID DESC
        """,
        (str(supplier_id),),
    )
    results: List[Dict[str, Any]] = []
    for row in recepciones:
        item = dict(row)
        item["TipoContexto"] = "RECEPCION"
        item["SinOC"] = item.get("OrdenCompraID") is None
        item["ContextoKey"] = f"RECEPCION:{item['RecepcionCompraID']}"
        results.append(item)
    for row in ordenes:
        item = dict(row)
        item["TipoContexto"] = "ORDEN_COMPRA"
        item["SinOC"] = False
        item["ContextoKey"] = f"ORDEN_COMPRA:{item['OrdenCompraID']}"
        results.append(item)
    return results


def resolve_cfdi_identity(
    cursor: Any,
    rfc_receptor: str,
    recepcion_compra_id: Optional[int],
    proveedor_id: int,
    sucursal_fiscal_id: Optional[int] = None,
    *,
    orden_compra_id: Optional[int] = None,
    lock_rows: bool = True,
) -> Dict[str, Any]:
    normalized_rfc = str(rfc_receptor or "").strip().upper()
    has_recepcion = recepcion_compra_id is not None and int(recepcion_compra_id) > 0
    has_orden = orden_compra_id is not None and int(orden_compra_id) > 0
    if not normalized_rfc or not proveedor_id or (has_recepcion == has_orden):
        raise HTTPException(status_code=422, detail="Contexto fiscal canónico requerido")

    table_lock = " WITH (UPDLOCK, HOLDLOCK)" if lock_rows else ""
    ref_lock = " WITH (HOLDLOCK)" if lock_rows else ""

    if has_recepcion:
        clauses = [
            "r.RecepcionCompraID = %s",
            "r.ProveedorID = %s",
            "r.EmpresaID = sf.EmpresaID",
            "r.SucursalID = sf.SucursalID",
            "UPPER(LTRIM(RTRIM(sf.RFC))) = %s",
            "ISNULL(r.Activo, 1) = 1",
            "ISNULL(sf.Activo, 1) = 1",
            "ISNULL(u.activo, 1) = 1",
            "r.EmpresaID IS NOT NULL",
            "r.unidad_negocio_pk IS NOT NULL",
        ]
        params: List[Any] = [int(recepcion_compra_id), int(proveedor_id), normalized_rfc]
        if sucursal_fiscal_id is not None:
            clauses.append("sf.SucursalFiscalID = %s")
            params.append(int(sucursal_fiscal_id))

        cursor.execute(
            f"""
            SELECT
                N'RECEPCION' AS TipoContexto,
                r.RecepcionCompraID, r.FolioRecepcion, r.CompraID, r.OrdenCompraID,
                r.ProveedorID, r.EmpresaID, r.SucursalID, r.AlmacenID,
                CONVERT(VARCHAR(36), u.id) AS UnidadNegocioID,
                sf.SucursalFiscalID, sf.RFC, sf.RazonSocial, sf.RegimenFiscal
            FROM dbo.Compras_Recepciones r{table_lock}
            INNER JOIN dbo.Unidades_Negocio u{ref_lock}
              ON CONVERT(VARCHAR(36), u.id) = CONVERT(VARCHAR(36), r.unidad_negocio_pk)
            INNER JOIN dbo.RH_Cat_SucursalesFiscal sf{table_lock}
              ON sf.SucursalID = r.SucursalID
             AND sf.EmpresaID = r.EmpresaID
            WHERE {' AND '.join(clauses)}
            ORDER BY sf.SucursalFiscalID
            """,
            tuple(params),
        )
    else:
        clauses = [
            "o.OrdenCompraID = %s",
            "o.ProveedorID = %s",
            "o.EmpresaID = sf.EmpresaID",
            "o.SucursalID = sf.SucursalID",
            "UPPER(LTRIM(RTRIM(sf.RFC))) = %s",
            "ISNULL(o.Activo, 1) = 1",
            "ISNULL(sf.Activo, 1) = 1",
            "ISNULL(u.activo, 1) = 1",
            "o.EmpresaID IS NOT NULL",
            "o.unidad_negocio_pk IS NOT NULL",
        ]
        params = [int(orden_compra_id), int(proveedor_id), normalized_rfc]
        if sucursal_fiscal_id is not None:
            clauses.append("sf.SucursalFiscalID = %s")
            params.append(int(sucursal_fiscal_id))

        cursor.execute(
            f"""
            SELECT
                N'ORDEN_COMPRA' AS TipoContexto,
                CAST(NULL AS BIGINT) AS RecepcionCompraID,
                CAST(NULL AS VARCHAR(30)) AS FolioRecepcion,
                CAST(NULL AS BIGINT) AS CompraID,
                o.OrdenCompraID,
                o.ProveedorID, o.EmpresaID, o.SucursalID, o.AlmacenID,
                CONVERT(VARCHAR(36), u.id) AS UnidadNegocioID,
                sf.SucursalFiscalID, sf.RFC, sf.RazonSocial, sf.RegimenFiscal
            FROM dbo.Compras_Ordenes o{table_lock}
            INNER JOIN dbo.Unidades_Negocio u{ref_lock}
              ON CONVERT(VARCHAR(36), u.id) = CONVERT(VARCHAR(36), o.unidad_negocio_pk)
            INNER JOIN dbo.RH_Cat_SucursalesFiscal sf{table_lock}
              ON sf.SucursalID = o.SucursalID
             AND sf.EmpresaID = o.EmpresaID
            WHERE {' AND '.join(clauses)}
            ORDER BY sf.SucursalFiscalID
            """,
            tuple(params),
        )
    rows = _cursor_rows(cursor)

    if not rows:
        raise HTTPException(status_code=422, detail="RFC receptor sin sucursal fiscal canónica autorizada")
    if len(rows) > 1:
        raise HTTPException(status_code=409, detail={
            "code": "FISCAL_IDENTITY_AMBIGUOUS",
            "message": "El contexto seleccionado tiene varias identidades fiscales autorizadas; seleccione una.",
            "options": [{
                "SucursalFiscalID": r.get("SucursalFiscalID"),
                "RazonSocial": r.get("RazonSocial"),
                "RegimenFiscal": r.get("RegimenFiscal"),
            } for r in rows],
        })

    return rows[0]


def _validate_existing_cfdi_conflict(
    existing: Dict[str, Any],
    *,
    supplier_id: int,
    xml_hash: str,
    pdf_hash: Optional[str],
    recepcion_compra_id: Optional[int],
) -> None:
    if existing.get("Activo") is not None and not bool(existing.get("Activo")):
        raise HTTPException(
            status_code=409,
            detail="UUID registrado en un documento fiscal inactivo; requiere revisión documental.",
        )
    if int(existing.get("ProveedorID") or 0) != supplier_id:
        raise HTTPException(status_code=409, detail="CFDI no disponible para este proveedor")
    existing_pdf_hash = str(existing.get("HashPDF") or "").strip().lower()
    if (
        str(existing.get("HashXML") or "").strip().lower() != xml_hash
        or (pdf_hash and existing_pdf_hash and existing_pdf_hash != pdf_hash)
        or (
            recepcion_compra_id is not None
            and existing.get("RecepcionCompraID") is not None
            and int(existing.get("RecepcionCompraID")) != int(recepcion_compra_id)
        )
    ):
        raise HTTPException(
            status_code=409,
            detail="UUID ya registrado con contenido o contexto distinto; requiere revisión documental.",
        )


def _save_cfdi_evidence(
    proveedor_id: int,
    uuid_value: str,
    xml_bytes: bytes,
    pdf_bytes: Optional[bytes],
    xml_name: str,
    pdf_name: Optional[str],
) -> Dict[str, Optional[str]]:
    """Store evidence under deterministic, tenant-scoped content-addressed keys."""
    from core.object_storage import put_object

    xml_hash = hashlib.sha256(xml_bytes).hexdigest()
    object_prefix = f"cfdi/{int(proveedor_id)}/{UUID(uuid_value).hex}/{xml_hash}"
    try:
        xml_object = put_object(
            f"{object_prefix}/documento.xml",
            xml_bytes,
            "application/xml",
        )
        pdf_object = None
        if pdf_bytes:
            pdf_hash = hashlib.sha256(pdf_bytes).hexdigest()
            pdf_object = put_object(
                f"{object_prefix}/{pdf_hash}.pdf",
                pdf_bytes,
                "application/pdf",
            )
    except Exception as exc:
        logger.exception("[PORTAL_CFDI] No se pudo almacenar evidencia en Object Storage")
        raise HTTPException(
            status_code=503,
            detail="No fue posible almacenar la evidencia documental; reintente la operación.",
        ) from exc

    xml_path = str((xml_object or {}).get("path") or "").strip()
    pdf_path = str((pdf_object or {}).get("path") or "").strip() or None
    if not xml_path or (pdf_bytes and not pdf_path):
        raise HTTPException(
            status_code=503,
            detail="Object Storage no confirmó la persistencia documental.",
        )

    return {
        "RutaXML": xml_path,
        "RutaPDF": pdf_path,
        "NombreArchivoXML": Path(str(xml_name or "documento.xml")).name[:255],
        "NombreArchivoPDF": Path(str(pdf_name or "")).name[:255] if pdf_name else None,
        "HashXML": xml_hash,
        "HashPDF": hashlib.sha256(pdf_bytes).hexdigest() if pdf_bytes else None,
    }


async def upload_cfdi_document(
    xml_file: UploadFile,
    pdf_file: Optional[UploadFile],
    current_supplier: Dict[str, Any],
    recepcion_compra_id: Optional[int] = None,
    sucursal_fiscal_id: Optional[int] = None,
    orden_compra_id: Optional[int] = None,
) -> Dict[str, Any]:
    supplier_rfc = str(current_supplier.get("rfc") or "").strip().upper()
    raw_supplier_id = current_supplier.get("proveedor_id") or current_supplier.get("id")
    try:
        supplier_id = int(raw_supplier_id)
    except (TypeError, ValueError):
        supplier_id = 0
    if supplier_id <= 0 or not supplier_rfc:
        raise HTTPException(status_code=403, detail="Proveedor sin RFC canónico")
    if str(current_supplier.get("status") or "").strip().lower() != "approved":
        raise HTTPException(status_code=403, detail="Proveedor sin autorización activa para cargar CFDI")

    has_recepcion = recepcion_compra_id is not None and int(recepcion_compra_id) > 0
    has_orden = orden_compra_id is not None and int(orden_compra_id) > 0
    if has_recepcion == has_orden:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "CFDI_AUTHORIZED_CONTEXT_REQUIRED",
                "message": "Seleccione exactamente un contexto autorizado del proveedor (recepción u orden de compra). Para otros orígenes sin recepción ni OC, solicite la resolución del contexto canónico.",
            },
        )
    context_type = "RECEPCION" if has_recepcion else "ORDEN_COMPRA"
    context_entity_id = str(int(recepcion_compra_id if has_recepcion else orden_compra_id))
    normalized_recepcion_id = int(recepcion_compra_id) if has_recepcion else None
    normalized_orden_id = int(orden_compra_id) if has_orden else None

    xml_bytes = await xml_file.read(5 * 1024 * 1024 + 1)
    parsed = parse_cfdi_xml(xml_bytes)
    if parsed["rfc_emisor"] != supplier_rfc:
        raise HTTPException(status_code=403, detail="El RFC emisor no corresponde al proveedor autenticado")

    pdf_bytes = None
    if pdf_file:
        pdf_bytes = await pdf_file.read(10 * 1024 * 1024 + 1)
        if not pdf_bytes:
            raise HTTPException(status_code=422, detail="PDF vacío")
        if len(pdf_bytes) > 10 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="PDF excede el límite permitido")
        if not pdf_bytes.startswith(b"%PDF-"):
            raise HTTPException(status_code=422, detail="PDF inválido")

    from core.sql_first.db import sql_connection

    xml_hash = hashlib.sha256(xml_bytes).hexdigest()
    pdf_hash = hashlib.sha256(pdf_bytes).hexdigest() if pdf_bytes else None

    # Fase 1: Pre-validación de solo lectura sin retener bloqueos SERIALIZABLE durante I/O HTTP.
    with sql_connection("default") as ro_conn:
        ro_cursor = ro_conn.cursor()
        try:
            ro_cursor.execute(
                """
                SELECT DocumentoFiscalID, ProveedorID, CompraID, RecepcionCompraID,
                       HashXML, HashPDF, RutaXML, RutaPDF, Activo
                FROM dbo.Compras_DocumentosFiscales
                WHERE UPPER(UUID) = %s
                """,
                (parsed["uuid"],),
            )
            pre_existing_rows = _cursor_rows(ro_cursor)
            resolve_cfdi_identity(
                ro_cursor,
                parsed["rfc_receptor"],
                normalized_recepcion_id,
                supplier_id,
                sucursal_fiscal_id,
                orden_compra_id=normalized_orden_id,
                lock_rows=False,
            )
            if pre_existing_rows:
                _validate_existing_cfdi_conflict(
                    pre_existing_rows[0],
                    supplier_id=supplier_id,
                    xml_hash=xml_hash,
                    pdf_hash=pdf_hash,
                    recepcion_compra_id=normalized_recepcion_id,
                )
            else:
                ro_cursor.execute(
                    """
                    SELECT TOP 1 MonedaID
                    FROM dbo.Proveedor_Monedas
                    WHERE UPPER(LTRIM(RTRIM(ClaveMoneda))) = %s
                      AND ISNULL(Activo, 1) = 1
                    """,
                    (parsed["moneda"],),
                )
                if not _cursor_rows(ro_cursor):
                    raise HTTPException(status_code=422, detail="Moneda CFDI no existe en el catálogo canónico activo")
        finally:
            ro_cursor.close()

    # Fase 2: Persistencia en Object Storage canónico fuera de la transacción SQL.
    evidence = _save_cfdi_evidence(
        supplier_id,
        parsed["uuid"],
        xml_bytes,
        pdf_bytes,
        getattr(xml_file, "filename", "documento.xml"),
        getattr(pdf_file, "filename", None) if pdf_file else None,
    )

    # Fase 3: Transacción única SERIALIZABLE sobre el perfil writer canónico (sin BEGIN TRANSACTION anidado).
    estatus_doc_id = 3 if evidence["RutaPDF"] else 2
    with sql_connection("writer") as conn:
        cursor = conn.cursor()
        try:
            cursor.execute("SET XACT_ABORT ON")
            cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")

            cursor.execute(
                """
                SELECT DocumentoFiscalID, ProveedorID, CompraID, RecepcionCompraID,
                       HashXML, HashPDF, RutaXML, RutaPDF, Activo
                FROM dbo.Compras_DocumentosFiscales WITH (UPDLOCK, HOLDLOCK)
                WHERE UPPER(UUID) = %s
                """,
                (parsed["uuid"],),
            )
            existing_rows = _cursor_rows(cursor)
            identity = resolve_cfdi_identity(
                cursor,
                parsed["rfc_receptor"],
                normalized_recepcion_id,
                supplier_id,
                sucursal_fiscal_id,
                orden_compra_id=normalized_orden_id,
                lock_rows=True,
            )
            if existing_rows:
                existing = existing_rows[0]
                _validate_existing_cfdi_conflict(
                    existing,
                    supplier_id=supplier_id,
                    xml_hash=xml_hash,
                    pdf_hash=pdf_hash,
                    recepcion_compra_id=normalized_recepcion_id,
                )
                cursor.execute(
                    """
                    UPDATE dbo.Compras_DocumentosFiscales
                    SET CompraID = COALESCE(CompraID, %s),
                        RecepcionCompraID = COALESCE(RecepcionCompraID, %s),
                        RutaXML = COALESCE(NULLIF(RutaXML, ''), %s),
                        RutaPDF = COALESCE(NULLIF(RutaPDF, ''), %s),
                        NombreArchivoXML = COALESCE(NULLIF(NombreArchivoXML, ''), %s),
                        NombreArchivoPDF = COALESCE(NULLIF(NombreArchivoPDF, ''), %s),
                        HashPDF = COALESCE(NULLIF(HashPDF, ''), %s),
                        EstatusDocumentoFiscalID = CASE
                            WHEN COALESCE(NULLIF(RutaPDF, ''), %s) IS NOT NULL THEN 3
                            ELSE EstatusDocumentoFiscalID
                        END,
                        ModifiedAt = SYSDATETIME()
                    WHERE DocumentoFiscalID = %s
                      AND ProveedorID = %s
                      AND ISNULL(Activo, 1) = 1
                      AND (%s IS NULL OR RecepcionCompraID IS NULL OR RecepcionCompraID = %s)
                    """,
                    (
                        identity.get("CompraID"),
                        normalized_recepcion_id,
                        evidence["RutaXML"],
                        evidence["RutaPDF"],
                        evidence["NombreArchivoXML"],
                        evidence["NombreArchivoPDF"],
                        evidence["HashPDF"],
                        evidence["RutaPDF"],
                        existing["DocumentoFiscalID"],
                        supplier_id,
                        normalized_recepcion_id,
                        normalized_recepcion_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("CFDI_EXISTING_LINK_ROWCOUNT_INVALID")
                cursor.execute(
                    """
                    SELECT DocumentoFiscalRelacionID
                    FROM dbo.Compras_DocumentosFiscalesRelaciones WITH (UPDLOCK, HOLDLOCK)
                    WHERE DocumentoFiscalID = %s
                      AND TipoContexto = %s
                      AND EntidadID = %s
                      AND Activo = 1
                    """,
                    (existing["DocumentoFiscalID"], context_type, context_entity_id),
                )
                if not _cursor_rows(cursor):
                    cursor.execute(
                        """
                        INSERT INTO dbo.Compras_DocumentosFiscalesRelaciones (
                            DocumentoFiscalID, TipoContexto, EntidadID, UnidadNegocioID,
                            ProveedorID, OrigenCarga, CreatedBy
                        ) VALUES (%s, %s, %s, %s, %s, N'PORTAL_PROVEEDOR', %s)
                        """,
                        (
                            existing["DocumentoFiscalID"],
                            context_type,
                            context_entity_id,
                            identity["UnidadNegocioID"],
                            supplier_id,
                            f"PORTAL_PROVEEDOR:{supplier_id}",
                        ),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError("CFDI_EXISTING_RELATION_ROWCOUNT_INVALID")
                conn.commit()
                return {
                    "message": "CFDI existente vinculado al contexto autorizado sin duplicar la obligación.",
                    "invoice": {**parsed, "documento_fiscal_id": existing["DocumentoFiscalID"]},
                    "linked_existing": True,
                    "financial_obligation_created": False,
                }

            cursor.execute(
                """
                SELECT TOP 1 MonedaID
                FROM dbo.Proveedor_Monedas WITH (HOLDLOCK)
                WHERE UPPER(LTRIM(RTRIM(ClaveMoneda))) = %s
                  AND ISNULL(Activo, 1) = 1
                """,
                (parsed["moneda"],),
            )
            currency_row = _cursor_rows(cursor)
            if not currency_row:
                raise HTTPException(status_code=422, detail="Moneda CFDI no existe en el catálogo canónico activo")

            columns = [
                "SucursalFiscalID", "SucursalID", "ProveedorID",
                "CompraID", "RecepcionCompraID", "EstatusDocumentoFiscalID",
                "UUID", "TipoComprobante", "Serie", "Folio",
                "FechaEmision", "RFCEmisor", "NombreEmisor", "RFCReceptor", "NombreReceptor",
                "Moneda", "TipoCambio", "Subtotal", "Descuento", "ImpuestoTrasladado",
                "ImpuestoRetenido", "Total", "MetodoPago", "FormaPago", "UsoCFDI", "VersionCFDI",
                "RutaXML", "RutaPDF", "NombreArchivoXML", "NombreArchivoPDF", "HashXML", "HashPDF",
                "OrigenDocumento",
            ]
            values = (
                identity["SucursalFiscalID"], identity["SucursalID"], supplier_id,
                identity.get("CompraID"), normalized_recepcion_id, estatus_doc_id,
                parsed["uuid"], parsed["tipo_comprobante"],
                parsed["serie"], parsed["folio"], parsed["fecha_emision"], parsed["rfc_emisor"],
                parsed["nombre_emisor"], parsed["rfc_receptor"], parsed["nombre_receptor"], parsed["moneda"],
                parsed["tipo_cambio"], parsed["subtotal"], parsed["descuento"], parsed["impuesto_trasladado"],
                parsed["impuesto_retenido"], parsed["total"], parsed["metodo_pago"], parsed["forma_pago"],
                parsed["uso_cfdi"], parsed["version_cfdi"], evidence["RutaXML"], evidence["RutaPDF"],
                evidence["NombreArchivoXML"], evidence["NombreArchivoPDF"], xml_hash, pdf_hash, "PORTAL",
            )
            placeholders = ",".join("%s" for _ in values)
            cursor.execute(
                f"INSERT INTO dbo.Compras_DocumentosFiscales ({','.join(columns)}) OUTPUT INSERTED.DocumentoFiscalID VALUES ({placeholders})",
                values,
            )
            inserted_rows = _cursor_rows(cursor)
            if len(inserted_rows) != 1 or not inserted_rows[0].get("DocumentoFiscalID"):
                raise RuntimeError("CFDI_DOCUMENT_INSERT_IDENTITY_INVALID")
            documento_id = int(inserted_rows[0]["DocumentoFiscalID"])

            cursor.execute(
                """
                INSERT INTO dbo.Compras_DocumentosFiscalesRelaciones (
                    DocumentoFiscalID, TipoContexto, EntidadID, UnidadNegocioID,
                    ProveedorID, OrigenCarga, CreatedBy
                ) VALUES (%s, %s, %s, %s, %s, N'PORTAL_PROVEEDOR', %s)
                """,
                (
                    documento_id,
                    context_type,
                    context_entity_id,
                    identity["UnidadNegocioID"],
                    supplier_id,
                    f"PORTAL_PROVEEDOR:{supplier_id}",
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("CFDI_RELATION_INSERT_ROWCOUNT_INVALID")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cursor.close()

    return {
        "message": "CFDI recibido y vinculado al contexto autorizado; no se creó una obligación CxP.",
        "invoice": {**parsed, "documento_fiscal_id": documento_id},
        "linked_existing": False,
        "financial_obligation_created": False,
    }


async def get_supplier_balances(
    supplier_id: str,
    supplier_rfc: Optional[str] = None,
    limit: int = 500,
) -> Dict[str, Any]:
    """
    Saldos CxP SQL-only del proveedor.
    Fuente canónica: dbo.Finanzas_CxP_Sync + dbo.Unidades_Negocio.
    No consulta Mongo ni servidores LIVE.
    """
    supplier_filters = ["CAST(c.ProveedorID AS VARCHAR(50)) = %s"]
    params = [str(supplier_id)]

    normalized_rfc = str(supplier_rfc or "").strip().upper()
    if normalized_rfc:
        supplier_filters.append("UPPER(LTRIM(RTRIM(c.ProveedorRFC))) = %s")
        params.append(normalized_rfc)

    sql = f"""
        SELECT TOP {int(limit)}
            c.CxpSyncID,
            c.HashOrigen,
            c.ProveedorID,
            c.ProveedorNombre,
            c.ProveedorRFC,
            c.UnidadNegocio,
            c.UnidadNegocioNombre,
            c.FolioEntrada,
            c.FolioFactura,
            c.FechaEntrada,
            c.FechaVencimiento,
            c.Referencia,
            c.MontoOriginal,
            c.Saldo,
            c.TipoProveedor,
            c.TipoProveedorNombre,
            c.Fuente,
            c.DiasVencido,
            CONVERT(varchar(36), u.id) AS UnidadNegocioIDCanonica,
            u.codigo AS UnidadNegocioCodigoCanonico,
            u.nombre AS UnidadNegocioNombreCanonico
        FROM dbo.Finanzas_CxP_Sync c
        INNER JOIN dbo.Unidades_Negocio u
            ON UPPER(LTRIM(RTRIM(c.UnidadNegocio))) = UPPER(LTRIM(RTRIM(u.codigo)))
           AND ISNULL(u.activo, 1) = 1
        WHERE ({' OR '.join(supplier_filters)})
          AND c.Activo = 1
          AND c.Saldo > 0
          AND ISNULL(c.EsDemo, 0) = 0
        ORDER BY c.FechaVencimiento ASC, c.FechaEntrada ASC
    """
    rows = _fetch_all(sql, tuple(params))

    facturas = []
    sucursales_map: Dict[str, Dict[str, Any]] = {}
    total_importe = 0.0
    total_pagado = 0.0
    total_saldo = 0.0

    for r in rows:
        importe = float(r.get("MontoOriginal") or 0)
        saldo = float(r.get("Saldo") or 0)
        pagado = max(0.0, importe - saldo)
        dias_vencido = int(r.get("DiasVencido") or 0)
        hash_origen = str(r.get("HashOrigen") or "").strip()
        cxp_sync_id = r.get("CxpSyncID")
        unidad_pk = str(
            r.get("UnidadNegocioIDCanonica")
            or r.get("UnidadNegocioCodigoCanonico")
            or r.get("UnidadNegocio")
            or "SIN_UNIDAD"
        )
        unidad_nombre = (
            r.get("UnidadNegocioNombreCanonico")
            or r.get("UnidadNegocioNombre")
            or r.get("UnidadNegocio")
            or "Sin unidad"
        )

        total_importe += importe
        total_pagado += pagado
        total_saldo += saldo

        sucursal = sucursales_map.setdefault(
            unidad_pk,
            {
                "id": unidad_pk,
                "name": unidad_nombre,
                "sistema_id": "EDARSAHUB_SQL",
                "system_type": "EDARSAHUB_SQL",
                "facturas": 0,
                "importe": 0.0,
                "pagado": 0.0,
                "saldo": 0.0,
            },
        )
        sucursal["facturas"] += 1
        sucursal["importe"] += importe
        sucursal["pagado"] += pagado
        sucursal["saldo"] += saldo

        folio = r.get("FolioFactura") or r.get("FolioEntrada") or r.get("Referencia") or ""
        documento = r.get("FolioEntrada") or r.get("Referencia") or str(cxp_sync_id or "")
        facturas.append({
            "cuenta_por_pagar_id": f"CXP_{hash_origen or cxp_sync_id}",
            "factura_sync_id": cxp_sync_id,
            "hash_origen": hash_origen or None,
            "documento_fiscal_id": None,
            "supplier_id": str(r.get("ProveedorID")),
            "supplier_rfc": r.get("ProveedorRFC") or "",
            "sucursal_id": unidad_pk,
            "sucursal": unidad_nombre,
            "unidad_negocio_pk": unidad_pk,
            "unidad_negocio_codigo": r.get("UnidadNegocioCodigoCanonico") or r.get("UnidadNegocio"),
            "folio": folio,
            "documento": documento,
            "referencia": r.get("Referencia") or str(cxp_sync_id or ""),
            "uuid": None,
            "fecha": str(r.get("FechaEntrada") or "")[:10],
            "vencimiento": str(r.get("FechaVencimiento") or "")[:10],
            "dias_vencido": dias_vencido,
            "importe": importe,
            "pagado": pagado,
            "saldo": saldo,
            "estatus_pago_id": None,
            "estatus": "Vencida" if dias_vencido > 0 else "Pendiente",
            "fuente": r.get("Fuente"),
        })

    sucursales = sorted(
        sucursales_map.values(),
        key=lambda item: item.get("saldo", 0),
        reverse=True,
    )

    return {
        "sistemas": [{
            "id": "EDARSAHUB_SQL",
            "name": "EDARSAHUB SQL",
            "system_type": "EDARSAHUB_SQL",
            "facturas": len(facturas),
            "importe": total_importe,
            "pagado": total_pagado,
            "saldo": total_saldo,
            "status": "connected"
        }],
        "sucursales": sucursales,
        "facturas_pendientes": [f for f in facturas if f.get("saldo", 0) > 0],
        "totales": {
            "importe": total_importe,
            "pagado": total_pagado,
            "saldo": total_saldo,
            "facturas": len(facturas)
        },
        "source_type": "EDARSAHUB_SQL_CANONICO"
    }
