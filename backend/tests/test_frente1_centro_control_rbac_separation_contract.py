import ast
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient


ROUTES_FILE = Path(__file__).resolve().parents[1] / "core" / "centro_control" / "routes.py"
FRONTEND_FILE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "CentroControl.jsx"

READ_ONLY_FUNCS = {
    "obtener_salud_sistema",
    "obtener_resumen_ejecutivo",
    "obtener_regresiones_modulo",
    "obtener_estado_fuentes",
    "obtener_alertas",
    "obtener_historial",
    "obtener_matriz_resolucion",
    "ping_centro_control",
    "obtener_estado_general",
    "obtener_salud_worker_autonomo",
    "obtener_handoffs_worker_autonomo",
    "obtener_estado_jobs",
    "obtener_bitacora",
    "obtener_metricas_estabilidad",
    "obtener_modulos_blindados",
    "websocket_status",
    "obtener_config_email",
    "obtener_config_whatsapp",
    "obtener_config_notificaciones",
    "listar_destinatarios",
    "resumen_destinatarios",
}

EDIT_FUNCS = {
    "reconocer_alerta",
    "crear_scheduler_job",
    "registrar_cambio_bitacora",
    "crear_destinatario",
    "actualizar_destinatario",
    "eliminar_destinatario",
}

EXECUTE_FUNCS = {
    "ejecutar_checks_regresion",
    "ejecutar_scheduler_job_manual",
    "notificar_alerta_critica",
    "notificar_test",
    "enviar_email_prueba",
    "enviar_alerta_critica_email",
    "enviar_whatsapp_prueba",
    "enviar_alerta_critica_whatsapp",
}


def _extract_route_permissions():
    src = ROUTES_FILE.read_text(encoding="utf-8")
    tree = ast.parse(src)
    found = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            seg = ast.get_source_segment(src, node) or ""
            for dec in node.decorator_list:
                d_str = ast.unparse(dec)
                if d_str.startswith("router.") and not d_str.startswith("router.websocket"):
                    perm = None
                    for candidate in ("CENTRO_CONTROL_VER", "CENTRO_CONTROL_EDITAR", "CENTRO_CONTROL_EJECUTAR"):
                        if f'require_explicit_permission("{candidate}")' in seg:
                            perm = candidate
                            break
                    found[node.name] = perm
    return found


def test_centro_control_no_unauthenticated_http_route_including_ping():
    perms = _extract_route_permissions()
    assert "ping_centro_control" in perms
    assert perms["ping_centro_control"] == "CENTRO_CONTROL_VER"
    unprotected = [name for name, p in perms.items() if p is None]
    assert unprotected == [], f"Rutas sin permiso explícito: {unprotected}"


def test_centro_control_separates_read_edit_and_execute_permissions():
    perms = _extract_route_permissions()
    for fn in READ_ONLY_FUNCS:
        assert perms.get(fn) == "CENTRO_CONTROL_VER", f"{fn} debe requerir CENTRO_CONTROL_VER"
    for fn in EDIT_FUNCS:
        assert perms.get(fn) == "CENTRO_CONTROL_EDITAR", f"{fn} debe requerir CENTRO_CONTROL_EDITAR"
    for fn in EXECUTE_FUNCS:
        assert perms.get(fn) == "CENTRO_CONTROL_EJECUTAR", f"{fn} debe requerir CENTRO_CONTROL_EJECUTAR"


def test_centro_control_ping_rejects_anonymous_401():
    from core.centro_control import routes as cc_routes

    app = FastAPI()
    app.include_router(cc_routes.router)
    client = TestClient(app)
    resp = client.get("/api/centro-control/ping")
    assert resp.status_code == 401


def test_centro_control_frontend_uses_canonical_test_notification_paths():
    src = FRONTEND_FILE.read_text(encoding="utf-8")
    assert "/centro-control/notificaciones/email/test" not in src
    assert "/centro-control/notificaciones/whatsapp/test" not in src
    assert "/centro-control/email/test" in src
    assert "/centro-control/whatsapp/test" in src
