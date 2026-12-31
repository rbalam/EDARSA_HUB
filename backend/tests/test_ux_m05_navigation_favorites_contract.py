"""Pruebas de regresión UX-M05 — Navegación y Favoritos (concurrencia, SQL ordenado,
aislamiento por usuario, recuperación ante fallas temporales y cero duplicación).

Fixtures 100% sintéticos (sin PII, correos reales, UUIDs reales ni acceso a Producción).
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-only-not-production-32bytes")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test-only")

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core.security import AUTH_COOKIE_NAME, create_access_token
from modules.sistema import menu_routes
from modules.sistema.menu_service import MenuService

MENU_CTX_SVC_PATH = ROOT / "frontend/src/services/menuContextService.js"
USE_FAV_HOOK_PATH = ROOT / "frontend/src/hooks/useMenuFavorites.js"
NAV_MENU_PATH = ROOT / "frontend/src/components/navigation/EnterpriseNavigationMenu.jsx"
SIDEBAR_MENU_PATH = ROOT / "frontend/src/components/navigation/EnterpriseSidebarMenu.jsx"


# ---------------------------------------------------------------------------
# 1. Contratos estáticos: cero efectos secundarios en setState, cero duplicación,
#    cero interferencia PWA y preservación de contratos certificados previos
# ---------------------------------------------------------------------------

def test_no_side_effects_inside_react_state_updaters_and_shared_hook_reuse():
    nav_src = NAV_MENU_PATH.read_text(encoding="utf-8")
    sidebar_src = SIDEBAR_MENU_PATH.read_text(encoding="utf-8")
    hook_src = USE_FAV_HOOK_PATH.read_text(encoding="utf-8")
    svc_src = MENU_CTX_SVC_PATH.read_text(encoding="utf-8")

    # Ambos componentes delegan al hook canónico compartido sin duplicar persistencia ni localStorage.
    for label, src in (("EnterpriseNavigationMenu", nav_src), ("EnterpriseSidebarMenu", sidebar_src)):
        assert "useMenuFavorites" in src, f"{label} debe reutilizar useMenuFavorites"
        assert "saveMenuFavoritos(" not in src, f"{label} no debe llamar saveMenuFavoritos directamente"
        assert "fetchMenuFavoritos(" not in src, f"{label} no debe llamar fetchMenuFavoritos directamente"
        assert "edarsahub_menu_favorites" not in src, f"{label} no debe usar llave global localStorage"
        assert "localStorage" not in src, f"{label} no debe manipular localStorage de favoritos directamente"
        # Feedback visual claro de guardado y recuperación ante errores temporales
        assert 'data-testid="favorites-sync-status"' in src, f"{label} debe mostrar estado visual de guardado"
        assert "Reintentar" in src, f"{label} debe ofrecer botón Reintentar ante fallas temporales"
        assert "aria-pressed=" in src, f"{label} debe exponer aria-pressed en botón de favorito"

    # El hook canónico no ejecuta llamadas de red ni localStorage dentro de updaters de setState
    assert "createMenuFavoritesCoordinator" in hook_src
    assert "resolveFavoriteUserScopeKey" in hook_src
    assert not re.search(r"setSyncState\s*\(\s*\w+\s*=>", hook_src)

    # El servicio canónico aísla caché por usuario con prefijo versionado y nunca toca PWA/serviceWorker
    assert "edarsahub_menu_favorites:v2:" in svc_src
    for src in (nav_src, sidebar_src, hook_src, svc_src):
        assert "serviceWorker" not in src
        assert "caches.open" not in src


# ---------------------------------------------------------------------------
# 2. Pruebas conductuales Node.js sobre menuContextService.js real:
#    cambios rápidos, orden SQL, descarte de respuestas obsoletas, recarga,
#    cambio de usuario, cambio de unidad y recuperación de fallas temporales
# ---------------------------------------------------------------------------

def test_frontend_favorites_coordinator_concurrency_isolation_and_recovery():
    svc_src = MENU_CTX_SVC_PATH.read_text(encoding="utf-8")
    # Convertir import de api en stub inyectado para ejecutar la lógica real en Node puro (sin transpilar)
    stripped = re.sub(
        r'^import\s+api\s+from\s+"\.\./lib/api";\s*',
        'const api = { get: async () => ({ data: {} }), put: async () => ({ data: {} }) };\n',
        svc_src,
        count=1,
        flags=re.MULTILINE,
    )

    test_driver = r"""
function assert(cond, msg) {
  if (!cond) throw new Error("ASSERT_FAILED: " + msg);
}
function eq(a, b, msg) {
  const ja = JSON.stringify(a);
  const jb = JSON.stringify(b);
  if (ja !== jb) throw new Error(`ASSERT_EQ_FAILED (${msg}): ${ja} !== ${jb}`);
}
function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
function makeMemoryStorage() {
  const map = new Map();
  return {
    _map: map,
    getItem(k) { return map.has(k) ? map.get(k) : null; },
    setItem(k, v) { map.set(k, String(v)); },
  };
}

async function runAll() {
  // === Caso A: Cambios rápidos serializados + descarte de respuesta obsoleta ===
  const storage = makeMemoryStorage();
  const initialGet = deferred();
  const saveCalls = [];
  let inFlightSaves = 0;
  let maxConcurrentSaves = 0;
  const states = [];

  const coord = createMenuFavoritesCoordinator({
    fetchFn: () => initialGet.promise,
    saveFn: (rutas, opts) => {
      inFlightSaves += 1;
      maxConcurrentSaves = Math.max(maxConcurrentSaves, inFlightSaves);
      const d = deferred();
      saveCalls.push({ rutas: [...rutas], clientSeq: opts.clientSeq, d });
      return d.promise.finally(() => { inFlightSaves -= 1; });
    },
    readCacheFn: (k) => readCachedMenuFavorites(k, storage),
    writeCacheFn: (k, r) => writeCachedMenuFavorites(k, r, storage),
    onStateChange: (s) => states.push(s),
  });

  const scopeA = resolveFavoriteUserScopeKey({ usuario_id: 101, email: "u101@synth.local" });
  const scopeB = resolveFavoriteUserScopeKey({ usuario_id: 202, email: "u202@synth.local" });
  assert(scopeA === "uid:101" && scopeB === "uid:202" && scopeA !== scopeB, "isolated scopes");
  assert(resolveFavoriteUserScopeKey(null) === null, "null user must fail-closed");

  const loadPromiseA = coord.setUserScope(scopeA);

  // 4 clics rápidos ANTES de que responda el GET inicial
  const p1 = coord.toggle("/comercial");
  const p2 = coord.toggle("/finanzas");
  const p3 = coord.toggle("/inventarios");
  const p4 = coord.toggle("/finanzas"); // quita /finanzas -> esperado final: ["/inventarios", "/comercial"]

  // Sólo 1 PUT en vuelo a la vez (serializado)
  assert(saveCalls.length === 1, "only first PUT sent while in flight");
  eq(saveCalls[0].rutas, ["/comercial"], "first PUT payload");
  eq(coord.getState().routes, ["/inventarios", "/comercial"], "optimistic latest state");
  assert(coord.getState().saveStatus === "saving", "visual saving status");

  // GET inicial obsoleto responde tarde con datos viejos -> DEBE descartarse
  initialGet.resolve({ rutas: ["/legacy-old"], has_configuracion: true, total: 1 });
  await loadPromiseA;
  eq(coord.getState().routes, ["/inventarios", "/comercial"], "stale GET discarded");

  // PUT #1 responde con ["/comercial"] -> DEBE descartarse y disparar PUT #2 con versión más reciente
  saveCalls[0].d.resolve({ rutas: ["/comercial"], has_configuracion: true, total: 1, client_seq: saveCalls[0].clientSeq });
  await new Promise(r => setTimeout(r, 0));

  assert(saveCalls.length === 2, "trailing coalesced PUT sent after PUT #1");
  eq(saveCalls[1].rutas, ["/inventarios", "/comercial"], "second PUT has exact final ordered state");
  assert(maxConcurrentSaves === 1, "strictly serialized single-flight PUTs");

  saveCalls[1].d.resolve({ rutas: ["/inventarios", "/comercial"], has_configuracion: true, total: 2, client_seq: saveCalls[1].clientSeq });
  await Promise.all([p1, p2, p3, p4]);

  eq(coord.getState().routes, ["/inventarios", "/comercial"], "confirmed SQL state");
  assert(coord.getState().saveStatus === "saved", "visual saved status");
  assert(coord.getState().hasPendingChanges === false, "no pending changes after save");

  // === Caso B: Recarga completa (nuevo coordinador leyendo cache de usuario + SQL) ===
  const coordReload = createMenuFavoritesCoordinator({
    fetchFn: async () => ({ rutas: ["/inventarios", "/comercial"], has_configuracion: true, total: 2 }),
    saveFn: async (r) => ({ rutas: r, has_configuracion: true, total: r.length }),
    readCacheFn: (k) => readCachedMenuFavorites(k, storage),
    writeCacheFn: (k, r) => writeCachedMenuFavorites(k, r, storage),
  });
  await coordReload.setUserScope(scopeA);
  eq(coordReload.getState().routes, ["/inventarios", "/comercial"], "reload preserves ordered favorites");
  coordReload.dispose();

  // === Caso C: Cambio de usuario (aislamiento total y descarte de PUT/GET del usuario previo) ===
  const slowUserAPut = deferred();
  const userBGet = deferred();
  let fetchCount = 0;
  const coordSwitch = createMenuFavoritesCoordinator({
    fetchFn: () => {
      fetchCount += 1;
      if (fetchCount === 1) return Promise.resolve({ rutas: ["/comercial"], has_configuracion: true, total: 1 });
      return userBGet.promise;
    },
    saveFn: () => slowUserAPut.promise,
    readCacheFn: (k) => readCachedMenuFavorites(k, storage),
    writeCacheFn: (k, r) => writeCachedMenuFavorites(k, r, storage),
  });

  await coordSwitch.setUserScope(scopeA);
  eq(coordSwitch.getState().routes, ["/comercial"], "user A loaded");

  // Dispara PUT lento para usuario A y cambia inmediatamente a usuario B
  const pSlowA = coordSwitch.toggle("/compras");
  const pSwitchB = coordSwitch.setUserScope(scopeB);

  // Usuario B nunca ve favoritos de Usuario A
  eq(coordSwitch.getState().routes, [], "user B starts clean with zero leak from user A");
  assert(coordSwitch.getState().userScopeKey === scopeB, "scope switched to B");

  // El PUT lento de Usuario A resuelve tarde -> DEBE descartarse
  slowUserAPut.resolve({ rutas: ["/compras", "/comercial"], has_configuracion: true, total: 2 });
  await pSlowA;
  eq(coordSwitch.getState().routes, [], "stale user A PUT discarded after user switch");

  userBGet.resolve({ rutas: ["/rh"], has_configuracion: true, total: 1 });
  await pSwitchB;
  eq(coordSwitch.getState().routes, ["/rh"], "user B owns only its own SQL favorites");
  eq(readCachedMenuFavorites(scopeA, storage), ["/compras", "/comercial"].slice(0, 2), "user A cache isolated under A key");
  eq(readCachedMenuFavorites(scopeB, storage), ["/rh"], "user B cache isolated under B key");
  coordSwitch.dispose();

  // === Caso D: Falla temporal 503 -> estado visual error -> Reintentar recupera -> 200 ===
  let attempt = 0;
  const coordErr = createMenuFavoritesCoordinator({
    fetchFn: async () => ({ rutas: ["/comercial"], has_configuracion: true, total: 1 }),
    saveFn: async (r) => {
      attempt += 1;
      if (attempt === 1) {
        const err = new Error("Service Unavailable");
        err.response = { status: 503, data: { detail: { message: "Error temporal SQL" } } };
        throw err;
      }
      return { rutas: r, has_configuracion: true, total: r.length };
    },
    readCacheFn: (k) => readCachedMenuFavorites(k, storage),
    writeCacheFn: (k, r) => writeCachedMenuFavorites(k, r, storage),
  });

  await coordErr.setUserScope("uid:303");
  await coordErr.toggle("/tablero-ejecutivo");
  assert(coordErr.getState().saveStatus === "error", "error status shown on 503");
  assert(coordErr.getState().hasPendingChanges === true, "pending changes preserved for retry");
  assert(coordErr.getState().errorMessage.includes("Error temporal SQL"), "clear error message exposed");
  eq(coordErr.getState().confirmedRoutes, ["/comercial"], "last confirmed SQL snapshot preserved");

  // Reintento exitoso recupera estado sin perder la intención del usuario
  await coordErr.retrySave();
  assert(coordErr.getState().saveStatus === "saved", "retry recovers cleanly to saved");
  assert(coordErr.getState().hasPendingChanges === false, "pending flag cleared after retry");
  eq(coordErr.getState().routes, ["/tablero-ejecutivo", "/comercial"], "retried routes persisted");

  // === Caso E: Descartar cambios pendientes ante error persistente ===
  attempt = 0; // próximo save volverá a fallar
  await coordErr.toggle("/presupuestos");
  assert(coordErr.getState().saveStatus === "error", "error status on second failure");
  coordErr.discardPendingChanges();
  assert(coordErr.getState().saveStatus === "idle", "discard resets saveStatus to idle");
  eq(coordErr.getState().routes, ["/tablero-ejecutivo", "/comercial"], "discard restores last confirmed SQL state");

  // === Caso F: Cambio de unidad de negocio no destruye favoritos de otras unidades ===
  const unitAlphaItems = [{ path: "/comercial", favoriteEligible: true }, { path: "/tablero-ejecutivo", favoriteEligible: true }];
  const unitBetaItems = [{ path: "/tablero-ejecutivo", favoriteEligible: true }, { path: "/finanzas", favoriteEligible: true }];
  const filterForUnit = (routes, items) => routes.filter(r => items.some(it => it.path === r && it.favoriteEligible));
  eq(filterForUnit(coordErr.getState().routes, unitAlphaItems), ["/tablero-ejecutivo", "/comercial"], "unit alpha shows both");
  eq(filterForUnit(coordErr.getState().routes, unitBetaItems), ["/tablero-ejecutivo"], "unit beta filters without mutating SQL");
  eq(coordErr.getState().routes, ["/tablero-ejecutivo", "/comercial"], "underlying user favorites preserved across unit switches");

  // === Caso G: Falla temporal al cargar -> loadStatus error -> reload recupera ===
  let loadAttempt = 0;
  const coordLoadErr = createMenuFavoritesCoordinator({
    fetchFn: async () => {
      loadAttempt += 1;
      if (loadAttempt === 1) {
        const err = new Error("Timeout");
        err.code = "ECONNABORTED";
        throw err;
      }
      return { rutas: ["/finanzas"], has_configuracion: true, total: 1 };
    },
    saveFn: async (r) => ({ rutas: r, has_configuracion: true, total: r.length }),
    readCacheFn: () => null,
    writeCacheFn: () => {},
  });
  await coordLoadErr.setUserScope("uid:404");
  assert(coordLoadErr.getState().loadStatus === "error", "temporary load failure surfaced");
  await coordLoadErr.load();
  assert(coordLoadErr.getState().loadStatus === "ready", "reload recovers cleanly");
  eq(coordLoadErr.getState().routes, ["/finanzas"], "reloaded favorites match SQL");

  coord.dispose();
  coordErr.dispose();
  coordLoadErr.dispose();
  console.log("FRONTEND_FAVORITES_COORDINATOR_TESTS=PASS");
}

runAll().catch(err => {
  console.error(err);
  process.exit(1);
});
"""

    script = stripped + "\n" + test_driver
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "FRONTEND_FAVORITES_COORDINATOR_TESTS=PASS" in proc.stdout


# ---------------------------------------------------------------------------
# 3. Pruebas Backend SQL: persistencia ordenada con lock por usuario,
#    aislamiento multiusuario y HTTP 503 recuperable ante fallas temporales
# ---------------------------------------------------------------------------

class _SynthFavoritesStore:
    def __init__(self):
        self.rows: dict[tuple[str, str], dict] = {}
        self.active_writers: dict[str, int] = {}
        self.max_concurrent_writers: dict[str, int] = {}
        self.sql_log: list[str] = []
        self._meta_lock = threading.Lock()


class _SynthFavoritesCursor:
    def __init__(self, store: _SynthFavoritesStore, delay_s: float = 0.0):
        self.store = store
        self.delay_s = delay_s
        self._one = None
        self._all = []

    def execute(self, sql: str, params=None):
        s = " ".join(sql.split())
        self.store.sql_log.append(s)
        p = tuple(params or ())

        if "OBJECT_ID('dbo.Usuario_MenuFavoritos'" in s:
            self._one = {"Existe": 1}
            return

        if "SELECT COUNT(1) AS Total FROM dbo.Usuario_MenuFavoritos" in s:
            uid = str(p[0])
            total = sum(1 for (u, _) in self.store.rows if u == uid)
            self._one = {"Total": total}
            return

        if "SELECT Ruta FROM dbo.Usuario_MenuFavoritos" in s:
            uid = str(p[0])
            active = [
                row for (u, _), row in self.store.rows.items()
                if u == uid and row["Activo"] == 1
            ]
            active.sort(key=lambda r: (r["Orden"], r["ID"]))
            self._all = [{"Ruta": r["Ruta"]} for r in active]
            return

        if "UPDATE dbo.Usuario_MenuFavoritos" in s and "SET Activo = 0" in s:
            uid = str(p[1])
            with self.store._meta_lock:
                cur_w = self.store.active_writers.get(uid, 0) + 1
                self.store.active_writers[uid] = cur_w
                self.store.max_concurrent_writers[uid] = max(
                    self.store.max_concurrent_writers.get(uid, 0), cur_w
                )
            if self.delay_s:
                time.sleep(self.delay_s)
            for (u, _), row in self.store.rows.items():
                if u == uid:
                    row["Activo"] = 0
            with self.store._meta_lock:
                self.store.active_writers[uid] = max(0, self.store.active_writers.get(uid, 1) - 1)
            return

        if "DECLARE @UsuarioID INT" in s and "dbo.Usuario_MenuFavoritos" in s:
            uid, ruta, orden = str(p[0]), str(p[1]), int(p[2])
            key = (uid, ruta)
            if key in self.store.rows:
                self.store.rows[key]["Orden"] = orden
                self.store.rows[key]["Activo"] = 1
            else:
                self.store.rows[key] = {
                    "ID": len(self.store.rows) + 1,
                    "UsuarioID": uid,
                    "Ruta": ruta,
                    "Orden": orden,
                    "Activo": 1,
                }
            return

    def fetchone(self):
        return self._one

    def fetchall(self):
        return list(self._all)


class _SynthFavoritesConn:
    def __init__(self, store: _SynthFavoritesStore, delay_s: float = 0.0):
        self.store = store
        self.delay_s = delay_s
        self.committed = False
        self.rolled_back = False

    def cursor(self, as_dict=True):
        return _SynthFavoritesCursor(self.store, delay_s=self.delay_s)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


def test_backend_favorites_per_user_ordered_serialization_and_isolation(monkeypatch):
    store = _SynthFavoritesStore()
    svc = MenuService()
    allowed_by_user = {
        "101": {"/tablero-ejecutivo", "/comercial", "/finanzas", "/inventarios"},
        "202": {"/tablero-ejecutivo", "/rh"},
    }

    monkeypatch.setattr(svc, "_get_connection", lambda: _SynthFavoritesConn(store, delay_s=0.03))
    monkeypatch.setattr(svc, "_resolver_usuario_id_canonico", lambda _cur, u: str(u["UsuarioID"]))
    monkeypatch.setattr(svc, "_rutas_menu_permitidas_usuario", lambda _cur, uid: allowed_by_user[str(uid)])

    # Concurrencia para el mismo usuario 101 + usuario aislado 202 en paralelo
    work = [
        ({"UsuarioID": 101}, ["/comercial", "/finanzas"]),
        ({"UsuarioID": 101}, ["/inventarios", "/comercial", "/no-autorizada"]),
        ({"UsuarioID": 202}, ["/rh", "/comercial"]),
    ]

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(svc.actualizar_favoritos_current_user, u, r) for u, r in work]
        results = [f.result() for f in futures]

    # El lock por usuario garantiza 0 escritores concurrentes traslapados para el mismo UsuarioID
    assert store.max_concurrent_writers.get("101", 0) == 1
    assert any("WITH (UPDLOCK, HOLDLOCK)" in q for q in store.sql_log)

    # Aislamiento estricto por usuario y preservación RBAC (ruta no autorizada filtrada)
    r101 = svc.obtener_favoritos_current_user({"UsuarioID": 101})
    r202 = svc.obtener_favoritos_current_user({"UsuarioID": 202})
    assert r101["usuario_id"] == "101"
    assert "/no-autorizada" not in r101["rutas"]
    assert "/rh" not in r101["rutas"]
    assert r202["usuario_id"] == "202"
    assert r202["rutas"] == ["/rh"]
    assert "/comercial" not in r202["rutas"]


def test_backend_favorites_transient_503_and_recovery_without_rbac_regression(monkeypatch):
    app = FastAPI()
    app.include_router(menu_routes.router)
    client = TestClient(app)

    synth_user = {
        "id": "101",
        "usuario_id": 101,
        "UsuarioID": 101,
        "email": "synth.u101@edarsa.local",
        "role": "OPERADOR",
        "active": True,
    }
    monkeypatch.setattr("core.security.verify_token_session_active", AsyncMock(return_value=True))
    monkeypatch.setattr("core.security._get_user_sql_only", AsyncMock(return_value=(synth_user, "SQL_USUARIO_CATALOGO")))

    store = _SynthFavoritesStore()
    state = {"fail_sql": True}
    svc = MenuService()

    def _conn_factory():
        if state["fail_sql"]:
            raise RuntimeError("Transient SQL outage")
        return _SynthFavoritesConn(store)

    monkeypatch.setattr(svc, "_get_connection", _conn_factory)
    monkeypatch.setattr(svc, "_resolver_usuario_id_canonico", lambda _cur, u: str(u["UsuarioID"]))
    monkeypatch.setattr(svc, "_rutas_menu_permitidas_usuario", lambda _cur, _uid: {"/comercial", "/finanzas"})
    monkeypatch.setattr(menu_routes, "get_menu_service", lambda: svc)

    token = create_access_token("101", "synth.u101@edarsa.local", "OPERADOR", usuario_id=101, session_id="sid-m05-1")

    # 1. Anónimo siempre 401 (RBAC intacto)
    assert client.get("/api/sistema/menus/favoritos").status_code == 401
    assert client.put("/api/sistema/menus/favoritos", json={"rutas": ["/comercial"]}).status_code == 401

    # 2. Falla SQL temporal -> 503 explícito (tanto Cookie como Bearer)
    r_get_503 = client.get("/api/sistema/menus/favoritos", cookies={AUTH_COOKIE_NAME: token})
    assert r_get_503.status_code == 503
    assert r_get_503.json()["detail"]["error_code"] == "MENU_FAVORITES_BACKEND_UNAVAILABLE"

    r_put_503 = client.put(
        "/api/sistema/menus/favoritos",
        json={"rutas": ["/finanzas", "/comercial"], "client_seq": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r_put_503.status_code == 503
    assert r_put_503.json()["detail"]["error_code"] == "MENU_FAVORITES_BACKEND_UNAVAILABLE"

    # 3. Recuperación automática -> 200 manteniendo orden exacto y client_seq
    state["fail_sql"] = False
    r_put_200 = client.put(
        "/api/sistema/menus/favoritos",
        json={"rutas": ["/finanzas", "/comercial"], "client_seq": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r_put_200.status_code == 200
    body = r_put_200.json()
    assert body["rutas"] == ["/finanzas", "/comercial"]
    assert body["client_seq"] == 7
    assert body["usuario_id"] == "101"

    r_get_200 = client.get("/api/sistema/menus/favoritos", cookies={AUTH_COOKIE_NAME: token})
    assert r_get_200.status_code == 200
    assert r_get_200.json()["rutas"] == ["/finanzas", "/comercial"]


def test_p0_pool_and_nonblocking_preserved_after_m05_reconciliation():
    """HO-UX-WORKERCONTROLP-B6C668C1D4FFB5BB: preserva pool canónico web y asyncio.to_thread tras reconciliar PREP-UX-C996BEBEE01B."""
    service_src = (ROOT / "backend/modules/sistema/menu_service.py").read_text(encoding="utf-8")
    routes_src = (ROOT / "backend/modules/sistema/menu_routes.py").read_text(encoding="utf-8")

    assert "def _get_readonly_connection(self):" in service_src
    assert "POOL_CONTEXT_WEB" in service_src
    assert service_src.count("conn = self._get_readonly_connection()") >= 2
    assert "_FAVORITES_USER_LOCKS" in service_src
    assert "WITH (UPDLOCK, HOLDLOCK)" in service_src

    assert "import asyncio" in routes_src
    assert "await asyncio.to_thread(" in routes_src
    assert "await asyncio.to_thread(service.obtener_favoritos_current_user, current_user)" in routes_src
    assert "await asyncio.to_thread(service.actualizar_favoritos_current_user, current_user, rutas)" in routes_src
    assert "MENU_FAVORITES_BACKEND_UNAVAILABLE" in routes_src


def test_multitab_favorites_storage_sync_and_user_isolation():
    """HO-UX-WORKERCONTROLP-B6C668C1D4FFB5BB: verifica sincronización multi-pestaña por usuario sin fuga ni sobrescritura de ediciones locales."""
    import textwrap

    hook_src = USE_FAV_HOOK_PATH.read_text(encoding="utf-8")
    assert 'window.addEventListener("storage", handleStorage)' in hook_src
    assert "getFavoritesStorageKey(userScopeKey)" in hook_src
    assert "applyExternalRoutes" in hook_src

    svc_path = MENU_CTX_SVC_PATH
    node_script = textwrap.dedent(
        f"""
        const fs = require('fs');
        const vm = require('vm');

        const raw = fs.readFileSync({json.dumps(str(svc_path))}, 'utf8');
        const transformed = raw
          .replace(/import api from ["']\\.\\.\\/lib\\/api["'];?/, "const api = {{}};")
          .replace(/export const /g, "const ")
          .replace(/export async function /g, "async function ")
          .replace(/export function /g, "function ")
          + `
          module.exports = {{
            createMenuFavoritesCoordinator,
            getFavoritesStorageKey,
            readCachedMenuFavorites,
            writeCachedMenuFavorites,
          }};
          `;

        const sandbox = {{ module: {{ exports: {{}} }}, exports: {{}}, console }};
        vm.runInNewContext(transformed, sandbox, {{ filename: 'menuContextService.js' }});
        const mod = sandbox.module.exports;

        (async () => {{
          const store = new Map();
          const fakeStorage = {{
            getItem: (k) => (store.has(k) ? store.get(k) : null),
            setItem: (k, v) => store.set(k, String(v)),
          }};

          let tabAPutCount = 0;
          let tabBPutCount = 0;
          let tabCPutCount = 0;

          const tabA = mod.createMenuFavoritesCoordinator({{
            fetchFn: async () => ({{ rutas: ['/tablero-ejecutivo'], has_configuracion: true }}),
            saveFn: async (rutas) => {{
              tabAPutCount += 1;
              return {{ rutas, has_configuracion: true }};
            }},
            readCacheFn: (scope) => mod.readCachedMenuFavorites(scope, fakeStorage),
            writeCacheFn: (scope, rutas) => mod.writeCachedMenuFavorites(scope, rutas, fakeStorage),
          }});

          const tabB = mod.createMenuFavoritesCoordinator({{
            fetchFn: async () => ({{ rutas: ['/tablero-ejecutivo'], has_configuracion: true }}),
            saveFn: async (rutas) => {{
              tabBPutCount += 1;
              return {{ rutas, has_configuracion: true }};
            }},
            readCacheFn: (scope) => mod.readCachedMenuFavorites(scope, fakeStorage),
            writeCacheFn: (scope, rutas) => mod.writeCachedMenuFavorites(scope, rutas, fakeStorage),
          }});

          const tabC = mod.createMenuFavoritesCoordinator({{
            fetchFn: async () => ({{ rutas: ['/finanzas'], has_configuracion: true }}),
            saveFn: async (rutas) => {{
              tabCPutCount += 1;
              return {{ rutas, has_configuracion: true }};
            }},
            readCacheFn: (scope) => mod.readCachedMenuFavorites(scope, fakeStorage),
            writeCacheFn: (scope, rutas) => mod.writeCachedMenuFavorites(scope, rutas, fakeStorage),
          }});

          await tabA.setUserScope('uid:8');
          await tabB.setUserScope('uid:8');
          await tabC.setUserScope('uid:9');

          // 1. Tab A guarda un nuevo favorito -> escribe key aislada uid:8
          await tabA.toggle('/comercial');
          const keyUser8 = mod.getFavoritesStorageKey('uid:8');
          const keyUser9 = mod.getFavoritesStorageKey('uid:9');
          if (keyUser8 === keyUser9) throw new Error('Storage keys collided across users');
          const persistedUser8 = JSON.parse(fakeStorage.getItem(keyUser8));
          if (JSON.stringify(persistedUser8) !== JSON.stringify(['/comercial', '/tablero-ejecutivo'])) {{
            throw new Error('Unexpected persisted routes for uid:8: ' + JSON.stringify(persistedUser8));
          }}

          // 2. Tab B (mismo usuario uid:8) recibe storage event -> sincroniza sin disparar PUT redundante
          tabB.applyExternalRoutes(persistedUser8);
          if (JSON.stringify(tabB.getState().routes) !== JSON.stringify(['/comercial', '/tablero-ejecutivo'])) {{
            throw new Error('Tab B did not sync routes from Tab A');
          }}
          if (tabBPutCount !== 0) throw new Error('Tab B must not issue redundant PUT on external sync');

          // 3. Tab C (usuario uid:9) permanece aislado
          if (JSON.stringify(tabC.getState().routes) !== JSON.stringify(['/finanzas'])) {{
            throw new Error('Cross-user leak into Tab C');
          }}
          if (tabCPutCount !== 0) throw new Error('Tab C must not issue PUT');

          // 4. Si Tab B tiene cambios pendientes sin guardar (error 503), un evento externo no debe pisarlos
          const tabBPending = mod.createMenuFavoritesCoordinator({{
            fetchFn: async () => ({{ rutas: ['/tablero-ejecutivo'], has_configuracion: true }}),
            saveFn: async () => {{ throw {{ response: {{ status: 503 }} }}; }},
            readCacheFn: (scope) => mod.readCachedMenuFavorites(scope, fakeStorage),
            writeCacheFn: (scope, rutas) => mod.writeCachedMenuFavorites(scope, rutas, fakeStorage),
          }});
          await tabBPending.setUserScope('uid:8');
          await tabBPending.toggle('/operaciones');
          if (!tabBPending.getState().hasPendingChanges) throw new Error('Expected pending changes after 503');
          tabBPending.applyExternalRoutes(['/tablero-ejecutivo']);
          if (!tabBPending.getState().routes.includes('/operaciones')) {{
            throw new Error('External sync clobbered local pending unsaved favorite!');
          }}

          console.log('NODE_M5_MULTITAB_OK');
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """
    )
    proc = subprocess.run(
        ["node", "-e", node_script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"Node multi-tab test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "NODE_M5_MULTITAB_OK" in proc.stdout
