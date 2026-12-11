"""Hermetic R3 contract, ACID atomicity, concurrency, SQL restart recovery, DG RBAC & security tests.

Covers all 12 V1.0 R3 requirements for Authorized Master Data Onboarding (Clientes & Proveedores):
1. Canonical reuse of CRMComercialService, CRM_ClientesSolicitudesAlta/Historial/Cliente_Catalogo & Proveedor_* tables.
2. Full ACID transactional atomicity with rollback on mid-operation failure.
3. Concurrency safety: sp_getapplock + UPDLOCK/HOLDLOCK folios (SOL-######) & IDENTITY-based supplier codes (PROV-######);
   ZERO COUNT(*)+1 and ZERO MAX(ProveedorID)+1 in production SQL; optimistic rowcount==1 conflict detection.
4. Exact SQL schema compliance: EstatusSolicitud <= 20 chars, Comentario <= 500 chars, Cliente_Catalogo.MonedaID,
   Proveedor_Integracion.ClaveExterna NOT NULL, dynamic Proveedor_Bancos catalog, exact SP signatures.
5. Persistent per-destination idempotency surviving full service restarts & mid-loop crashes.
6. Independent per-destination reconciliation (SoftRestaurant & ManagementPro): partial success, retry, completion.
7. Mandatory 4-stage workflow (Solicitante -> Auditor -> Correction/Resubmit -> Competent Authority / DG -> Engine).
8. Material modification invalidates prior Auditor validation & official SQL authorization.
9. Mandatory Director General accreditation for Proveedores via Gobierno_PersonaVinculo + Gobierno_PersonaEmpresaRol +
   Usuario_MatrizAutorizacion + RBAC SQL; rejects DIRECCION, ADMINISTRADOR & SUPERADMIN without DG accreditation.
10. Strict separation of duties (Solicitante != Auditor != Autorizador) & fail-closed executor/company scope.
11. Fiscal & banking document security: Banxico CLABE checksum, bank prefix validation, vault path/extension/SHA-256 guards,
    duplicate RFC/CLABE blocking, masked projections, and RBAC document access control.
12. Official Mis Tareas (Sistema_Tareas idempotency + obsolete task closure) & core.communications NotificationEvent.
"""
from __future__ import annotations

import copy
import json
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import MagicMock, patch

import pytest

from core.communications import ChannelType, NotificationEvent
from modules.agent_harness import sql_lab_metadata_policy as lab_policy
from modules.integrations_center.homologation import HomologationStatus
from modules.master_data_onboarding import (
    ActorAutenticadoSQL,
    AuthorityPolicyError,
    CANONICAL_TABLES_REUSED,
    CanonicalSQLAuthorityProvider,
    ConcurrencyConflictError,
    ContextoEscrituraExterna,
    CuentaBancariaProveedorAlta,
    DocumentoAdjuntoAlta,
    DuplicateMasterDataError,
    ESTADO_TO_CRM_SQL_ESTATUS,
    EstadoSolicitudAlta,
    NombramientoGobiernoCorporativo,
    ObservacionAuditoria,
    OnboardingWorkflowError,
    PayloadAltaCliente,
    PayloadAltaProveedor,
    PuenteNotificacionesOficial,
    RegistroMatrizAutorizacion,
    RepositorioAltasSQLCanonico,
    ServicioAltasAutorizadasV1,
    SistemaDestinoAlta,
    TipoAltaMaestra,
    construir_registro_adaptadores_v1,
    enmascarar_clabe,
    enmascarar_cuenta,
    enmascarar_ruta_documento,
    proyectar_expediente_seguro,
    validar_clabe_banxico,
    validar_ruta_documento_segura,
)
from modules.master_data_onboarding.authority_policy import (
    PERMISO_ALTA_AUDITAR,
    PERMISO_CLIENTE_AUTORIZAR,
    PERMISO_CLIENTE_SOLICITAR,
    PERMISO_DOCUMENTOS_SENSIBLES_VER,
    PERMISO_PROVEEDOR_AUTORIZAR_DG,
    PERMISO_PROVEEDOR_SOLICITAR,
    ROL_CORPORATIVO_DIRECTOR_GENERAL,
    TIPO_AUTORIZACION_CLIENTE_ALTA,
    TIPO_AUTORIZACION_PROVEEDOR_ALTA,
)
from tools.mirror_sync import worker_lifecycle_recovery as lifecycle

MODULE_DIR = Path(__file__).resolve().parents[1] / "modules" / "master_data_onboarding"
VALID_HASH = "a" * 64
VALID_HASH_2 = "c" * 64
VALID_R3_SHA = "b" * 64


def _make_valid_clabe(prefix17: str) -> str:
    """Compute valid 18-digit Banxico CLABE for deterministic testing."""
    assert len(prefix17) == 17 and prefix17.isdigit()
    weights = (3, 7, 1) * 6
    total = sum((int(prefix17[i]) * weights[i]) % 10 for i in range(17))
    check = (10 - (total % 10)) % 10
    return f"{prefix17}{check}"


VALID_CLABE_BBVA = _make_valid_clabe("01218000123456789")
VALID_CLABE_BBVA_2 = _make_valid_clabe("01218000987654321")
VALID_CLABE_BANAMEX = _make_valid_clabe("00218000123456789")


class _TransactionalSQLRunnerDouble:
    """ACID in-memory SQL test double — lives EXCLUSIVELY in backend/tests/."""

    def __init__(
        self,
        *,
        simulate_concurrency_conflict: bool = False,
        fail_applock: bool = False,
        fail_on_sql_substring: str | None = None,
    ) -> None:
        self._state: dict[str, Any] = {
            "crm_solicitudes": {},
            "crm_historial": [],
            "crm_cuentas": {},
            "clientes": {},
            "proveedores": {},
            "proveedor_docs": [],
            "proveedor_cuentas": [],
            "proveedor_integracion": [],
            "autorizaciones": {},
            "tareas": {},
            "cli_seq": 100,
            "prov_seq": 500,
            "auth_seq": 900,
            "integ_seq": 1,
        }
        self.applocks_acquired: list[str] = []
        self.executed_sql: list[str] = []
        self.commits: int = 0
        self.rollbacks: int = 0
        self.simulate_concurrency_conflict = simulate_concurrency_conflict
        self.fail_applock = fail_applock
        self.fail_on_sql_substring = fail_on_sql_substring

        # Non-default catalog IDs prove ZERO hardcoded numeric IDs in production code
        self.cat_sistemas = [
            {"SistemaID": 22, "Descripcion": "MPRO"},
            {"SistemaID": 33, "Descripcion": "SOFTRESTAURANT"},
        ]
        self.cat_estatus_prov = [
            {"EstatusProveedorID": 11, "Descripcion": "ACTIVO"},
            {"EstatusProveedorID": 44, "Descripcion": "EN REVISION"},
        ]
        self.cat_estatus_sync = [
            {"EstatusSincronizacionID": 101, "Descripcion": "PENDIENTE"},
            {"EstatusSincronizacionID": 202, "Descripcion": "OK"},
            {"EstatusSincronizacionID": 303, "Descripcion": "ERROR"},
        ]
        self.cat_monedas = [
            {"MonedaID": 7, "ClaveMoneda": "MXN"},
            {"MonedaID": 8, "ClaveMoneda": "USD"},
        ]
        self.cat_regimenes = [{"RegimenFiscalID": 61, "ClaveSAT": "601"}]
        self.cat_tipos_prov = [{"TipoProveedorID": 71, "Descripcion": "INSUMOS"}]
        self.cat_tipos_doc = [
            {"TipoDocumentoID": 81, "Descripcion": "CONSTANCIA DE SITUACION FISCAL", "EsObligatorio": True},
            {"TipoDocumentoID": 82, "Descripcion": "CARATULA BANCARIA", "EsObligatorio": True},
            {"TipoDocumentoID": 83, "Descripcion": "ACTA CONSTITUTIVA", "EsObligatorio": False},
        ]
        self.cat_bancos = [
            {"BancoID": 91, "ClaveBanco": "012", "NombreBanco": "BBVA MEXICO"},
            {"BancoID": 92, "ClaveBanco": "002", "NombreBanco": "CITIBANAMEX"},
        ]

    @property
    def crm_solicitudes(self):
        return self._state["crm_solicitudes"]

    @property
    def crm_historial(self):
        return self._state["crm_historial"]

    @property
    def clientes(self):
        return self._state["clientes"]

    @property
    def proveedores(self):
        return self._state["proveedores"]

    @property
    def proveedor_docs(self):
        return self._state["proveedor_docs"]

    @property
    def proveedor_cuentas(self):
        return self._state["proveedor_cuentas"]

    @property
    def proveedor_integracion(self):
        return self._state["proveedor_integracion"]

    @property
    def autorizaciones(self):
        return self._state["autorizaciones"]

    @property
    def tareas(self):
        return self._state["tareas"]

    @contextmanager
    def transaction(self) -> Iterator["_TransactionalSQLRunnerDouble"]:
        snapshot = copy.deepcopy(self._state)
        try:
            yield self
            self.commits += 1
        except Exception:
            self._state = snapshot
            self.rollbacks += 1
            raise

    def _maybe_inject_failure(self, sql: str) -> None:
        if self.fail_on_sql_substring and self.fail_on_sql_substring in sql:
            raise RuntimeError(f"INJECTED_SQL_FAILURE:{self.fail_on_sql_substring}")

    def fetch_all(self, sql: str, params=()) -> list[dict[str, Any]]:
        s = sql.strip()
        self.executed_sql.append(s)
        self._maybe_inject_failure(s)

        if "EXEC @lock_res = sp_getapplock" in s:
            self.applocks_acquired.append(str(params[0]))
            return [{"lock_result": -1 if self.fail_applock else 0}]

        if "FROM dbo.Proveedor_SistemasIntegracion" in s:
            return list(self.cat_sistemas)
        if "FROM dbo.Proveedor_EstatusProveedor" in s:
            return list(self.cat_estatus_prov)
        if "FROM dbo.Proveedor_EstatusSincronizacion" in s:
            return list(self.cat_estatus_sync)
        if "FROM dbo.Proveedor_Monedas" in s:
            return list(self.cat_monedas)
        if "FROM dbo.Proveedor_RegimenFiscal" in s:
            return list(self.cat_regimenes)
        if "FROM dbo.Proveedor_TipoProveedor" in s:
            return list(self.cat_tipos_prov)
        if "FROM dbo.Proveedor_TipoDocumento" in s:
            return list(self.cat_tipos_doc)
        if "FROM dbo.Proveedor_Bancos" in s:
            return list(self.cat_bancos)

        if "MAX(TRY_CAST(SUBSTRING(FolioSolicitud" in s:
            emp = str(params[0])
            nums = []
            for row in self.crm_solicitudes.values():
                if row["EmpresaID"] == emp and str(row["FolioSolicitud"]).startswith("SOL-"):
                    try:
                        nums.append(int(str(row["FolioSolicitud"])[4:]))
                    except ValueError:
                        pass
            return [{"next_seq": (max(nums) if nums else 0) + 1}]

        if "FROM dbo.Cliente_Catalogo" in s and "UPPER(RFC)" in s:
            rfc = str(params[0]).upper()
            return [dict(c) for c in self.clientes.values() if c["RFC"].upper() == rfc and c.get("Activo", 1) == 1]

        if "SELECT TOP 1 SolicitudID, FolioSolicitud, EstatusSolicitud FROM dbo.CRM_ClientesSolicitudesAlta" in s:
            emp, rfc = str(params[0]), str(params[1]).upper()
            excl = str(params[2]) if len(params) >= 3 else None
            out = []
            for row in self.crm_solicitudes.values():
                if row["EmpresaID"] == emp and row["RFC"].upper() == rfc and row["Activo"] == 1:
                    if row["EstatusSolicitud"] not in ("RECHAZADA", "CANCELADA"):
                        if excl is None or row["SolicitudID"] != excl:
                            out.append(dict(row))
            return out[:1]

        if "SELECT SolicitudID, EmpresaID, SucursalID, FolioSolicitud" in s and "FROM dbo.CRM_ClientesSolicitudesAlta" in s:
            row = self.crm_solicitudes.get(str(params[0]))
            return [dict(row)] if row and row.get("Activo", 1) == 1 else []

        if "INSERT INTO dbo.Cliente_Catalogo" in s:
            # Verify MonedaID is dynamically supplied (index 5)
            assert isinstance(params[5], int) and params[5] in {7, 8}
            self._state["cli_seq"] += 1
            cid = self._state["cli_seq"]
            self.clientes[cid] = {
                "ClienteID": cid,
                "CodigoCliente": params[0],
                "RFC": str(params[1]).upper(),
                "RazonSocial": params[2],
                "MonedaID": params[5],
                "Activo": 1,
            }
            return [{"ClienteID": cid}]

        if "SELECT TOP 1 ProveedorID, CodigoProveedor FROM dbo.Proveedor_Catalogo" in s:
            rfc = str(params[0]).upper()
            excl = int(params[1]) if len(params) >= 2 else None
            out = []
            for p in self.proveedores.values():
                if p["RFC"].upper() == rfc and p["Activo"] == 1 and (excl is None or p["ProveedorID"] != excl):
                    out.append(dict(p))
            return out[:1]

        if "SELECT TOP 1 ProveedorID FROM dbo.Proveedor_CuentasBancarias" in s:
            clabe = str(params[0])
            excl = int(params[1]) if len(params) >= 2 else None
            out = []
            for c in self.proveedor_cuentas:
                if c["CLABE"] == clabe and c["Activa"] == 1 and (excl is None or c["ProveedorID"] != excl):
                    out.append({"ProveedorID": c["ProveedorID"]})
            return out[:1]

        if "INSERT INTO dbo.Proveedor_Catalogo" in s:
            self._state["prov_seq"] += 1
            pid = self._state["prov_seq"]
            self.proveedores[pid] = {
                "ProveedorID": pid,
                "CodigoProveedor": params[0],
                "RFC": str(params[1]).upper(),
                "CURP": params[2],
                "RazonSocial": params[3],
                "NombreComercial": params[4],
                "TipoPersona": params[5],
                "RegimenFiscalID": params[6],
                "TipoProveedorID": params[7],
                "EstatusProveedorID": params[8],
                "DiasCredito": params[9],
                "LimiteCredito": params[10],
                "MonedaID": params[11],
                "EmailPrincipal": params[12],
                "TelefonoPrincipal": params[13],
                "Ciudad": params[14],
                "Estado": params[15],
                "Pais": params[16],
                "CodigoPostal": params[17],
                "Activo": 1,
            }
            return [{"ProveedorID": pid}]

        if "SELECT ProveedorID, CodigoProveedor, RFC, CURP" in s and "FROM dbo.Proveedor_Catalogo" in s:
            p = self.proveedores.get(int(params[0]))
            return [dict(p)] if p and p.get("Activo", 1) == 1 else []

        if "FROM dbo.Proveedor_Documentos d" in s:
            pid = int(params[0])
            td_map = {r["TipoDocumentoID"]: r["Descripcion"] for r in self.cat_tipos_doc}
            return [
                {
                    "TipoDocumentoID": d["TipoDocumentoID"],
                    "TipoDocDesc": td_map[d["TipoDocumentoID"]],
                    "NombreArchivo": d["NombreArchivo"],
                    "RutaArchivo": d["RutaArchivo"],
                    "FechaEmision": d["FechaEmision"],
                    "FechaVencimiento": d["FechaVencimiento"],
                    "HashArchivo": d["HashArchivo"],
                    "TamanoBytes": d["TamanoBytes"],
                }
                for d in self.proveedor_docs
                if d["ProveedorID"] == pid and d["Activo"] == 1 and d["Vigente"] == 1
            ]

        if "FROM dbo.Proveedor_CuentasBancarias c" in s:
            pid = int(params[0])
            b_map = {r["BancoID"]: r["ClaveBanco"] for r in self.cat_bancos}
            m_map = {r["MonedaID"]: r["ClaveMoneda"] for r in self.cat_monedas}
            return [
                {
                    "BancoID": c["BancoID"],
                    "ClaveBanco": b_map.get(c["BancoID"], ""),
                    "ClaveMoneda": m_map[c["MonedaID"]],
                    "TitularCuenta": c["TitularCuenta"],
                    "RFC_Titular": c["RFC_Titular"],
                    "Cuenta": c["Cuenta"],
                    "CLABE": c["CLABE"],
                    "EsPrincipal": c["EsPrincipal"],
                }
                for c in self.proveedor_cuentas
                if c["ProveedorID"] == pid and c["Activa"] == 1
            ]

        if "SELECT IntegracionID FROM dbo.Proveedor_Integracion" in s:
            pid, sid = int(params[0]), int(params[1])
            return [dict(r) for r in self.proveedor_integracion if r["ProveedorID"] == pid and r["SistemaID"] == sid and r["Activo"] == 1]

        if "FROM dbo.Proveedor_Integracion pi" in s:
            pid = int(params[0])
            s_map = {r["SistemaID"]: r["Descripcion"] for r in self.cat_sistemas}
            es_map = {r["EstatusSincronizacionID"]: r["Descripcion"] for r in self.cat_estatus_sync}
            return [
                {
                    "IntegracionID": r["IntegracionID"],
                    "ProveedorID": r["ProveedorID"],
                    "SistemaID": r["SistemaID"],
                    "SistemaDesc": s_map[r["SistemaID"]],
                    "ClaveExterna": r["ClaveExterna"],
                    "EstatusSincronizacionID": r["EstatusSincronizacionID"],
                    "EstatusSyncDesc": es_map[r["EstatusSincronizacionID"]],
                    "MensajeError": r["MensajeError"],
                }
                for r in self.proveedor_integracion
                if r["ProveedorID"] == pid and r["Activo"] == 1
            ]

        if "EXEC dbo.sp_Usuario_CrearAutorizacion" in s:
            # Verify exact canonical SP parameter names
            for required_param in (
                "@FolioAutorizacion=",
                "@TipoAutorizacionCodigo=",
                "@EntidadNombre=",
                "@EntidadID=",
                "@FolioReferencia=",
                "@UsuarioSolicitanteID=",
                "@Justificacion=",
                "@UnidadNegocioID=",
                "@AutorizacionID=",
            ):
                assert required_param in s, f"Missing SP param {required_param}"
            self._state["auth_seq"] += 1
            aid = self._state["auth_seq"]
            row = {
                "AutorizacionID": aid,
                "FolioAutorizacion": str(params[0]),
                "TipoAutorizacionCodigo": str(params[1]),
                "EntidadNombre": str(params[2]),
                "EntidadID": str(params[3]),
                "FolioReferencia": str(params[4]),
                "UsuarioSolicitanteID": int(params[5]),
                "Justificacion": str(params[8]),
                "UnidadNegocioID": params[9],
                "EstatusAutorizacion": "PENDIENTE",
                "ComentariosResolucionFinal": None,
                "Activo": 1,
            }
            self.autorizaciones[aid] = row
            return [{"AutorizacionID": aid, "FolioAutorizacion": row["FolioAutorizacion"]}]

        if "EXEC dbo.sp_Usuario_ResolverAutorizacion" in s:
            for required_param in ("@AutorizacionID=", "@UsuarioAutorizadorID=", "@Resultado=", "@Comentarios="):
                assert required_param in s, f"Missing SP param {required_param}"
            aid = int(params[0])
            row = self.autorizaciones[aid]
            row["EstatusAutorizacion"] = str(params[2]).upper()
            row["ComentariosResolucionFinal"] = str(params[3])
            return [dict(row)]

        if "FROM dbo.Usuario_Autorizaciones" in s:
            aid = int(params[0])
            row = self.autorizaciones.get(aid)
            if row and row["EntidadNombre"] == str(params[1]) and row["EntidadID"] == str(params[2]):
                return [dict(row)]
            return []

        if "SELECT TOP 1 MetadataJSON FROM dbo.Sistema_Tareas" in s:
            row = self.tareas.get(str(params[0]))
            return [{"MetadataJSON": row["MetadataJSON"]}] if row else []

        return []

    def execute(self, sql: str, params=()) -> int:
        s = sql.strip()
        self.executed_sql.append(s)
        self._maybe_inject_failure(s)

        if "INSERT INTO dbo.CRM_ClientesSolicitudesAlta " in s:
            est = str(params[30])
            assert len(est) <= 20, f"EstatusSolicitud exceeds NVARCHAR(20): {est}"
            self.crm_solicitudes[str(params[0])] = {
                "SolicitudID": str(params[0]),
                "EmpresaID": str(params[1]),
                "SucursalID": params[2],
                "FolioSolicitud": str(params[3]),
                "NombreComercial": params[5],
                "RazonSocial": params[6],
                "RFC": str(params[7]).upper(),
                "ObservacionesSolicitante": params[29],
                "EstatusSolicitud": est,
                "ClienteIDGenerado": None,
                "Activo": 1,
            }
            return 1

        if "INSERT INTO dbo.CRM_ClientesSolicitudesAltaHistorial" in s:
            ant, nvo, com = params[1], params[2], str(params[3])
            if ant is not None:
                assert len(str(ant)) <= 20
            assert len(str(nvo)) <= 20
            assert len(com) <= 500
            self.crm_historial.append({
                "SolicitudID": params[0],
                "EstatusAnterior": ant,
                "EstatusNuevo": nvo,
                "Comentario": com,
            })
            return 1

        if "UPDATE dbo.CRM_ClientesSolicitudesAlta SET ObservacionesSolicitante = %s" in s:
            if self.simulate_concurrency_conflict:
                return 0
            meta_obs, _, sid, expected = params
            row = self.crm_solicitudes.get(str(sid))
            if not row or row["EstatusSolicitud"] != expected or row["Activo"] != 1:
                return 0
            row["ObservacionesSolicitante"] = meta_obs
            return 1

        if "UPDATE dbo.CRM_ClientesSolicitudesAlta SET" in s:
            if self.simulate_concurrency_conflict:
                return 0
            sid, expected = str(params[-2]), str(params[-1])
            row = self.crm_solicitudes.get(sid)
            if not row or row["EstatusSolicitud"] != expected or row["Activo"] != 1:
                return 0
            est_new = str(params[0])
            assert len(est_new) <= 20, f"EstatusSolicitud exceeds NVARCHAR(20): {est_new}"
            row["EstatusSolicitud"] = est_new
            row["ObservacionesSolicitante"] = params[1]
            if "ClienteIDGenerado = %s" in s:
                # Find ClienteIDGenerado parameter dynamically
                m = re.search(r"SET (.+) WHERE ", s)
                set_parts = [p.strip() for p in m.group(1).split(",")]
                p_idx = 0
                for part in set_parts:
                    if "%s" in part:
                        if part.startswith("ClienteIDGenerado"):
                            row["ClienteIDGenerado"] = int(params[p_idx])
                        elif part.startswith("RFC ="):
                            row["RFC"] = str(params[p_idx]).upper()
                        elif part.startswith("RazonSocial ="):
                            row["RazonSocial"] = params[p_idx]
                        elif part.startswith("NombreComercial ="):
                            row["NombreComercial"] = params[p_idx]
                        p_idx += 1
            return 1

        if "UPDATE dbo.CRM_Cuentas" in s:
            self._state["crm_cuentas"][str(params[4])] = {
                "ClienteID": int(params[0]),
                "RazonSocialSnapshot": params[1],
                "RFCSnapshot": params[2],
            }
            return 1

        if "UPDATE dbo.Proveedor_Catalogo SET CodigoProveedor = %s" in s:
            codigo, pid, temp = params
            p = self.proveedores.get(int(pid))
            if not p or p["CodigoProveedor"] != temp:
                return 0
            p["CodigoProveedor"] = codigo
            return 1

        if "UPDATE dbo.Proveedor_Catalogo SET RFC = %s" in s:
            pid = int(params[17])
            p = self.proveedores.get(pid)
            if not p or p["Activo"] != 1:
                return 0
            p.update({
                "RFC": str(params[0]).upper(),
                "CURP": params[1],
                "RazonSocial": params[2],
                "NombreComercial": params[3],
                "TipoPersona": params[4],
                "RegimenFiscalID": params[5],
                "TipoProveedorID": params[6],
                "EstatusProveedorID": params[7],
                "DiasCredito": params[8],
                "LimiteCredito": params[9],
                "MonedaID": params[10],
                "EmailPrincipal": params[11],
                "TelefonoPrincipal": params[12],
                "Ciudad": params[13],
                "Estado": params[14],
                "Pais": params[15],
                "CodigoPostal": params[16],
            })
            return 1

        if "UPDATE dbo.Proveedor_Catalogo SET EstatusProveedorID = %s" in s:
            if self.simulate_concurrency_conflict:
                return 0
            est_new, pid, est_a, est_b = int(params[0]), int(params[1]), int(params[2]), int(params[3])
            p = self.proveedores.get(pid)
            if not p or p["EstatusProveedorID"] not in (est_a, est_b):
                return 0
            p["EstatusProveedorID"] = est_new
            return 1

        if "UPDATE dbo.Proveedor_Documentos SET Vigente = 0, Activo = 0" in s:
            pid = int(params[0])
            cnt = 0
            for d in self.proveedor_docs:
                if d["ProveedorID"] == pid and d["Activo"] == 1:
                    d["Vigente"] = 0
                    d["Activo"] = 0
                    cnt += 1
            return cnt

        if "UPDATE dbo.Proveedor_CuentasBancarias SET Activa = 0" in s:
            pid = int(params[0])
            cnt = 0
            for c in self.proveedor_cuentas:
                if c["ProveedorID"] == pid and c["Activa"] == 1:
                    c["Activa"] = 0
                    cnt += 1
            return cnt

        if "INSERT INTO dbo.Proveedor_Documentos" in s:
            self.proveedor_docs.append({
                "ProveedorID": int(params[0]),
                "TipoDocumentoID": int(params[1]),
                "NombreArchivo": params[2],
                "RutaArchivo": params[4],
                "ExtensionArchivo": params[5],
                "TamanoBytes": params[6],
                "FechaEmision": params[7],
                "FechaVencimiento": params[8],
                "Vigente": 1,
                "Activo": 1,
                "UsuarioCarga": params[9],
                "HashArchivo": params[10],
            })
            return 1

        if "INSERT INTO dbo.Proveedor_CuentasBancarias" in s:
            self.proveedor_cuentas.append({
                "ProveedorID": int(params[0]),
                "BancoID": int(params[1]),
                "MonedaID": int(params[2]),
                "TitularCuenta": params[3],
                "RFC_Titular": params[4],
                "Cuenta": params[5],
                "CLABE": params[6],
                "EsPrincipal": int(params[7]),
                "Activa": 1,
            })
            return 1

        if "INSERT INTO dbo.Proveedor_Integracion" in s:
            clave = params[2]
            assert clave is not None and str(clave).strip() != "", "ClaveExterna is NOT NULL in SQL schema!"
            iid = self._state["integ_seq"]
            self._state["integ_seq"] += 1
            self.proveedor_integracion.append({
                "IntegracionID": iid,
                "ProveedorID": int(params[0]),
                "SistemaID": int(params[1]),
                "ClaveExterna": str(clave),
                "EstatusSincronizacionID": int(params[3]),
                "MensajeError": params[4],
                "Activo": 1,
            })
            return 1

        if "UPDATE dbo.Proveedor_Integracion" in s:
            clave, estatus_id, msg, iid = params
            assert clave is not None and str(clave).strip() != "", "ClaveExterna is NOT NULL in SQL schema!"
            for r in self.proveedor_integracion:
                if r["IntegracionID"] == int(iid):
                    r["ClaveExterna"] = str(clave)
                    r["EstatusSincronizacionID"] = int(estatus_id)
                    r["MensajeError"] = msg
                    return 1
            return 0

        if "UPDATE dbo.Usuario_Autorizaciones SET EstatusAutorizacion = 'CANCELADA'" in s:
            motivo, ent_nom, ent_id = params
            cnt = 0
            for a in self.autorizaciones.values():
                if a["EntidadNombre"] == ent_nom and a["EntidadID"] == ent_id and a["Activo"] == 1:
                    a["EstatusAutorizacion"] = "CANCELADA"
                    a["Activo"] = 0
                    a["ComentariosResolucionFinal"] = motivo
                    cnt += 1
            return cnt

        if "IF NOT EXISTS (SELECT 1 FROM dbo.Sistema_Tareas" in s:
            codigo = str(params[0])
            if codigo not in self.tareas:
                self.tareas[codigo] = {
                    "CodigoTarea": codigo,
                    "TipoTarea": params[2],
                    "EstadoTarea": "PENDIENTE",
                    "TituloTarea": params[3],
                    "Descripcion": params[4],
                    "Modulo": params[5],
                    "EntidadTipo": params[6],
                    "EntidadID": params[7],
                    "MetadataJSON": params[9],
                }
                return 1
            return 0

        if "UPDATE dbo.Sistema_Tareas SET MetadataJSON = %s" in s:
            meta, desc, codigo = params
            if codigo in self.tareas:
                self.tareas[codigo]["MetadataJSON"] = meta
                self.tareas[codigo]["Descripcion"] = desc
                return 1
            return 0

        if "INSERT INTO dbo.Sistema_Tareas" in s and "CHECKPOINT_ESTADO_ALTA" in s:
            codigo = str(params[0])
            self.tareas[codigo] = {
                "CodigoTarea": codigo,
                "TipoTarea": "CHECKPOINT_ESTADO_ALTA",
                "EstadoTarea": "CERRADA",
                "TituloTarea": params[1],
                "Descripcion": params[2],
                "Modulo": "MASTER_DATA_ONBOARDING",
                "EntidadTipo": "Proveedor_Catalogo",
                "EntidadID": params[3],
                "MetadataJSON": params[5],
            }
            return 1

        if "UPDATE dbo.Sistema_Tareas SET EstadoTarea = 'CANCELADA'" in s:
            codigo = str(params[0])
            row = self.tareas.get(codigo)
            if row and row["EstadoTarea"] == "PENDIENTE":
                row["EstadoTarea"] = "CANCELADA"
                return 1
            return 0

        return 1


class _StubAuthorityProvider:
    def __init__(self, *, matrix=None, nombramientos=None) -> None:
        self.matrix = list(matrix or [])
        self.nombramientos = list(nombramientos or [])

    def obtener_registros_matriz(self, *, codigo_tipo_autorizacion: str, empresa_id: str):
        return [m for m in self.matrix if m.codigo_tipo_autorizacion == codigo_tipo_autorizacion]

    def obtener_nombramientos_gobierno(self, *, usuario_id: int, empresa_id: str):
        return [n for n in self.nombramientos if n.usuario_id == usuario_id and n.empresa_id == empresa_id]


class _FakeExternalExecutor:
    def __init__(
        self,
        *,
        fail_systems: set[SistemaDestinoAlta] | None = None,
        crash_systems: set[SistemaDestinoAlta] | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail_systems = set(fail_systems or ())
        self.crash_systems = set(crash_systems or ())

    def ejecutar_alta_atomica(self, **kwargs):
        self.calls.append(kwargs)
        sis = kwargs["sistema"]
        if sis in self.crash_systems:
            raise ConnectionError(f"SIMULATED_MID_EXECUTION_CRASH:{sis.value}")
        if sis in self.fail_systems:
            return {"clave_externa": "", "verificado_post_escritura": False}
        prefix = "SR" if sis == SistemaDestinoAlta.SOFTRESTAURANT else "MPRO"
        return {
            "clave_externa": f"{prefix}-{kwargs['tipo_alta'].value[:3]}-{len(self.calls):04d}",
            "verificado_post_escritura": True,
            "evidencia_before_after": {"before": None, "after": kwargs["payload_mapeado"]},
        }


def _actors(emp="EMP-01"):
    solicitante = ActorAutenticadoSQL(
        usuario_id=11,
        email="solicitante@edarsa.com.mx",
        empresas_autorizadas=(emp,),
        roles_codigos=("COMPRAS",),
        permisos_sql=(PERMISO_CLIENTE_SOLICITAR, PERMISO_PROVEEDOR_SOLICITAR),
    )
    auditor = ActorAutenticadoSQL(
        usuario_id=22,
        email="auditor@edarsa.com.mx",
        empresas_autorizadas=(emp,),
        roles_codigos=("AUDITOR",),
        permisos_sql=(PERMISO_ALTA_AUDITAR,),
    )
    auth_cliente = ActorAutenticadoSQL(
        usuario_id=33,
        email="gerente.comercial@edarsa.com.mx",
        empresas_autorizadas=(emp,),
        roles_codigos=("GERENCIA_COMERCIAL",),
        permisos_sql=(PERMISO_CLIENTE_AUTORIZAR,),
    )
    direccion_no_dg = ActorAutenticadoSQL(
        usuario_id=44,
        email="direccion@edarsa.com.mx",
        empresas_autorizadas=(emp,),
        roles_codigos=("DIRECCION",),
        permisos_sql=(PERMISO_PROVEEDOR_AUTORIZAR_DG,),
    )
    superadmin_no_dg = ActorAutenticadoSQL(
        usuario_id=45,
        email="superadmin@edarsa.com.mx",
        empresas_autorizadas=(emp,),
        roles_codigos=("SUPERADMIN", "ADMINISTRADOR"),
        permisos_sql=(PERMISO_PROVEEDOR_AUTORIZAR_DG,),
    )
    dg_acreditado = ActorAutenticadoSQL(
        usuario_id=55,
        email="dg@edarsa.com.mx",
        empresas_autorizadas=(emp,),
        roles_codigos=(ROL_CORPORATIVO_DIRECTOR_GENERAL,),
        permisos_sql=(PERMISO_PROVEEDOR_AUTORIZAR_DG,),
    )
    return solicitante, auditor, auth_cliente, direccion_no_dg, superadmin_no_dg, dg_acreditado


def _authority(emp="EMP-01", dg_uid=55, *, dg_vigente_hasta="2099-12-31", dg_facultades="Autorizacion definitiva de proveedores"):
    return _StubAuthorityProvider(
        matrix=[
            RegistroMatrizAutorizacion(
                matriz_autorizacion_id=101,
                codigo_tipo_autorizacion=TIPO_AUTORIZACION_CLIENTE_ALTA,
                nivel_autorizacion=1,
                rol_id=10,
                rol_codigo="GERENCIA_COMERCIAL",
                usuario_id=None,
                empresa_id=emp,
            ),
            RegistroMatrizAutorizacion(
                matriz_autorizacion_id=202,
                codigo_tipo_autorizacion=TIPO_AUTORIZACION_PROVEEDOR_ALTA,
                nivel_autorizacion=1,
                rol_id=20,
                rol_codigo=ROL_CORPORATIVO_DIRECTOR_GENERAL,
                usuario_id=dg_uid,
                empresa_id=emp,
                facultad_director_general_acreditada=True,
            ),
        ],
        nombramientos=[
            NombramientoGobiernoCorporativo(
                persona_empresa_rol_id=777,
                usuario_id=dg_uid,
                empresa_id=emp,
                rol_corporativo_codigo=ROL_CORPORATIVO_DIRECTOR_GENERAL,
                facultades=dg_facultades,
                vigente_desde="2025-01-01",
                vigente_hasta=dg_vigente_hasta,
                activo=True,
                requiere_facultades=True,
            ),
        ],
    )


def _payload_cliente(rfc="XAXX010101000", razon="CLIENTE DEMO SA DE CV", cuenta_crm_id=None):
    return PayloadAltaCliente(
        rfc=rfc,
        razon_social=razon,
        nombre_comercial="CLIENTE DEMO",
        clave_moneda="MXN",
        regimen_fiscal="601",
        uso_cfdi="G03",
        email_facturacion="facturacion@demo.mx",
        telefono_facturacion="9991234567",
        codigo_postal="97000",
        ciudad="MERIDA",
        estado="YUCATAN",
        cuenta_crm_id=cuenta_crm_id,
        documentos=(
            DocumentoAdjuntoAlta(
                tipo_documento_descripcion="CONSTANCIA DE SITUACION FISCAL",
                nombre_archivo="csf_cliente.pdf",
                ruta_archivo="/vault/clientes/csf_cliente.pdf",
                hash_archivo=VALID_HASH,
            ),
        ),
    )


def _payload_proveedor(
    rfc="PRO250101ABC",
    razon="PROVEEDOR INSUMOS SA DE CV",
    clabe=VALID_CLABE_BBVA,
    clave_banco="012",
    docs=None,
):
    default_docs = (
        DocumentoAdjuntoAlta(
            tipo_documento_descripcion="CONSTANCIA DE SITUACION FISCAL",
            nombre_archivo="csf_prov.pdf",
            ruta_archivo="/vault/proveedores/csf_prov.pdf",
            hash_archivo=VALID_HASH,
        ),
        DocumentoAdjuntoAlta(
            tipo_documento_descripcion="CARATULA BANCARIA",
            nombre_archivo="caratula_bbva.pdf",
            ruta_archivo="/vault/proveedores/caratula_bbva.pdf",
            hash_archivo=VALID_HASH_2,
        ),
    )
    return PayloadAltaProveedor(
        rfc=rfc,
        razon_social=razon,
        nombre_comercial="PROVEEDOR INSUMOS",
        clave_regimen_fiscal_sat="601",
        tipo_proveedor_descripcion="INSUMOS",
        clave_moneda="MXN",
        dias_credito=30,
        limite_credito=250000.0,
        email_principal="pagos@proveedor.mx",
        telefono_principal="9999887766",
        ciudad="MERIDA",
        estado="YUCATAN",
        codigo_postal="97100",
        cuentas_bancarias=(
            CuentaBancariaProveedorAlta(
                clave_banco=clave_banco,
                clave_moneda="MXN",
                titular_cuenta=razon,
                rfc_titular=rfc,
                cuenta="0123456789",
                clabe=clabe,
                es_principal=True,
            ),
        ),
        documentos=default_docs if docs is None else docs,
    )


def _accredited_ctx(tmp_path: Path, *, family: str, version_hash: str, dominio: str):
    now = datetime.now(timezone.utc)
    auth_id = f"GO-LAB-{family}-R3"
    att_id = f"ATT-{family}-001"
    server_id = "d8425038-5e57-42d9-8f3a-62e287888874" if family == "SOFTRESTAURANT" else "11111111-2222-3333-4444-555555555555"
    expected_server = "lab-sql-isolated.internal"
    expected_db = "softrestaurant12_lab" if family == "SOFTRESTAURANT" else "mpro_lab_isolated"
    issued = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    expires = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    dba_email = "dba@edarsa.com.mx"

    binding = lab_policy.compute_lab_attestation_binding_sha256(
        attestation_id=att_id,
        authorization_ref=auth_id,
        server_id=server_id,
        system_family=family,
        expected_server_name=expected_server,
        expected_database=expected_db,
        expected_login=lab_policy.CANONICAL_READONLY_LOGIN,
        attested_by=dba_email,
        issued_at_utc=issued,
        expires_at_utc=expires,
    )
    att = lab_policy.LabIsolationAttestation(
        attestation_id=att_id,
        authorization_ref=auth_id,
        server_id=server_id,
        system_family=family,
        expected_server_name=expected_server,
        expected_database=expected_db,
        expected_login=lab_policy.CANONICAL_READONLY_LOGIN,
        attested_by=dba_email,
        issued_at_utc=issued,
        expires_at_utc=expires,
        binding_sha256=binding,
    )
    auth_dir = tmp_path / "maintenance" / "authorizations"
    auth_dir.mkdir(parents=True, exist_ok=True)
    auth_doc = {
        "schema": lifecycle.SCHEMA_GATE_AUTHORIZATION,
        "authorization_id": auth_id,
        "authorization_ref": auth_id,
        "gate_id": auth_id,
        "production_allowed": False,
        "production_touched": False,
        "target_branch": "Edarsahub_Desarrollo",
        "revoked": False,
        "expires_at_utc": expires,
        "granted_by": dba_email,
        "sql_usuario_id": 8,
        "authenticated_identity": {
            "auth_source": "SQL_CANONICAL_RBAC",
            "email": dba_email,
        },
        "consent_evidence": {
            "verified": True,
            "approval_verified": True,
            "verified_email": dba_email,
            "verified_usuario_id": 8,
            "channel": "OAUTH_CONSENT",
        },
        "scope": {
            "domains": [lab_policy.DBA_AUTHORITY_DOMAIN],
            "lab_attestation_binding_sha256": binding,
        },
        "lab_attestation_binding_sha256": binding,
    }
    (auth_dir / f"{auth_id}.json").write_text(json.dumps(auth_doc), encoding="utf-8")

    ctx = ContextoEscrituraExterna(
        escritura_fisica_habilitada=True,
        esquema_fisico_certificado_r3=True,
        evidencia_r3_sha256=VALID_R3_SHA,
        homologation_profile={
            "status": HomologationStatus.CERTIFIED.value,
            "domains": [{"domain": dominio, "status": HomologationStatus.CERTIFIED.value}],
        },
        lab_attestation=att,
        autorizacion_escritura_ref=f"WR-{family}-001",
        autorizacion_escritura_hash=version_hash,
        reversibilidad_verificada=True,
        state_root=tmp_path,
        now_utc=now,
    )
    return ctx, auth_doc


# ---------------------------------------------------------------------------
# 1. Static architecture & anti-regression guards
# ---------------------------------------------------------------------------

def test_static_guards_no_unsafe_counters_no_inmemory_prod_and_canonical_joins():
    import ast

    all_src = "\n".join(p.read_text(encoding="utf-8") for p in sorted(MODULE_DIR.glob("*.py")))
    # Check executable string literals (excluding docstrings) for ZERO COUNT(*) + 1 and ZERO MAX(ProveedorID)
    code_strings: list[str] = []
    for p in sorted(MODULE_DIR.glob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        docstring_nodes: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
                first = node.body[0]
                if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                    docstring_nodes.add(id(first.value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstring_nodes:
                code_strings.append(node.value)
    joined_exec = "\n".join(code_strings)
    assert "COUNT(*) + 1" not in joined_exec
    assert "MAX(ProveedorID)" not in joined_exec
    # Must use sp_getapplock & canonical Gobierno_PersonaVinculo join
    assert "sp_getapplock" in all_src
    assert "dbo.Gobierno_PersonaVinculo" in all_src
    assert "CRMComercialService" in all_src
    # All CRM SQL statuses must fit NVARCHAR(20)
    for st, sql_val in ESTADO_TO_CRM_SQL_ESTATUS.items():
        assert len(sql_val) <= 20, f"{st} -> {sql_val} exceeds 20 chars"
    # Canonical table registry includes all required domains
    assert "dbo.CRM_ClientesSolicitudesAlta" in CANONICAL_TABLES_REUSED["CLIENTE"]
    assert "dbo.Proveedor_Bancos" in CANONICAL_TABLES_REUSED["PROVEEDOR"]
    assert "dbo.Gobierno_PersonaVinculo" in CANONICAL_TABLES_REUSED["AUTORIZACIONES_TAREAS_GOBIERNO"]


def test_canonical_authority_provider_uses_persona_vinculo_join():
    captured = []

    def _fake_fetch(sql, params):
        captured.append((sql, params))
        return [{
            "PersonaEmpresaRolID": 901,
            "UsuarioID": 55,
            "EmpresaID": "EMP-01",
            "RolCodigo": "DIRECTOR_GENERAL",
            "Facultades": "Alta definitiva de proveedores",
            "VigenteDesde": "2025-01-01",
            "VigenteHasta": "2099-12-31",
            "Activo": 1,
            "RequiereFacultades": 1,
        }]

    prov = CanonicalSQLAuthorityProvider(fetch_all_fn=_fake_fetch)
    rows = prov.obtener_nombramientos_gobierno(usuario_id=55, empresa_id="EMP-01")
    assert len(rows) == 1
    assert rows[0].persona_empresa_rol_id == 901
    assert "JOIN dbo.Gobierno_PersonaVinculo pv ON pv.PersonaID = per.PersonaID" in captured[0][0]
    assert captured[0][1] == ("EMP-01", 55)


def test_crm_bridge_reuses_crm_comercial_service_for_listing():
    runner = _TransactionalSQLRunnerDouble()
    mock_crm = MagicMock()
    mock_crm.listar_solicitudes_alta.return_value = {"items": [{"FolioSolicitud": "SOL-000001"}], "total": 1}
    repo = RepositorioAltasSQLCanonico(runner=runner)
    repo.crm._crm_service = mock_crm
    res = repo.crm.listar_solicitudes_crm_canonicas(empresa_id="EMP-01", estatus="ENVIADA", limit=20, offset=0)
    assert res["total"] == 1
    mock_crm.listar_solicitudes_alta.assert_called_once_with(empresa_id="EMP-01", estatus="ENVIADA", limit=20, offset=0)


# ---------------------------------------------------------------------------
# 2. Full Cliente workflow + correction loop + CRM_Cuentas link + restart + idempotency
# ---------------------------------------------------------------------------

def test_cliente_end_to_end_workflow_with_correction_and_accredited_destinations(tmp_path):
    runner = _TransactionalSQLRunnerDouble()
    sol, aud, auth_cli, _, _, _ = _actors()
    auth_prov = _authority()
    exec_sr = _FakeExternalExecutor()
    exec_mpro = _FakeExternalExecutor()

    repo = RepositorioAltasSQLCanonico(runner=runner)
    svc = ServicioAltasAutorizadasV1(sql_repo=repo, authority_provider=auth_prov)

    # 1. Solicitante precarga borrador
    exp = svc.precargar_expediente(
        actor=sol,
        tipo_alta=TipoAltaMaestra.CLIENTE,
        empresa_id="EMP-01",
        unidad_negocio_pk="UN-01",
        payload=_payload_cliente(cuenta_crm_id="CTA-CRM-001"),
    )
    assert exp.folio == "SOL-000001"
    assert exp.estado == EstadoSolicitudAlta.BORRADOR
    assert "EDARSAHUB:CRM_SOLICITUD_FOLIO:EMP-01" in runner.applocks_acquired

    # 2. Solicitante envia a auditoria (crea tarea en Sistema_Tareas + notificacion)
    exp, notifs = svc.enviar_a_auditoria(expediente=exp, actor=sol)
    assert exp.estado == EstadoSolicitudAlta.ENVIADA
    assert exp.tarea_activa_ref in runner.tareas
    assert runner.tareas[exp.tarea_activa_ref]["EstadoTarea"] == "PENDIENTE"
    assert len(notifs) == 1
    ev = PuenteNotificacionesOficial.to_notification_event(notifs[0])
    assert isinstance(ev, NotificationEvent)
    assert ev.canal == ChannelType.EMAIL

    # 3. Auditor inicia revision y devuelve con observaciones especificas
    exp = svc.iniciar_revision_auditor(expediente=exp, actor=aud)
    assert exp.estado == EstadoSolicitudAlta.EN_REVISION_AUDITOR
    old_task = exp.tarea_activa_ref
    exp, _ = svc.devolver_para_correcciones(
        expediente=exp,
        actor=aud,
        observaciones=[ObservacionAuditoria(campo_o_documento="razon_social", observacion="Corregir razon social conforme CSF")],
    )
    assert exp.estado == EstadoSolicitudAlta.DEVUELTA_CORRECCION
    assert runner.tareas[old_task]["EstadoTarea"] == "CANCELADA"
    assert runner.tareas[exp.tarea_activa_ref]["EstadoTarea"] == "PENDIENTE"

    # 4. Solicitante corrige y reenvia -> version 2, nuevo hash, cierra tarea anterior
    hash_v1 = exp.payload_version_hash
    corr_task = exp.tarea_activa_ref
    exp, _ = svc.corregir_y_reenviar(
        expediente=exp,
        actor=sol,
        nuevo_payload=_payload_cliente(razon="CLIENTE DEMO CORREGIDO SA DE CV", cuenta_crm_id="CTA-CRM-001"),
        nota_correccion="Razon social ajustada exactamente a la CSF vigente",
    )
    assert exp.version_numero == 2
    assert exp.payload_version_hash != hash_v1
    assert runner.tareas[corr_task]["EstadoTarea"] == "CANCELADA"

    # 5. Auditor valida version exacta v2 (rechaza hash obsoleto v1)
    exp = svc.iniciar_revision_auditor(expediente=exp, actor=aud)
    with pytest.raises(OnboardingWorkflowError, match="VERSION_HASH_MISMATCH_AUDITORIA"):
        svc.validar_por_auditor(expediente=exp, actor=aud, expected_version_hash=hash_v1)

    exp, _ = svc.validar_por_auditor(expediente=exp, actor=aud, expected_version_hash=exp.payload_version_hash)
    assert exp.estado == EstadoSolicitudAlta.VALIDADA_AUDITOR
    assert exp.autorizacion_sql_id is not None

    # 6. Autoridad competente autoriza version definitiva -> Cliente_Catalogo + CRM_Cuentas actualizados atomicamente
    exp, _ = svc.autorizar_version_definitiva(
        expediente=exp,
        actor=auth_cli,
        expected_version_hash=exp.payload_version_hash,
    )
    assert exp.estado == EstadoSolicitudAlta.APROBADA
    assert exp.entidad_canonica_id is not None
    assert exp.entidad_canonica_id in runner.clientes
    assert runner._state["crm_cuentas"]["CTA-CRM-001"]["ClienteID"] == exp.entidad_canonica_id

    # 7. Default adapters fail-closed before accreditation -> BLOQUEADA_ACREDITACION_EXTERNA
    exp_blocked, res_blocked, _ = svc.ejecutar_y_conciliar_destinos(expediente=exp, actor_ejecutor=auth_cli)
    assert exp_blocked.estado == EstadoSolicitudAlta.BLOQUEADA_ACREDITACION_EXTERNA
    assert all(r.estatus == "BLOQUEADO_ACREDITACION" for r in res_blocked)

    # 8. Accredited execution on both SR & MPro + restart recovery + persistent idempotency
    ctx_sr, _ = _accredited_ctx(tmp_path, family="SOFTRESTAURANT", version_hash=exp.payload_version_hash, dominio="clientes")
    ctx_mpro, _ = _accredited_ctx(tmp_path, family="MANAGEMENTPRO", version_hash=exp.payload_version_hash, dominio="clientes")
    svc_exec = ServicioAltasAutorizadasV1(
        sql_repo=repo,
        authority_provider=auth_prov,
        registro_adaptadores=construir_registro_adaptadores_v1(
            contexto_sr=ctx_sr,
            contexto_mpro=ctx_mpro,
            ejecutor_sr=exec_sr,
            ejecutor_mpro=exec_mpro,
        ),
    )

    exp_ok, res_ok, _ = svc_exec.ejecutar_y_conciliar_destinos(expediente=exp_blocked, actor_ejecutor=auth_cli)
    assert exp_ok.estado == EstadoSolicitudAlta.CONCILIADA
    assert {r.estatus for r in res_ok} == {"EJECUTADO_VERIFICADO"}
    assert len(exec_sr.calls) == 1
    assert len(exec_mpro.calls) == 1

    # Simulate FULL restart (brand new service instance, rehydrate strictly from SQL)
    svc_restarted = ServicioAltasAutorizadasV1(
        sql_repo=RepositorioAltasSQLCanonico(runner=runner),
        authority_provider=auth_prov,
    )
    rehydrated = svc_restarted.recuperar_expediente(
        expediente_id=exp.expediente_id,
        tipo_alta=TipoAltaMaestra.CLIENTE,
    )
    assert rehydrated.estado == EstadoSolicitudAlta.CONCILIADA
    assert rehydrated.payload_version_hash == exp.payload_version_hash
    assert rehydrated.estados_destinos["SOFTRESTAURANT"].clave_externa is not None
    assert rehydrated.estados_destinos["MPRO"].clave_externa is not None


# ---------------------------------------------------------------------------
# 3. Proveedor DG mandatory policy, DIRECCION/SUPERADMIN rejection & E2E recovery
# ---------------------------------------------------------------------------

def test_proveedor_requires_accredited_director_general_never_direccion_or_superadmin():
    runner = _TransactionalSQLRunnerDouble()
    sol, aud, _, direccion_no_dg, superadmin_no_dg, dg_acreditado = _actors()
    auth_prov = _authority()
    svc = ServicioAltasAutorizadasV1(sql_repo=RepositorioAltasSQLCanonico(runner=runner), authority_provider=auth_prov)

    exp = svc.precargar_expediente(
        actor=sol,
        tipo_alta=TipoAltaMaestra.PROVEEDOR,
        empresa_id="EMP-01",
        unidad_negocio_pk="UN-01",
        payload=_payload_proveedor(),
    )
    assert exp.folio.startswith("PROV-")
    assert "EDARSAHUB:PROVEEDOR_CODIGO_GEN" in runner.applocks_acquired

    exp, _ = svc.enviar_a_auditoria(expediente=exp, actor=sol)
    exp = svc.iniciar_revision_auditor(expediente=exp, actor=aud)
    exp, _ = svc.validar_por_auditor(expediente=exp, actor=aud, expected_version_hash=exp.payload_version_hash)

    # DIRECCION without DG corporate appointment MUST fail closed
    with pytest.raises(AuthorityPolicyError, match="DIRECCION_ROLE_NOT_EQUIVALENT_TO_DIRECTOR_GENERAL"):
        svc.autorizar_version_definitiva(expediente=exp, actor=direccion_no_dg, expected_version_hash=exp.payload_version_hash)

    # SUPERADMIN / ADMINISTRADOR without DG corporate appointment MUST fail closed
    with pytest.raises(AuthorityPolicyError, match="PROVEEDOR_DIRECTOR_GENERAL_FACULTAD_NO_ACREDITADA"):
        svc.autorizar_version_definitiva(expediente=exp, actor=superadmin_no_dg, expected_version_hash=exp.payload_version_hash)

    # Accredited DG succeeds & activates Proveedor in EDARSAHUB
    exp_aprob, _ = svc.autorizar_version_definitiva(expediente=exp, actor=dg_acreditado, expected_version_hash=exp.payload_version_hash)
    assert exp_aprob.estado == EstadoSolicitudAlta.APROBADA
    assert exp_aprob.autorizacion_evidencia["director_general_verificado"] is True
    assert exp_aprob.autorizacion_evidencia["gobierno_persona_empresa_rol_id"] == 777
    assert runner.proveedores[exp_aprob.entidad_canonica_id]["EstatusProveedorID"] == 11  # ACTIVO


def test_proveedor_expired_dg_appointment_blocks_authorization_and_pre_execution():
    runner = _TransactionalSQLRunnerDouble()
    sol, aud, _, _, _, dg_acreditado = _actors()
    auth_prov = _authority(dg_vigente_hasta="2025-12-31")
    svc = ServicioAltasAutorizadasV1(sql_repo=RepositorioAltasSQLCanonico(runner=runner), authority_provider=auth_prov)

    exp = svc.precargar_expediente(
        actor=sol, tipo_alta=TipoAltaMaestra.PROVEEDOR, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=_payload_proveedor()
    )
    exp, _ = svc.enviar_a_auditoria(expediente=exp, actor=sol)
    exp = svc.iniciar_revision_auditor(expediente=exp, actor=aud)
    exp, _ = svc.validar_por_auditor(expediente=exp, actor=aud, expected_version_hash=exp.payload_version_hash)

    with pytest.raises(AuthorityPolicyError, match="DIRECTOR_GENERAL_NOMBRAMIENTO_VENCIDO"):
        svc.autorizar_version_definitiva(
            expediente=exp,
            actor=dg_acreditado,
            expected_version_hash=exp.payload_version_hash,
            now_utc=datetime(2026, 6, 1, tzinfo=timezone.utc),
        )


def test_material_modification_invalidates_prior_authorization_in_sql():
    runner = _TransactionalSQLRunnerDouble()
    sol, aud, _, _, _, dg = _actors()
    auth_prov = _authority()
    svc = ServicioAltasAutorizadasV1(sql_repo=RepositorioAltasSQLCanonico(runner=runner), authority_provider=auth_prov)

    exp = svc.precargar_expediente(
        actor=sol, tipo_alta=TipoAltaMaestra.PROVEEDOR, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=_payload_proveedor()
    )
    exp, _ = svc.enviar_a_auditoria(expediente=exp, actor=sol)
    exp = svc.iniciar_revision_auditor(expediente=exp, actor=aud)
    exp, _ = svc.validar_por_auditor(expediente=exp, actor=aud, expected_version_hash=exp.payload_version_hash)
    exp_aprob, _ = svc.autorizar_version_definitiva(expediente=exp, actor=dg, expected_version_hash=exp.payload_version_hash)
    old_auth_id = exp_aprob.autorizacion_sql_id

    # Material modification (changing bank account) MUST invalidate prior SQL auth & reset to ENVIADA v2
    exp_v2, _ = svc.corregir_y_reenviar(
        expediente=exp_aprob,
        actor=sol,
        nuevo_payload=_payload_proveedor(clabe=VALID_CLABE_BBVA_2),
        nota_correccion="Actualizacion de cuenta bancaria principal",
    )
    assert exp_v2.estado == EstadoSolicitudAlta.ENVIADA
    assert exp_v2.version_numero == 2
    assert exp_v2.autorizacion_sql_id is None
    assert runner.autorizaciones[old_auth_id]["EstatusAutorizacion"] == "CANCELADA"
    assert runner.autorizaciones[old_auth_id]["Activo"] == 0

    # Stale pre-modification object CANNOT execute
    with pytest.raises(AuthorityPolicyError, match="EXPEDIENTE_VERSION_DESACTUALIZADA_EN_EJECUCION"):
        svc.ejecutar_y_conciliar_destinos(expediente=exp_aprob, actor_ejecutor=dg)


# ---------------------------------------------------------------------------
# 4. Mid-loop crash recovery, partial reconciliation & persistent idempotency
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tipo_alta", [TipoAltaMaestra.CLIENTE, TipoAltaMaestra.PROVEEDOR])
def test_mid_loop_crash_and_restart_recovery_skips_already_ok_destination_idempotently(tmp_path, tipo_alta):
    runner = _TransactionalSQLRunnerDouble()
    sol, aud, auth_cli, _, _, dg = _actors()
    auth_prov = _authority()
    approver = auth_cli if tipo_alta == TipoAltaMaestra.CLIENTE else dg
    payload = _payload_cliente() if tipo_alta == TipoAltaMaestra.CLIENTE else _payload_proveedor()
    dominio = "clientes" if tipo_alta == TipoAltaMaestra.CLIENTE else "proveedores"

    repo = RepositorioAltasSQLCanonico(runner=runner)
    svc = ServicioAltasAutorizadasV1(sql_repo=repo, authority_provider=auth_prov)
    exp = svc.precargar_expediente(actor=sol, tipo_alta=tipo_alta, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=payload)
    exp, _ = svc.enviar_a_auditoria(expediente=exp, actor=sol)
    exp = svc.iniciar_revision_auditor(expediente=exp, actor=aud)
    exp, _ = svc.validar_por_auditor(expediente=exp, actor=aud, expected_version_hash=exp.payload_version_hash)
    exp, _ = svc.autorizar_version_definitiva(expediente=exp, actor=approver, expected_version_hash=exp.payload_version_hash)

    ctx_sr, _ = _accredited_ctx(tmp_path, family="SOFTRESTAURANT", version_hash=exp.payload_version_hash, dominio=dominio)
    ctx_mpro, _ = _accredited_ctx(tmp_path, family="MANAGEMENTPRO", version_hash=exp.payload_version_hash, dominio=dominio)

    # First run: MPRO succeeds (sorted alphabetically: MPRO then SOFTRESTAURANT), SOFTRESTAURANT crashes mid-loop!
    exec_sr_1 = _FakeExternalExecutor(crash_systems={SistemaDestinoAlta.SOFTRESTAURANT})
    exec_mpro_1 = _FakeExternalExecutor()
    svc_crash = ServicioAltasAutorizadasV1(
        sql_repo=repo,
        authority_provider=auth_prov,
        registro_adaptadores=construir_registro_adaptadores_v1(
            contexto_sr=ctx_sr, contexto_mpro=ctx_mpro, ejecutor_sr=exec_sr_1, ejecutor_mpro=exec_mpro_1
        ),
    )

    with pytest.raises(ConnectionError, match="SIMULATED_MID_EXECUTION_CRASH:SOFTRESTAURANT"):
        svc_crash.ejecutar_y_conciliar_destinos(expediente=exp, actor_ejecutor=approver)
    assert len(exec_mpro_1.calls) == 1

    # Restart with a brand new service instance -> recovers MPRO=OK from SQL -> skips MPRO idempotently & executes ONLY SR!
    exec_sr_2 = _FakeExternalExecutor()
    exec_mpro_2 = _FakeExternalExecutor()
    svc_recovered = ServicioAltasAutorizadasV1(
        sql_repo=RepositorioAltasSQLCanonico(runner=runner),
        authority_provider=auth_prov,
        registro_adaptadores=construir_registro_adaptadores_v1(
            contexto_sr=ctx_sr, contexto_mpro=ctx_mpro, ejecutor_sr=exec_sr_2, ejecutor_mpro=exec_mpro_2
        ),
    )
    rehydrated = svc_recovered.recuperar_expediente(expediente_id=exp.expediente_id, tipo_alta=tipo_alta)
    assert rehydrated.estados_destinos["MPRO"].estatus_sincronizacion_desc == "OK"

    final_exp, final_res, _ = svc_recovered.ejecutar_y_conciliar_destinos(expediente=rehydrated, actor_ejecutor=approver)
    assert final_exp.estado == EstadoSolicitudAlta.CONCILIADA
    by_sys = {r.sistema_destino: r for r in final_res}
    assert by_sys["MPRO"].estatus == "OMITIDO_IDEMPOTENTE"
    assert by_sys["SOFTRESTAURANT"].estatus == "EJECUTADO_VERIFICADO"
    assert len(exec_mpro_2.calls) == 0  # NEVER double-written!
    assert len(exec_sr_2.calls) == 1


def test_independent_destination_partial_failure_and_targeted_retry(tmp_path):
    runner = _TransactionalSQLRunnerDouble()
    sol, aud, _, _, _, dg = _actors()
    auth_prov = _authority()
    repo = RepositorioAltasSQLCanonico(runner=runner)
    svc = ServicioAltasAutorizadasV1(sql_repo=repo, authority_provider=auth_prov)

    exp = svc.precargar_expediente(actor=sol, tipo_alta=TipoAltaMaestra.PROVEEDOR, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=_payload_proveedor())
    exp, _ = svc.enviar_a_auditoria(expediente=exp, actor=sol)
    exp = svc.iniciar_revision_auditor(expediente=exp, actor=aud)
    exp, _ = svc.validar_por_auditor(expediente=exp, actor=aud, expected_version_hash=exp.payload_version_hash)
    exp, _ = svc.autorizar_version_definitiva(expediente=exp, actor=dg, expected_version_hash=exp.payload_version_hash)

    ctx_sr, _ = _accredited_ctx(tmp_path, family="SOFTRESTAURANT", version_hash=exp.payload_version_hash, dominio="proveedores")
    ctx_mpro, _ = _accredited_ctx(tmp_path, family="MANAGEMENTPRO", version_hash=exp.payload_version_hash, dominio="proveedores")

    exec_sr = _FakeExternalExecutor()
    exec_mpro_fail = _FakeExternalExecutor(fail_systems={SistemaDestinoAlta.MPRO})

    svc_partial = ServicioAltasAutorizadasV1(
        sql_repo=repo,
        authority_provider=auth_prov,
        registro_adaptadores=construir_registro_adaptadores_v1(
            contexto_sr=ctx_sr, contexto_mpro=ctx_mpro, ejecutor_sr=exec_sr, ejecutor_mpro=exec_mpro_fail
        ),
    )
    exp_part, res_part, _ = svc_partial.ejecutar_y_conciliar_destinos(expediente=exp, actor_ejecutor=dg)
    assert exp_part.estado == EstadoSolicitudAlta.RECONCILIACION_PARCIAL
    by_sys = {r.sistema_destino: r for r in res_part}
    assert by_sys["SOFTRESTAURANT"].estatus == "EJECUTADO_VERIFICADO"
    assert by_sys["MPRO"].estatus == "ERROR"

    # Retry ONLY MPRO after external destination recovers
    exec_mpro_ok = _FakeExternalExecutor()
    svc_retry = ServicioAltasAutorizadasV1(
        sql_repo=repo,
        authority_provider=auth_prov,
        registro_adaptadores=construir_registro_adaptadores_v1(
            contexto_sr=ctx_sr, contexto_mpro=ctx_mpro, ejecutor_sr=exec_sr, ejecutor_mpro=exec_mpro_ok
        ),
    )
    exp_done, res_done, _ = svc_retry.ejecutar_y_conciliar_destinos(
        expediente=exp_part,
        actor_ejecutor=dg,
        destinos_objetivo=[SistemaDestinoAlta.MPRO],
    )
    assert exp_done.estado == EstadoSolicitudAlta.CONCILIADA
    assert len(res_done) == 1 and res_done[0].sistema_destino == "MPRO" and res_done[0].estatus == "EJECUTADO_VERIFICADO"
    assert len(exec_sr.calls) == 1  # SR untouched


# ---------------------------------------------------------------------------
# 5. ACID Rollback, Concurrency, Separation of Duties, Duplicates & Security
# ---------------------------------------------------------------------------

def test_acid_rollback_leaves_zero_partial_rows_on_mid_transaction_error():
    runner = _TransactionalSQLRunnerDouble(fail_on_sql_substring="INSERT INTO dbo.Proveedor_CuentasBancarias")
    sol, _, _, _, _, _ = _actors()
    svc = ServicioAltasAutorizadasV1(sql_repo=RepositorioAltasSQLCanonico(runner=runner), authority_provider=_authority())

    with pytest.raises(RuntimeError, match="INJECTED_SQL_FAILURE"):
        svc.precargar_expediente(
            actor=sol,
            tipo_alta=TipoAltaMaestra.PROVEEDOR,
            empresa_id="EMP-01",
            unidad_negocio_pk="UN-01",
            payload=_payload_proveedor(),
        )
    assert runner.rollbacks == 1
    assert len(runner.proveedores) == 0
    assert len(runner.proveedor_docs) == 0
    assert len(runner.proveedor_cuentas) == 0
    assert len(runner.tareas) == 0


def test_concurrency_applock_failure_and_optimistic_conflict_fail_closed():
    sol, _, _, _, _, _ = _actors()
    runner_lock = _TransactionalSQLRunnerDouble(fail_applock=True)
    svc_lock = ServicioAltasAutorizadasV1(sql_repo=RepositorioAltasSQLCanonico(runner=runner_lock), authority_provider=_authority())
    with pytest.raises(ConcurrencyConflictError, match="APPLOCK_ACQUISITION_FAILED"):
        svc_lock.precargar_expediente(actor=sol, tipo_alta=TipoAltaMaestra.CLIENTE, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=_payload_cliente())

    runner_occ = _TransactionalSQLRunnerDouble()
    svc_occ = ServicioAltasAutorizadasV1(sql_repo=RepositorioAltasSQLCanonico(runner=runner_occ), authority_provider=_authority())
    exp = svc_occ.precargar_expediente(actor=sol, tipo_alta=TipoAltaMaestra.CLIENTE, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=_payload_cliente())
    runner_occ.simulate_concurrency_conflict = True
    with pytest.raises(ConcurrencyConflictError, match="CONCURRENCY_CONFLICT_CRM_SOLICITUD"):
        svc_occ.enviar_a_auditoria(expediente=exp, actor=sol)
    assert runner_occ.rollbacks >= 1


def test_separation_of_duties_and_synthetic_or_cross_company_actors_rejected():
    runner = _TransactionalSQLRunnerDouble()
    sol, aud, auth_cli, _, _, _ = _actors()
    # Give solicitante AUDITOR & CLIENTE_AUTORIZAR perms to prove SoD still blocks self-audit & self-approval
    sol_super = ActorAutenticadoSQL(
        usuario_id=11,
        email="solicitante@edarsa.com.mx",
        empresas_autorizadas=("EMP-01",),
        roles_codigos=("AUDITOR", "GERENCIA_COMERCIAL"),
        permisos_sql=(PERMISO_CLIENTE_SOLICITAR, PERMISO_ALTA_AUDITAR, PERMISO_CLIENTE_AUTORIZAR),
    )
    aud_super = ActorAutenticadoSQL(
        usuario_id=22,
        email="auditor@edarsa.com.mx",
        empresas_autorizadas=("EMP-01",),
        roles_codigos=("AUDITOR", "GERENCIA_COMERCIAL"),
        permisos_sql=(PERMISO_ALTA_AUDITAR, PERMISO_CLIENTE_AUTORIZAR),
    )
    synthetic = ActorAutenticadoSQL(
        usuario_id=99,
        email="worker@edarsahub.local",
        empresas_autorizadas=("EMP-01",),
        permisos_sql=(PERMISO_CLIENTE_SOLICITAR,),
    )
    wrong_emp = ActorAutenticadoSQL(
        usuario_id=77,
        email="otro@edarsa.com.mx",
        empresas_autorizadas=("EMP-99",),
        permisos_sql=(PERMISO_CLIENTE_AUTORIZAR,),
    )
    svc = ServicioAltasAutorizadasV1(sql_repo=RepositorioAltasSQLCanonico(runner=runner), authority_provider=_authority())

    with pytest.raises(AuthorityPolicyError, match="ACTOR_IDENTIDAD_SINTETICA_PROHIBIDA"):
        svc.precargar_expediente(actor=synthetic, tipo_alta=TipoAltaMaestra.CLIENTE, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=_payload_cliente())

    exp = svc.precargar_expediente(actor=sol_super, tipo_alta=TipoAltaMaestra.CLIENTE, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=_payload_cliente())
    exp, _ = svc.enviar_a_auditoria(expediente=exp, actor=sol_super)

    # Solicitante cannot audit own request
    with pytest.raises(AuthorityPolicyError, match="SEPARACION_FUNCIONES_VIOLADA:SOLICITANTE_NO_PUEDE_AUDITAR"):
        svc.iniciar_revision_auditor(expediente=exp, actor=sol_super)

    exp = svc.iniciar_revision_auditor(expediente=exp, actor=aud_super)
    exp, _ = svc.validar_por_auditor(expediente=exp, actor=aud_super, expected_version_hash=exp.payload_version_hash)

    # Auditor cannot authorize what they audited
    with pytest.raises(AuthorityPolicyError, match="SEPARACION_FUNCIONES_VIOLADA:AUDITOR_NO_PUEDE_AUTORIZAR"):
        svc.autorizar_version_definitiva(expediente=exp, actor=aud_super, expected_version_hash=exp.payload_version_hash)

    # Cross-company executor blocked on execution
    exp, _ = svc.autorizar_version_definitiva(expediente=exp, actor=auth_cli, expected_version_hash=exp.payload_version_hash)
    with pytest.raises(AuthorityPolicyError, match="EMPRESA_SCOPE_FORBIDDEN"):
        svc.ejecutar_y_conciliar_destinos(expediente=exp, actor_ejecutor=wrong_emp)


def test_fiscal_bank_security_clabe_vault_duplicates_and_masked_projections():
    # Banxico CLABE check-digit validation
    assert validar_clabe_banxico(VALID_CLABE_BBVA) is True
    bad_clabe = VALID_CLABE_BBVA[:-1] + str((int(VALID_CLABE_BBVA[-1]) + 1) % 10)
    assert validar_clabe_banxico(bad_clabe) is False

    # Vault path security guards
    assert validar_ruta_documento_segura("/vault/prov/csf.pdf", "csf.pdf") == ".pdf"
    with pytest.raises(ValueError, match="DOCUMENTO_RUTA_EXTERNA_PROHIBIDA"):
        validar_ruta_documento_segura("https://evil.example/csf.pdf", "csf.pdf")
    with pytest.raises(ValueError, match="DOCUMENTO_RUTA_TRAVERSAL_PROHIBIDO"):
        validar_ruta_documento_segura("/vault/prov/../../etc/passwd.pdf", "passwd.pdf")
    with pytest.raises(ValueError, match="DOCUMENTO_EXTENSION_NO_PERMITIDA"):
        validar_ruta_documento_segura("/vault/prov/shell.exe", "shell.exe")

    # Masking checks
    assert enmascarar_clabe(VALID_CLABE_BBVA).endswith(VALID_CLABE_BBVA[-4:])
    assert VALID_CLABE_BBVA not in enmascarar_clabe(VALID_CLABE_BBVA)
    assert "0123456789" not in enmascarar_cuenta("0123456789")
    assert "/vault/" not in enmascarar_ruta_documento("/vault/prov/csf.pdf", VALID_HASH)

    # Bank prefix mismatch against dynamic Proveedor_Bancos rejected
    runner = _TransactionalSQLRunnerDouble()
    sol, aud, _, _, _, _ = _actors()
    svc = ServicioAltasAutorizadasV1(sql_repo=RepositorioAltasSQLCanonico(runner=runner), authority_provider=_authority())
    with pytest.raises(OnboardingWorkflowError, match="CLABE_BANCO_MISMATCH"):
        svc.precargar_expediente(
            actor=sol,
            tipo_alta=TipoAltaMaestra.PROVEEDOR,
            empresa_id="EMP-01",
            unidad_negocio_pk="UN-01",
            payload=_payload_proveedor(clabe=VALID_CLABE_BANAMEX, clave_banco="012"),
        )

    # Duplicate RFC & Duplicate CLABE rejected fail-closed
    exp1 = svc.precargar_expediente(
        actor=sol, tipo_alta=TipoAltaMaestra.PROVEEDOR, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=_payload_proveedor()
    )
    with pytest.raises(DuplicateMasterDataError, match="DUPLICADO_RFC_PROVEEDOR_CATALOGO"):
        svc.precargar_expediente(
            actor=sol,
            tipo_alta=TipoAltaMaestra.PROVEEDOR,
            empresa_id="EMP-01",
            unidad_negocio_pk="UN-01",
            payload=_payload_proveedor(clabe=VALID_CLABE_BBVA_2),
        )
    with pytest.raises(DuplicateMasterDataError, match="DUPLICADO_CLABE_PROVEEDOR"):
        svc.precargar_expediente(
            actor=sol,
            tipo_alta=TipoAltaMaestra.PROVEEDOR,
            empresa_id="EMP-01",
            unidad_negocio_pk="UN-01",
            payload=_payload_proveedor(rfc="OTR250101XYZ", clabe=VALID_CLABE_BBVA),
        )

    # Sistema_Tareas checkpoint MUST NOT contain raw CLABE or raw vault paths
    chk_raw = runner.tareas[f"CHK-PROV-{exp1.expediente_id}"]["MetadataJSON"]
    assert VALID_CLABE_BBVA not in chk_raw
    assert "/vault/proveedores/csf_prov.pdf" not in chk_raw

    # RBAC-protected read projection
    viewer_basic = ActorAutenticadoSQL(
        usuario_id=88, email="consulta@edarsa.com.mx", empresas_autorizadas=("EMP-01",), roles_codigos=("CONSULTA",)
    )
    masked_view = svc.obtener_expediente_protegido(
        expediente_id=exp1.expediente_id, tipo_alta=TipoAltaMaestra.PROVEEDOR, actor=viewer_basic, incluir_datos_sensibles=False
    )
    assert "clabe" not in masked_view["payload"]["cuentas_bancarias"][0]
    assert "clabe_enmascarada" in masked_view["payload"]["cuentas_bancarias"][0]

    with pytest.raises(AuthorityPolicyError, match="DOCUMENTACION_FISCAL_BANCARIA_ACCESO_DENEGADO"):
        svc.obtener_expediente_protegido(
            expediente_id=exp1.expediente_id, tipo_alta=TipoAltaMaestra.PROVEEDOR, actor=viewer_basic, incluir_datos_sensibles=True
        )

    # Authorized sensitive document viewer (or Auditor) can read unmasked docs
    viewer_priv = ActorAutenticadoSQL(
        usuario_id=89,
        email="tesoreria.docs@edarsa.com.mx",
        empresas_autorizadas=("EMP-01",),
        permisos_sql=(PERMISO_DOCUMENTOS_SENSIBLES_VER,),
    )
    unmasked_view = svc.obtener_expediente_protegido(
        expediente_id=exp1.expediente_id, tipo_alta=TipoAltaMaestra.PROVEEDOR, actor=viewer_priv, incluir_datos_sensibles=True
    )
    assert unmasked_view["payload"]["cuentas_bancarias"][0]["clabe"] == VALID_CLABE_BBVA


def test_rejection_by_auditor_and_pre_execution_revoked_sql_auth_fail_closed():
    runner = _TransactionalSQLRunnerDouble()
    sol, aud, auth_cli, _, _, _ = _actors()
    svc = ServicioAltasAutorizadasV1(sql_repo=RepositorioAltasSQLCanonico(runner=runner), authority_provider=_authority())

    # Auditor rejection closes active task & transitions to RECHAZADA
    exp = svc.precargar_expediente(actor=sol, tipo_alta=TipoAltaMaestra.CLIENTE, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=_payload_cliente(rfc="REJ010101AAA"))
    exp, _ = svc.enviar_a_auditoria(expediente=exp, actor=sol)
    exp = svc.iniciar_revision_auditor(expediente=exp, actor=aud)
    task_id = exp.tarea_activa_ref
    exp_rej, notifs = svc.rechazar_expediente(expediente=exp, actor=aud, motivo="Documentacion fiscal apocrifa o vencida", como_auditor=True)
    assert exp_rej.estado == EstadoSolicitudAlta.RECHAZADA
    assert runner.tareas[task_id]["EstadoTarea"] == "CANCELADA"
    assert notifs[0].evento == "ALTA_RECHAZADA"

    # Revoking SQL authorization after approval blocks execution pre-flight
    exp2 = svc.precargar_expediente(actor=sol, tipo_alta=TipoAltaMaestra.CLIENTE, empresa_id="EMP-01", unidad_negocio_pk="UN-01", payload=_payload_cliente(rfc="REV010101BBB"))
    exp2, _ = svc.enviar_a_auditoria(expediente=exp2, actor=sol)
    exp2 = svc.iniciar_revision_auditor(expediente=exp2, actor=aud)
    exp2, _ = svc.validar_por_auditor(expediente=exp2, actor=aud, expected_version_hash=exp2.payload_version_hash)
    exp2, _ = svc.autorizar_version_definitiva(expediente=exp2, actor=auth_cli, expected_version_hash=exp2.payload_version_hash)
    runner.autorizaciones[exp2.autorizacion_sql_id]["Activo"] = 0
    with pytest.raises(AuthorityPolicyError, match="AUTORIZACION_SQL_INACTIVA_O_REVOCADA"):
        svc.ejecutar_y_conciliar_destinos(expediente=exp2, actor_ejecutor=auth_cli)
