import asyncio
import importlib
from contextlib import contextmanager

import pytest
from fastapi import HTTPException

from core.sql_first import db as sql_db
from routes import portal_proveedores_repository_sql as portal_sql


XML = b'''<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
 xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" TipoDeComprobante="I"
 Version="4.0" Fecha="2026-12-08T10:00:00" SubTotal="100.00" Total="116.00"
 Moneda="MXN" TipoCambio="1" MetodoPago="PPD" FormaPago="99">
 <cfdi:Emisor Rfc="ABC010101AA1" Nombre="Proveedor Uno"/>
 <cfdi:Receptor Rfc="XYZ010101AA2" Nombre="Empresa Uno"/>
 <cfdi:Conceptos>
  <cfdi:Concepto Importe="100.00">
   <cfdi:Impuestos>
    <cfdi:Traslados>
     <cfdi:Traslado Base="100.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="16.00"/>
    </cfdi:Traslados>
   </cfdi:Impuestos>
  </cfdi:Concepto>
 </cfdi:Conceptos>
 <cfdi:Impuestos TotalImpuestosTrasladados="16.00">
  <cfdi:Traslados>
   <cfdi:Traslado Base="100.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="16.00"/>
  </cfdi:Traslados>
 </cfdi:Impuestos>
 <cfdi:Complemento><tfd:TimbreFiscalDigital UUID="12345678-1234-1234-1234-123456789012"/></cfdi:Complemento>
</cfdi:Comprobante>'''

CONTEXT = {
    "TipoContexto": "RECEPCION",
    "RecepcionCompraID": 91,
    "FolioRecepcion": "REC-91",
    "CompraID": 51,
    "OrdenCompraID": 41,
    "ProveedorID": 7,
    "EmpresaID": 3,
    "SucursalID": 5,
    "AlmacenID": 8,
    "UnidadNegocioID": "12345678-1234-1234-1234-123456789012",
    "SucursalFiscalID": 11,
    "RFC": "XYZ010101AA2",
    "RazonSocial": "Empresa Uno",
    "RegimenFiscal": "601",
}

OC_CONTEXT = {
    "TipoContexto": "ORDEN_COMPRA",
    "RecepcionCompraID": None,
    "FolioRecepcion": None,
    "CompraID": None,
    "OrdenCompraID": 41,
    "ProveedorID": 7,
    "EmpresaID": 3,
    "SucursalID": 5,
    "AlmacenID": 8,
    "UnidadNegocioID": "12345678-1234-1234-1234-123456789012",
    "SucursalFiscalID": 11,
    "RFC": "XYZ010101AA2",
    "RazonSocial": "Empresa Uno",
    "RegimenFiscal": "601",
}


class FakeUpload:
    def __init__(self, value, filename="factura.xml"):
        self.value = value
        self.filename = filename

    async def read(self, size=-1):
        return self.value if size is None or size < 0 else self.value[:size]


class FakeCursor:
    def __init__(self, *, existing=None, contexts=None, fail_relation=False, currency_exists=True):
        self.existing = existing
        self.contexts = contexts if contexts is not None else [CONTEXT]
        self.fail_relation = fail_relation
        self.currency_exists = currency_exists
        self.description = None
        self.rows = []
        self.rowcount = -1
        self.statements = []

    def execute(self, sql, params=()):
        statement = " ".join(str(sql).split())
        self.statements.append((statement, tuple(params or ())))
        self.rows = []
        self.description = None
        self.rowcount = -1
        if "FROM dbo.Compras_DocumentosFiscales" in statement and "WHERE UPPER(UUID) = %s" in statement:
            if self.existing:
                cols = (
                    "DocumentoFiscalID",
                    "ProveedorID",
                    "CompraID",
                    "RecepcionCompraID",
                    "HashXML",
                    "HashPDF",
                    "RutaXML",
                    "RutaPDF",
                    "Activo",
                )
                row = tuple(self.existing.get(key, 1 if key == "Activo" else None) for key in cols)
                self._set_rows(list(cols), [row])
        elif "FROM dbo.Compras_Recepciones r" in statement or "FROM dbo.Compras_Ordenes o" in statement:
            if len(self.contexts) == 1:
                context = self.contexts[0]
                self._set_rows(list(context), [tuple(context.values())])
            elif self.contexts:
                self._set_rows(list(self.contexts[0]), [tuple(row.values()) for row in self.contexts])
        elif "FROM dbo.Proveedor_Monedas" in statement:
            if self.currency_exists:
                self._set_rows(["MonedaID"], [(1,)])
        elif statement.startswith("INSERT INTO dbo.Compras_DocumentosFiscales ("):
            col_list = [col.strip() for col in statement.split("(", 1)[1].split(")", 1)[0].split(",")]
            assert "DocumentoFiscalID" not in col_list
            assert "EstatusDocumentoFiscalID" in col_list
            assert "OUTPUT INSERTED.DocumentoFiscalID" in statement
            self.rowcount = 1
            self._set_rows(["DocumentoFiscalID"], [(201,)])
        elif statement.startswith("UPDATE dbo.Compras_DocumentosFiscales"):
            self.rowcount = 1
        elif statement.startswith("INSERT INTO dbo.Compras_DocumentosFiscalesRelaciones ("):
            if self.fail_relation:
                raise RuntimeError("relation insert failed")
            self.rowcount = 1
        return self

    def _set_rows(self, columns, rows):
        self.description = [(column,) for column in columns]
        self.rows = list(rows)

    def fetchall(self):
        return list(self.rows)

    def close(self):
        pass


class FakeConnection:
    def __init__(self, cursor, profile):
        self.fake_cursor = cursor
        self.profile = profile
        self.committed = False
        self.rolled_back = False

    def cursor(self):
        return self.fake_cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


class ConnectionHarness:
    def __init__(self, cursor):
        self.cursor = cursor
        self.connections = []
        self.storage_calls = []

    @property
    def writer_connection(self):
        writers = [c for c in self.connections if c.profile == "writer"]
        return writers[-1] if writers else None

    @property
    def committed(self):
        return any(c.committed for c in self.connections)

    @property
    def rolled_back(self):
        return any(c.rolled_back for c in self.connections)


def _install_connection(monkeypatch, cursor):
    harness = ConnectionHarness(cursor)

    @contextmanager
    def connection_context(profile="default"):
        conn = FakeConnection(cursor, profile)
        harness.connections.append(conn)
        yield conn

    monkeypatch.setattr(sql_db, "sql_connection", connection_context)

    def fake_save(supplier_id, uuid_value, xml_bytes, pdf_bytes, xml_name, pdf_name):
        # Object Storage must NEVER be called while a writer transaction is already open.
        assert harness.writer_connection is None, "Object Storage must run outside writer SQL locks"
        harness.storage_calls.append((supplier_id, uuid_value, bool(pdf_bytes)))
        return {
            "RutaXML": f"obj://cfdi/{supplier_id}/{uuid_value}/xml",
            "RutaPDF": f"obj://cfdi/{supplier_id}/{uuid_value}/pdf" if pdf_bytes else None,
            "NombreArchivoXML": xml_name,
            "NombreArchivoPDF": pdf_name,
            "HashXML": portal_sql.hashlib.sha256(xml_bytes).hexdigest(),
            "HashPDF": portal_sql.hashlib.sha256(pdf_bytes).hexdigest() if pdf_bytes else None,
        }

    monkeypatch.setattr(portal_sql, "_save_cfdi_evidence", fake_save)
    return harness


def test_upload_inserts_document_and_relation_in_one_serializable_transaction(monkeypatch):
    cursor = FakeCursor()
    harness = _install_connection(monkeypatch, cursor)
    result = asyncio.run(
        portal_sql.upload_cfdi_document(
            FakeUpload(XML), None, {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
            recepcion_compra_id=91,
        )
    )

    assert result["financial_obligation_created"] is False
    assert result["invoice"]["documento_fiscal_id"] == 201
    assert result["invoice"]["impuesto_trasladado"] == "16.00"
    assert harness.writer_connection is not None
    assert harness.writer_connection.committed is True
    assert harness.writer_connection.rolled_back is False
    assert len(harness.storage_calls) == 1
    statements = [sql for sql, _ in cursor.statements]
    assert "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" in statements
    assert "BEGIN TRANSACTION" not in statements
    assert not any("MAX(DocumentoFiscalID)" in sql for sql in statements)
    assert any("UPDLOCK, HOLDLOCK" in sql and "WHERE UPPER(UUID) = %s" in sql for sql in statements)
    assert any("OUTPUT INSERTED.DocumentoFiscalID" in sql for sql in statements)
    assert any(sql.startswith("INSERT INTO dbo.Compras_DocumentosFiscalesRelaciones") for sql in statements)
    assert not any("Finanzas_CxP_Sync" in sql for sql in statements)


def test_existing_same_supplier_same_hash_links_receipt_without_duplicate_document(monkeypatch):
    xml_hash = portal_sql.hashlib.sha256(XML).hexdigest()
    existing = {
        "DocumentoFiscalID": 17, "ProveedorID": 7, "CompraID": 51,
        "RecepcionCompraID": 91, "HashXML": xml_hash, "HashPDF": None, "Activo": 1,
    }
    cursor = FakeCursor(existing=existing)
    harness = _install_connection(monkeypatch, cursor)
    result = asyncio.run(
        portal_sql.upload_cfdi_document(
            FakeUpload(XML), None, {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
            recepcion_compra_id=91,
        )
    )
    assert result["linked_existing"] is True
    assert result["financial_obligation_created"] is False
    assert result["invoice"]["documento_fiscal_id"] == 17
    assert harness.committed is True
    assert not any(sql.startswith("INSERT INTO dbo.Compras_DocumentosFiscales (") for sql, _ in cursor.statements)
    assert sum(sql.startswith("INSERT INTO dbo.Compras_DocumentosFiscalesRelaciones (") for sql, _ in cursor.statements) == 1


def test_existing_same_supplier_can_attach_pdf_when_hashpdf_was_null_and_rejects_mismatch(monkeypatch):
    xml_hash = portal_sql.hashlib.sha256(XML).hexdigest()
    existing_no_pdf = {
        "DocumentoFiscalID": 17, "ProveedorID": 7, "CompraID": 51,
        "RecepcionCompraID": 91, "HashXML": xml_hash, "HashPDF": None, "Activo": 1,
    }
    cursor = FakeCursor(existing=existing_no_pdf)
    harness = _install_connection(monkeypatch, cursor)
    result = asyncio.run(
        portal_sql.upload_cfdi_document(
            FakeUpload(XML), FakeUpload(b"%PDF-1.4 sample", "factura.pdf"),
            {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
            recepcion_compra_id=91,
        )
    )
    assert result["linked_existing"] is True
    assert harness.committed is True
    assert any("HashPDF = COALESCE(NULLIF(HashPDF, ''), %s)" in sql for sql, _ in cursor.statements)

    existing_other_pdf = {**existing_no_pdf, "HashPDF": "deadbeef" * 8}
    cursor2 = FakeCursor(existing=existing_other_pdf)
    harness2 = _install_connection(monkeypatch, cursor2)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            portal_sql.upload_cfdi_document(
                FakeUpload(XML), FakeUpload(b"%PDF-1.4 different", "factura.pdf"),
                {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
                recepcion_compra_id=91,
            )
        )
    assert exc.value.status_code == 409
    assert harness2.storage_calls == []
    assert harness2.writer_connection is None


def test_existing_uuid_from_another_supplier_fails_before_storage(monkeypatch):
    existing = {
        "DocumentoFiscalID": 17, "ProveedorID": 88, "CompraID": 51,
        "RecepcionCompraID": 91, "HashXML": "different", "HashPDF": None, "Activo": 1,
    }
    cursor = FakeCursor(existing=existing)
    harness = _install_connection(monkeypatch, cursor)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            portal_sql.upload_cfdi_document(
                FakeUpload(XML), None, {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
                recepcion_compra_id=91,
            )
        )
    assert exc.value.status_code == 409
    assert harness.storage_calls == []
    assert harness.writer_connection is None
    assert harness.committed is False
    assert not any(sql.startswith("INSERT ") for sql, _ in cursor.statements)


def test_inactive_existing_uuid_fails_closed_before_storage(monkeypatch):
    xml_hash = portal_sql.hashlib.sha256(XML).hexdigest()
    existing = {
        "DocumentoFiscalID": 17, "ProveedorID": 7, "CompraID": 51,
        "RecepcionCompraID": 91, "HashXML": xml_hash, "HashPDF": None, "Activo": 0,
    }
    cursor = FakeCursor(existing=existing)
    harness = _install_connection(monkeypatch, cursor)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            portal_sql.upload_cfdi_document(
                FakeUpload(XML), None, {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
                recepcion_compra_id=91,
            )
        )
    assert exc.value.status_code == 409
    assert harness.storage_calls == []
    assert harness.writer_connection is None


def test_ambiguous_fiscal_identity_fails_closed_with_regimen_fiscal(monkeypatch):
    cursor = FakeCursor(contexts=[CONTEXT, {**CONTEXT, "SucursalFiscalID": 12, "RegimenFiscal": "603"}])
    harness = _install_connection(monkeypatch, cursor)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            portal_sql.upload_cfdi_document(
                FakeUpload(XML), None, {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
                recepcion_compra_id=91,
            )
        )
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "FISCAL_IDENTITY_AMBIGUOUS"
    assert exc.value.detail["options"][0]["RegimenFiscal"] == "601"
    assert exc.value.detail["options"][1]["RegimenFiscal"] == "603"
    assert harness.storage_calls == []
    assert harness.writer_connection is None
    assert not any(sql.startswith("INSERT ") for sql, _ in cursor.statements)


def test_relation_failure_rolls_back_document_insert(monkeypatch):
    cursor = FakeCursor(fail_relation=True)
    harness = _install_connection(monkeypatch, cursor)
    with pytest.raises(RuntimeError, match="relation insert failed"):
        asyncio.run(
            portal_sql.upload_cfdi_document(
                FakeUpload(XML), None, {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
                recepcion_compra_id=91,
            )
        )
    assert harness.writer_connection is not None
    assert harness.writer_connection.committed is False
    assert harness.writer_connection.rolled_back is True


def test_missing_or_dual_context_and_wrong_issuer_are_rejected_before_sql(monkeypatch):
    cursor = FakeCursor()
    harness = _install_connection(monkeypatch, cursor)
    with pytest.raises(HTTPException) as no_context:
        asyncio.run(
            portal_sql.upload_cfdi_document(
                FakeUpload(XML), None, {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
            )
        )
    assert no_context.value.status_code == 422
    with pytest.raises(HTTPException) as dual_context:
        asyncio.run(
            portal_sql.upload_cfdi_document(
                FakeUpload(XML), None, {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
                recepcion_compra_id=91,
                orden_compra_id=41,
            )
        )
    assert dual_context.value.status_code == 422
    with pytest.raises(HTTPException) as wrong_issuer:
        asyncio.run(
            portal_sql.upload_cfdi_document(
                FakeUpload(XML), None, {"id": "7", "proveedor_id": 7, "rfc": "OTRORFC12345", "status": "approved"},
                recepcion_compra_id=91,
            )
        )
    assert wrong_issuer.value.status_code == 403
    assert cursor.statements == []
    assert harness.committed is False


def test_orden_compra_context_links_with_orden_compra_tipo_contexto(monkeypatch):
    cursor = FakeCursor(contexts=[OC_CONTEXT])
    harness = _install_connection(monkeypatch, cursor)
    result = asyncio.run(
        portal_sql.upload_cfdi_document(
            FakeUpload(XML), None, {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "approved"},
            orden_compra_id=41,
        )
    )
    assert result["financial_obligation_created"] is False
    assert harness.committed is True
    rel_inserts = [params for sql, params in cursor.statements if sql.startswith("INSERT INTO dbo.Compras_DocumentosFiscalesRelaciones (")]
    assert len(rel_inserts) == 1
    assert rel_inserts[0][1] == "ORDEN_COMPRA"
    assert rel_inserts[0][2] == "41"


def test_storage_key_is_tenant_scoped_and_content_addressed(monkeypatch):
    from core import object_storage

    calls = []

    def fake_put(path, data, content_type):
        calls.append((path, data, content_type))
        return {"path": path}

    monkeypatch.setattr(object_storage, "put_object", fake_put)
    evidence = portal_sql._save_cfdi_evidence(7, "12345678-1234-1234-1234-123456789012", XML, b"%PDF-test", "../invoice.xml", "../invoice.pdf")
    assert len(calls) == 2
    assert calls[0][0].startswith("cfdi/7/12345678123412341234123456789012/")
    assert calls[0][0].endswith("/documento.xml")
    assert calls[1][0].endswith(".pdf")
    assert evidence["NombreArchivoXML"] == "invoice.xml"
    assert evidence["NombreArchivoPDF"] == "invoice.pdf"


def test_object_storage_failure_is_fail_closed(monkeypatch):
    from core import object_storage

    monkeypatch.setattr(object_storage, "put_object", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("storage unavailable")))
    with pytest.raises(HTTPException) as exc:
        portal_sql._save_cfdi_evidence(7, "12345678-1234-1234-1234-123456789012", XML, None, "invoice.xml", None)
    assert exc.value.status_code == 503


def test_parser_rejects_doctype_external_entity_and_unstamped_xml():
    malicious = b'<!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4">&xxe;</cfdi:Comprobante>'
    with pytest.raises(HTTPException) as exc:
        portal_sql.parse_cfdi_xml(malicious)
    assert exc.value.status_code == 422

    unstamped = b'''<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" TipoDeComprobante="I"
 Version="4.0" Fecha="2026-12-08T10:00:00" SubTotal="100.00" Total="116.00"
 Moneda="MXN" UUID="12345678-1234-1234-1234-123456789012">
 <cfdi:Emisor Rfc="ABC010101AA1" Nombre="Proveedor Uno"/>
 <cfdi:Receptor Rfc="XYZ010101AA2" Nombre="Empresa Uno"/>
</cfdi:Comprobante>'''
    with pytest.raises(HTTPException) as unstamped_exc:
        portal_sql.parse_cfdi_xml(unstamped)
    assert unstamped_exc.value.status_code == 422


def test_parser_does_not_double_count_concept_and_root_taxes_and_handles_bom():
    parsed = portal_sql.parse_cfdi_xml(b"\xef\xbb\xbf" + XML)
    assert parsed["impuesto_trasladado"] == "16.00"
    assert parsed["impuesto_retenido"] == "0"


def test_parser_rejects_malformed_rfc_and_oversized_xml():
    invalid_rfc = XML.replace(b"ABC010101AA1", b"INVALID-RFC")
    with pytest.raises(HTTPException) as invalid:
        portal_sql.parse_cfdi_xml(invalid_rfc)
    assert invalid.value.status_code == 422
    with pytest.raises(HTTPException) as oversized:
        portal_sql.parse_cfdi_xml(b"x" * (5 * 1024 * 1024 + 1))
    assert oversized.value.status_code == 413


def test_non_approved_supplier_is_rejected_before_sql(monkeypatch):
    cursor = FakeCursor()
    harness = _install_connection(monkeypatch, cursor)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            portal_sql.upload_cfdi_document(
                FakeUpload(XML), None,
                {"id": "7", "proveedor_id": 7, "rfc": "ABC010101AA1", "status": "pending"},
                recepcion_compra_id=91,
            )
        )
    assert exc.value.status_code == 403
    assert cursor.statements == []
    assert harness.committed is False


def test_contexts_route_awaits_async_repository_and_enforces_approved_status(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "hermetic-only-jwt-secret")
    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "hermetic-test.local")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "HRLectura")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "hermetic-only-placeholder")
    portal_routes = importlib.import_module("routes.portal_proveedores")

    def fake_fetch_all(sql, params=()):
        if "FROM dbo.Compras_Recepciones" in sql:
            return [{"RecepcionCompraID": 91, "FolioRecepcion": "REC-91", "OrdenCompraID": None, "UnidadNegocioNombre": "ORIGEN"}]
        return [{"OrdenCompraID": 41, "FolioOrden": "OC-41", "UnidadNegocioNombre": "ORIGEN"}]

    monkeypatch.setattr(portal_sql, "_fetch_all", fake_fetch_all)

    contexts = asyncio.run(
        portal_routes.get_supplier_invoice_contexts(
            current_supplier={"id": "7", "status": "approved"},
        )
    )
    assert len(contexts) == 2
    assert contexts[0]["TipoContexto"] == "RECEPCION"
    assert contexts[0]["SinOC"] is True
    assert contexts[1]["TipoContexto"] == "ORDEN_COMPRA"

    with pytest.raises(HTTPException) as pending_exc:
        asyncio.run(
            portal_routes.get_supplier_invoice_contexts(
                current_supplier={"id": "7", "status": "pending"},
            )
        )
    assert pending_exc.value.status_code == 403
