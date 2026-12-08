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
import json
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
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
            if not pre_existing_rows:
                _assert_supplier_not_blocked_by_overdue_ppd(ro_cursor, supplier_id)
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


# ============================================================================
# COMPLEMENTOS DE PAGO CFDI PPD (PAGOS 2.0 / 1.0) + REGLA DE BLOQUEO
# ============================================================================

_PPD_PAGOS_NS = {
    "http://www.sat.gob.mx/Pagos20": "2.0",
    "http://www.sat.gob.mx/Pagos": "1.0",
}
_PPD_EXCEPTION_ENTITY_NAME = "PORTAL_PROVEEDOR_EXCEPCION_PPD"


def _ppd_deadline_day_of_next_month() -> int:
    raw = str(os.environ.get("EDARSAHUB_PPD_DEADLINE_DAY_OF_NEXT_MONTH", "5")).strip()
    try:
        day = int(raw)
    except ValueError:
        day = 5
    return max(1, min(28, day))


def _ppd_exception_ttl_days() -> int:
    raw = str(os.environ.get("EDARSAHUB_PPD_EXCEPTION_TTL_DAYS", "30")).strip()
    try:
        days = int(raw)
    except ValueError:
        days = 30
    return max(1, min(365, days))


def _coerce_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            return None


def _ppd_deadline_for_payment_date(fecha_pago: date, deadline_day: Optional[int] = None) -> date:
    """SAT RMF Regla 2.7.1.32: día límite configurable del mes inmediato siguiente al pago."""
    day = _ppd_deadline_day_of_next_month() if deadline_day is None else max(1, min(28, int(deadline_day)))
    if fecha_pago.month == 12:
        return date(fecha_pago.year + 1, 1, day)
    return date(fecha_pago.year, fecha_pago.month + 1, day)


def _parse_ppd_entidad_clave(clave: Optional[str]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for token in str(clave or "").split("|"):
        if ":" not in token:
            continue
        k, v = token.split(":", 1)
        result[k.strip().upper()] = v.strip()
    return result


def parse_cfdi_ppd_complement_xml(xml_bytes: bytes) -> Dict[str, Any]:
    """
    Parser estricto SAT CFDI 4.0 Pagos 2.0 (y 3.3 Pagos 1.0) para Complementos de Pago PPD.
    La presencia de TimbreFiscalDigital valida estructura XML, NO autenticidad ni vigencia SAT.
    """
    if not isinstance(xml_bytes, bytes) or not xml_bytes:
        raise HTTPException(status_code=400, detail="XML de complemento PPD vacío")
    if len(xml_bytes) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="XML excede el límite permitido")

    xml_payload = xml_bytes[3:] if xml_bytes.startswith(b"\xef\xbb\xbf") else xml_bytes
    parser = ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, recover=False, huge_tree=False)
    try:
        root = ET.fromstring(xml_payload, parser=parser)
    except (ET.XMLSyntaxError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="XML de complemento PPD inválido") from exc

    if root.getroottree().docinfo.doctype:
        raise HTTPException(status_code=422, detail="Complemento PPD no permite declaraciones DTD")

    namespace = str(ET.QName(root).namespace or "")
    if namespace not in {"http://www.sat.gob.mx/cfd/3", "http://www.sat.gob.mx/cfd/4"}:
        raise HTTPException(status_code=422, detail="Versión o namespace CFDI no soportado para complemento PPD")
    expected_version = "3.3" if namespace.endswith("/cfd/3") else "4.0"
    if str(root.get("Version") or "").strip() != expected_version:
        raise HTTPException(status_code=422, detail="Versión CFDI no coincide con su namespace")

    comprobante_type = str(root.get("TipoDeComprobante") or "").strip().upper()
    if comprobante_type != "P":
        raise HTTPException(
            status_code=422,
            detail="El XML debe ser un Complemento de Recepción de Pagos (TipoDeComprobante='P').",
        )

    moneda_root = str(root.get("Moneda") or "").strip().upper()
    if moneda_root != "XXX":
        raise HTTPException(status_code=422, detail="En CFDI de Pagos el atributo Moneda raíz debe ser 'XXX'.")

    subtotal = _xml_decimal(root.get("SubTotal") or "0", "SubTotal")
    total = _xml_decimal(root.get("Total") or "0", "Total")
    if subtotal != Decimal("0") or total != Decimal("0"):
        raise HTTPException(status_code=422, detail="En CFDI de Pagos SubTotal y Total raíz deben ser 0.")

    if str(root.get("MetodoPago") or "").strip() or str(root.get("FormaPago") or "").strip():
        raise HTTPException(status_code=422, detail="En CFDI de Pagos no deben existir MetodoPago ni FormaPago en el comprobante raíz.")

    uuid_values = root.xpath("./*[local-name()='Complemento']//*[local-name()='TimbreFiscalDigital']/@UUID")
    if len(uuid_values) != 1:
        raise HTTPException(status_code=422, detail="Complemento PPD requiere exactamente un TimbreFiscalDigital con UUID válido")
    uuid_value = str(uuid_values[0] or "").strip().upper()
    try:
        UUID(uuid_value)
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=422, detail="UUID del complemento PPD inválido") from exc

    raw_fecha = str(root.get("Fecha") or "").strip()
    if not raw_fecha:
        raise HTTPException(status_code=422, detail="Complemento PPD requiere fecha de emisión")
    try:
        datetime.fromisoformat(raw_fecha.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Fecha de emisión del complemento PPD inválida") from exc

    issuer = root.xpath("./*[local-name()='Emisor']")
    receiver = root.xpath("./*[local-name()='Receptor']")
    if not issuer or not receiver:
        raise HTTPException(status_code=422, detail="Complemento PPD sin emisor o receptor")
    rfc_emisor = str(issuer[0].get("Rfc") or issuer[0].get("RFC") or "").strip().upper()
    rfc_receptor = str(receiver[0].get("Rfc") or receiver[0].get("RFC") or "").strip().upper()
    rfc_pattern = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")
    if not rfc_pattern.fullmatch(rfc_emisor) or not rfc_pattern.fullmatch(rfc_receptor):
        raise HTTPException(status_code=422, detail="RFC emisor o receptor inválido en complemento PPD")

    # Relaciones de sustitución/cancelación (ej. TipoRelacion="04")
    cfdi_relacionados: List[Dict[str, str]] = []
    for rel_group in root.xpath("./*[local-name()='CfdiRelacionados']"):
        tipo_rel = str(rel_group.get("TipoRelacion") or "").strip()
        for rel_node in rel_group.xpath("./*[local-name()='CfdiRelacionado']"):
            rel_uuid = str(rel_node.get("UUID") or "").strip().upper()
            if rel_uuid:
                try:
                    UUID(rel_uuid)
                except (ValueError, AttributeError) as exc:
                    raise HTTPException(status_code=422, detail="UUID en CfdiRelacionados inválido") from exc
                cfdi_relacionados.append({"tipo_relacion": tipo_rel, "uuid": rel_uuid})

    pagos_nodes = root.xpath("./*[local-name()='Complemento']/*[local-name()='Pagos']")
    if len(pagos_nodes) != 1:
        raise HTTPException(status_code=422, detail="El CFDI tipo P debe contener exactamente un nodo Pagos (Pagos 2.0 o 1.0).")

    pagos_node = pagos_nodes[0]
    pagos_ns = str(ET.QName(pagos_node).namespace or "")
    expected_pagos_ver = _PPD_PAGOS_NS.get(pagos_ns)
    pagos_version = str(pagos_node.get("Version") or "").strip()
    if not expected_pagos_ver or pagos_version != expected_pagos_ver:
        raise HTTPException(status_code=422, detail="Namespace o versión de nodo Pagos no soportado (requiere Pagos 2.0 o 1.0).")

    totales_nodes = pagos_node.xpath("./*[local-name()='Totales']")
    declared_monto_total_pagos: Optional[Decimal] = None
    if totales_nodes:
        raw_mtp = totales_nodes[0].get("MontoTotalPagos")
        if raw_mtp is not None:
            declared_monto_total_pagos = _xml_decimal(raw_mtp, "MontoTotalPagos")
            if declared_monto_total_pagos <= 0:
                raise HTTPException(status_code=422, detail="MontoTotalPagos debe ser mayor a cero.")

    pago_elements = pagos_node.xpath("./*[local-name()='Pago']")
    if not pago_elements:
        raise HTTPException(status_code=422, detail="El complemento PPD debe contener al menos un nodo Pago.")

    pagos: List[Dict[str, Any]] = []
    all_doctos: List[Dict[str, Any]] = []
    computed_total_pagos_mxn = Decimal("0.00")
    seen_doc_parcialidades: set = set()

    for idx_pago, p_node in enumerate(pago_elements, start=1):
        raw_fecha_pago = str(p_node.get("FechaPago") or "").strip()
        if not raw_fecha_pago:
            raise HTTPException(status_code=422, detail=f"Pago #{idx_pago} requiere FechaPago.")
        try:
            datetime.fromisoformat(raw_fecha_pago.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Pago #{idx_pago} tiene FechaPago inválida.") from exc

        forma_pago_p = str(p_node.get("FormaDePagoP") or "").strip()
        if not forma_pago_p:
            raise HTTPException(status_code=422, detail=f"Pago #{idx_pago} requiere FormaDePagoP.")

        moneda_p = str(p_node.get("MonedaP") or "").strip().upper()
        if not moneda_p or moneda_p == "XXX":
            raise HTTPException(status_code=422, detail=f"Pago #{idx_pago} requiere MonedaP válida (distinta de XXX).")

        raw_tc_p = p_node.get("TipoCambioP")
        if moneda_p == "MXN":
            tipo_cambio_p = _xml_decimal(raw_tc_p if raw_tc_p is not None else "1", "TipoCambioP")
            if tipo_cambio_p != Decimal("1"):
                raise HTTPException(status_code=422, detail=f"Pago #{idx_pago}: TipoCambioP para MXN debe ser 1.")
        else:
            if raw_tc_p is None or not str(raw_tc_p).strip():
                raise HTTPException(status_code=422, detail=f"Pago #{idx_pago}: TipoCambioP es obligatorio para moneda {moneda_p}.")
            tipo_cambio_p = _xml_decimal(raw_tc_p, "TipoCambioP")
            if tipo_cambio_p <= 0:
                raise HTTPException(status_code=422, detail=f"Pago #{idx_pago}: TipoCambioP debe ser mayor a cero.")

        monto_p = _xml_decimal(p_node.get("Monto"), "Monto")
        if monto_p <= 0:
            raise HTTPException(status_code=422, detail=f"Pago #{idx_pago}: Monto debe ser mayor a cero.")

        computed_total_pagos_mxn += (monto_p * tipo_cambio_p).quantize(Decimal("0.01"))

        impuestos_p_trasladados = Decimal("0.00")
        impuestos_p_retenidos = Decimal("0.00")
        for t_node in p_node.xpath("./*[local-name()='ImpuestosP']/*[local-name()='TrasladosP']/*[local-name()='TrasladoP']"):
            if t_node.get("ImporteP") is not None:
                impuestos_p_trasladados += _xml_decimal(t_node.get("ImporteP"), "ImporteP")
        for r_node in p_node.xpath("./*[local-name()='ImpuestosP']/*[local-name()='RetencionesP']/*[local-name()='RetencionP']"):
            if r_node.get("ImporteP") is not None:
                impuestos_p_retenidos += _xml_decimal(r_node.get("ImporteP"), "ImporteP")

        docto_nodes = p_node.xpath("./*[local-name()='DoctoRelacionado']")
        if not docto_nodes:
            raise HTTPException(status_code=422, detail=f"Pago #{idx_pago} debe relacionar al menos un DoctoRelacionado.")

        doctos_in_pago: List[Dict[str, Any]] = []
        sum_pagado_in_moneda_p = Decimal("0.00")

        for idx_dr, dr in enumerate(docto_nodes, start=1):
            id_doc = str(dr.get("IdDocumento") or "").strip().upper()
            try:
                UUID(id_doc)
            except (ValueError, AttributeError) as exc:
                raise HTTPException(status_code=422, detail=f"Pago #{idx_pago} DoctoRelacionado #{idx_dr}: IdDocumento UUID inválido.") from exc

            moneda_dr = str(dr.get("MonedaDR") or "").strip().upper()
            if not moneda_dr or moneda_dr == "XXX":
                raise HTTPException(status_code=422, detail=f"DoctoRelacionado {id_doc}: MonedaDR inválida.")

            raw_eq = dr.get("EquivalenciaDR") if pagos_version == "2.0" else dr.get("TipoCambioDR")
            if moneda_dr == moneda_p:
                equivalencia_dr = _xml_decimal(raw_eq if raw_eq is not None else "1", "EquivalenciaDR")
                if equivalencia_dr != Decimal("1"):
                    raise HTTPException(
                        status_code=422,
                        detail=f"DoctoRelacionado {id_doc}: EquivalenciaDR debe ser 1 cuando MonedaDR coincide con MonedaP.",
                    )
            else:
                if raw_eq is None or not str(raw_eq).strip():
                    raise HTTPException(
                        status_code=422,
                        detail=f"DoctoRelacionado {id_doc}: EquivalenciaDR es obligatoria cuando MonedaDR ({moneda_dr}) difiere de MonedaP ({moneda_p}).",
                    )
                equivalencia_dr = _xml_decimal(raw_eq, "EquivalenciaDR")
                if equivalencia_dr <= 0:
                    raise HTTPException(status_code=422, detail=f"DoctoRelacionado {id_doc}: EquivalenciaDR debe ser mayor a cero.")

            try:
                num_parcialidad = int(str(dr.get("NumParcialidad") or "").strip())
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"DoctoRelacionado {id_doc}: NumParcialidad debe ser entero positivo.") from exc
            if num_parcialidad < 1:
                raise HTTPException(status_code=422, detail=f"DoctoRelacionado {id_doc}: NumParcialidad debe ser >= 1.")

            if (id_doc, num_parcialidad) in seen_doc_parcialidades:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "PPD_PARCIALIDAD_DUPLICADA_EN_XML",
                        "message": f"Parcialidad {num_parcialidad} duplicada dentro del mismo XML para {id_doc}.",
                    },
                )
            seen_doc_parcialidades.add((id_doc, num_parcialidad))

            imp_saldo_ant = _xml_decimal(dr.get("ImpSaldoAnt"), "ImpSaldoAnt")
            imp_pagado = _xml_decimal(dr.get("ImpPagado"), "ImpPagado")
            imp_saldo_insoluto = _xml_decimal(dr.get("ImpSaldoInsoluto"), "ImpSaldoInsoluto")

            if imp_saldo_ant <= 0 or imp_pagado <= 0 or imp_saldo_insoluto < 0:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "PPD_IMPORTES_INVALIDOS",
                        "message": f"DoctoRelacionado {id_doc}: ImpSaldoAnt e ImpPagado deben ser > 0 e ImpSaldoInsoluto >= 0.",
                    },
                )
            if imp_pagado > imp_saldo_ant:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "PPD_PAGO_EXCEDE_SALDO_ANTERIOR",
                        "message": f"DoctoRelacionado {id_doc}: ImpPagado ({imp_pagado}) excede ImpSaldoAnt ({imp_saldo_ant}).",
                    },
                )

            expected_insoluto = (imp_saldo_ant - imp_pagado).quantize(Decimal("0.01"))
            if abs(expected_insoluto - imp_saldo_insoluto) > Decimal("0.01"):
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "PPD_SALDO_INSOLUTO_INCONSISTENTE",
                        "message": (
                            f"DoctoRelacionado {id_doc}: ImpSaldoInsoluto ({imp_saldo_insoluto}) "
                            f"no coincide con ImpSaldoAnt - ImpPagado ({expected_insoluto})."
                        ),
                    },
                )

            converted_pagado = (imp_pagado / equivalencia_dr).quantize(Decimal("0.01"))
            sum_pagado_in_moneda_p += converted_pagado

            impuestos_dr_tras = Decimal("0.00")
            impuestos_dr_ret = Decimal("0.00")
            for t_dr in dr.xpath("./*[local-name()='ImpuestosDR']/*[local-name()='TrasladosDR']/*[local-name()='TrasladoDR']"):
                if t_dr.get("ImporteDR") is not None:
                    impuestos_dr_tras += _xml_decimal(t_dr.get("ImporteDR"), "ImporteDR")
            for r_dr in dr.xpath("./*[local-name()='ImpuestosDR']/*[local-name()='RetencionesDR']/*[local-name()='RetencionDR']"):
                if r_dr.get("ImporteDR") is not None:
                    impuestos_dr_ret += _xml_decimal(r_dr.get("ImporteDR"), "ImporteDR")

            docto_obj = {
                "id_documento": id_doc,
                "serie": str(dr.get("Serie") or "")[:25],
                "folio": str(dr.get("Folio") or "")[:40],
                "moneda_dr": moneda_dr[:10],
                "equivalencia_dr": str(equivalencia_dr),
                "num_parcialidad": num_parcialidad,
                "imp_saldo_ant": str(imp_saldo_ant.quantize(Decimal("0.01"))),
                "imp_pagado": str(imp_pagado.quantize(Decimal("0.01"))),
                "imp_saldo_insoluto": str(imp_saldo_insoluto.quantize(Decimal("0.01"))),
                "objeto_imp_dr": str(dr.get("ObjetoImpDR") or "")[:10],
                "impuesto_trasladado_dr": str(impuestos_dr_tras.quantize(Decimal("0.01"))),
                "impuesto_retenido_dr": str(impuestos_dr_ret.quantize(Decimal("0.01"))),
                "fecha_pago": raw_fecha_pago[:30],
                "forma_pago_p": forma_pago_p[:10],
                "moneda_p": moneda_p[:10],
                "tipo_cambio_p": str(tipo_cambio_p),
            }
            doctos_in_pago.append(docto_obj)
            all_doctos.append(docto_obj)

        if sum_pagado_in_moneda_p > monto_p + Decimal("0.02"):
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "PPD_MONTO_PAGO_INCONSISTENTE",
                    "message": (
                        f"Pago #{idx_pago}: la suma de DoctoRelacionado ({sum_pagado_in_moneda_p} {moneda_p}) "
                        f"excede el Monto del pago ({monto_p} {moneda_p})."
                    ),
                },
            )

        pagos.append(
            {
                "fecha_pago": raw_fecha_pago[:30],
                "forma_pago_p": forma_pago_p[:10],
                "moneda_p": moneda_p[:10],
                "tipo_cambio_p": str(tipo_cambio_p),
                "monto": str(monto_p.quantize(Decimal("0.01"))),
                "num_operacion": str(p_node.get("NumOperacion") or "")[:100],
                "impuesto_trasladado_p": str(impuestos_p_trasladados.quantize(Decimal("0.01"))),
                "impuesto_retenido_p": str(impuestos_p_retenidos.quantize(Decimal("0.01"))),
                "doctos_relacionados": doctos_in_pago,
            }
        )

    if declared_monto_total_pagos is not None and abs(declared_monto_total_pagos - computed_total_pagos_mxn) > Decimal("0.05"):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PPD_MONTO_TOTAL_PAGOS_INCONSISTENTE",
                "message": (
                    f"MontoTotalPagos ({declared_monto_total_pagos}) no concilia con la suma de pagos "
                    f"en moneda nacional ({computed_total_pagos_mxn})."
                ),
            },
        )

    return {
        "uuid": uuid_value,
        "tipo_comprobante": "P",
        "version_cfdi": expected_version,
        "version_pagos": pagos_version,
        "serie": str(root.get("Serie") or "")[:25],
        "folio": str(root.get("Folio") or "")[:40],
        "fecha_emision": raw_fecha[:30],
        "rfc_emisor": rfc_emisor,
        "nombre_emisor": str(issuer[0].get("Nombre") or "")[:200],
        "rfc_receptor": rfc_receptor,
        "nombre_receptor": str(receiver[0].get("Nombre") or "")[:200],
        "moneda": "XXX",
        "tipo_cambio": "1",
        "subtotal": "0.00",
        "descuento": "0.00",
        "impuesto_trasladado": "0.00",
        "impuesto_retenido": "0.00",
        "total": "0.00",
        "uso_cfdi": str(receiver[0].get("UsoCFDI") or "CP01")[:10],
        "estatus_sat": "NO_VERIFICADO_SAT",
        "sat_vigencia_verificada": False,
        "monto_total_pagos_mxn": str(computed_total_pagos_mxn.quantize(Decimal("0.01"))),
        "cfdi_relacionados": cfdi_relacionados,
        "pagos": pagos,
        "doctos_relacionados": all_doctos,
    }


def _evaluate_supplier_ppd_compliance_with_cursor(
    cursor: Any,
    supplier_id: int,
    *,
    as_of: Optional[date] = None,
) -> Dict[str, Any]:
    today = as_of or datetime.now(timezone.utc).date()
    deadline_day = _ppd_deadline_day_of_next_month()
    ttl_days = _ppd_exception_ttl_days()

    cursor.execute(
        """
        SELECT
            df.DocumentoFiscalID,
            UPPER(df.UUID) AS UUID,
            df.Serie,
            df.Folio,
            df.FechaEmision,
            df.Total,
            df.Moneda,
            COALESCE(p_agg.TotalPagadoReal, cxp.MontoPagado, 0) AS MontoPagado,
            COALESCE(p_agg.UltimaFechaPago, cxp.FechaVencimiento, CAST(df.FechaEmision AS DATE)) AS FechaReferenciaPago,
            COALESCE(rep_agg.TotalComplementado, 0) AS TotalComplementado,
            COALESCE(rep_agg.CantidadComplementos, 0) AS CantidadComplementos
        FROM dbo.Compras_DocumentosFiscales df
        LEFT JOIN dbo.Finanzas_CuentasPorPagar cxp
            ON cxp.DocumentoFiscalID = df.DocumentoFiscalID
           AND ISNULL(cxp.Activo, 1) = 1
        OUTER APPLY (
            SELECT
                SUM(fp.MontoPagado) AS TotalPagadoReal,
                MAX(fp.FechaPago) AS UltimaFechaPago
            FROM dbo.Finanzas_Pagos fp
            WHERE fp.CuentaPorPagarID = cxp.CuentaPorPagarID
              AND ISNULL(fp.Activo, 1) = 1
        ) p_agg
        OUTER APPLY (
            SELECT
                SUM(rel.MontoAplicado) AS TotalComplementado,
                COUNT(1) AS CantidadComplementos
            FROM dbo.Compras_DocumentosFiscalesRelaciones rel
            INNER JOIN dbo.Compras_DocumentosFiscales rep_df
                ON rep_df.DocumentoFiscalID = rel.DocumentoFiscalID
               AND ISNULL(rep_df.Activo, 1) = 1
               AND UPPER(ISNULL(rep_df.TipoComprobante, '')) = 'P'
               AND ISNULL(rep_df.EstatusDocumentoFiscalID, 0) <> 5
            WHERE rel.TipoContexto = N'CXP'
              AND rel.EntidadID LIKE 'PPD:' + UPPER(df.UUID) + ':%'
              AND ISNULL(rel.Activo, 1) = 1
        ) rep_agg
        WHERE df.ProveedorID = %s
          AND ISNULL(df.Activo, 1) = 1
          AND UPPER(ISNULL(df.TipoComprobante, '')) = 'I'
          AND UPPER(ISNULL(df.MetodoPago, '')) = 'PPD'
          AND ISNULL(df.EstatusDocumentoFiscalID, 0) <> 5
          AND COALESCE(p_agg.TotalPagadoReal, cxp.MontoPagado, 0) > 0
        ORDER BY df.FechaEmision ASC, df.DocumentoFiscalID ASC
        """,
        (int(supplier_id),),
    )
    paid_ppd_rows = _cursor_rows(cursor)

    pending_documents: List[Dict[str, Any]] = []
    overdue_documents: List[Dict[str, Any]] = []

    for row in paid_ppd_rows:
        monto_pagado = Decimal(str(row.get("MontoPagado") or "0")).quantize(Decimal("0.01"))
        total_comp = Decimal(str(row.get("TotalComplementado") or "0")).quantize(Decimal("0.01"))
        faltante = (monto_pagado - total_comp).quantize(Decimal("0.01"))
        if faltante <= Decimal("0.01"):
            continue
        fecha_pago = _coerce_date(row.get("FechaReferenciaPago")) or _coerce_date(row.get("FechaEmision")) or today
        fecha_limite = _ppd_deadline_for_payment_date(fecha_pago, deadline_day=deadline_day)
        is_overdue = today > fecha_limite
        item = {
            "documento_fiscal_id": row.get("DocumentoFiscalID"),
            "uuid": str(row.get("UUID") or "").upper(),
            "serie": row.get("Serie") or "",
            "folio": row.get("Folio") or "",
            "moneda": row.get("Moneda") or "MXN",
            "total_factura": float(row.get("Total") or 0),
            "monto_pagado": float(monto_pagado),
            "monto_complementado": float(total_comp),
            "monto_pendiente_complemento": float(faltante),
            "fecha_pago": fecha_pago.isoformat(),
            "fecha_limite_complemento": fecha_limite.isoformat(),
            "vencido": is_overdue,
            "dias_atraso": max(0, (today - fecha_limite).days) if is_overdue else 0,
        }
        pending_documents.append(item)
        if is_overdue:
            overdue_documents.append(item)

    exception_auth_id = None
    has_active_exception = False
    if overdue_documents:
        cursor.execute(
            """
            SELECT TOP 1
                AutorizacionID,
                FolioAutorizacion,
                EstatusAutorizacion,
                FechaResolucionFinal,
                FechaSolicitud
            FROM dbo.Usuario_Autorizaciones
            WHERE EntidadNombre = %s
              AND EntidadID = %s
              AND UPPER(EstatusAutorizacion) = 'AUTORIZADA'
              AND ISNULL(Activo, 1) = 1
            ORDER BY AutorizacionID DESC
            """,
            (_PPD_EXCEPTION_ENTITY_NAME, str(int(supplier_id))),
        )
        exc_rows = _cursor_rows(cursor)
        if exc_rows:
            exc_row = exc_rows[0]
            ref_date = _coerce_date(exc_row.get("FechaResolucionFinal")) or _coerce_date(exc_row.get("FechaSolicitud"))
            if ref_date is not None and (today - ref_date) <= timedelta(days=ttl_days):
                has_active_exception = True
                exception_auth_id = exc_row.get("AutorizacionID")

    return {
        "blocked_for_new_invoices": bool(overdue_documents and not has_active_exception),
        "can_upload_ppd_complement": True,
        "has_active_exception": has_active_exception,
        "exception_authorization_id": exception_auth_id,
        "deadline_day_of_next_month": deadline_day,
        "overdue_count": len(overdue_documents),
        "pending_count": len(pending_documents),
        "overdue_documents": overdue_documents,
        "pending_documents": pending_documents,
        "fecha_evaluacion": today.isoformat(),
    }


def _assert_supplier_not_blocked_by_overdue_ppd(
    cursor: Any,
    supplier_id: int,
    *,
    as_of: Optional[date] = None,
) -> None:
    compliance = _evaluate_supplier_ppd_compliance_with_cursor(cursor, supplier_id, as_of=as_of)
    if compliance["blocked_for_new_invoices"]:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "PPD_COMPLEMENTS_OVERDUE_BLOCKED",
                "message": (
                    f"Carga de nuevas facturas bloqueada: existen {compliance['overdue_count']} "
                    "complemento(s) de pago CFDI PPD pendiente(s) y vencido(s). "
                    "Cargue el complemento PPD faltante en 'Mis Pagos / Complementos PPD' para regularizar "
                    "o solicite una excepción autorizada."
                ),
                "overdue_count": compliance["overdue_count"],
                "overdue_documents": compliance["overdue_documents"],
                "can_upload_ppd_complement": True,
            },
        )


async def get_supplier_ppd_compliance_status(
    supplier_id: str,
    *,
    as_of: Optional[date] = None,
) -> Dict[str, Any]:
    from core.sql_first.db import sql_connection

    sid = int(supplier_id)
    with sql_connection("default") as conn:
        cursor = conn.cursor()
        try:
            compliance = _evaluate_supplier_ppd_compliance_with_cursor(cursor, sid, as_of=as_of)
            cursor.execute(
                """
                SELECT TOP 200
                    df.DocumentoFiscalID,
                    UPPER(df.UUID) AS UUID,
                    df.Serie,
                    df.Folio,
                    df.FechaEmision,
                    df.EstatusSAT,
                    df.Observaciones,
                    e.Descripcion AS EstatusDocumento
                FROM dbo.Compras_DocumentosFiscales df
                LEFT JOIN dbo.Compras_DocumentosFiscalesEstatus e
                    ON e.EstatusDocumentoFiscalID = df.EstatusDocumentoFiscalID
                WHERE df.ProveedorID = %s
                  AND ISNULL(df.Activo, 1) = 1
                  AND UPPER(ISNULL(df.TipoComprobante, '')) = 'P'
                ORDER BY df.CreatedAt DESC
                """,
                (sid,),
            )
            uploaded_rows = _cursor_rows(cursor)
        finally:
            cursor.close()

    uploaded = []
    for r in uploaded_rows:
        meta = {}
        try:
            if r.get("Observaciones"):
                meta = json.loads(str(r.get("Observaciones")))
        except (ValueError, TypeError):
            meta = {}
        uploaded.append(
            {
                "documento_fiscal_id": r.get("DocumentoFiscalID"),
                "uuid": r.get("UUID"),
                "serie": r.get("Serie") or "",
                "folio": r.get("Folio") or "",
                "fecha_emision": str(r.get("FechaEmision") or "")[:19],
                "estatus_documento": r.get("EstatusDocumento") or "",
                "estatus_sat": r.get("EstatusSAT") or "NO_VERIFICADO_SAT",
                "monto_total_pagos_mxn": meta.get("monto_total_pagos_mxn"),
                "cantidad_doctos": meta.get("cantidad_doctos"),
            }
        )

    return {
        **compliance,
        "uploaded_complements": uploaded,
        "source_type": "EDARSAHUB_SQL_CANONICO",
    }


def _validate_ppd_doctos_against_sql(
    cursor: Any,
    parsed: Dict[str, Any],
    supplier_id: int,
    *,
    lock_rows: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """
    Valida contra SQL canónico que:
    1) todas las monedas MonedaP y MonedaDR existan activas en Proveedor_Monedas;
    2) cada IdDocumento exista como CFDI original activo Tipo='I', MetodoPago='PPD' del proveedor;
    3) no existan parcialidades duplicadas, saltos inconsistentes de ImpSaldoAnt ni sobrepagos.
    """
    lock = " WITH (UPDLOCK, HOLDLOCK)" if lock_rows else ""
    ref_lock = " WITH (HOLDLOCK)" if lock_rows else ""

    currencies = sorted(
        {p["moneda_p"] for p in parsed["pagos"]}
        | {d["moneda_dr"] for d in parsed["doctos_relacionados"]}
    )
    for cur_code in currencies:
        cursor.execute(
            f"""
            SELECT TOP 1 MonedaID
            FROM dbo.Proveedor_Monedas{ref_lock}
            WHERE UPPER(LTRIM(RTRIM(ClaveMoneda))) = %s
              AND ISNULL(Activo, 1) = 1
            """,
            (cur_code,),
        )
        if not _cursor_rows(cursor):
            raise HTTPException(
                status_code=422,
                detail=f"Moneda '{cur_code}' del complemento PPD no existe activa en el catálogo canónico.",
            )

    resolved_originals: Dict[str, Dict[str, Any]] = {}
    doctos_by_uuid: Dict[str, List[Dict[str, Any]]] = {}
    for d in parsed["doctos_relacionados"]:
        doctos_by_uuid.setdefault(d["id_documento"], []).append(d)

    for id_doc, doc_entries in doctos_by_uuid.items():
        cursor.execute(
            f"""
            SELECT TOP 1
                df.DocumentoFiscalID,
                df.SucursalFiscalID,
                df.SucursalID,
                df.ProveedorID,
                UPPER(df.UUID) AS UUID,
                df.TipoComprobante,
                df.MetodoPago,
                df.RFCReceptor,
                df.Total,
                df.Moneda,
                df.EstatusDocumentoFiscalID,
                df.Activo,
                (
                    SELECT TOP 1 CONVERT(VARCHAR(36), rel.UnidadNegocioID)
                    FROM dbo.Compras_DocumentosFiscalesRelaciones rel
                    WHERE rel.DocumentoFiscalID = df.DocumentoFiscalID
                      AND ISNULL(rel.Activo, 1) = 1
                    ORDER BY rel.DocumentoFiscalRelacionID DESC
                ) AS UnidadNegocioID
            FROM dbo.Compras_DocumentosFiscales df{lock}
            WHERE UPPER(df.UUID) = %s
            """,
            (id_doc,),
        )
        orig_rows = _cursor_rows(cursor)
        if not orig_rows:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "PPD_CFDI_ORIGINAL_NO_ENCONTRADO",
                    "message": f"El CFDI original {id_doc} no está registrado en EDARSAHUB.",
                },
            )
        orig = orig_rows[0]
        if not bool(orig.get("Activo", 1)) or int(orig.get("EstatusDocumentoFiscalID") or 0) == 5:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "PPD_CFDI_ORIGINAL_CANCELADO_O_INACTIVO",
                    "message": f"El CFDI original {id_doc} está cancelado o inactivo.",
                },
            )
        if int(orig.get("ProveedorID") or 0) != int(supplier_id):
            raise HTTPException(status_code=403, detail=f"El CFDI original {id_doc} no pertenece al proveedor autenticado.")
        if str(orig.get("TipoComprobante") or "").strip().upper() != "I":
            raise HTTPException(status_code=422, detail=f"El CFDI relacionado {id_doc} debe ser de tipo Ingreso ('I').")
        if str(orig.get("MetodoPago") or "").strip().upper() != "PPD":
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "PPD_CFDI_ORIGINAL_NO_ES_PPD",
                    "message": f"El CFDI original {id_doc} no tiene MetodoPago='PPD'.",
                },
            )
        orig_rfc_receptor = str(orig.get("RFCReceptor") or "").strip().upper()
        if orig_rfc_receptor and orig_rfc_receptor != parsed["rfc_receptor"]:
            raise HTTPException(
                status_code=422,
                detail=f"El RFC receptor del complemento no coincide con el CFDI original {id_doc}.",
            )
        if not orig.get("UnidadNegocioID"):
            raise HTTPException(
                status_code=409,
                detail=f"El CFDI original {id_doc} no tiene UnidadNegocioID canónica vinculada.",
            )

        # Validar historial previo de parcialidades activas para este IdDocumento
        cursor.execute(
            f"""
            SELECT
                rel.DocumentoFiscalRelacionID,
                rel.DocumentoFiscalID AS ComplementoDocID,
                rel.EntidadID,
                rel.EntidadClave,
                rel.MontoAplicado,
                UPPER(rep_df.UUID) AS ComplementoUUID
            FROM dbo.Compras_DocumentosFiscalesRelaciones rel{lock}
            INNER JOIN dbo.Compras_DocumentosFiscales rep_df
                ON rep_df.DocumentoFiscalID = rel.DocumentoFiscalID
               AND ISNULL(rep_df.Activo, 1) = 1
               AND UPPER(ISNULL(rep_df.TipoComprobante, '')) = 'P'
               AND ISNULL(rep_df.EstatusDocumentoFiscalID, 0) <> 5
            WHERE rel.TipoContexto = N'CXP'
              AND rel.EntidadID LIKE %s
              AND ISNULL(rel.Activo, 1) = 1
            """,
            (f"PPD:{id_doc}:%",),
        )
        prior_rels = _cursor_rows(cursor)
        substituted_uuids = {
            r["uuid"] for r in parsed.get("cfdi_relacionados", []) if r.get("tipo_relacion") == "04"
        }
        prior_active = [
            r for r in prior_rels
            if str(r.get("ComplementoUUID") or "").upper() not in substituted_uuids
        ]

        orig_total = Decimal(str(orig.get("Total") or "0")).quantize(Decimal("0.01"))
        used_parcialidades = set()
        cumulative_paid = Decimal("0.00")
        last_insoluto = orig_total
        max_parc = 0

        for pr in prior_active:
            meta_k = _parse_ppd_entidad_clave(pr.get("EntidadClave"))
            p_num = int(meta_k.get("P") or 0)
            if p_num > 0:
                used_parcialidades.add(p_num)
                if p_num >= max_parc:
                    max_parc = p_num
                    if "INS" in meta_k:
                        try:
                            last_insoluto = Decimal(meta_k["INS"]).quantize(Decimal("0.01"))
                        except InvalidOperation:
                            pass
            cumulative_paid += Decimal(str(pr.get("MontoAplicado") or "0")).quantize(Decimal("0.01"))

        for entry in sorted(doc_entries, key=lambda x: x["num_parcialidad"]):
            num_p = int(entry["num_parcialidad"])
            imp_ant = Decimal(entry["imp_saldo_ant"]).quantize(Decimal("0.01"))
            imp_pag = Decimal(entry["imp_pagado"]).quantize(Decimal("0.01"))
            imp_ins = Decimal(entry["imp_saldo_insoluto"]).quantize(Decimal("0.01"))

            if num_p in used_parcialidades:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "PPD_PARCIALIDAD_DUPLICADA",
                        "message": f"La parcialidad {num_p} para {id_doc} ya existe en un complemento PPD activo.",
                    },
                )
            if num_p != max_parc + 1:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "PPD_PARCIALIDAD_FUERA_DE_SECUENCIA",
                        "message": f"Parcialidad esperada {max_parc + 1} para {id_doc}, pero el XML reporta {num_p}.",
                    },
                )
            if abs(imp_ant - last_insoluto) > Decimal("0.02"):
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "PPD_SALDO_ANTERIOR_INCONSISTENTE",
                        "message": (
                            f"ImpSaldoAnt ({imp_ant}) para {id_doc} parcialidad {num_p} no coincide "
                            f"con el saldo insoluto vigente ({last_insoluto})."
                        ),
                    },
                )
            if cumulative_paid + imp_pag > orig_total + Decimal("0.01"):
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "PPD_SOBREPAGO_DETECTADO",
                        "message": (
                            f"El acumulado pagado ({cumulative_paid + imp_pag}) excede el total del "
                            f"CFDI original {id_doc} ({orig_total})."
                        ),
                    },
                )
            used_parcialidades.add(num_p)
            max_parc = num_p
            cumulative_paid += imp_pag
            last_insoluto = imp_ins

        resolved_originals[id_doc] = orig

    return resolved_originals


async def upload_ppd_complement_document(
    xml_file: UploadFile,
    pdf_file: Optional[UploadFile],
    current_supplier: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Recepción e idempotencia SQL SERIALIZABLE de Complementos de Pago CFDI PPD (TipoDeComprobante='P').
    NUNCA es bloqueado por la regla de PPD vencidos (permite regularizar al proveedor).
    No declara vigencia SAT ni confirma pagos bancarios automáticamente.
    """
    supplier_rfc = str(current_supplier.get("rfc") or "").strip().upper()
    raw_supplier_id = current_supplier.get("proveedor_id") or current_supplier.get("id")
    try:
        supplier_id = int(raw_supplier_id)
    except (TypeError, ValueError):
        supplier_id = 0
    if supplier_id <= 0 or not supplier_rfc:
        raise HTTPException(status_code=403, detail="Proveedor sin RFC canónico")
    if str(current_supplier.get("status") or "").strip().lower() != "approved":
        raise HTTPException(status_code=403, detail="Proveedor sin autorización activa para cargar complementos PPD")

    xml_bytes = await xml_file.read(5 * 1024 * 1024 + 1)
    parsed = parse_cfdi_ppd_complement_xml(xml_bytes)
    if parsed["rfc_emisor"] != supplier_rfc:
        raise HTTPException(status_code=403, detail="El RFC emisor del complemento PPD no corresponde al proveedor autenticado")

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

    # Fase 1: Pre-validación read-only sin retener bloqueos SERIALIZABLE durante I/O Object Storage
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
            pre_existing = _cursor_rows(ro_cursor)
            if pre_existing:
                _validate_existing_cfdi_conflict(
                    pre_existing[0],
                    supplier_id=supplier_id,
                    xml_hash=xml_hash,
                    pdf_hash=pdf_hash,
                    recepcion_compra_id=None,
                )
            else:
                _validate_ppd_doctos_against_sql(ro_cursor, parsed, supplier_id, lock_rows=False)
        finally:
            ro_cursor.close()

    # Fase 2: Evidencia documental en Object Storage fuera de transacción SQL
    evidence = _save_cfdi_evidence(
        supplier_id,
        parsed["uuid"],
        xml_bytes,
        pdf_bytes,
        getattr(xml_file, "filename", "complemento_ppd.xml"),
        getattr(pdf_file, "filename", None) if pdf_file else None,
    )

    estatus_doc_id = 3 if evidence["RutaPDF"] else 2
    obs_summary = json.dumps(
        {
            "version_pagos": parsed["version_pagos"],
            "monto_total_pagos_mxn": parsed["monto_total_pagos_mxn"],
            "cantidad_pagos": len(parsed["pagos"]),
            "cantidad_doctos": len(parsed["doctos_relacionados"]),
            "cfdi_relacionados": parsed["cfdi_relacionados"][:5],
            "sat_vigencia_verificada": False,
        },
        ensure_ascii=False,
    )[:1000]

    # Fase 3: Transacción única SERIALIZABLE sobre perfil writer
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
            if existing_rows:
                existing = existing_rows[0]
                _validate_existing_cfdi_conflict(
                    existing,
                    supplier_id=supplier_id,
                    xml_hash=xml_hash,
                    pdf_hash=pdf_hash,
                    recepcion_compra_id=None,
                )
                cursor.execute(
                    """
                    UPDATE dbo.Compras_DocumentosFiscales
                    SET RutaXML = COALESCE(NULLIF(RutaXML, ''), %s),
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
                    """,
                    (
                        evidence["RutaXML"],
                        evidence["RutaPDF"],
                        evidence["NombreArchivoXML"],
                        evidence["NombreArchivoPDF"],
                        evidence["HashPDF"],
                        evidence["RutaPDF"],
                        existing["DocumentoFiscalID"],
                        supplier_id,
                    ),
                )
                conn.commit()
                return {
                    "message": "Complemento PPD ya registrado; evidencia verificada de forma idempotente.",
                    "complement": {**parsed, "documento_fiscal_id": existing["DocumentoFiscalID"]},
                    "idempotent_replay": True,
                    "sat_vigencia_verificada": False,
                    "financial_payment_confirmed": False,
                }

            resolved_originals = _validate_ppd_doctos_against_sql(cursor, parsed, supplier_id, lock_rows=True)
            first_orig = resolved_originals[parsed["doctos_relacionados"][0]["id_documento"]]

            columns = [
                "SucursalFiscalID", "SucursalID", "ProveedorID",
                "EstatusDocumentoFiscalID", "UUID", "TipoComprobante", "Serie", "Folio",
                "FechaEmision", "RFCEmisor", "NombreEmisor", "RFCReceptor", "NombreReceptor",
                "Moneda", "TipoCambio", "Subtotal", "Descuento", "ImpuestoTrasladado",
                "ImpuestoRetenido", "Total", "UsoCFDI", "VersionCFDI", "EstatusSAT",
                "RutaXML", "RutaPDF", "NombreArchivoXML", "NombreArchivoPDF", "HashXML", "HashPDF",
                "OrigenDocumento", "Observaciones",
            ]
            values = (
                first_orig["SucursalFiscalID"], first_orig["SucursalID"], supplier_id,
                estatus_doc_id, parsed["uuid"], "P", parsed["serie"], parsed["folio"],
                parsed["fecha_emision"], parsed["rfc_emisor"], parsed["nombre_emisor"],
                parsed["rfc_receptor"], parsed["nombre_receptor"],
                "XXX", "1", "0.00", "0.00", "0.00", "0.00", "0.00",
                parsed["uso_cfdi"], parsed["version_cfdi"], "NO_VERIFICADO_SAT",
                evidence["RutaXML"], evidence["RutaPDF"],
                evidence["NombreArchivoXML"], evidence["NombreArchivoPDF"], xml_hash, pdf_hash,
                "PORTAL", obs_summary,
            )
            placeholders = ",".join("%s" for _ in values)
            cursor.execute(
                f"INSERT INTO dbo.Compras_DocumentosFiscales ({','.join(columns)}) OUTPUT INSERTED.DocumentoFiscalID VALUES ({placeholders})",
                values,
            )
            inserted_rows = _cursor_rows(cursor)
            if len(inserted_rows) != 1 or not inserted_rows[0].get("DocumentoFiscalID"):
                raise RuntimeError("PPD_DOCUMENT_INSERT_IDENTITY_INVALID")
            complement_doc_id = int(inserted_rows[0]["DocumentoFiscalID"])

            for docto in parsed["doctos_relacionados"]:
                orig = resolved_originals[docto["id_documento"]]
                entidad_id = f"PPD:{docto['id_documento']}:P{docto['num_parcialidad']}"[:80]
                entidad_clave = (
                    f"UUID:{docto['id_documento']}|P:{docto['num_parcialidad']}|M:{docto['moneda_dr']}"
                    f"|EQ:{docto['equivalencia_dr']}|ANT:{docto['imp_saldo_ant']}|INS:{docto['imp_saldo_insoluto']}"
                )[:120]
                estatus_rel = "CONCILIADO" if Decimal(docto["imp_saldo_insoluto"]) == Decimal("0.00") else "PENDIENTE"
                cursor.execute(
                    """
                    INSERT INTO dbo.Compras_DocumentosFiscalesRelaciones (
                        DocumentoFiscalID, TipoContexto, EntidadID, EntidadClave,
                        UnidadNegocioID, ProveedorID, MontoAplicado, EstatusAplicacion,
                        OrigenCarga, CreatedBy
                    ) VALUES (%s, N'CXP', %s, %s, %s, %s, %s, %s, N'PORTAL_PROVEEDOR', %s)
                    """,
                    (
                        complement_doc_id,
                        entidad_id,
                        entidad_clave,
                        orig["UnidadNegocioID"],
                        supplier_id,
                        docto["imp_pagado"],
                        estatus_rel,
                        f"PORTAL_PROVEEDOR:{supplier_id}",
                    ),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("PPD_RELATION_INSERT_ROWCOUNT_INVALID")

            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cursor.close()

    return {
        "message": (
            "Complemento de pago CFDI PPD recibido y vinculado. "
            "La vigencia SAT y la conciliación bancaria permanecen separadas de la recepción documental."
        ),
        "complement": {**parsed, "documento_fiscal_id": complement_doc_id},
        "idempotent_replay": False,
        "sat_vigencia_verificada": False,
        "financial_payment_confirmed": False,
    }


async def list_supplier_payments(
    supplier_id: str,
    supplier_rfc: Optional[str] = None,
    limit: int = 500,
) -> Dict[str, Any]:
    """
    Consulta SQL-only de pagos aplicados y estado de complementos PPD del proveedor.
    Fuente canónica: dbo.Finanzas_Pagos + dbo.Finanzas_CuentasPorPagar + dbo.Compras_DocumentosFiscales + dbo.Finanzas_CxP_Sync.
    """
    sid = int(supplier_id)
    rows = _fetch_all(
        f"""
        SELECT TOP {int(limit)}
            fp.PagoID,
            fp.CuentaPorPagarID,
            fp.FechaPago,
            fp.MontoPagado,
            fp.NumeroReferencia,
            fp.Observaciones,
            cxp.NumeroDocumento,
            cxp.MontoOriginal,
            cxp.MontoPagado AS TotalPagadoCxP,
            df.DocumentoFiscalID,
            UPPER(df.UUID) AS FacturaUUID,
            df.Serie,
            df.Folio,
            df.MetodoPago,
            df.Moneda,
            u.nombre AS UnidadNegocioNombre,
            COALESCE(rep_agg.TotalComplementado, 0) AS TotalComplementado
        FROM dbo.Finanzas_Pagos fp
        INNER JOIN dbo.Finanzas_CuentasPorPagar cxp
            ON cxp.CuentaPorPagarID = fp.CuentaPorPagarID
           AND ISNULL(cxp.Activo, 1) = 1
        LEFT JOIN dbo.Compras_DocumentosFiscales df
            ON df.DocumentoFiscalID = cxp.DocumentoFiscalID
           AND ISNULL(df.Activo, 1) = 1
        LEFT JOIN dbo.Unidades_Negocio u
            ON u.id = (
                SELECT TOP 1 rel.UnidadNegocioID
                FROM dbo.Compras_DocumentosFiscalesRelaciones rel
                WHERE rel.DocumentoFiscalID = df.DocumentoFiscalID
                  AND ISNULL(rel.Activo, 1) = 1
                ORDER BY rel.DocumentoFiscalRelacionID DESC
            )
        OUTER APPLY (
            SELECT SUM(rel.MontoAplicado) AS TotalComplementado
            FROM dbo.Compras_DocumentosFiscalesRelaciones rel
            INNER JOIN dbo.Compras_DocumentosFiscales rep_df
                ON rep_df.DocumentoFiscalID = rel.DocumentoFiscalID
               AND ISNULL(rep_df.Activo, 1) = 1
               AND UPPER(ISNULL(rep_df.TipoComprobante, '')) = 'P'
               AND ISNULL(rep_df.EstatusDocumentoFiscalID, 0) <> 5
            WHERE df.UUID IS NOT NULL
              AND rel.TipoContexto = N'CXP'
              AND rel.EntidadID LIKE 'PPD:' + UPPER(df.UUID) + ':%'
              AND ISNULL(rel.Activo, 1) = 1
        ) rep_agg
        WHERE cxp.ProveedorID = %s
          AND ISNULL(fp.Activo, 1) = 1
        ORDER BY fp.FechaPago DESC, fp.PagoID DESC
        """,
        (sid,),
    )

    today = datetime.now(timezone.utc).date()
    payments: List[Dict[str, Any]] = []
    total_pagado = Decimal("0.00")
    pagos_del_mes = 0
    facturas_pagadas_ids: set = set()

    for r in rows:
        monto = Decimal(str(r.get("MontoPagado") or "0")).quantize(Decimal("0.01"))
        total_pagado += monto
        fecha_pago = _coerce_date(r.get("FechaPago"))
        if fecha_pago and fecha_pago.year == today.year and fecha_pago.month == today.month:
            pagos_del_mes += 1
        if r.get("CuentaPorPagarID") is not None:
            facturas_pagadas_ids.add(r.get("CuentaPorPagarID"))

        metodo_pago = str(r.get("MetodoPago") or "").strip().upper()
        requiere_ppd = metodo_pago == "PPD"
        total_comp = Decimal(str(r.get("TotalComplementado") or "0")).quantize(Decimal("0.01"))
        total_pagado_cxp = Decimal(str(r.get("TotalPagadoCxP") or monto)).quantize(Decimal("0.01"))
        ppd_completo = (not requiere_ppd) or (total_comp >= total_pagado_cxp - Decimal("0.01"))

        payments.append(
            {
                "id": str(r.get("PagoID")),
                "pago_id": r.get("PagoID"),
                "cuenta_por_pagar_id": r.get("CuentaPorPagarID"),
                "referencia": r.get("NumeroReferencia") or f"PAGO-{r.get('PagoID')}",
                "fecha": fecha_pago.isoformat() if fecha_pago else "",
                "facturas": r.get("NumeroDocumento") or f"{r.get('Serie') or ''}{r.get('Folio') or ''}" or "-",
                "factura_uuid": r.get("FacturaUUID"),
                "unidad_negocio": r.get("UnidadNegocioNombre") or "",
                "moneda": r.get("Moneda") or "MXN",
                "monto": float(monto),
                "metodo": metodo_pago or "PAGO_APLICADO",
                "estado": "Aplicado",
                "requiere_complemento_ppd": requiere_ppd,
                "complemento_ppd_estado": "NO_APLICA" if not requiere_ppd else ("RECIBIDO" if ppd_completo else "PENDIENTE"),
                "observaciones": r.get("Observaciones") or "",
            }
        )

    balances = await get_supplier_balances(str(sid), supplier_rfc=supplier_rfc, limit=limit)
    ppd_status = await get_supplier_ppd_compliance_status(str(sid))

    return {
        "payments": payments,
        "resumen": {
            "total_pagado": float(total_pagado),
            "total_pagado_sync": float(balances.get("totales", {}).get("pagado") or 0),
            "pagos_del_mes": pagos_del_mes,
            "saldo_pendiente": float(balances.get("totales", {}).get("saldo") or 0),
            "facturas_pagadas": len(facturas_pagadas_ids),
            "facturas_pendientes": int(balances.get("totales", {}).get("facturas") or 0),
            "ppd_pendientes": ppd_status["pending_count"],
            "ppd_vencidos": ppd_status["overdue_count"],
            "bloqueado_nuevas_facturas": ppd_status["blocked_for_new_invoices"],
        },
        "ppd_compliance": ppd_status,
        "source_type": "EDARSAHUB_SQL_CANONICO",
    }


async def list_supplier_purchase_orders(supplier_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    """Lista órdenes de compra canónicas del proveedor desde dbo.Compras_Ordenes + dbo.Unidades_Negocio."""
    rows = _fetch_all(
        f"""
        SELECT TOP {int(limit)}
            o.OrdenCompraID,
            o.Serie,
            o.FolioOrden,
            o.FechaOrden,
            o.FechaEntregaPrometida,
            o.Subtotal,
            o.DescuentoTotal,
            o.ImpuestoTotal,
            o.Total,
            o.EstatusOrdenCompraID,
            o.ReferenciaProveedor,
            CONVERT(VARCHAR(36), u.id) AS UnidadNegocioID,
            u.codigo AS UnidadNegocioCodigo,
            u.nombre AS UnidadNegocioNombre,
            m.ClaveMoneda AS Moneda
        FROM dbo.Compras_Ordenes o
        INNER JOIN dbo.Unidades_Negocio u
            ON CONVERT(VARCHAR(36), u.id) = CONVERT(VARCHAR(36), o.unidad_negocio_pk)
           AND ISNULL(u.activo, 1) = 1
        LEFT JOIN dbo.Proveedor_Monedas m
            ON m.MonedaID = o.MonedaID
        WHERE o.ProveedorID = %s
          AND ISNULL(o.Activo, 1) = 1
        ORDER BY o.FechaOrden DESC, o.OrdenCompraID DESC
        """,
        (int(supplier_id),),
    )
    return [
        {
            "id": str(r.get("OrdenCompraID")),
            "orden_compra_id": r.get("OrdenCompraID"),
            "serie": r.get("Serie") or "",
            "folio": r.get("FolioOrden") or str(r.get("OrdenCompraID")),
            "fecha_orden": str(r.get("FechaOrden") or "")[:10],
            "fecha_entrega_prometida": str(r.get("FechaEntregaPrometida") or "")[:10],
            "unidad_negocio_pk": r.get("UnidadNegocioID"),
            "unidad_negocio_codigo": r.get("UnidadNegocioCodigo") or "",
            "unidad_negocio_nombre": r.get("UnidadNegocioNombre") or "",
            "moneda": r.get("Moneda") or "MXN",
            "subtotal": float(r.get("Subtotal") or 0),
            "descuento": float(r.get("DescuentoTotal") or 0),
            "impuesto": float(r.get("ImpuestoTotal") or 0),
            "total": float(r.get("Total") or 0),
            "estatus_id": r.get("EstatusOrdenCompraID"),
            "referencia_proveedor": r.get("ReferenciaProveedor") or "",
        }
        for r in rows
    ]
