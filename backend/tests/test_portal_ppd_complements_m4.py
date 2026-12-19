"""Pruebas herméticas M4 para Complementos de Pago CFDI PPD (Pagos 2.0), bloqueo y Portal de Proveedores."""
import asyncio
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
import hashlib
import importlib

import pytest
from fastapi import HTTPException

from core.sql_first import db as sql_db
from routes import portal_proveedores_repository_sql as portal_sql


ORIG_UUID_1 = "11111111-1111-1111-1111-111111111111"
ORIG_UUID_2 = "22222222-2222-2222-2222-222222222222"
COMP_UUID_1 = "AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA"
COMP_UUID_2 = "BBBBBBBB-BBBB-BBBB-BBBB-BBBBBBBBBBBB"
UNIT_UUID = "99999999-9999-9999-9999-999999999999"

INVOICE_XML = f'''<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
 xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" TipoDeComprobante="I"
 Version="4.0" Fecha="2026-12-08T10:00:00" SubTotal="100.00" Total="116.00"
 Moneda="MXN" TipoCambio="1" MetodoPago="PPD" FormaPago="99">
 <cfdi:Emisor Rfc="ABC010101AA1" Nombre="Proveedor Uno"/>
 <cfdi:Receptor Rfc="XYZ010101AA2" Nombre="Empresa Uno"/>
 <cfdi:Complemento><tfd:TimbreFiscalDigital UUID="{ORIG_UUID_1}"/></cfdi:Complemento>
</cfdi:Comprobante>'''.encode("utf-8")


def _make_ppd_xml(
    *,
    uuid=COMP_UUID_1,
    moneda_root="XXX",
    monto_total_pagos="1500.00",
    moneda_p="MXN",
    tipo_cambio_p="1",
    monto_p="1500.00",
    doctos=None,
    tipo_relacion=None,
    rel_uuid=None,
):
    if doctos is None:
        doctos = [
            dict(
                id_doc=ORIG_UUID_1,
                moneda_dr="MXN",
                eq="1",
                parc="1",
                ant="1000.00",
                pag="1000.00",
                ins="0.00",
            ),
            dict(
                id_doc=ORIG_UUID_2,
                moneda_dr="MXN",
                eq="1",
                parc="1",
                ant="1000.00",
                pag="500.00",
                ins="500.00",
            ),
        ]
    rel_block = ""
    if tipo_relacion and rel_uuid:
        rel_block = (
            f'<cfdi:CfdiRelacionados TipoRelacion="{tipo_relacion}">'
            f'<cfdi:CfdiRelacionado UUID="{rel_uuid}"/>'
            f"</cfdi:CfdiRelacionados>"
        )
    dr_nodes = []
    for d in doctos:
        eq_attr = f' EquivalenciaDR="{d["eq"]}"' if d.get("eq") is not None else ""
        dr_nodes.append(
            f'<pago20:DoctoRelacionado IdDocumento="{d["id_doc"]}" MonedaDR="{d["moneda_dr"]}"'
            f'{eq_attr} NumParcialidad="{d["parc"]}" ImpSaldoAnt="{d["ant"]}" '
            f'ImpPagado="{d["pag"]}" ImpSaldoInsoluto="{d["ins"]}" ObjetoImpDR="02"/>'
        )
    tc_attr = f' TipoCambioP="{tipo_cambio_p}"' if tipo_cambio_p is not None else ""
    tot_attr = f' MontoTotalPagos="{monto_total_pagos}"' if monto_total_pagos is not None else ""
    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
 xmlns:pago20="http://www.sat.gob.mx/Pagos20"
 xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"
 Version="4.0" Serie="P" Folio="10" Fecha="2026-12-08T12:00:00"
 SubTotal="0" Total="0" Moneda="{moneda_root}" TipoDeComprobante="P">
 {rel_block}
 <cfdi:Emisor Rfc="ABC010101AA1" Nombre="Proveedor Uno"/>
 <cfdi:Receptor Rfc="XYZ010101AA2" Nombre="Empresa Uno" UsoCFDI="CP01"/>
 <cfdi:Complemento>
  <pago20:Pagos Version="2.0">
   <pago20:Totales{tot_attr}/>
   <pago20:Pago FechaPago="2026-12-05T15:00:00" FormaDePagoP="03" MonedaP="{moneda_p}"{tc_attr} Monto="{monto_p}">
    {''.join(dr_nodes)}
   </pago20:Pago>
  </pago20:Pagos>
  <tfd:TimbreFiscalDigital UUID="{uuid}"/>
 </cfdi:Complemento>
</cfdi:Comprobante>'''
    return xml.encode("utf-8")


class FakeUpload:
    def __init__(self, value, filename="complemento.xml"):
        self.value = value
        self.filename = filename

    async def read(self, size=-1):
        return self.value if size is None or size < 0 else self.value[:size]


class FakePPDCursor:
    def __init__(
        self,
        *,
        existing_comp=None,
        originals=None,
        prior_rels=None,
        overdue_paid_rows=None,
        active_exception=None,
        currencies=("MXN", "USD", "EUR"),
    ):
        self.existing_comp = existing_comp
        self.originals = originals or {}
        self.prior_rels = prior_rels or {}
        self.overdue_paid_rows = overdue_paid_rows or []
        self.active_exception = active_exception
        self.currencies = {c.upper() for c in currencies}
        self.description = None
        self.rows = []
        self.rowcount = -1
        self.statements = []
        self.inserted_relations = []

    def _set_rows(self, cols, rows):
        self.description = [(c,) for c in cols]
        self.rows = list(rows)

    def execute(self, sql, params=()):
        st = " ".join(str(sql).split())
        self.statements.append((st, tuple(params or ())))
        self.description = None
        self.rows = []
        self.rowcount = -1

        if "FROM dbo.Proveedor_Monedas" in st:
            code = str(params[0]).upper()
            if code in self.currencies:
                self._set_rows(["MonedaID"], [(1,)])
        elif "FROM dbo.Usuario_Autorizaciones" in st:
            if self.active_exception:
                cols = list(self.active_exception.keys())
                self._set_rows(cols, [tuple(self.active_exception.values())])
        elif "COALESCE(p_agg.TotalPagadoReal" in st:
            if self.overdue_paid_rows:
                cols = list(self.overdue_paid_rows[0].keys())
                self._set_rows(cols, [tuple(r.values()) for r in self.overdue_paid_rows])
        elif "FROM dbo.Compras_DocumentosFiscales df" in st and "WHERE UPPER(df.UUID) = %s" in st:
            uid = str(params[0]).upper()
            orig = self.originals.get(uid)
            if orig:
                cols = list(orig.keys())
                self._set_rows(cols, [tuple(orig.values())])
        elif "FROM dbo.Compras_DocumentosFiscales" in st and "WHERE UPPER(UUID) = %s" in st:
            if self.existing_comp:
                cols = list(self.existing_comp.keys())
                self._set_rows(cols, [tuple(self.existing_comp.values())])
        elif "FROM dbo.Compras_DocumentosFiscalesRelaciones rel" in st and "rel.EntidadID LIKE %s" in st:
            prefix = str(params[0])  # PPD:<UUID>:%
            uid = prefix.split(":")[1].upper()
            rels = self.prior_rels.get(uid, [])
            if rels:
                cols = list(rels[0].keys())
                self._set_rows(cols, [tuple(r.values()) for r in rels])
        elif "INSERT INTO dbo.Compras_DocumentosFiscales (" in st:
            self.rowcount = 1
            self._set_rows(["DocumentoFiscalID"], [(5001,)])
        elif "INSERT INTO dbo.Compras_DocumentosFiscalesRelaciones" in st:
            self.rowcount = 1
            self.inserted_relations.append(params)
        elif "UPDATE dbo.Compras_DocumentosFiscales" in st:
            self.rowcount = 1

    def fetchall(self):
        return list(self.rows)

    def close(self):
        return None


def _orig(uuid, total="1000.00", metodo="PPD", proveedor_id=7, rfc_rec="XYZ010101AA2"):
    return {
        "DocumentoFiscalID": 100 if uuid == ORIG_UUID_1 else 101,
        "SucursalFiscalID": 11,
        "SucursalID": 5,
        "ProveedorID": proveedor_id,
        "UUID": uuid,
        "TipoComprobante": "I",
        "MetodoPago": metodo,
        "RFCReceptor": rfc_rec,
        "Total": Decimal(total),
        "Moneda": "MXN",
        "EstatusDocumentoFiscalID": 3,
        "Activo": 1,
        "UnidadNegocioID": UNIT_UUID,
    }


def _supplier():
    return {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "razon_social": "Proveedor Uno", "status": "approved"}


def _patch_sql_and_storage(monkeypatch, cursor_factory):
    profiles = []
    commits = []

    @contextmanager
    def fake_conn(profile="default"):
        profiles.append(profile)
        cur = cursor_factory(profile)
        class Conn:
            def cursor(self):
                return cur
            def commit(self):
                commits.append(profile)
            def rollback(self):
                return None
        yield Conn()

    monkeypatch.setattr(sql_db, "sql_connection", fake_conn)
    monkeypatch.setattr(
        "core.object_storage.put_object",
        lambda path, _data, _ctype: {"path": f"storage/{path}"},
    )
    return profiles, commits


def test_parse_ppd_pagos20_multi_invoice_and_substitution():
    xml = _make_ppd_xml(tipo_relacion="04", rel_uuid=COMP_UUID_2)
    parsed = portal_sql.parse_cfdi_ppd_complement_xml(xml)
    assert parsed["tipo_comprobante"] == "P"
    assert parsed["moneda"] == "XXX"
    assert parsed["version_pagos"] == "2.0"
    assert parsed["sat_vigencia_verificada"] is False
    assert parsed["estatus_sat"] == "NO_VERIFICADO_SAT"
    assert len(parsed["doctos_relacionados"]) == 2
    assert parsed["cfdi_relacionados"] == [{"tipo_relacion": "04", "uuid": COMP_UUID_2}]


def test_parse_ppd_rejects_inconsistent_saldo_insoluto_and_bad_currency():
    bad_insoluto = _make_ppd_xml(
        monto_total_pagos="500.00",
        monto_p="500.00",
        doctos=[dict(id_doc=ORIG_UUID_1, moneda_dr="MXN", eq="1", parc="1", ant="1000.00", pag="500.00", ins="400.00")],
    )
    with pytest.raises(HTTPException) as exc:
        portal_sql.parse_cfdi_ppd_complement_xml(bad_insoluto)
    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "PPD_SALDO_INSOLUTO_INCONSISTENTE"

    bad_root_cur = _make_ppd_xml(moneda_root="MXN")
    with pytest.raises(HTTPException) as exc2:
        portal_sql.parse_cfdi_ppd_complement_xml(bad_root_cur)
    assert exc2.value.status_code == 422


def test_upload_ppd_complement_multi_invoice_uses_writer_serializable_no_nested_begin(monkeypatch):
    cursors = []
    def factory(_profile):
        c = FakePPDCursor(originals={ORIG_UUID_1: _orig(ORIG_UUID_1), ORIG_UUID_2: _orig(ORIG_UUID_2)})
        cursors.append(c)
        return c

    profiles, commits = _patch_sql_and_storage(monkeypatch, factory)
    res = asyncio.run(
        portal_sql.upload_ppd_complement_document(
            FakeUpload(_make_ppd_xml(), "rep.xml"),
            None,
            _supplier(),
        )
    )

    assert res["idempotent_replay"] is False
    assert res["sat_vigencia_verificada"] is False
    assert res["financial_payment_confirmed"] is False
    assert res["complement"]["documento_fiscal_id"] == 5001
    assert profiles == ["default", "writer"]
    assert commits == ["writer"]
    writer_cur = cursors[-1]
    sqls = [s for s, _ in writer_cur.statements]
    assert "SET XACT_ABORT ON" in sqls
    assert "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" in sqls
    assert all("BEGIN TRANSACTION" not in s.upper() for s in sqls)
    assert len(writer_cur.inserted_relations) == 2


def test_upload_ppd_second_partiality_and_duplicate_partiality_blocked(monkeypatch):
    prior = {
        ORIG_UUID_1: [
            {
                "DocumentoFiscalRelacionID": 1,
                "ComplementoDocID": 4000,
                "EntidadID": f"PPD:{ORIG_UUID_1}:P1",
                "EntidadClave": f"UUID:{ORIG_UUID_1}|P:1|M:MXN|EQ:1|ANT:1000.00|INS:400.00",
                "MontoAplicado": Decimal("600.00"),
                "ComplementoUUID": COMP_UUID_1,
            }
        ]
    }
    # Parcialidad 2 válida (ImpSaldoAnt=400.00, ImpPagado=400.00, ImpSaldoInsoluto=0.00)
    xml_p2 = _make_ppd_xml(
        uuid=COMP_UUID_2,
        monto_total_pagos="400.00",
        monto_p="400.00",
        doctos=[dict(id_doc=ORIG_UUID_1, moneda_dr="MXN", eq="1", parc="2", ant="400.00", pag="400.00", ins="0.00")],
    )
    _patch_sql_and_storage(
        monkeypatch,
        lambda _p: FakePPDCursor(originals={ORIG_UUID_1: _orig(ORIG_UUID_1)}, prior_rels=prior),
    )
    ok = asyncio.run(portal_sql.upload_ppd_complement_document(FakeUpload(xml_p2), None, _supplier()))
    assert ok["complement"]["documento_fiscal_id"] == 5001

    # Parcialidad 1 duplicada -> HTTP 409 PPD_PARCIALIDAD_DUPLICADA
    xml_dup = _make_ppd_xml(
        uuid=COMP_UUID_2,
        monto_total_pagos="600.00",
        monto_p="600.00",
        doctos=[dict(id_doc=ORIG_UUID_1, moneda_dr="MXN", eq="1", parc="1", ant="1000.00", pag="600.00", ins="400.00")],
    )
    with pytest.raises(HTTPException) as exc_dup:
        asyncio.run(portal_sql.upload_ppd_complement_document(FakeUpload(xml_dup), None, _supplier()))
    assert exc_dup.value.status_code == 409
    assert exc_dup.value.detail["code"] == "PPD_PARCIALIDAD_DUPLICADA"

    # Parcialidad 2 con ImpSaldoAnt incorrecto -> HTTP 422 PPD_SALDO_ANTERIOR_INCONSISTENTE
    xml_bad_ant = _make_ppd_xml(
        uuid=COMP_UUID_2,
        monto_total_pagos="300.00",
        monto_p="300.00",
        doctos=[dict(id_doc=ORIG_UUID_1, moneda_dr="MXN", eq="1", parc="2", ant="500.00", pag="300.00", ins="200.00")],
    )
    with pytest.raises(HTTPException) as exc_ant:
        asyncio.run(portal_sql.upload_ppd_complement_document(FakeUpload(xml_bad_ant), None, _supplier()))
    assert exc_ant.value.status_code == 422
    assert exc_ant.value.detail["code"] == "PPD_SALDO_ANTERIOR_INCONSISTENTE"


def test_overdue_ppd_blocks_new_invoice_but_never_blocks_ppd_complement_and_respects_exception(monkeypatch):
    overdue_row = {
        "DocumentoFiscalID": 100,
        "UUID": ORIG_UUID_1,
        "Serie": "F",
        "Folio": "100",
        "FechaEmision": "2026-10-01T10:00:00",
        "Total": Decimal("1000.00"),
        "Moneda": "MXN",
        "MontoPagado": Decimal("1000.00"),
        "FechaReferenciaPago": date(2026, 10, 15),  # Vence 2026-11-05 -> vencido en 2026-12-08
        "TotalComplementado": Decimal("0.00"),
        "CantidadComplementos": 0,
    }
    _patch_sql_and_storage(
        monkeypatch,
        lambda _p: FakePPDCursor(
            originals={ORIG_UUID_1: _orig(ORIG_UUID_1)},
            overdue_paid_rows=[overdue_row],
        ),
    )

    # 1. Nueva factura I queda bloqueada con HTTP 409
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            portal_sql.upload_cfdi_document(
                FakeUpload(INVOICE_XML, "nueva.xml"),
                None,
                _supplier(),
                recepcion_compra_id=91,
            )
        )
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "PPD_COMPLEMENTS_OVERDUE_BLOCKED"
    assert exc.value.detail["can_upload_ppd_complement"] is True

    # 2. Subir el propio complemento PPD NO está bloqueado (permite regularizar)
    xml_rep = _make_ppd_xml(
        monto_total_pagos="1000.00",
        monto_p="1000.00",
        doctos=[dict(id_doc=ORIG_UUID_1, moneda_dr="MXN", eq="1", parc="1", ant="1000.00", pag="1000.00", ins="0.00")],
    )
    ok_rep = asyncio.run(portal_sql.upload_ppd_complement_document(FakeUpload(xml_rep), None, _supplier()))
    assert ok_rep["complement"]["documento_fiscal_id"] == 5001

    # 3. Excepción canónica autorizada en Usuario_Autorizaciones levanta el bloqueo
    cur_exc = FakePPDCursor(
        overdue_paid_rows=[overdue_row],
        active_exception={
            "AutorizacionID": 77,
            "FolioAutorizacion": "EXC-PPD-7",
            "EstatusAutorizacion": "AUTORIZADA",
            "FechaResolucionFinal": date(2026, 12, 1),
            "FechaSolicitud": date(2026, 12, 1),
        },
    )
    status_exc = portal_sql._evaluate_supplier_ppd_compliance_with_cursor(cur_exc, 7, as_of=date(2026, 12, 8))
    assert status_exc["overdue_count"] == 1
    assert status_exc["has_active_exception"] is True
    assert status_exc["blocked_for_new_invoices"] is False


def test_portal_routes_payments_purchase_orders_and_account_status(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "hermetic-portal-secret")
    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "hermetic.local")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "HRLectura")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")
    portal_routes = importlib.import_module("routes.portal_proveedores")

    async def fake_payments(*_a, **_kw):
        return {
            "payments": [{"id": "1", "referencia": "SPEI-1", "monto": 500.0, "estado": "Aplicado", "complemento_ppd_estado": "PENDIENTE"}],
            "resumen": {"total_pagado": 500.0, "saldo_pendiente": 250.0, "ppd_pendientes": 1, "ppd_vencidos": 0, "bloqueado_nuevas_facturas": False},
            "ppd_compliance": {"pending_count": 1, "overdue_count": 0, "blocked_for_new_invoices": False},
            "source_type": "EDARSAHUB_SQL_CANONICO",
        }

    async def fake_orders(*_a, **_kw):
        return [{"id": "41", "folio": "OC-41", "total": 1200.0, "moneda": "MXN"}]

    async def fake_invoices(*_a, **_kw):
        return [{"id": "100", "tipo_comprobante": "I", "status": "CONCILIADO", "total": 1000.0}]

    async def fake_balances(*_a, **_kw):
        return {"totales": {"importe": 1000.0, "pagado": 500.0, "saldo": 500.0, "facturas": 1}}

    async def fake_ppd_status(*_a, **_kw):
        return {"pending_count": 1, "overdue_count": 1, "blocked_for_new_invoices": True, "can_upload_ppd_complement": True}

    monkeypatch.setattr(portal_sql, "list_supplier_payments", fake_payments)
    monkeypatch.setattr(portal_sql, "list_supplier_purchase_orders", fake_orders)
    monkeypatch.setattr(portal_sql, "list_supplier_invoices", fake_invoices)
    monkeypatch.setattr(portal_sql, "get_supplier_balances", fake_balances)
    monkeypatch.setattr(portal_sql, "get_supplier_ppd_compliance_status", fake_ppd_status)

    pay = asyncio.run(portal_routes.get_supplier_payments(current_supplier=_supplier()))
    assert pay["source_type"] == "EDARSAHUB_SQL_CANONICO"
    assert len(pay["payments"]) == 1

    po = asyncio.run(portal_routes.get_purchase_orders(current_supplier=_supplier()))
    assert "Funcionalidad en desarrollo" not in str(po)
    assert po["total"] == 1

    acc = asyncio.run(portal_routes.get_account_status(current_supplier=_supplier()))
    assert acc["resumen"]["total_facturado"] == 1000.0
    assert acc["resumen"]["total_pagado"] == 500.0
    assert acc["resumen"]["saldo_pendiente"] == 500.0
    assert acc["resumen"]["bloqueado_nuevas_facturas"] is True



def _cxp360_payment_xml(**changes):
    """Synthetic parser fixture only. No live invoices, SQL or SAT calls."""
    import xml.etree.ElementTree as ET

    root = ET.fromstring(b'''<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
        xmlns:pago20="http://www.sat.gob.mx/Pagos20"
        xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"
        Version="4.0" Fecha="2026-10-20T11:00:00" TipoDeComprobante="P"
        Moneda="XXX" SubTotal="0" Total="0" Exportacion="01" LugarExpedicion="97000">
      <cfdi:Emisor Rfc="AAA010101AAA" Nombre="EMISOR PRUEBA" RegimenFiscal="601"/>
      <cfdi:Receptor Rfc="BBB010101BBB" Nombre="RECEPTOR PRUEBA"
        UsoCFDI="CP01" DomicilioFiscalReceptor="97000" RegimenFiscalReceptor="601"/>
      <cfdi:Conceptos><cfdi:Concepto ClaveProdServ="84111506" Cantidad="1"
        ClaveUnidad="ACT" Descripcion="Pago" ValorUnitario="0" Importe="0" ObjetoImp="01"/></cfdi:Conceptos>
      <cfdi:Complemento>
        <pago20:Pagos Version="2.0">
          <pago20:Totales MontoTotalPagos="60.00"/>
          <pago20:Pago FechaPago="2026-10-19T12:00:00" FormaDePagoP="03"
            MonedaP="MXN" TipoCambioP="1" Monto="60.00">
            <pago20:DoctoRelacionado IdDocumento="11111111-1111-4111-8111-111111111111"
              MonedaDR="MXN" EquivalenciaDR="1" NumParcialidad="2" ImpSaldoAnt="100.00"
              ImpPagado="60.00" ImpSaldoInsoluto="40.00" ObjetoImpDR="01"/>
          </pago20:Pago>
        </pago20:Pagos>
        <tfd:TimbreFiscalDigital Version="1.1" UUID="22222222-2222-4222-8222-222222222222"
          FechaTimbrado="2026-10-20T11:00:01" RfcProvCertif="AAA010101AAA"/>
      </cfdi:Complemento>
    </cfdi:Comprobante>''')
    doc = root.find(".//{http://www.sat.gob.mx/Pagos20}DoctoRelacionado")
    doc.attrib.update(changes)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def test_cxp360_ppd_partial_and_final_payment():
    from routes.portal_proveedores_repository_sql import parse_cfdi_ppd_complement_xml as parse
    assert parse(_cxp360_payment_xml())
    assert parse(_cxp360_payment_xml(ImpSaldoAnt="60.00", ImpSaldoInsoluto="0.00"))


@pytest.mark.parametrize("changes", [
    {"NumParcialidad": "0"},
    {"NumParcialidad": "-1"},
    {"ImpSaldoAnt": "59.00", "ImpSaldoInsoluto": "-1.00"},
    {"ImpPagado": "0.00", "ImpSaldoInsoluto": "100.00"},
    {"ImpPagado": "-1.00", "ImpSaldoInsoluto": "101.00"},
    {"IdDocumento": ""},
    {"IdDocumento": "UUID-INVALIDO"},
], ids=["zero-installment", "negative-installment", "overpayment",
        "zero-payment", "negative-payment", "empty-invoice", "invalid-invoice"])
def test_cxp360_ppd_reject_invalid_payment(changes):
    from fastapi import HTTPException
    from routes.portal_proveedores_repository_sql import parse_cfdi_ppd_complement_xml as parse
    with pytest.raises(HTTPException) as rejected:
        parse(_cxp360_payment_xml(**changes))
    assert rejected.value.status_code in (400, 422)



def test_cxp360_concurrent_ppd_replay_and_invalid_sibling():
    """Concurrent parsing only. Database uniqueness requires separate transaction tests."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from fastapi import HTTPException
    from routes.portal_proveedores_repository_sql import parse_cfdi_ppd_complement_xml as parse

    first = _cxp360_payment_xml()
    second = first.replace(b"11111111-1111-4111-8111-111111111111",
                           b"33333333-3333-4333-8333-333333333333").replace(
                           b"22222222-2222-4222-8222-222222222222",
                           b"44444444-4444-4444-8444-444444444444")
    invalid = _cxp360_payment_xml(ImpSaldoInsoluto="999.00")
    payloads = [first, second, first, invalid]
    expected_a, expected_b = parse(first), parse(second)
    assert expected_a != expected_b
    barrier = Barrier(len(payloads), timeout=10)

    def run(payload):
        barrier.wait()
        if payload is invalid:
            with pytest.raises(HTTPException) as exc:
                parse(payload)
            assert exc.value.status_code in (400, 422)
            return None
        return parse(payload)

    with ThreadPoolExecutor(max_workers=len(payloads)) as pool:
        results = list(pool.map(run, payloads))
    assert results == [expected_a, expected_b, expected_a, None]
    assert results[0] is not results[2]


@pytest.mark.parametrize("suffix,role", [
    ("/invoices/upload", "supplier"),
    ("/ppd-complements/upload", "supplier"),
    ("/invoices/{invoice_id}", "supplier"),
    ("/admin/invoices", "internal"),
])
def test_cxp360_distinct_route_guards(suffix, role):
    """Inspect FastAPI's resolved dependency graph without issuing a live request."""
    from fastapi import APIRouter
    from routes import portal_proveedores as portal

    routes = {id(r): r for router in vars(portal).values() if isinstance(router, APIRouter)
              for r in router.routes if r.path.endswith(suffix) and hasattr(r, "dependant")}
    assert routes, suffix
    for route in routes.values():
        stack = list(route.dependant.dependencies)
        names = set()
        while stack:
            dep = stack.pop()
            names.add(getattr(dep.call, "__name__", ""))
            stack.extend(dep.dependencies)
        supplier = names & {"get_current_supplier", "get_current_supplier_dual",
                            "get_supplier_dual_dep"}
        if role == "supplier":
            assert supplier, (suffix, names)
        else:
            assert "require_portal_admin" in names and not supplier, (suffix, names)


def test_cxp360_portal_evidence_does_not_post_payments_directly():
    """Detect direct SQL posting from portal evidence code, not stored procedure effects."""
    import ast
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    path = root / "routes" / "portal_proveedores_repository_sql.py"
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    posting = re.compile(
        r"\b(?:insert(?:\s+into)?|update|delete(?:\s+from)?|merge(?:\s+into)?)\s+"
        r"(?:\w+\s*\.\s*)*finanzas_(?:pagos|cxp_pagosorigenqueue)\b", re.I)
    assert posting.search("INSERT INTO dbo.Finanzas_Pagos (importe) VALUES (?)")
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            sql = node.value.replace("[", "").replace("]", "")
            assert not posting.search(sql), (path.name, node.lineno)



@pytest.mark.parametrize("workers", [4, 8, 16])
def test_cxp360_ppd_isolated_mixed_waves(workers):
    """16 synchronized waves per tier. No external I/O or persistence claims."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from uuid import UUID
    from fastapi import HTTPException
    from routes.portal_proveedores_repository_sql import parse_cfdi_ppd_complement_xml as parse

    invoice = b"11111111-1111-4111-8111-111111111111"
    payment = b"22222222-2222-4222-8222-222222222222"

    def payload(key, invalid=False):
        # Each valid pair has a unique payment and invoice, including the replay pair.
        balance = key % 41
        raw = _cxp360_payment_xml(
            ImpSaldoAnt=f"{60 + balance}.00",
            ImpSaldoInsoluto="999.00" if invalid else f"{balance}.00",
        )
        assert invoice in raw and payment in raw
        return raw.replace(invoice, str(UUID(int=2*key, version=4)).encode()).replace(
            payment, str(UUID(int=2*key+1, version=4)).encode())

    barrier = Barrier(workers, timeout=10)

    def read(data):
        barrier.wait()
        try:
            return parse(data)
        except HTTPException as exc:
            assert exc.status_code in (400, 422)
            return None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for wave in range(16):
            keys = [1 + wave * workers + i for i in range(workers)]
            originals = [payload(key) for key in keys]
            expected = [parse(data) for data in originals]
            assert all(expected)
            assert all(expected[0] != item for item in expected[1:])
            baseline = expected.copy()
            batch = originals.copy()
            for offset in range(0, workers, 4):
                batch[offset + 1] = batch[offset]
                expected[offset + 1] = expected[offset]
                batch[offset + 2] = payload(keys[offset + 2], invalid=True)
                expected[offset + 2] = None
            # Rotate the failure and duplicate positions across worker submissions.
            shift = wave % workers
            batch = batch[shift:] + batch[:shift]
            expected = expected[shift:] + expected[:shift]
            actual = list(pool.map(read, batch, timeout=20))
            assert actual == expected, (workers, wave)
            for offset in range(0, workers, 4):
                a = (offset - shift) % workers
                assert actual[a] is not actual[(a + 1) % workers]
                # A rejected payment must still parse when corrected.
                assert parse(originals[offset + 2]) == baseline[offset + 2]
