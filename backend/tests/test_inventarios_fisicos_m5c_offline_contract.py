"""Pruebas herméticas de contrato y ejecución offline para Inventarios Físicos M5-C Macrolote 2.

Verifica:
- Reutilización estricta de frontend/src/services/localDB.js y frontend/src/services/syncManager.js
  (sin crear una segunda base IndexedDB ni un syncManager paralelo).
- Persistencia de sesiones recuperables y outbox en STORES.CAPTURA_SESIONES / STORES.CAPTURA_OUTBOX.
- Deduplicación estricta por client_event_id.
- Captura y resolución de conflictos HTTP 409 (ACCEPT_SERVER y SUBMIT_RECOUNT).
- Reanudación offline -> online en runtime real de Node.js con mock hermético de IndexedDB.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCAL_DB_PATH = REPO_ROOT / "frontend" / "src" / "services" / "localDB.js"
SYNC_MANAGER_PATH = REPO_ROOT / "frontend" / "src" / "services" / "syncManager.js"
OFFLINE_ADAPTER_PATH = REPO_ROOT / "frontend" / "src" / "services" / "capturaMovilOffline.js"


def test_offline_files_reuse_localdb_and_syncmanager_without_parallel_stores():
    local_db_src = LOCAL_DB_PATH.read_text(encoding="utf-8")
    sync_mgr_src = SYNC_MANAGER_PATH.read_text(encoding="utf-8")
    adapter_src = OFFLINE_ADAPTER_PATH.read_text(encoding="utf-8")

    # localDB conserva la única BD edarsa_hub_local y agrega stores M5-C retrocompatibles
    assert "const DB_NAME = 'edarsa_hub_local';" in local_db_src
    assert "const DB_VERSION = 2;" in local_db_src
    assert "CAPTURA_SESIONES: 'captura_sesiones'" in local_db_src
    assert "CAPTURA_OUTBOX: 'captura_outbox'" in local_db_src
    assert "getByPrefix" in local_db_src
    assert "upsertByKey" in local_db_src

    # syncManager mantiene API existente y añade outbox persistente + conflictos 409
    for symbol in (
        "registerMutationHandler",
        "enqueuePersistentMutation",
        "flushPersistentQueue",
        "getOutboxItems",
        "getOutboxSummary",
        "resolveOutboxConflict",
        "VERSION_CONFLICT",
    ):
        assert symbol in sync_mgr_src

    # capturaMovilOffline reutiliza exclusivamente localDB y syncManager (no abre indexedDB propio)
    assert "import localDB, { STORES } from './localDB';" in adapter_src
    assert "import syncManager from './syncManager';" in adapter_src
    assert "indexedDB.open" not in adapter_src


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js requerido para prueba runtime offline")
def test_offline_deduplication_conflict_409_and_resume_runtime_in_node(tmp_path):
    """Ejecuta localDB.js, syncManager.js y capturaMovilOffline.js reales en Node.js con IndexedDB en memoria."""
    runner = tmp_path / "run_offline_test.mjs"
    # Crear módulos temporales ESM ligeros transformando logger a stub sin modificar repo
    work = tmp_path / "services"
    work.mkdir()
    (work / "logger.js").write_text(
        "export default { debug() {}, warn() {}, error() {}, info() {} };\n",
        encoding="utf-8",
    )
    for src in (LOCAL_DB_PATH, SYNC_MANAGER_PATH, OFFLINE_ADAPTER_PATH):
        content = src.read_text(encoding="utf-8")
        for rel in ("./logger", "./localDB", "./syncManager"):
            content = content.replace(f"'{rel}'", f"'{rel}.js'")
        (work / src.name).write_text(content, encoding="utf-8")

    runner.write_text(
        """
// Mock hermético mínimo de IndexedDB + window + navigator para probar la lógica real de M5-C
const storesData = new Map();
function makeReq(executor) {
  const req = { result: null, error: null, onsuccess: null, onerror: null, onupgradeneeded: null };
  queueMicrotask(() => executor(req));
  return req;
}
globalThis.indexedDB = {
  open(_name, _version) {
    return makeReq((req) => {
      const db = {
        objectStoreNames: { contains: (n) => storesData.has(n) },
        createObjectStore(n) {
          if (!storesData.has(n)) storesData.set(n, new Map());
          return { createIndex() {} };
        },
        transaction(storeName) {
          if (!storesData.has(storeName)) storesData.set(storeName, new Map());
          const map = storesData.get(storeName);
          return {
            objectStore() {
              return {
                put(record) { return makeReq((r) => { map.set(record.id, structuredClone(record)); r.result = record.id; r.onsuccess?.({ target: r }); }); },
                get(key) { return makeReq((r) => { r.result = map.has(key) ? structuredClone(map.get(key)) : undefined; r.onsuccess?.({ target: r }); }); },
                delete(key) { return makeReq((r) => { map.delete(key); r.onsuccess?.({ target: r }); }); },
                getAll() { return makeReq((r) => { r.result = Array.from(map.values()).map((v) => structuredClone(v)); r.onsuccess?.({ target: r }); }); },
                clear() { return makeReq((r) => { map.clear(); r.onsuccess?.({ target: r }); }); },
                openCursor() { return makeReq((r) => { r.result = null; r.onsuccess?.({ target: r }); }); },
              };
            }
          };
        }
      };
      req.result = db;
      req.onupgradeneeded?.({ target: req });
      req.onsuccess?.({ target: req });
    });
  }
};
const listeners = new Map();
globalThis.window = {
  addEventListener(ev, fn) { listeners.set(ev, fn); },
};
Object.defineProperty(globalThis, 'navigator', { value: { onLine: false }, configurable: true });

const { default: localDB, STORES } = await import('./services/localDB.js');
const { default: syncManager } = await import('./services/syncManager.js');
const { default: offline } = await import('./services/capturaMovilOffline.js');

await localDB.initDB();
const baseSession = {
  sesion_id: 'CAP-OFF-001',
  unidad_negocio_pk: 'UNI-ORIGEN-01',
  almacen_id: 'ALM-BAR',
  estado: 'ABIERTA',
  version: 1,
  partidas: {},
};
await offline.saveSessionSnapshot(baseSession);

// 1. Encolar offline + deduplicación por client_event_id
const evtId = offline.buildClientEventId('cap', 'CAP-OFF-001', 'SKU-01', 'fixed1');
const q1 = await offline.queueCapturaMutation({
  sesion: baseSession,
  clientEventId: evtId,
  payload: {
    codigo_producto: 'SKU-01',
    nombre_producto: 'Tequila Reposado',
    cantidad: 3,
    unidad_captura: 'BOTELLA',
    unidad_base: 'BOTELLA',
    factor_conversion: 1
  }
});
const qDup = await offline.queueCapturaMutation({
  sesion: q1.sesion,
  clientEventId: evtId,
  payload: { codigo_producto: 'SKU-01', cantidad: 3, unidad_captura: 'BOTELLA', unidad_base: 'BOTELLA', factor_conversion: 1 }
});

// 2. Recuperación de sesión tras reinicio de vista
const recoveredList = await offline.listLocalRecoverableSessions('UNI-ORIGEN-01');

// 3. Registrar handler que devuelve 409 Conflict en captura y éxito en reconteo
let captureCalls = 0;
let recountCalls = 0;
offline.registerCapturaOfflineHandlers({
  submitCapturaFn: async () => {
    captureCalls += 1;
    const err = new Error('Conflicto de versión');
    err.status = 409;
    err.payload = { detail: { code: 'VERSION_CONFLICT', server_version: 2, server_item: { codigo_producto: 'SKU-01', cantidad_base: 5 } } };
    throw err;
  },
  submitReconteoFn: async (_sid, body) => {
    recountCalls += 1;
    return {
      success: true,
      data: { ...baseSession, version: body.expected_version + 1, estado: 'PENDIENTE_CIERRE' }
    };
  }
});

// 4. Volver online y disparar flush -> detecta conflicto 409 sin perder dato
syncManager.init();
listeners.get('online')?.();
await new Promise((r) => setTimeout(r, 40));
const summaryAfter409 = await syncManager.getOutboxSummary('CAP-OFF-001');

// 5. Resolver conflicto como SUBMIT_RECOUNT -> sincroniza sobre version 2 -> pasa a version 3
const resolved = await offline.resolveCapturaConflict({
  clientEventId: evtId,
  strategy: 'SUBMIT_RECOUNT',
  serverSession: { ...baseSession, version: 2 }
});
const summaryFinal = await syncManager.getOutboxSummary('CAP-OFF-001');

console.log(JSON.stringify({
  dedupFirst: q1.deduplicated,
  dedupSecond: qDup.deduplicated,
  recoveredCount: recoveredList.length,
  captureCalls,
  recountCalls,
  conflictsAfter409: summaryAfter409.conflicts,
  finalSynced: summaryFinal.synced,
  finalConflicts: summaryFinal.conflicts,
  resolvedFlushed: resolved.flushResult.flushed,
}));
process.exit(0);
""",
        encoding="utf-8",
    )

    proc = subprocess.run(
        ["node", str(runner)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"Node runtime failed: {proc.stderr}\n{proc.stdout}"
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["dedupFirst"] is False
    assert result["dedupSecond"] is True
    assert result["recoveredCount"] == 1
    assert result["captureCalls"] == 1
    assert result["conflictsAfter409"] == 1
    assert result["recountCalls"] == 1
    assert result["resolvedFlushed"] == 1
    assert result["finalSynced"] == 1
    assert result["finalConflicts"] == 0
