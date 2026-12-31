# EDARSAHUB - MÁXIMAS INQUEBRANTABLES
## Documento de Arquitectura y Políticas Fundamentales

**Versión:** 1.0  
**Fecha:** 2026-06-02  
**Estado:** VIGENTE - CUMPLIMIENTO OBLIGATORIO

---

## 🏛️ ARQUITECTURA CANÓNICA (OBLIGATORIA)

```
┌─────────────────────────────────────────────────────────────────┐
│                    FUENTES EXTERNAS                              │
│         SoftRestaurant  /  MPRO  /  NetPay                       │
└─────────────────────────────────────────────────────────────────┘
                              ↓
                    [Scheduler / Jobs]
                    Sincronizaciones controladas
                              ↓
┌─────────────────────────────────────────────────────────────────┐
│                    EDARSAHUB SQL SERVER                          │
│   ┌─────────────────┐    ┌─────────────────────────────────┐    │
│   │  Tablas Sync_*  │ →  │  Vistas / Agregados / SP        │    │
│   │  Comercial_*    │    │  VW_KPIsEjecutivos              │    │
│   └─────────────────┘    └─────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────────┘
                              ↓
                         [FastAPI]
                    Endpoints REST seguros
                              ↓
┌─────────────────────────────────────────────────────────────────┐
│                    REACT DASHBOARD                               │
│                    Portal Inteligencia                           │
└─────────────────────────────────────────────────────────────────┘
```

---

## 🚫 ANTIPATRÓN PROHIBIDO

```
┌─────────────────────────────────────────────────────────────────┐
│              ❌ ARQUITECTURA PROHIBIDA ❌                         │
│                                                                   │
│   React / FastAPI Dashboard                                       │
│            ↓                                                      │
│   MongoDB o Conexión LIVE a Soft/MPRO                            │
│                                                                   │
│   PROBLEMAS:                                                      │
│   - Latencia en dashboards                                        │
│   - Dependencia de disponibilidad POS                             │
│   - Riesgo de sobrecarga en sistemas origen                       │
│   - Datos inconsistentes entre vistas                             │
│   - Imposibilidad de auditoría                                    │
└─────────────────────────────────────────────────────────────────┘
```

---

## 📜 LAS 10 MÁXIMAS INQUEBRANTABLES

### MÁXIMA 1: NO-LIVE EN DASHBOARDS
> **Los dashboards y reportes ejecutivos NUNCA consultan sistemas externos en tiempo real.**

- ❌ PROHIBIDO: `pymssql.connect()` a SoftRestaurant desde endpoints de dashboard
- ❌ PROHIBIDO: `requests.get()` a APIs MPRO desde reportes
- ✅ PERMITIDO: Lectura de vistas SQL EDARSAHUB pre-sincronizadas

### MÁXIMA 2: SQL SERVER ES LA FUENTE DE VERDAD
> **Toda información operativa existe primero en EDARSAHUB SQL Server.**

- La tabla canónica siempre está en SQL Server
- MongoDB es SOLO caché temporal o legacy en migración
- Las decisiones de negocio se basan en datos SQL

### MÁXIMA 3: SINCRONIZACIÓN CONTROLADA
> **Las conexiones a sistemas externos SOLO ocurren dentro de Jobs programados.**

Paths permitidos para conexiones live:
- `/scheduler/`
- `/jobs/`
- `/sync/`
- `/sincronizacion/`
- `/adapters.py` (solo si no se importa desde endpoints)

### MÁXIMA 4: GOBIERNO DE TABLAS
> **Cada tabla tiene un propietario, estado y reglas de uso documentados.**

Tabla de gobierno: `Sistema_Gobierno_Tablas`
- Categorías: CANONICA, SINCRONIZADA, DERIVADA, LEGADO_REVISION, STAGING, LOG
- Estados: ACTIVA, NO_USAR_NUEVO, DEPRECADA

### MÁXIMA 5: VISTAS COMO CONTRATO
> **Los dashboards consumen VISTAS, no tablas directamente.**

- `Comercial_Inteligencia_VW_KPIsEjecutivos` - KPIs ejecutivos
- `Comercial_Inteligencia_VW_SyncStatus` - Estado de sincronización
- `Sistema_VW_Servidores_Conexiones_Publico` - Servidores sin credenciales

### MÁXIMA 6: CREDENCIALES NUNCA AL FRONTEND
> **El frontend JAMÁS recibe contraseñas, API keys ni queries SQL.**

Vista pública obligatoria: `Sistema_VW_Servidores_Conexiones_Publico`
Campos prohibidos en respuestas API:
- `password_encrypted`
- `api_key_encrypted`
- `username` (si no es necesario)
- `query_ventas`, `query_inventario`, `query_movimientos`

### MÁXIMA 7: RBAC SQL-NATIVE
> **Los permisos se definen y validan en SQL Server.**

Tablas canónicas:
- `Sistema_RBAC_Permisos`
- `Sistema_RBAC_Roles`
- `Sistema_RBAC_RolesPermisos`

### MÁXIMA 8: AUDITORÍA PERMANENTE
> **Toda acción crítica deja rastro en SQL Server.**

- Cambios de configuración → Log
- Ejecución de sincronizaciones → Log
- Errores de sistema → Log

### MÁXIMA 9: MIGRACIÓN DOCUMENTADA
> **Cada colección MongoDB tiene un plan de migración a SQL.**

Tabla de mapeo: `Sistema_Migracion_MongoSQL_Mapeo`
- Estado: PENDIENTE, EN_PROGRESO, COMPLETADA, DEPRECADA
- Prioridad: P0, P1, P2

### MÁXIMA 10: CERO DEPENDENCIAS EXTERNAS EN RUNTIME
> **El dashboard debe funcionar aunque SoftRestaurant/MPRO estén caídos.**

- Datos pre-sincronizados en SQL
- Fallbacks proporcionales para gráficos
- Indicadores de "última sincronización"

### MÁXIMA 11: GOBIERNO PREVIO A CREACIÓN
> **Cualquier tabla nueva debe validarse contra `Sistema_Gobierno_Tablas` antes de crearse.**

```sql
-- OBLIGATORIO antes de CREATE TABLE:
SELECT * FROM Sistema_Gobierno_Tablas
WHERE nombre_tabla LIKE '%<nombre_similar>%'
   OR modulo = '<modulo_destino>';

-- Si no existe conflicto, registrar PRIMERO:
INSERT INTO Sistema_Gobierno_Tablas 
    (nombre_tabla, modulo, categoria, estado)
VALUES 
    ('<nueva_tabla>', '<modulo>', '<categoria>', 'ACTIVA');

-- DESPUÉS crear la tabla
CREATE TABLE ...
```

Checklist obligatorio:
1. ✅ Verificar que no existe tabla similar
2. ✅ Verificar que no existe tabla LEGADO con mismo propósito
3. ✅ Definir clasificación: CANONICA, SINCRONIZADA, DERIVADA
4. ✅ Registrar en gobierno ANTES de CREATE
5. ✅ Documentar fuente de verdad

---

## 🔧 LAS TRES PIEZAS FUNDAMENTALES

### 1. Sistema_Gobierno_Tablas
```sql
-- Registra el estado y uso permitido de cada tabla
SELECT * FROM Sistema_Gobierno_Tablas WHERE estado = 'ACTIVA';
```

### 2. Auditoría MongoDB/Live
```bash
# Detecta violaciones de conexiones live
python backend/core/policies/no_live_dashboard_policy.py
bash scripts/audit_mongodb_dependencies.sh /app
bash scripts/audit_live_connections.sh /app
```

### 3. Comercial_Inteligencia_VW_KPIsEjecutivos
```sql
-- Vista única de KPIs ejecutivos (fuente de verdad para dashboards)
SELECT * FROM Comercial_Inteligencia_VW_KPIsEjecutivos;
EXEC Sp_Validar_Inteligencia_Comercial_Status;
```

---

## 📋 CHECKLIST DE CUMPLIMIENTO

Antes de cada release, verificar:

- [ ] `python backend/core/policies/no_live_dashboard_policy.py` retorna OK
- [ ] Nuevas tablas registradas en `Sistema_Gobierno_Tablas`
- [ ] Colecciones MongoDB tienen plan en `Sistema_Migracion_MongoSQL_Mapeo`
- [ ] Endpoints de dashboard usan vistas, no tablas directas
- [ ] Credenciales excluidas de respuestas API
- [ ] Jobs de sincronización tienen logs activos

---

## 🚨 VIOLACIONES Y CONSECUENCIAS

| Nivel | Descripción | Acción |
|-------|-------------|--------|
| CRÍTICO | Conexión live en endpoint de dashboard | Bloquear deploy |
| ALTO | Credenciales expuestas en API | Hotfix inmediato |
| MEDIO | Tabla sin gobierno documentado | Documentar antes de merge |
| BAJO | MongoDB usado sin plan de migración | Agregar a backlog P1 |

---

## 📚 DOCUMENTOS RELACIONADOS

- `/app/backend/core/policies/no_live_dashboard_policy.py`
- `/app/scripts/audit_mongodb_dependencies.sh`
- `/app/scripts/audit_live_connections.sh`
- `/app/backend/database/migrations/*.sql`
- `/app/docs/reports/AUDITORIA_*.md`

---

*Este documento es ley. No hay excepciones.*

**Firmado:** Arquitectura EDARSAHUB  
**Vigencia:** Permanente

---

## MÁXIMA — SYNC_SALES SOFTRESTAURANT LEGACY

**Fecha establecida:** 2026-06-02  
**Prioridad:** CRÍTICA - NO NEGOCIABLE

Para SoftRestaurant legacy queda **PROHIBIDO**:
1. Usar `FOR JSON PATH` en queries
2. Usar `cheqdet.totalsrx` como importe confiable
3. Usar `cheqdet.subtotalsrx` como importe confiable

El flujo correcto es:

1. SQL origen entrega **filas planas** (NO JSON)
2. Python calcula importe de item como `cantidad * precio`
3. Python construye items JSON con `json.dumps()`
4. `MontoTotal` usa `cheques.total` si es > 0; si no, se recalcula como suma de items
5. El dry-run **debe fallar** si hay tickets con monto cero sin justificación

### Unidades afectadas
- CIENFUEGOS
- 130MID  
- ESTELAR

### Documento rector
`/app/docs/rules/RULE_SYNC_SALES_SOFTRESTAURANT_LEGACY_AMOUNTS.md`

### Validador
```bash
bash /app/scripts/validate_sync_sales_softrestaurant_legacy_rules.sh /app
```

---

## 🏆 MÁXIMAS DE ORO OPERATIVAS Y UX (CERTIFICADAS M3–M10)

**Fecha de incorporación:** 2026-12-18
**Origen normativo:** `HO-UX-ARCHITECTURE-87844855D29B8DA1` (`UX-PERFORMANCE-MAXIMS-NORMATIVE-R1`) + certificaciones P0/M3/M5/M7/M9
**Estado:** VIGENTE — CUMPLIMIENTO OBLIGATORIO (sin duplicar Máximas 1–11; preserva seguridad RBAC e integridad financiera)

### MÁXIMA 12: RENDIMIENTO PROGRESIVO, AGREGACIÓN SQL Y RECONCILIACIÓN FINANCIERA $0.00
> **Toda consulta ejecutiva o de menú debe priorizar agregación en SQL, reutilizar el pool web canónico y no bloquear la interfaz ni el event loop.**

- **SQL Aggregation First & Batch:** Prohibido consultar unidad por unidad o en bucles N+1 desde Python cuando SQL Server puede agregar en un solo viaje (`OPENJSON`, `GROUP BY`, consultas consolidadas).
- **Pool Web Canónico y Rutas No Bloqueantes:** Lecturas frecuentes (menú, favoritos, KPIs, presupuestos) reutilizan `POOL_CONTEXT_WEB` y descargan E/S bloqueante con `asyncio.to_thread(...)`.
- **UI Progresiva KPI-First:** Los bloques secundarios (como `PresupuestoVentasPanel`) se renderizan debajo de los KPIs consolidados y por unidad y nunca bloquean la carga inicial de KPIs.
- **Performance Gate (SLAs p95 obligatorios en Preview):**
  - Menú RBAC: `p95 <= 1,000 ms`
  - Primeros KPIs (`operacion-en-curso`): `p95 <= 2,000 ms`
  - KPIs completos (`dashboard`): `p95 <= 5,000 ms`
  - Presupuestos (`presupuestos/resumen`): `p95 <= 10,000 ms`
- **Reconciliación Financiera Exacta:** `Ventas = ventas_total` con IVA. La diferencia entre KPIs ejecutivos y Presupuestos para el mismo periodo canónico debe ser exactamente **`$0.00`**.

### MÁXIMA 13: RECUPERACIÓN AUTOMÁTICA DE SESIÓN FAIL-CLOSED
> **Una falla temporal de infraestructura jamás debe expulsar al usuario; una revocación real de sesión jamás debe tolerarse.**

- **Clasificación estricta:** Fallas transitorias (`500–599` incluyendo Cloudflare `520–530`, `408`, `429`, `ERR_NETWORK`, timeouts) preservan el estado de sesión y propagan el error real (`fail-closed`, nunca datos vacíos simulados).
- **Revocación confirmada (`401`/`403`):** Limpia memoria, almacenamiento de sesión, propaga logout multi-pestaña y cancela peticiones salientes pendientes antes de redirigir a `/login` (evitando errores XHR durante descarga de página en Safari/WebKit).
- **Cero cierres falsos:** Prohibido emitir `broadcastLogout` ante errores transitorios o fallos temporales de SQL en `/api/auth/refresh` (debe responder `503` preservando cookies).

### MÁXIMA 14: COHERENCIA DE ARTEFACTOS FRONTEND, MÓDULOS PUROS Y ALMACENAMIENTO GOBERNADO
> **La lógica crítica de autenticación y clasificación vive en módulos puros inmunes a HMR, con coherencia verificable entre código, build y runtime bajo `AGENT_STORAGE_POLICY_V1`.**

- **Módulos puros sin efectos secundarios:** Clasificadores críticos (`frontend/src/lib/authRecovery.js`) se mantienen separados de clientes stateful (`axios`, `BroadcastChannel`, interceptores) para eliminar fallos de exportación parcial bajo Webpack HMR (`isTransientError is not a function`).
- **Coherencia código ↔ build ↔ Preview:** Toda entrega frontend exige compilación limpia (`CI=true yarn build`), guardianes de navegación (`yarn validate:navigation`) y verificación de coherencia del bundle servido en Preview.
- **Gestión preventiva de cachés efímeras (`AGENT_STORAGE_POLICY_V1`):** Supervisar `/app` (warning `80%`, bloqueo `90%`) y depurar únicamente cachés efímeras regenerables autorizadas (ej. `frontend/node_modules/.cache` inactiva), protegiendo siempre código operativo, evidencias, `.git/universal-worker-queue` y worktrees activos.

### MÁXIMA 15: CERTIFICACIÓN OBLIGATORIA EN NAVEGADORES REALES (ESCRITORIO Y MÓVIL)
> **Ningún cambio crítico de autenticación, navegación o tablero se certifica únicamente con pruebas estáticas o mocks aislados.**

- **Ejecución real obligatoria:** Validar flujos críticos en **Chromium** y **WebKit (motor Safari)** reales (`backend/tests/test_ux_m03_browser_login_regression.py` y `backend/tests/test_ux_m11_desktop_mobile_visual_a11y_certification.py`).
- **Criterios bloqueantes:** Cero `pageerror`, cero errores `5xx` no esperados, cero desbordamiento horizontal en escritorio (`1440x900`) y móvil (`390x844`), accesibilidad validada (`frontend/scripts/validate_ux_accessibility.js`) y respeto estricto de RBAC real.
- **Retroalimentación al Knowledge Loop:** Toda causa raíz certificada se incorpora al Knowledge Loop (`tools/mirror_sync/worker_repair_auto_loop.py` y `docs/agent-governance/lessons/ARCHITECTURAL_FAILURES_AND_LESSONS.md`) y se coordina con `backend/modules/reporte_fallos/` antes de habilitar pruebas humanas.

### MÁXIMA 16: GOBERNANZA DE LIBERACIÓN EMERGENT, EVENT LOOP NO BLOQUEANTE Y AISLAMIENTO SQL
> **Republicar empaqueta todo `/app` (incluso sin commit), `Edarsahub_Produccion` no acredita el deploy vivo y el rollback de código jamás revierte efectos SQL ni secretos.**

- **Ventana congelada y candidato inmutable:** Antes de publicar, congelar cambios en Preview, limpiar `.emergent/system_deps.txt` (solo dependencias productivas mínimas, cero librerías GUI/Playwright) y emitir un manifiesto `edarsahub.release-manifest.v1` (`tools/mirror_sync/release_manifest.py`) vinculando `commit_sha`, `tree_sha`, `deployment_id`, `active_run_id`, evidencia de pruebas y `health_p95_ms < 1000`.
- **Ventana real de rollback (3 publicaciones):** Emergent conserva solo las últimas 3 publicaciones exitosas y el rollback mantiene los secretos actuales sin revertir DDL/DML SQL.
- **Cero DDL en arranque, login o GET:** Ningún módulo puede ejecutar `CREATE`/`ALTER TABLE` en importación, arranque, autenticación o rutas de lectura sobre `EDARSAHUB` compartido (`sql_environment_isolation.is_runtime_ddl_allowed()`, fail-closed por defecto).
- **Event loop protegido sin inflar timeouts:** Operaciones síncronas (`bcrypt`, SQL auth/RBAC, `JobLogger`, syncs del Scheduler) deben ejecutarse fuera del event loop (`asyncio.to_thread`) y cerrar conexiones en `finally` para garantizar `/health` p95 < 1s y cero reinicios inesperados.
- **Referencia operativa:** `docs/operacion/GOBERNANZA_DESPLIEGUE_Y_MANIFIESTO_LIBERACION_P0.md`.

### MÁXIMA 17: INTEGRIDAD RBAC DESDE EL DISEÑO Y COBERTURA CANÓNICA DE SUPERADMIN
> **Toda funcionalidad nueva debe incluir desde su implementación los permisos correspondientes, la matriz de roles, la validación efectiva de acceso y las pruebas RBAC. No liberar funcionalidades con permisos inexistentes o incompletos.**

- **RBAC completo desde la implementación:** Ningún endpoint, pantalla, acción operativa ni flujo crítico puede implementarse exigiendo un permiso ausente en el catálogo canónico (`dbo.Usuario_Modulos`, `dbo.Usuario_Acciones`, `dbo.Usuario_PermisosRolModulo`), sin definir su matriz de roles permitidos/denegados ni sin pruebas automatizadas positivas y negativas de acceso efectivo.
- **Cobertura canónica de `SUPERADMIN`:** `SUPERADMIN` es la máxima autoridad del sistema y su cobertura debe validarse conforme a la política de seguridad canónica (verificando identidad SQL activa, permisos explícitos y reglas de denegación explícita, sin fallbacks por etiquetas visuales JWT ni bypass de RBAC).
- **Compuerta obligatoria previa a liberación:** Queda prohibido liberar funcionalidades con permisos inexistentes, incompletos o sin validación efectiva; la certificación de código (`CERTIFIED_CODE`) nunca sustituye la certificación funcional (`CERTIFIED_FUNCTIONAL`) ni el aislamiento SQL verificado antes de cualquier prueba con escritura.
- **Origen normativo y trazabilidad Knowledge Loop:** Incidente P0 `DOGHAUS 8017` — registro canónico `LESSON-P0-DOGHAUS-8017-RBAC-PERSISTENCE-COORDINATION` (estado: `RESOLUCION_PENDIENTE` hasta certificación funcional en Preview; `production_touched=false`, `doghaus_8018_touched=false`).

### MÁXIMA 18 — Acceso asistido a EDARSAHUB con ChatGPT Contraseñas

- En tareas autorizadas que requieran iniciar sesión desde ChatGPT, verificar el dominio, el entorno y la cuenta. Reutilizar la sesión vigente si corresponde.
- Si se requiere iniciar sesión, usar ChatGPT Contraseñas para completar el acceso con la cuenta guardada. Nunca solicitar contraseñas ni códigos en el chat, ni copiarlos a instrucciones, registros o evidencias.
- Preparar la solicitud para que el usuario solo tenga que revisar el alcance y pulsar **Autorizar**. Respetar las confirmaciones del gestor, la selección de cuenta y la autenticación multifactor cuando sean necesarias. Si falta acceso, indicar el único paso pendiente mediante la interfaz segura.
- El inicio de sesión no concede permisos ni sustituye el consentimiento. Mantener RBAC, la separación de entornos y las firmas humanas exigidas. Nunca aprobar en nombre del usuario.
