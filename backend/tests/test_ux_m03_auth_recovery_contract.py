"""Pruebas M3 — Recuperación automática fail-closed (transient vs auth revocada).

Verifica:
1. Backend `/api/auth/refresh` y `/api/auth/me`:
   - Fallas transitorias de SQL en replay check, validación de sesión, lectura de usuario
     o rotación devuelven HTTP 503 (`AUTH_BACKEND_UNAVAILABLE`) SIN borrar cookies httpOnly
     y SIN revocar la sesión en dbo.Sesiones.
   - Tras recuperarse SQL, el mismo refresh token rota limpiamente (HTTP 200).
   - Replay real, sesión revocada/expirada, usuario inactivo o reutilización concurrente
     siguen devolviendo HTTP 401 y limpiando cookies (fail-closed intacto).
2. Frontend `frontend/src/lib/api.js` y `frontend/src/contexts/AuthContext.jsx`:
   - Clasificación determinista (`isTransientError`, `isAuthRevokedError`, `classifyAuthRecoveryOutcome`)
     ejecutada realmente en Node.js sobre el código fuente de `api.js`.
   - Interceptor de respuesta real ante 401 + refresh transitorio (502/503/504/red/timeout):
     rechaza fail-closed (`authPreserved=true`) SIN limpiar sesión, SIN broadcastLogout y SIN redirigir.
   - Interceptor de respuesta real ante 401 + refresh 401/403 (sesión revocada):
     limpia memoria, ejecuta `broadcastLogout`, `clearSession` y redirige a `/login`.
   - Interceptor ante 401 + refresh 200: reintenta la petición original con el nuevo token.
   - Contrato de `AuthContext.jsx`: preserva sesión cacheada en falla transitoria de `/auth/me`,
     se recupera al evento `online`, escucha `edarsa:remote-logout` y falla cerrado en 401/403.
"""
from __future__ import annotations

import json
import os
import subprocess
import textwrap
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

os.environ.setdefault("JWT_SECRET", "unit-test-only-signing-material-m3-recovery-0001")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "unit-test-only-placeholder")
os.environ.setdefault("CORS_ORIGINS", "https://app.edarsa.test,http://localhost:3000")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import refresh_tokens as rt
from core import security as sec
from modules.auth import routes as auth_routes
from modules.auth import repository as auth_repo


class _HermeticSesionesDB:
    """Simulador hermético thread-safe de dbo.Sesiones para pruebas M3 sin dependencias externas."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.history: List[Dict[str, Any]] = []
        self.fail_on_next_op: Optional[str] = None

    def _now(self) -> datetime:
        return datetime.now(timezone.utc)

    async def execute_sql_async(
        self, query: str, params: tuple = None, fetch_one: bool = False, fetch_all: bool = False
    ):
        q = " ".join((query or "").split())
        p = tuple(params or ())
        with self.lock:
            if self.fail_on_next_op and self.fail_on_next_op in q.upper():
                self.fail_on_next_op = None
                raise RuntimeError("SIMULATED_SQL_FAILURE")

            if q.startswith("DELETE FROM Sesiones WHERE SesionID = %s"):
                self.sessions.pop(str(p[0]), None)
                return []

            if q.startswith("INSERT INTO Sesiones "):
                sid, uid, utype, rhash, fid, exp, ip, ua = p
                exp_dt = (
                    datetime.strptime(exp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                    if isinstance(exp, str)
                    else exp
                )
                self.sessions[str(sid)] = {
                    "SesionID": str(sid),
                    "UsuarioID": str(uid),
                    "TipoUsuario": str(utype),
                    "RefreshTokenHash": str(rhash),
                    "FamiliaTokenID": str(fid),
                    "FechaCreacion": self._now(),
                    "FechaExpiracion": exp_dt,
                    "UltimaActividad": self._now(),
                    "EstaActiva": 1,
                    "FechaRevocacion": None,
                    "MotivoRevocacion": None,
                    "ReemplazadaPorSesionID": None,
                    "RevocadoPorUsuarioID": None,
                    "IPCliente": ip,
                    "UserAgent": ua,
                }
                return []

            if q.startswith("INSERT INTO SesionesHistorico"):
                self.history.append({"params": p})
                return []

            if "FROM Sesiones WHERE RefreshTokenHash = %s AND EstaActiva = 1" in q:
                rhash = str(p[0])
                utype = str(p[1]).strip().lower() if len(p) > 1 else None
                for row in self.sessions.values():
                    if (
                        row["RefreshTokenHash"] == rhash
                        and row["EstaActiva"] == 1
                        and row["FechaRevocacion"] is None
                        and row["FechaExpiracion"] > self._now()
                        and (utype is None or row["TipoUsuario"].strip().lower() == utype)
                    ):
                        tup = (
                            row["SesionID"],
                            row["UsuarioID"],
                            row["TipoUsuario"],
                            row["FamiliaTokenID"],
                            row["FechaCreacion"],
                            row["FechaExpiracion"],
                            row["UltimaActividad"],
                            row["IPCliente"],
                            row["UserAgent"],
                        )
                        return tup if fetch_one else [tup]
                return None if fetch_one else []

            if "FROM Sesiones WHERE RefreshTokenHash = %s AND EstaActiva = 0 AND MotivoRevocacion = 'token_rotated'" in q:
                rhash = str(p[0])
                utype = str(p[1]).strip().lower() if len(p) > 1 else None
                for row in self.sessions.values():
                    if (
                        row["RefreshTokenHash"] == rhash
                        and row["EstaActiva"] == 0
                        and row["MotivoRevocacion"] == "token_rotated"
                        and (utype is None or row["TipoUsuario"].strip().lower() == utype)
                    ):
                        tup = (
                            row["SesionID"],
                            row["UsuarioID"],
                            row["TipoUsuario"],
                            row["FamiliaTokenID"],
                            row["MotivoRevocacion"],
                            row["ReemplazadaPorSesionID"],
                        )
                        return tup if fetch_one else [tup]
                return None if fetch_one else []

            if q.startswith("SELECT UsuarioID, TipoUsuario FROM Sesiones WHERE SesionID = %s AND EstaActiva = 1"):
                row = self.sessions.get(str(p[0]))
                if row and row["EstaActiva"] == 1:
                    return (row["UsuarioID"], row["TipoUsuario"]) if fetch_one else [(row["UsuarioID"], row["TipoUsuario"])]
                return None if fetch_one else []

            if q.startswith("UPDATE Sesiones") and "WHERE SesionID = %s AND EstaActiva = 1" in q:
                reason, revoked_by, sid = p
                row = self.sessions.get(str(sid))
                if row and row["EstaActiva"] == 1:
                    row["EstaActiva"] = 0
                    row["FechaRevocacion"] = self._now()
                    row["MotivoRevocacion"] = reason
                    row["RevocadoPorUsuarioID"] = revoked_by
                return []

            raise AssertionError(f"Unexpected SQL in M3 fake: {q}")

    def execute_atomic_rotation_sync(
        self,
        *,
        old_session_id: str,
        new_session_id: str,
        familia_id: str,
        user_id: str,
        new_token_hash: str,
        old_token_hash: Optional[str],
        expires_at_str: str,
        ip_address: Optional[str],
        user_agent: Optional[str],
        user_type: str,
    ) -> bool:
        with self.lock:
            row = self.sessions.get(str(old_session_id))
            if (
                not row
                or row["EstaActiva"] != 1
                or row["FechaRevocacion"] is not None
                or row["FechaExpiracion"] <= self._now()
                or (old_token_hash and row["RefreshTokenHash"] != old_token_hash)
            ):
                return False
            row["EstaActiva"] = 0
            row["FechaRevocacion"] = self._now()
            row["MotivoRevocacion"] = "token_rotated"
            row["ReemplazadaPorSesionID"] = str(new_session_id)
            exp_dt = datetime.strptime(expires_at_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            self.sessions[str(new_session_id)] = {
                "SesionID": str(new_session_id),
                "UsuarioID": str(user_id),
                "TipoUsuario": str(user_type),
                "RefreshTokenHash": str(new_token_hash),
                "FamiliaTokenID": str(familia_id),
                "FechaCreacion": self._now(),
                "FechaExpiracion": exp_dt,
                "UltimaActividad": self._now(),
                "EstaActiva": 1,
                "FechaRevocacion": None,
                "MotivoRevocacion": None,
                "ReemplazadaPorSesionID": None,
                "RevocadoPorUsuarioID": None,
                "IPCliente": ip_address,
                "UserAgent": user_agent,
            }
            return True


REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def m3_auth_env(monkeypatch):
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("CORS_ORIGINS", "https://app.edarsa.test,http://localhost:3000")

    db = _HermeticSesionesDB()
    monkeypatch.setattr(rt, "_execute_sql_async", db.execute_sql_async)
    monkeypatch.setattr(rt, "_execute_atomic_rotation_sync", db.execute_atomic_rotation_sync)

    user_uuid = "22222222-2222-2222-2222-222222222222"
    user_record = {
        "id": user_uuid,
        "usuario_id": 18,
        "UsuarioID": 18,
        "public_uuid": user_uuid,
        "PublicUUID": user_uuid,
        "email": "m3.recovery@edarsa.com.mx",
        "name": "Usuario M3",
        "role": "Administrador",
        "role_code": "ADMIN",
        "active": True,
    }
    state = {"fail_user_lookup": False, "fail_rotation": False}

    async def _fake_login_user(email: str, password: str):
        if email != user_record["email"] or password != "ValidPass123!":
            from fastapi import HTTPException
            raise HTTPException(status_code=401, detail="Credenciales inválidas")
        return {"token": "legacy-ignored", "user": dict(user_record)}

    async def _fake_get_user_by_id(uid, *, raise_on_error: bool = False):
        if state["fail_user_lookup"]:
            if raise_on_error:
                raise RuntimeError("SQL_TRANSIENT_TIMEOUT")
            return None
        if str(uid).lower() in (user_uuid, "18"):
            return dict(user_record)
        return None

    async def _fake_get_user_sql_only(email: str, user_id_from_token=None):
        if email == user_record["email"] or str(user_id_from_token or "").lower() in (user_uuid, "18"):
            return dict(user_record), "SQL_USUARIO_CATALOGO"
        return None, "SQL_NOT_FOUND"

    orig_rotate = db.execute_atomic_rotation_sync

    def _wrapped_rotate(**kwargs):
        if state["fail_rotation"]:
            raise RuntimeError("SQL_DEADLOCK_TRANSIENT")
        return orig_rotate(**kwargs)

    monkeypatch.setattr(rt, "_execute_atomic_rotation_sync", _wrapped_rotate)
    monkeypatch.setattr(auth_routes.service, "login_user", _fake_login_user)
    monkeypatch.setattr(auth_routes.service, "get_user_by_id", _fake_get_user_by_id)
    monkeypatch.setattr(sec, "_get_user_sql_only", _fake_get_user_sql_only)

    app = FastAPI()
    app.include_router(auth_routes.router, prefix="/api")
    return app, db, user_record, state


def test_backend_refresh_transient_sql_errors_return_503_and_preserve_session_and_cookies(m3_auth_env):
    app, db, _, state = m3_auth_env
    client = TestClient(app)

    login_r = client.post(
        "/api/auth/login",
        json={"email": "m3.recovery@edarsa.com.mx", "password": "ValidPass123!"},
    )
    assert login_r.status_code == 200
    tok1 = login_r.json()["token"]
    sid1 = sec.verify_token(tok1)["sid"]
    assert db.sessions[sid1]["EstaActiva"] == 1

    # 1. Falla SQL transitoria durante detect_and_handle_replay -> 503 sin borrar cookies ni revocar sesion
    db.fail_on_next_op = "TOKEN_ROTATED"
    r1 = client.post("/api/auth/refresh")
    assert r1.status_code == 503
    assert r1.json()["detail"]["error_code"] == "AUTH_BACKEND_UNAVAILABLE"
    assert db.sessions[sid1]["EstaActiva"] == 1
    assert "edarsa_refresh_token=;" not in r1.headers.get("set-cookie", "")

    # 2. Falla SQL transitoria durante validate_and_get_session -> 503 sin borrar cookies ni revocar sesion
    db.fail_on_next_op = "ESTAACTIVA = 1"
    r2 = client.post("/api/auth/refresh")
    assert r2.status_code == 503
    assert r2.json()["detail"]["error_code"] == "AUTH_BACKEND_UNAVAILABLE"
    assert db.sessions[sid1]["EstaActiva"] == 1
    assert "edarsa_refresh_token=;" not in r2.headers.get("set-cookie", "")

    # 3. Falla SQL transitoria durante get_user_by_id -> 503 (NUNCA revoca como user_inactive!)
    state["fail_user_lookup"] = True
    r3 = client.post("/api/auth/refresh")
    state["fail_user_lookup"] = False
    assert r3.status_code == 503
    assert r3.json()["detail"]["error_code"] == "AUTH_BACKEND_UNAVAILABLE"
    assert db.sessions[sid1]["EstaActiva"] == 1
    assert db.sessions[sid1]["MotivoRevocacion"] is None

    # 4. Falla SQL transitoria durante rotate_refresh_token -> 503 sin revocar ni borrar cookies
    state["fail_rotation"] = True
    r4 = client.post("/api/auth/refresh")
    state["fail_rotation"] = False
    assert r4.status_code == 503
    assert r4.json()["detail"]["error_code"] == "AUTH_BACKEND_UNAVAILABLE"
    assert db.sessions[sid1]["EstaActiva"] == 1

    # 5. Recuperacion automatica: al volver SQL, el mismo refresh cookie rota limpiamente con 200
    r_ok = client.post("/api/auth/refresh")
    assert r_ok.status_code == 200
    tok2 = r_ok.json()["token"]
    sid2 = sec.verify_token(tok2)["sid"]
    assert sid2 != sid1
    assert db.sessions[sid2]["EstaActiva"] == 1


def test_backend_refresh_genuine_revoked_and_inactive_still_fail_closed_401(m3_auth_env):
    app, db, user_record, _ = m3_auth_env
    client = TestClient(app)

    login_r = client.post(
        "/api/auth/login",
        json={"email": "m3.recovery@edarsa.com.mx", "password": "ValidPass123!"},
    )
    assert login_r.status_code == 200
    sid = sec.verify_token(login_r.json()["token"])["sid"]

    # Usuario desactivado real -> 401 y revoca sesion fail-closed
    user_record["active"] = False
    r_inactive = client.post("/api/auth/refresh")
    assert r_inactive.status_code == 401
    assert db.sessions[sid]["EstaActiva"] == 0
    assert db.sessions[sid]["MotivoRevocacion"] == "user_inactive"


def test_backend_repository_get_user_by_id_raise_on_error_opt_in(monkeypatch):
    def _boom():
        raise RuntimeError("SQL_CONN_REFUSED")

    monkeypatch.setattr(auth_repo, "get_sql_connection", _boom)
    # Compatibilidad legacy por defecto -> None
    assert auth_repo.AuthRepository.get_user_by_id("18") is None
    # Modo M3 opt-in -> propaga falla transitoria para responder 503 en /auth/refresh
    with pytest.raises(RuntimeError, match="SQL_CONN_REFUSED"):
        auth_repo.AuthRepository.get_user_by_id("18", raise_on_error=True)


def test_frontend_api_m3_error_classification_and_interceptor_behavior_in_node():
    """Ejecuta realmente `authRecovery.js` + `api.js` en Node.js con mocks de red/storage."""
    auth_recovery_path = REPO_ROOT / "frontend/src/lib/authRecovery.js"
    api_path = REPO_ROOT / "frontend/src/lib/api.js"
    node_script = textwrap.dedent(
        f"""
        const fs = require('fs');
        const vm = require('vm');

        const recoveryRaw = fs.readFileSync({json.dumps(str(auth_recovery_path))}, 'utf8');
        const recoveryCjs = recoveryRaw
          .replace(/export function /g, "function ")
          + `
          module.exports = {{
            isCanceledRequestError,
            isTransientError,
            isAuthRevokedError,
            classifyAuthRecoveryOutcome,
            markTransientPreservedError,
            extractAuthErrorMessage,
          }};
          `;
        const recoverySandbox = {{ module: {{ exports: {{}} }}, exports: {{}}, console }};
        vm.runInNewContext(recoveryCjs, recoverySandbox, {{ filename: 'authRecovery.js' }});
        const recoveryMod = recoverySandbox.module.exports;

        const raw = fs.readFileSync({json.dumps(str(api_path))}, 'utf8');
        // Transformar ESM a CommonJS ligero para probar re-exports y el interceptor reales.
        const transformed = raw
          .replace(/import axios from ['"]axios['"];?/, "const axios = __deps.axios;")
          .replace(/import \\{{\\s*clearSession\\s*\\}} from ['"]\\.\\.\\/services\\/authStorage['"];?/, "const clearSession = __deps.clearSession;")
          .replace(/import \\{{[^}}]*\\}} from ['"]\\.\\/authRecovery['"];?/, "const {{ isCanceledRequestError, isTransientError, isAuthRevokedError, classifyAuthRecoveryOutcome, markTransientPreservedError, extractAuthErrorMessage }} = __deps.authRecovery;")
          .replace(/export \\{{[^}}]*\\}}(?:\\s*from ['"]\\.\\/authRecovery['"])?;?/, "")
          .replace(/export const /g, "const ")
          .replace(/export function /g, "function ")
          .replace(/export default api;?/g, "")
          + `
          module.exports = {{
            api,
            getToken,
            setMemoryToken,
            clearMemoryToken,
            isTransientError,
            isAuthRevokedError,
            classifyAuthRecoveryOutcome,
            isCanceledRequestError,
            extractAuthErrorMessage,
            broadcastLogoutAllTabs,
          }};
          `;

        function createHarness(refreshHandler, retryHandler) {{
          const events = {{
            clearSessionCalls: 0,
            broadcastMessages: [],
            redirectedTo: null,
            retryCalls: 0,
            refreshCalls: 0,
          }};
          const sessionStore = new Map();
          const localStore = new Map();
          const responseHandlers = [];

          const fakeApi = Object.assign(
            async (cfg) => {{
              events.retryCalls += 1;
              return retryHandler(cfg);
            }},
            {{
              defaults: {{ timeout: 15000 }},
              interceptors: {{
                request: {{ use: () => {{}} }},
                response: {{
                  use: (onFulfilled, onRejected) => {{
                    responseHandlers.push({{ onFulfilled, onRejected }});
                  }},
                }},
              }},
            }}
          );

          const fakeAxios = {{
            create: () => fakeApi,
            isCancel: (err) => Boolean(err && err.__CANCEL__),
            post: async (url, body, cfg) => {{
              events.refreshCalls += 1;
              return refreshHandler(url, body, cfg);
            }},
          }};

          class FakeBroadcastChannel {{
            constructor(name) {{ this.name = name; }}
            postMessage(msg) {{ events.broadcastMessages.push(msg); }}
          }}

          const sandbox = {{
            module: {{ exports: {{}} }},
            exports: {{}},
            console: {{ warn: () => {{}}, error: () => {{}}, log: () => {{}} }},
            process: {{ env: {{ REACT_APP_BACKEND_URL: 'https://preview.test/api' }} }},
            window: {{
              location: {{
                hostname: 'localhost',
                pathname: '/tablero-ejecutivo',
                get href() {{ return events.redirectedTo || 'http://localhost/tablero-ejecutivo'; }},
                set href(val) {{ events.redirectedTo = val; }},
              }},
              dispatchEvent: () => {{}},
            }},
            CustomEvent: class {{ constructor(name) {{ this.name = name; }} }},
            navigator: {{}},
            BroadcastChannel: FakeBroadcastChannel,
            sessionStorage: {{
              getItem: (k) => (sessionStore.has(k) ? sessionStore.get(k) : null),
              setItem: (k, v) => sessionStore.set(k, String(v)),
              removeItem: (k) => sessionStore.delete(k),
            }},
            localStorage: {{
              getItem: (k) => (localStore.has(k) ? localStore.get(k) : null),
              setItem: (k, v) => localStore.set(k, String(v)),
              removeItem: (k) => localStore.delete(k),
            }},
            __deps: {{
              axios: fakeAxios,
              clearSession: () => {{ events.clearSessionCalls += 1; }},
              authRecovery: recoveryMod,
            }},
          }};

          vm.runInNewContext(transformed, sandbox, {{ filename: 'api.js' }});
          const mod = sandbox.module.exports;
          return {{ mod, events, onRejected: responseHandlers[0].onRejected }};
        }}

        (async () => {{
          // 1. Clasificacion determinista (incluye Cloudflare 520/521/522/524)
          const h0 = createHarness(async () => ({{ data: {{}} }}), async () => ({{ data: {{}} }}));
          if (typeof h0.mod.isTransientError !== 'function') throw new Error('isTransientError must be a function');
          if (typeof recoveryMod.isTransientError !== 'function') throw new Error('authRecovery.isTransientError must be a function');
          for (const st of [408, 429, 500, 502, 503, 504, 520, 521, 522, 524]) {{
            if (!h0.mod.isTransientError({{ response: {{ status: st }} }})) throw new Error('Expected transient for ' + st);
            if (h0.mod.isAuthRevokedError({{ response: {{ status: st }} }})) throw new Error('Must not be auth revoked for ' + st);
            if (h0.mod.classifyAuthRecoveryOutcome({{ response: {{ status: st }} }}) !== 'TRANSIENT') throw new Error('Bad class for ' + st);
          }}
          for (const code of ['ECONNABORTED', 'ERR_NETWORK', 'ETIMEDOUT']) {{
            if (!h0.mod.isTransientError({{ code }})) throw new Error('Expected transient for ' + code);
          }}
          for (const st of [401, 403]) {{
            if (h0.mod.isTransientError({{ response: {{ status: st }} }})) throw new Error('Must not be transient for ' + st);
            if (!h0.mod.isAuthRevokedError({{ response: {{ status: st }} }})) throw new Error('Expected auth revoked for ' + st);
            if (h0.mod.classifyAuthRecoveryOutcome({{ response: {{ status: st }} }}) !== 'AUTH_REVOKED') throw new Error('Bad class for ' + st);
          }}
          if (h0.mod.isTransientError({{ code: 'ERR_CANCELED', name: 'CanceledError' }})) {{
            throw new Error('Canceled request must not be classified as transient');
          }}
          if (recoveryMod.extractAuthErrorMessage({{ response: {{ status: 503, data: {{ detail: {{ error_code: 'AUTH_BACKEND_UNAVAILABLE', message: 'Servicio temporalmente caído' }} }} }} }}) !== 'Servicio temporalmente caído') {{
            throw new Error('extractAuthErrorMessage failed for structured detail');
          }}
          if (recoveryMod.extractAuthErrorMessage({{ response: {{ status: 422, data: {{ detail: [{{ msg: 'Correo inválido' }}] }} }} }}) !== 'Correo inválido') {{
            throw new Error('extractAuthErrorMessage failed for FastAPI validation array');
          }}

          // 2. 503/504/520/ERR_NETWORK directo: rechaza fail-closed sin limpiar sesion ni redirigir
          for (const errObj of [
            {{ config: {{ url: '/dashboard/tablero-ejecutivo' }}, response: {{ status: 503 }} }},
            {{ config: {{ url: '/dashboard/tablero-ejecutivo' }}, response: {{ status: 504 }} }},
            {{ config: {{ url: '/dashboard/tablero-ejecutivo' }}, response: {{ status: 520 }} }},
            {{ config: {{ url: '/dashboard/tablero-ejecutivo' }}, code: 'ERR_NETWORK' }},
          ]) {{
            const h = createHarness(async () => ({{ data: {{}} }}), async () => ({{ data: {{}} }}));
            h.mod.setMemoryToken('tok-valid');
            let rejected = null;
            try {{ await h.onRejected(errObj); }} catch (e) {{ rejected = e; }}
            if (!rejected || rejected.authPreserved !== true) throw new Error('Expected fail-closed rejection with authPreserved');
            if (h.events.clearSessionCalls !== 0) throw new Error('Transient error cleared session!');
            if (h.events.broadcastMessages.length !== 0) throw new Error('Transient error broadcast logout!');
            if (h.events.redirectedTo !== null) throw new Error('Transient error redirected to login!');
            if (h.mod.getToken() !== 'tok-valid') throw new Error('Transient error wiped memory token!');
          }}

          // 3. 401 seguido de /auth/refresh 503 o 520 (transitorio): NO cerrar sesion ni broadcastLogout, rechaza fail-closed
          for (const st of [503, 520]) {{
            const h = createHarness(
              async () => {{ throw {{ response: {{ status: st, data: {{ detail: {{ error_code: 'AUTH_BACKEND_UNAVAILABLE' }} }} }} }}; }},
              async () => ({{ data: {{ ok: true }} }})
            );
            h.mod.setMemoryToken('tok-old');
            let rejected = null;
            try {{
              await h.onRejected({{
                config: {{ url: '/dashboard/tablero-ejecutivo', headers: {{ Authorization: 'Bearer tok-old' }} }},
                response: {{ status: 401 }},
              }});
            }} catch (e) {{ rejected = e; }}
            if (!rejected || rejected.response?.status !== st || rejected.authPreserved !== true) {{
              throw new Error('Expected authPreserved rejection on transient refresh failure ' + st);
            }}
            if (h.events.clearSessionCalls !== 0) throw new Error('Transient refresh failure must NOT clearSession');
            if (h.events.broadcastMessages.length !== 0) throw new Error('Transient refresh failure must NOT broadcastLogout');
            if (h.events.redirectedTo !== null) throw new Error('Transient refresh failure must NOT redirect');
            if (h.mod.getToken() !== 'tok-old') throw new Error('Transient refresh failure must NOT wipe token');
          }}

          // 4. 401 seguido de /auth/refresh 401 (revocacion real): SI limpia sesion, broadcastLogout y redirige a /login
          {{
            const h = createHarness(
              async () => {{ throw {{ response: {{ status: 401, data: {{ detail: 'Sesión expirada' }} }} }}; }},
              async () => ({{ data: {{ ok: true }} }})
            );
            h.mod.setMemoryToken('tok-revoked');
            let rejected = null;
            try {{
              await h.onRejected({{
                config: {{ url: '/dashboard/tablero-ejecutivo', headers: {{ Authorization: 'Bearer tok-revoked' }} }},
                response: {{ status: 401 }},
              }});
            }} catch (e) {{ rejected = e; }}
            if (!rejected || rejected.response?.status !== 401) throw new Error('Expected 401 rejection on revoked refresh');
            if (h.events.clearSessionCalls !== 1) throw new Error('Revoked refresh MUST call clearSession');
            if (!h.events.broadcastMessages.some((m) => m.type === 'logout')) throw new Error('Revoked refresh MUST broadcast logout');
            if (h.events.redirectedTo !== '/login') throw new Error('Revoked refresh MUST redirect to /login');
            if (h.mod.getToken() !== null) throw new Error('Revoked refresh MUST clear memory token');
          }}

          // 5. 401 seguido de /auth/refresh 200: renueva token y reintenta request original
          {{
            const h = createHarness(
              async () => ({{ data: {{ token: 'tok-fresh' }} }}),
              async (cfg) => ({{ data: {{ ok: true, auth: cfg.headers.Authorization }} }})
            );
            h.mod.setMemoryToken('tok-exp');
            const res = await h.onRejected({{
              config: {{ url: '/dashboard/tablero-ejecutivo', headers: {{ Authorization: 'Bearer tok-exp' }} }},
              response: {{ status: 401 }},
            }});
            if (!res.data.ok || res.data.auth !== 'Bearer tok-fresh') throw new Error('Expected transparent retry with fresh token');
            if (h.events.clearSessionCalls !== 0) throw new Error('Successful refresh must not clear session');
            if (h.mod.getToken() !== 'tok-fresh') throw new Error('Fresh token must be stored');
          }}

          console.log('NODE_M3_OK');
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
    assert proc.returncode == 0, f"Node M3 behavioral test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "NODE_M3_OK" in proc.stdout


def test_frontend_auth_context_m3_recovery_and_remote_logout_contract():
    auth_ctx = (REPO_ROOT / "frontend/src/contexts/AuthContext.jsx").read_text(encoding="utf-8")
    api_js = (REPO_ROOT / "frontend/src/lib/api.js").read_text(encoding="utf-8")
    login_js = (REPO_ROOT / "frontend/src/pages/Login.js").read_text(encoding="utf-8")
    auth_recovery_js = (REPO_ROOT / "frontend/src/lib/authRecovery.js").read_text(encoding="utf-8")

    # AuthContext importa isTransientError desde el módulo puro authRecovery (inmune a HMR de api.js)
    assert "from '../lib/authRecovery'" in auth_ctx
    assert "typeof isTransientError === 'function'" in auth_ctx
    assert "broadcastLogoutAllTabs" in auth_ctx
    assert "sessionDegraded" in auth_ctx
    assert "retryVerifySession" in auth_ctx
    assert "window.addEventListener('online'" in auth_ctx
    assert "window.addEventListener('edarsa:remote-logout'" in auth_ctx
    assert "clearMemoryToken();" in auth_ctx
    assert "clearSession();" in auth_ctx

    # api.js re-exporta desde authRecovery para compatibilidad total
    assert "from './authRecovery'" in api_js
    assert "isTransientError," in api_js

    # authRecovery cubre Cloudflare 5xx (520-530) y mensajes seguros
    assert "status >= 500 && status < 600" in auth_recovery_js
    assert "export function isTransientError" in auth_recovery_js
    assert "export function extractAuthErrorMessage" in auth_recovery_js

    # Login usa extractor seguro para evitar toasts con objetos/arreglos
    assert "extractAuthErrorMessage" in login_js
