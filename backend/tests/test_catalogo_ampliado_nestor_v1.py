"""Pruebas integrales R2 de Nestor V1.0 (Catalogo Ampliado / Gobierno Corporativo) — 4 areas + hardening."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from modules.catalogo_ampliado import document_service as doc_svc  # noqa: E402
from modules.catalogo_ampliado import repository as repo  # noqa: E402
from modules.catalogo_ampliado import routes as ca_routes  # noqa: E402
from modules.sistema.menu_service import MenuService  # noqa: E402


def _make_client(user: dict | None = None, full_access: bool = True, monkeypatch=None) -> TestClient:
    app = FastAPI()
    app.include_router(ca_routes.router, prefix="/api")
    actor = user if user is not None else {"_sql_usuario_id": 8}
    app.dependency_overrides[ca_routes.get_current_user] = lambda: actor
    if monkeypatch is not None:
        monkeypatch.setattr(ca_routes, "has_full_access", lambda u: full_access)
    else:
        ca_routes.has_full_access = lambda u: full_access
    return TestClient(app)


def test_rbac_fail_closed_without_full_access_or_sql_id(monkeypatch):
    client_deny = _make_client({"_sql_usuario_id": 8}, full_access=False, monkeypatch=monkeypatch)
    assert client_deny.get("/api/catalogo-ampliado/empresas").status_code == 403

    client_noid = _make_client({"email": "sin-id@edarsa.com"}, full_access=True, monkeypatch=monkeypatch)
    assert client_noid.get("/api/catalogo-ampliado/empresas").status_code == 403


def test_area1_personas_vinculos_destinos_and_duplicate_roles_concurrency(monkeypatch):
    monkeypatch.setattr(repo, "empresa_existe", lambda eid: eid == 1)
    monkeypatch.setattr(
        repo,
        "get_empresa_configuracion",
        lambda eid: {"EmpresaID": eid, "CatalogoLegalAmpliadoActivo": True, "Activo": True},
    )
    monkeypatch.setattr(repo, "get_persona", lambda pid: {"PersonaID": pid, "Nombre": "Ana", "Activo": True})
    monkeypatch.setattr(repo, "get_rol_catalogo", lambda rid: {"RolCorporativoID": rid, "Codigo": "SOCIO", "Activo": True})
    monkeypatch.setattr(repo, "update_persona", lambda pid, data, uid: {"PersonaID": pid, **data})
    monkeypatch.setattr(repo, "list_vinculos", lambda pid: [{"VinculoID": 10, "PersonaID": pid, "DestinoTipo": "usuario_id"}])
    monkeypatch.setattr(repo, "deactivate_vinculo", lambda pid, vid: {"VinculoID": vid, "Activo": False})
    monkeypatch.setattr(repo, "list_vinculo_destinos", lambda tipo, q=None, limit=50: [{"id": 8, "label": "Ricardo", "detail": "ricardo@edarsa.com.mx"}])
    monkeypatch.setattr(repo, "list_empresa_roles", lambda eid, rol_corporativo_id=None, incluir_inactivos=False: [{"PersonaEmpresaRolID": 5, "EmpresaID": eid, "RolNombre": "Socio", "Activo": True}])

    # Simula candado atomico UPDLOCK/HOLDLOCK bajo concurrencia real de hilos
    lock = threading.Lock()
    active_roles: dict[tuple[int, int, int], int] = {}
    seq = {"n": 0}

    def _create_role_atomic(eid, data, uid):
        key = (int(data["persona_id"]), int(eid), int(data["rol_corporativo_id"]))
        with lock:
            if key in active_roles:
                raise ValueError("RELACION_ACTIVA_DUPLICADA")
            seq["n"] += 1
            active_roles[key] = seq["n"]
            return {"PersonaEmpresaRolID": seq["n"], "EmpresaID": eid, **data, "Activo": True}

    def _update_role_atomic(eid, rid, data):
        if data.get("activo", True) and rid == 99:
            raise ValueError("RELACION_ACTIVA_DUPLICADA")
        return {"PersonaEmpresaRolID": rid, "EmpresaID": eid, **data}

    monkeypatch.setattr(repo, "create_empresa_rol", _create_role_atomic)
    monkeypatch.setattr(repo, "update_empresa_rol", _update_role_atomic)

    client = _make_client(monkeypatch=monkeypatch)

    # Whitespace-only nombre rejected (422)
    assert client.post("/api/catalogo-ampliado/personas", json={"nombre": "   "}).status_code == 422

    r_upd = client.put("/api/catalogo-ampliado/personas/7", json={"nombre": "Ana", "rfc": "XAXX010101000", "activo": False})
    assert r_upd.status_code == 200
    assert r_upd.json()["data"]["activo"] is False

    assert client.get("/api/catalogo-ampliado/personas/7/vinculos").status_code == 200
    assert client.delete("/api/catalogo-ampliado/personas/7/vinculos/10").status_code == 200
    assert client.get("/api/catalogo-ampliado/catalogos/vinculos-destino", params={"tipo": "usuario_id"}).status_code == 200
    assert client.get("/api/catalogo-ampliado/catalogos/vinculos-destino", params={"tipo": "tabla_invalida"}).status_code == 422
    assert client.get("/api/catalogo-ampliado/empresas/1/roles", params={"incluir_inactivos": True}).status_code == 200

    # Fechas invertidas rechazadas 422
    r_role_bad_dates = client.put(
        "/api/catalogo-ampliado/empresas/1/roles/5",
        json={"rol_corporativo_id": 2, "vigente_desde": "2026-12-31", "vigente_hasta": "2026-01-01", "activo": True},
    )
    assert r_role_bad_dates.status_code == 422

    # Concurrencia: 6 hilos intentan asignar el mismo rol activo -> exactamente 1 exito (201) y 5 conflictos (409)
    def _assign_once(_):
        return client.post(
            "/api/catalogo-ampliado/empresas/1/roles",
            json={"persona_id": 7, "rol_corporativo_id": 2, "participacion_pct": 50.0},
        ).status_code

    with ThreadPoolExecutor(max_workers=6) as ex:
        statuses = list(ex.map(_assign_once, range(6)))
    assert statuses.count(201) == 1
    assert statuses.count(409) == 5

    # Reactivacion duplicada rechazada 409
    r_dup_upd = client.put(
        "/api/catalogo-ampliado/empresas/1/roles/99",
        json={"rol_corporativo_id": 2, "activo": True},
    )
    assert r_dup_upd.status_code == 409


def test_area2_security_multiempresa_propietario_sha256_and_active_empresa(monkeypatch):
    empresa_active = {1: True, 2: True}
    monkeypatch.setattr(repo, "empresa_existe", lambda eid: eid in empresa_active)
    monkeypatch.setattr(
        repo,
        "get_empresa_configuracion",
        lambda eid: {"EmpresaID": eid, "CatalogoLegalAmpliadoActivo": empresa_active[eid], "Activo": True},
    )
    tipos = {
        1: {"TipoDocumentoID": 1, "PropietarioPermitido": "EMPRESA", "RequiereVigencia": True, "Activo": True},
        2: {"TipoDocumentoID": 2, "PropietarioPermitido": "RELACION", "RequiereVigencia": False, "Activo": True},
        3: {"TipoDocumentoID": 3, "PropietarioPermitido": "PERSONA", "RequiereVigencia": False, "Activo": True},
    }
    monkeypatch.setattr(repo, "get_tipo_documento", lambda tid: tipos.get(tid))
    monkeypatch.setattr(repo, "get_persona", lambda pid: {"PersonaID": pid, "Activo": True} if pid in (7, 8) else None)
    monkeypatch.setattr(repo, "persona_pertenece_a_empresa", lambda pid, eid: (pid == 7 and eid == 1))
    monkeypatch.setattr(
        repo,
        "get_empresa_rol",
        lambda rid: {"PersonaEmpresaRolID": rid, "PersonaID": 7, "EmpresaID": 1 if rid == 11 else 2, "Activo": True} if rid in (11, 22) else None,
    )
    monkeypatch.setattr(repo, "create_documento", lambda data, uid: {"DocumentoID": 3, "Activo": True, **data})
    monkeypatch.setattr(repo, "get_documento", lambda did: {"DocumentoID": did, "TipoDocumentoID": 1, "EmpresaID": 1, "PropietarioTipo": "EMPRESA", "Activo": True} if did == 3 else None)
    monkeypatch.setattr(
        repo,
        "get_documento_empresas_estado",
        lambda did: [{"EmpresaID": 1, "CatalogoLegalAmpliadoActivo": empresa_active[1], "ConfiguracionActiva": True}] if did == 3 else [],
    )
    monkeypatch.setattr(repo, "update_documento", lambda did, data, uid: {"DocumentoID": did, **data})
    monkeypatch.setattr(repo, "list_documento_versiones", lambda did: [{"DocumentoVersionID": 20, "NumeroVersion": 1, "EstadoRevision": "PENDIENTE"}])
    monkeypatch.setattr(repo, "documento_version_sha_exists", lambda did, sha: False)
    monkeypatch.setattr(repo, "get_kardex", lambda did: [{"MovimientoID": 1, "TipoMovimiento": "CREACION"}])

    good_pdf = b"%PDF-1.4 contenido autentico"
    good_sha = hashlib.sha256(good_pdf).hexdigest()
    storage_blob = {"bytes": good_pdf}

    monkeypatch.setattr(doc_svc.object_storage, "put_object", lambda key, raw, mime: {"path": key, "size": len(raw)})
    monkeypatch.setattr(doc_svc.object_storage, "get_object", lambda key: (storage_blob["bytes"], "application/pdf"))
    monkeypatch.setattr(repo, "create_documento_version", lambda doc_id, payload, uid: {"DocumentoVersionID": 21, "DocumentoID": doc_id, "NumeroVersion": 2, **payload})
    monkeypatch.setattr(
        repo,
        "get_documento_version",
        lambda did, vid: {"DocumentoVersionID": vid, "StorageKey": "catalogo-ampliado/doc-3/sample.pdf", "NombreArchivo": "acta.pdf", "MimeType": "application/pdf", "SHA256": good_sha}
        if vid == 21
        else None,
    )
    monkeypatch.setattr(doc_svc, "review_documento_version", lambda documento_id, version_id, estado_revision, motivo, usuario_id: {"DocumentoVersionID": version_id, "EstadoRevision": estado_revision, "RevisadoPorUsuarioID": usuario_id})

    client = _make_client(monkeypatch=monkeypatch)

    # Negativo 1: TipoDocumento PropietarioPermitido=EMPRESA rechazado para RELACION (422)
    r_bad_owner = client.post(
        "/api/catalogo-ampliado/empresas/1/documentos",
        json={"tipo_documento_id": 1, "propietario_tipo": "RELACION", "persona_empresa_rol_id": 11, "titulo": "Invalido"},
    )
    assert r_bad_owner.status_code == 422

    # Negativo 2: Cross-empresa RELACION (relacion 22 pertenece a empresa 2, ruta empresa 1) -> 403
    r_cross_rel = client.post(
        "/api/catalogo-ampliado/empresas/1/documentos",
        json={"tipo_documento_id": 2, "propietario_tipo": "RELACION", "persona_empresa_rol_id": 22, "titulo": "Cross Empresa"},
    )
    assert r_cross_rel.status_code == 403

    # Negativo 3: PERSONA no perteneciente a empresa 1 -> 403
    r_cross_pers = client.post(
        "/api/catalogo-ampliado/empresas/1/documentos",
        json={"tipo_documento_id": 3, "propietario_tipo": "PERSONA", "persona_id": 8, "titulo": "Persona ajena"},
    )
    assert r_cross_pers.status_code == 403

    # Positivo: RELACION perteneciente a empresa 1 + tipo RELACION -> 201
    r_ok_rel = client.post(
        "/api/catalogo-ampliado/empresas/1/documentos",
        json={"tipo_documento_id": 2, "propietario_tipo": "RELACION", "persona_empresa_rol_id": 11, "titulo": "Poder Notarial"},
    )
    assert r_ok_rel.status_code == 201

    # Positivo: upload + SHA256 + vigencia requerida
    r_up_no_vig = client.post(
        "/api/catalogo-ampliado/documentos/3/versiones/upload",
        files={"archivo": ("acta.pdf", good_pdf, "application/pdf")},
    )
    assert r_up_no_vig.status_code == 422

    r_up = client.post(
        "/api/catalogo-ampliado/documentos/3/versiones/upload",
        files={"archivo": ("acta.pdf", good_pdf, "application/pdf")},
        data={"fecha_emision": "2026-01-01", "fecha_vencimiento": "2027-01-01"},
    )
    assert r_up.status_code == 201
    assert r_up.json()["data"]["sha256"] == good_sha

    # Negativo MIME
    assert client.post(
        "/api/catalogo-ampliado/documentos/3/versiones/upload",
        files={"archivo": ("mal.exe", b"MZ", "application/x-msdownload")},
        data={"fecha_vencimiento": "2027-01-01"},
    ).status_code == 422

    # Positivo descarga con SHA256 verificado y header X-Content-SHA256
    r_dl = client.get("/api/catalogo-ampliado/documentos/3/versiones/21/archivo", params={"empresa_id": 1})
    assert r_dl.status_code == 200
    assert r_dl.content == good_pdf
    assert r_dl.headers.get("X-Content-SHA256") == good_sha

    # Negativo descarga cross-empresa via empresa_id=2 -> 403
    assert client.get("/api/catalogo-ampliado/documentos/3/versiones/21/archivo", params={"empresa_id": 2}).status_code == 403

    # Negativo integridad SHA256 alterada -> 409 fail-closed
    storage_blob["bytes"] = b"ARCHIVO_ALTERADO"
    r_tamper = client.get("/api/catalogo-ampliado/documentos/3/versiones/21/archivo")
    assert r_tamper.status_code == 409
    storage_blob["bytes"] = good_pdf

    # Negativo empresa desactivada -> TODAS las rutas documentales responden 409 fail-closed
    empresa_active[1] = False
    assert client.put("/api/catalogo-ampliado/documentos/3", json={"titulo": "X", "estado": "VIGENTE", "activo": True}).status_code == 409
    assert client.get("/api/catalogo-ampliado/documentos/3/versiones").status_code == 409
    assert client.get("/api/catalogo-ampliado/documentos/3/versiones/21/archivo").status_code == 409
    assert client.post("/api/catalogo-ampliado/documentos/3/versiones/21/revision", json={"estado_revision": "VALIDADO"}).status_code == 409
    assert client.get("/api/catalogo-ampliado/documentos/3/kardex").status_code == 409
    empresa_active[1] = True

    # Positivo revision + negativo estado invalido
    assert client.post("/api/catalogo-ampliado/documentos/3/versiones/21/revision", json={"estado_revision": "VALIDADO", "motivo": "OK"}).status_code == 200
    assert client.post("/api/catalogo-ampliado/documentos/3/versiones/21/revision", json={"estado_revision": "PENDIENTE"}).status_code == 422


def test_area3_and_area4_cumplimiento_vigentes_persona_alerts_and_catalogos(monkeypatch):
    monkeypatch.setattr(repo, "empresa_existe", lambda eid: eid == 1)
    monkeypatch.setattr(
        repo,
        "get_empresa_configuracion",
        lambda eid: {"EmpresaID": eid, "CatalogoLegalAmpliadoActivo": True, "Activo": True},
    )
    monkeypatch.setattr(repo, "list_empresas_gobierno", lambda: [{"EmpresaID": 1, "NombreEmpresa": "ORIGEN", "CatalogoLegalAmpliadoActivo": True}])
    monkeypatch.setattr(repo, "create_rol_catalogo", lambda data: {"RolCorporativoID": 1, **data})
    monkeypatch.setattr(repo, "update_rol_catalogo", lambda rid, data: {"RolCorporativoID": rid, **data})
    monkeypatch.setattr(repo, "create_tipo_documento", lambda data: {"TipoDocumentoID": 1, **data})
    monkeypatch.setattr(repo, "update_tipo_documento", lambda tid, data: {"TipoDocumentoID": tid, **data})
    monkeypatch.setattr(
        repo,
        "get_cumplimiento_resumen",
        lambda eid, dias: {"EmpresaID": eid, "HorizonteDias": dias, "TotalDocumentos": 5, "Validados": 4, "Vigentes": 1, "Vencidos": 1, "ProximosVencer": 2},
    )
    monkeypatch.setattr(
        repo,
        "list_vencimientos",
        lambda eid, dias, incluir_vencidos=False, incluir_vigentes=False: [
            {"DocumentoVersionID": 10, "Semaforo": "VIGENTE" if incluir_vigentes else "PROXIMO"}
        ],
    )
    monkeypatch.setattr(repo, "update_alerta_regla", lambda eid, rid, data: {"AlertaReglaID": rid, "EmpresaID": eid, **data})

    client = _make_client(monkeypatch=monkeypatch)

    assert client.get("/api/catalogo-ampliado/empresas").status_code == 200
    assert client.post("/api/catalogo-ampliado/roles-corporativos", json={"codigo": "SOCIO", "nombre": "Socio Accionista", "requiere_participacion": True}).status_code == 201
    assert client.put("/api/catalogo-ampliado/roles-corporativos/1", json={"nombre": "Socio", "requiere_participacion": True, "requiere_facultades": False, "activo": True}).status_code == 200
    assert client.post("/api/catalogo-ampliado/tipos-documento", json={"codigo": "ACTA", "nombre": "Acta Constitutiva", "propietario_permitido": "EMPRESA", "requiere_vigencia": True, "sensibilidad": "CONFIDENCIAL"}).status_code == 201
    assert client.put("/api/catalogo-ampliado/tipos-documento/1", json={"nombre": "Acta Constitutiva", "propietario_permitido": "EMPRESA", "requiere_vigencia": True, "sensibilidad": "CONFIDENCIAL", "activo": True}).status_code == 200

    r_res = client.get("/api/catalogo-ampliado/empresas/1/cumplimiento/resumen", params={"dias": 45})
    assert r_res.status_code == 200
    assert r_res.json()["data"]["Vigentes"] == 1
    assert r_res.json()["data"]["Vencidos"] == 1

    r_venc = client.get("/api/catalogo-ampliado/empresas/1/vencimientos", params={"dias": 30, "incluir_vencidos": True, "incluir_vigentes": True})
    assert r_venc.status_code == 200
    assert r_venc.json()["data"][0]["Semaforo"] == "VIGENTE"

    r_al = client.put("/api/catalogo-ampliado/empresas/1/alertas/reglas/3", json={"dias_antes": 15, "canal": "EMAIL", "activo": False})
    assert r_al.status_code == 200
    assert r_al.json()["data"]["activo"] is False

    # Verificar contrato SQL en repository.py: PERSONA en alertas sin duplicados (SELECT DISTINCT + DocEmpresas + Vigentes)
    repo_src = (ROOT / "backend/modules/catalogo_ampliado/repository.py").read_text(encoding="utf-8")
    assert "WITH DocEmpresas AS" in repo_src
    assert "SELECT DISTINCT v.DocumentoVersionID,r.AlertaReglaID" in repo_src
    assert "AS Vigentes" in repo_src
    assert "(r.EmpresaID IS NULL OR r.EmpresaID=%s)" in repo_src


def test_menu_service_rbac_visibility_for_gobierno_catalogo_ampliado():
    class _FakeCursor:
        def __init__(self, modulos, menus):
            self._modulos = modulos
            self._menus = menus
            self._cur = []

        def execute(self, sql, params=None):
            if "FROM dbo.Sistema_ModulosMenus" in sql:
                self._cur = list(self._menus)
            elif "FROM dbo.Sistema_Modulos" in sql:
                self._cur = list(self._modulos)
            else:
                self._cur = []

        def fetchall(self):
            return list(self._cur)

    modulos = [{"ModuloID": 26, "Codigo": "CATALOGOS", "Nombre": "Catalogos Maestros", "Descripcion": "", "Icono": "BookOpen", "Orden": 26, "EsPrincipal": True, "EsSatelite": False, "EsPortal": False, "URLExterna": None, "Activo": True}]
    menus = [
        {"MenuID": 52, "ModuloID": 26, "MenuPadreID": None, "Codigo": "catalogos.general", "Nombre": "Catalogos", "Descripcion": "", "Icono": "BookOpen", "Ruta": "/catalogos", "Orden": 1, "RequierePermiso": "catalogos", "Activo": True},
        {"MenuID": 2001, "ModuloID": 26, "MenuPadreID": None, "Codigo": "gobierno.catalogo_ampliado", "Nombre": "Gobierno Corporativo", "Descripcion": "Gobierno", "Icono": "ShieldCheck", "Ruta": "/catalogo-ampliado", "Orden": 2, "RequierePermiso": "RBAC_ADMIN", "Activo": True},
    ]
    svc = MenuService()
    sa = svc._obtener_menus_usuario_resuelto(_FakeCursor(modulos, menus), superadmin=True, permisos_modulo=set())
    sa_codes = [m["codigo"] for mod in sa for m in mod["menus"]]
    assert "gobierno.catalogo_ampliado" in sa_codes

    low = svc._obtener_menus_usuario_resuelto(_FakeCursor(modulos, menus), superadmin=False, permisos_modulo={"CATALOGOS", "COMERCIAL"})
    low_codes = [m["codigo"] for mod in low for m in mod["menus"]]
    assert "catalogos.general" in low_codes
    assert "gobierno.catalogo_ampliado" not in low_codes


def test_enterprise_navigation_and_tab_registry_contracts():
    nav = json.loads((ROOT / "frontend/src/config/enterpriseNavigationRegistry.json").read_text(encoding="utf-8"))
    tabs = json.loads((ROOT / "frontend/src/config/enterpriseTabRegistry.json").read_text(encoding="utf-8"))

    entry = nav["menuMappings"].get("gobierno.catalogo_ampliado")
    assert isinstance(entry, dict)
    assert entry["groupId"] == "personas-organizacion"
    assert entry["sectionId"] == "socios-gobierno"
    assert entry["expectedPath"] == "/catalogo-ampliado"
    assert entry["status"] == "active"

    tab_ids = {t["id"] for t in tabs.get("tabs", [])}
    expected_tabs = {
        "gobierno.catalogo_ampliado.personas-relaciones",
        "gobierno.catalogo_ampliado.gestion-documental",
        "gobierno.catalogo_ampliado.vigencias-cumplimiento",
        "gobierno.catalogo_ampliado.administracion-empresarial",
    }
    assert expected_tabs.issubset(tab_ids)

    page = (ROOT / "frontend/src/pages/catalogo-ampliado/CatalogoAmpliadoDashboard.jsx").read_text(encoding="utf-8")
    for tid in expected_tabs:
        assert tid in page
    for ux_marker in ("Integridad SHA-256", "Mostrar inactivos", "Mostrar historial (inactivas)", "Vigentes", "Kardex"):
        assert ux_marker in page

    proc = subprocess.run(
        ["node", str(ROOT / "frontend/scripts/validate_enterprise_navigation.js")],
        cwd=str(ROOT / "frontend"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"validate_enterprise_navigation failed: {proc.stdout}\n{proc.stderr}"
    assert "ENTERPRISE_NAVIGATION_GUARDIAN=PASS" in proc.stdout
