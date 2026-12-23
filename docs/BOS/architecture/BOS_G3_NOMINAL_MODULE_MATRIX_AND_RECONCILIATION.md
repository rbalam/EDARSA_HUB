# EDARSAHUB BOS — Gate G3: Matriz Nominal de Módulos y Reconciliación SQL / Frontend

- **Estado del Gate G3:** `CERTIFIED` (sujeto a ejecución verde de `backend/tests/test_bos_architecture_g3_g8_governance.py` y commit publicado en `Edarsahub_Desarrollo`)
- **Rama:** `Edarsahub_Desarrollo`
- **Producción tocada:** `production_touched=false`
- **Fuente canónica máquina:** `docs/BOS/architecture/bos_architecture_program_manifest.json`
- **Evidencias certificadas reutilizadas (sin repetir):**
  - `SEM-REQUEST-EEF08AD2B95AF426550FA47B` (commit `dbe96d4faeb3d5a13e72c6c596c292a4e8c5a408` — reparación Ingress + perfil SQL sellado `BOS_MODULE_NAVIGATION_CATALOG_V1`)
  - `SEM-REQUEST-DC5F3CC6B00FEB60931CB1D4` (`CERTIFIED_READ_ONLY` — inventario nominal SQL sobre `EDARSAHUB` con `HRLectura`)
  - `SEM-REQUEST-D50B86CA3799B5AEDDDE0E64` (`CERTIFIED_READ_ONLY` — contratos de navegación frontend)
- **Handoffs originales reutilizados:**
  - `HO-BOSARCHITECTUR-WORKERCONTROLP-B408E916821A5435`
  - `HO-BOSARCHITECTUR-ARQUITECTURA-8C57B93B0C6FC130`
- **Paquete NO republicado:** `PREP-WORKER_CONTROL-0A253EC9E5BF` (ya integrado).

---

## 1. Reconciliación SQL Canónico vs Contratos de Navegación Frontend

### 1.1 Totales certificados

| Fuente | Conteo verificado | Notas |
|---|---:|---|
| SQL `dbo.Sistema_Modulos` (`SEM-REQUEST-DC5F3CC6B00FEB60931CB1D4`) | **29** módulos (29 activos) | 8 módulos activos sin menús SQL registrados |
| SQL `dbo.Sistema_ModulosMenus` | **69** menús (65 activos, 4 inactivos, 0 huérfanos) | 0 rutas SQL duplicadas |
| `frontend/src/config/enterpriseNavigationRegistry.json` | 8 grupos, **28** `moduleMappings`, **76** `menuMappings`, 54 `plannedItems`, 52 `legacyActiveIds`, 2 `routeExemptions` | Consumido por `enterpriseNavigationRegistry.js` + `EnterpriseNavigationMenu.jsx` |
| `frontend/src/config/enterpriseMenuConfig.js` | **42** rutas (menú agrupado Enterprise / `EnterpriseSidebarMenu.jsx`) | Convive con `Layout.js` (`/auth/me/menu-permissions`) |
| `frontend/src/App.js` | **97** rutas efectivas normalizadas | Incluye rutas públicas, alias legacy, subrutas dinámicas y 6 rutas `<ComingSoonPage />` |
| `frontend/src/config/enterpriseRouteBaseline.json` | **89** rutas baseline | +9 rutas nuevas post-baseline; -1 ruta retirada (`/mi-seguridad`) |
| `frontend/src/config/enterpriseTabBaseline.json` | **51** firmas de pestañas pre-guardian | Congeladas como baseline |
| `frontend/src/config/enterpriseTabRegistry.json` | **9** pestañas gobernadas post-guardian | Servidores (2), Finanzas CxP (1), Compras (1), Operaciones (1), Gobierno/Catálogo Ampliado (4) |

### 1.2 Discrepancias exactas detectadas

1. **Módulo SQL ausente en `enterpriseNavigationRegistry.json.moduleMappings` (1):**
   - `ARBITROA` (`module_id=29`) — cae al fallback heurístico (`needsClassification=true`, `comingSoon`).
2. **8 módulos SQL activos con 0 menús SQL registrados:**
   - `HOST_TO_HOST` (9), `CONTABILIDAD` (11), `ACTIVOS_FIJOS` (13), `COMISIONES` (15), `CALIDAD` (21), `PROYECTOS` (22), `MARKETING` (23), `INTEGRACIONES` (25).
   - Todos figuran en `moduleMappings` con `status="comingSoon"` y en `enterpriseMenuConfig.js` con `comingSoon: true`. (`INTEGRACIONES` tiene infraestructura backend activa, pero su UI operativa vive actualmente bajo `SISTEMA`: `/servidores`, `/admin/sync-monitor`, `/scheduler`.)
3. **4 menús SQL inactivos (todos pertenecen a `COMANDERO_RESTAURANTERO`):**
   - `comandero.mesas` (`/comandero/mesas`), `comandero.comandas` (`/comandero/comandas`), `comandero.cuentas` (`/comandero/cuentas`), `comandero.cortes` (`/comandero/cortes`) — no montados en `App.js` porque operan consolidados dentro de `/comandero` (`comandero.dashboard`, activo).
4. **2 menús SQL activos ausentes en `enterpriseNavigationRegistry.json.menuMappings`:**
   - `arbitroa.inicio` (`/arbitroa`, `ARBITROA`) — además **es la única ruta SQL activa que falta en `App.js`**.
   - `cava.corporativas` (`/cavas-corporativas`, `CAVA_SOCIOS`) — montada en `App.js` y listada en `routeExemptions`, pero faltante en `menuMappings`.
5. **9 entradas en `enterpriseNavigationRegistry.json.menuMappings` ausentes en SQL `dbo.Sistema_ModulosMenus`:**
   - `coa.dashboard` (`/coa`), `gobierno.catalogo_ampliado` (`/catalogo-ampliado`), `comercial.cajas_incidencias` (`/comercial/cajas/incidencias`), `sistema.calendario_corporativo` (`/admin/calendario-corporativo`), `sistema.sync_historical` (`/sync-historical`), `tablajeria.lotes_proveedor` (`/tablajeria/lotes-proveedor`), `cava.auditoria_ciega` (`/cava-socios/auditoria-ciega`), `cava.consumos` (`/cava-socios/consumos`), `cava.inventario` (`/cava-socios/inventario`).
6. **6 menús SQL activos cuya ruta en `App.js` renderiza `<ComingSoonPage />`:**
   - `/inventarios/existencias`, `/edarsa-go`, `/edarsa-go/links`, `/portal/comisionistas`, `/portal/clientes`, `/chef-ia`, `/pos/generico`, `/pos/caja` (8 rutas en 6 módulos).
7. **Rutas post-baseline agregadas en `App.js` (9) y retirada (1):**
   - Nuevas: `/admin/calendario-corporativo`, `/catalogo-ampliado`, `/cava-socios/auditoria-ciega`, `/cavas-corporativas`, `/coa`, `/comercial/cajas/incidencias`, `/sync-historical`, `/tablajeria/lotes-proveedor`, `/worker-console`.
   - Retirada del baseline: `/mi-seguridad`.

---

## 2. Explicación de la Diferencia: 29 Módulos SQL vs 33 Módulos del Objetivo Histórico

> **Regla vinculante:** No se crean 4 módulos artificiales en SQL ni en el registro.

El catálogo SQL canónico (`dbo.Sistema_Modulos`) contiene **29 módulos activos**. La referencia histórica de **33 módulos V1.0** se explica por **4 capacidades empresariales ya construidas en el repositorio** que operan con backend, rutas o portales propios fuera de una fila dedicada en `dbo.Sistema_Modulos`:

| # | Código | Relación exacta con SQL | Propietario | Madurez | Decisión arquitectónica |
|---|---|---|---|---|---|
| Δ1 | `COA` | Activo en `App.js` (`/coa`), `enterpriseNavigationRegistry.json` (`coa.dashboard`) y `enterpriseMenuConfig.js` (Satélites); **sin fila en `dbo.Sistema_Modulos` ni `dbo.Sistema_ModulosMenus`**. | `FINANZAS_CXP` | **M2** | Definir en Ola 5 si se registra en SQL o se consolida bajo `FINANZAS` (sin duplicar). |
| Δ2 | `CATALOGO_AMPLIADO` | Activo en `App.js` (`/catalogo-ampliado`), `enterpriseNavigationRegistry.json` (`gobierno.catalogo_ampliado`), 4 tabs en `enterpriseTabRegistry.json` y migración preparada `20261210_002_catalogo_ampliado_nestor_enterprise_menu.sql`; **aún no aplicado en SQL**. | `CATALOGO_AMPLIADO_NOTIFICATIONS` | **M3** | Aplicar migración SQL autorizada tras cerrar handoffs `SEC_RBAC`/`CONEXIONES`. |
| Δ3 | `CAVAS_CORPORATIVAS` | Backend independiente (`backend/modules/cavas_corporativas/`), ruta `/cavas-corporativas` (`routeExemptions`) y dominio propio; en SQL está anidado como submenú `cava.corporativas` (`menu_id=1078`) de `CAVA_SOCIOS`. | `CAVAS_CORPORATIVAS` | **M3** | Conservar bajo `CAVA_SOCIOS` en SQL y agregar mapeo faltante en `menuMappings`. |
| Δ4 | `INTELIGENCIA_COMERCIAL` | Portal externo/dual independiente (`/inteligencia-comercial/*`), backend dedicado (`inteligencia_comercial/`), módulo RBAC propio (`INTELIGENCIA_COMERCIAL`, ID 59); en SQL está anidado como submenú `comercial.inteligencia` (`menu_id=88`) de `COMERCIAL`. | `COMERCIAL_ANALYTICS` | **M3** | Conservar bajo `COMERCIAL` en SQL sin crear duplicado; completar pruebas ISCAM. |

*Verticales de expansión futura (`HOSPITALITY`, `EDARSAHUB_SERVICES`, `LOGISTICS`, `PRIMARY_INDUSTRIES`) permanecen clasificados en Ola 8 / Post-V1.0 y no se contabilizan como módulos faltantes de `dbo.Sistema_Modulos`.*

---

## 3. Criterios de Madurez M0–M4 (No Compensatorios)

- **M0 (Registrado):** Solo existe en catálogo SQL/navegación (`comingSoon`); sin backend ni UI operativos.
- **M1 (Fundación / Placeholder):** Diseño arquitectónico, DDL inicial, backend parcial o rutas montadas como `<ComingSoonPage />` sin flujo funcional E2E.
- **M2 (Operativo parcial):** Backend SQL-first + UI funcional en Desarrollo, pero con brechas relevantes de cobertura de pruebas, RBAC, rutas o paridad SQL/Frontend.
- **M3 (Integrado con contratos):** Backend + SQL + Frontend + RBAC integrados en `Edarsahub_Desarrollo` con pruebas deterministas PASS; pendiente certificación integral M4 (E2E funcional completo, rendimiento, experiencia operativa y cierre de bloqueos).
- **M4 (Certificado integral):** Cumple las **10 dimensiones no compensatorias de G7** con evidencia terminal en Desarrollo y `production_touched=false`. **Una auditoría `READ_ONLY` o un merge sin validación funcional nunca equivale a M4.**

**Resumen actual (29 módulos SQL):** `M4 = 0`, `M3 = 10`, `M2 = 6`, `M1 = 11`, `M0 = 2`.

---

## 4. Matriz Nominal Completa (29 Módulos SQL Canónicos)

| ID | Módulo | Propietario | Menús SQL (Act/Tot) | Ola | Madurez | Dependencias | Evidencia terminal verificada | Bloqueos concretos | Siguiente acción | Criterios pendientes M4 |
|---:|---|---|---:|---:|---|---|---|---|---|---|
| 1 | `DIRECCION` | `BOS_EXECUTIVE` | 1/1 | 7 | **M3** | SISTEMA, CATALOGOS, COMERCIAL, FINANZAS, INVENTARIOS | `BOS-V1-GATE-E-E3D` (`cecb42b1`), `iscam-executive-parity-r3`, 9 tests | `HO-BOSCERTIFICATI-BOSEXECUTIVE-2629C03EDE04098F` (BLK-04); ruta legacy `/admin/dashboard-ejecutivo` | Cerrar BLK-04 y correr E2E + carga `/tablero-ejecutivo` | E2E multiunidad, P95 carga, UX operativa |
| 2 | `COMERCIAL` | `COMERCIAL_ANALYTICS` | 9/9 | 4 | **M3** | SISTEMA, CATALOGOS, INTEGRACIONES | `SEM-REQUEST-D8585CDD83C79A3DD57B36CE-RESUME-1` (`43f79a41`), `1001984e`, 131 tests | `HO-BOSCERTIFICATI-COMERCIALANALY-F0FE7AD7E28E4C58`, `HO-COMERCIALANALY-SCHEDULER-E89368932385675D`, menú `cajas_incidencias` fuera SQL | Integrar Macrolotes A/B/C0 `FIN_MARGENES` y reconciliar ISCAM + calendario | Cierre P0 stale sync, E2E submenús, P95 |
| 3 | `COMANDERO_RESTAURANTERO` | `COMERCIAL_POS` | 1/5 | 4 | **M2** | SISTEMA, CATALOGOS, INTEGRACIONES, INVENTARIOS | `SEM-REQUEST-AB028DC21324D637A9B424D9` (`bbe843e5`), 2 tests | 4 submenús SQL inactivos sin ruta App.js; handoffs RH y Omnicanal | Consolidar `/comandero` y cerrar contratos con RH y Omnicanal | Ciclo completo comanda-cuenta-corte, RBAC sucursal, E2E |
| 4 | `COMPRAS` | `COMPRAS` | 3/3 | 3 | **M3** | SISTEMA, CATALOGOS, INTEGRACIONES | `SEM-REQUEST-B604F18513B0FA3388780F10` (`c650dc58`), 14 tests, tab `operacion-nativa` | Excepción LIVE diferida en `productos-para-captura`; handoffs `ARQUITECTURA`/`BOS_CERTIFICATION` | Implementar sync detalle compras para retirar excepción LIVE | Migración NO-LIVE, E2E requisición-OC-recepción, UX |
| 5 | `INVENTARIOS` | `INVENTARIOS_FISICOS` | 2/2 | 3 | **M3** | SISTEMA, CATALOGOS, INTEGRACIONES, COMPRAS | `SEM-REQUEST-6FE24854F63120709265F24A` (`a254e43e`), `a38ff034`, `13c35ae5`, 30 tests | `/inventarios/existencias` en `ComingSoonPage`; P0 RBAC Gate 8 (`E61B83B9ABB01467`); L4 pendiente | Ejecutar L4 M5C, cerrar P0 RBAC y reemplazar `ComingSoonPage` | Existencias real, RBAC Gate 8, E2E + stress M5C |
| 6 | `TABLAJERIA` | `TABLAJERIA` | 4/4 | 3 | **M2** | SISTEMA, CATALOGOS, INVENTARIOS, COMPRAS | `TABLAJERIA-G2C-SQL-TYPES` (`0e30a100`), 5 tests | P0 transferencia funcional (`2CE9827664436FDD`), tablajería inversa, `lotes_proveedor` fuera SQL, rutas `/produccion/*` duplicadas | Reconciliar menú SQL, cerrar P0 y consolidar rutas | Ciclo órdenes-mermas-costeo, RBAC, E2E |
| 7 | `CAVA_SOCIOS` | `CAVA_SOCIOS` | 3/3 | 4 | **M3** | SISTEMA, CATALOGOS, COMERCIAL, FINANZAS | `SEM-REQUEST-079CD921E1B1DEB93EFE6577` (`b6cee6a3`), 30 tests | `cava.corporativas` ausente en `menuMappings`; 3 menús frontend ausentes en SQL | Reconciliar paridad SQL/Registry y cerrar handoff `CAVAS_CORPORATIVAS` | Paridad menús, E2E custodia/consumos/auditoría ciega |
| 8 | `FINANZAS` | `FINANZAS_CXP` | 2/2 | 5 | **M3** | SISTEMA, CATALOGOS, COMPRAS, COMERCIAL, INTEGRACIONES | `SEM-REQUEST-58FF229E5F977A70C171BBFD` (`c89b7e5e`), Slice 2.5 CxP (17/17 tests), 36 tests | Slice 3 CxP bloqueado por decisión humana aprovisionamiento roles contextuales (0/5 unidades); expediente 360 | Aprobar aprovisionamiento contextual CxP Slice 3 y cerrar expediente 360 | RBAC contextual 5/5 unidades, E2E pago y Super Caja |
| 9 | `HOST_TO_HOST` | `FINANZAS_CXP` | 0/0 | 5 | **M1** | SISTEMA, INTEGRACIONES, FINANZAS | `UNIVERSAL_BANKING_GATE1_CANONICAL_MINIMAL_DOMAIN_DESIGN.md`, 8 RO | 0 menús SQL, 0 rutas App.js, sin adaptadores productivos BBVA/Banorte | Ejecutar Gates 2-4 Universal Banking Connector tras CxP | DDL + adaptadores bancarios, UI, seguridad + E2E |
| 10 | `EDARSA_GO` | `COMERCIAL_POS` | 2/2 | 8 | **M1** | SISTEMA, FINANZAS, INTEGRACIONES, COMERCIAL | 2 menús SQL activos, 1 RO | `/edarsa-go` y `/edarsa-go/links` en `ComingSoonPage`; 0 tests | Definir alcance Ola 8 reutilizando adaptador NetPay | Backend/SQL, UI real, seguridad PCI/RBAC, E2E |
| 11 | `CONTABILIDAD` | `FINANZAS_CXP` | 0/0 | 5 | **M0** | SISTEMA, CATALOGOS, FINANZAS, COMPRAS, COMERCIAL | Registro nominal SQL `module_id=11` | 0 menús SQL, 0 rutas App.js, 0 módulo backend, 0 tests | Iniciar Gate 1 Contabilidad tras estabilizar Finanzas/Tesorería | Arquitectura + DDL + Backend + UI + RBAC + E2E |
| 12 | `RH` | `RH` | 2/2 | 6 | **M3** | SISTEMA, CATALOGOS, FINANZAS | `SEM-REQUEST-C9D022680893C498F2BE5C57` (`590ddafb`), 25 tests | Handoffs asistencia G3A, perfil `RH_PAYROLL_SYNC_PREFLIGHT`, custodia y horas efectivas POS | Cerrar handoffs RH pendientes y validar RBAC contextual | Asistencia + nómina sync, RBAC unidades, E2E |
| 13 | `ACTIVOS_FIJOS` | `OPERACIONES` | 0/0 | 6 | **M1** | SISTEMA, CATALOGOS, COMPRAS, FINANZAS | `backend/modules/activos/` inicial, registro SQL `module_id=13` | 0 menús SQL, 0 rutas App.js, 0 tests | Auditar `modules/activos` y abrir Gate 1-2 | DDL + API + menú SQL + UI + RBAC + E2E |
| 14 | `CRM` | `CRM` | 11/11 | 4 | **M2** | SISTEMA, CATALOGOS, COMERCIAL | `BOS-AGENTS-IA-GATE3-CRM` (`e10fedde`), 11/11 menús activos, consentimiento G2 `APPROVED` | P0 RBAC minutas/acuerdos (`D02B4660347F582E`); baja cobertura pytest (1 test) | Ejecutar G2 seguridad actividades y cerrar P0 RBAC minutas | Suite RBAC completa, E2E pipeline-postventa |
| 15 | `COMISIONES` | `FINANZAS_CXP` | 0/0 | 5 | **M0** | SISTEMA, COMERCIAL, FINANZAS, RH | Registro nominal SQL `module_id=15` | 0 menús SQL, 0 rutas App.js, 0 módulo backend, 0 tests | Diseñar dominio Comisiones reutilizando ventas canónicas y COA | Arquitectura + DDL + Backend + UI + RBAC + E2E |
| 16 | `PORTAL_PROVEEDORES` | `PORTAL_PROVEEDORES` | 2/2 | 8 | **M2** | SISTEMA, CATALOGOS, COMPRAS, FINANZAS | `SEM-REQUEST-9DA0F37C2225672B46B6399B` (`a35ee1ee`), 2/2 menús activos | Validación HTTP/DNS/TLS (`6BC132BE1EDD4BB4`); expediente 360 (`C05E9E1C3AFA40ED`) | Integrar expediente 360 con CxP/CFDI y validar acceso web externo | DNS/TLS/auth portal externo, E2E CFDI, OWASP |
| 17 | `PORTAL_COMISIONISTAS` | `PORTAL_PROVEEDORES` | 1/1 | 8 | **M1** | SISTEMA, COMERCIAL, COMISIONES, PORTAL_PROVEEDORES | 1 menú SQL activo | `/portal/comisionistas` en `ComingSoonPage`; bloqueado por `COMISIONES` (M0) | Esperar cierre `COMISIONES` Ola 5 y reutilizar auth portal | Backend + auth externa + UI real + E2E |
| 18 | `PORTAL_CLIENTES` | `CRM` | 1/1 | 8 | **M1** | SISTEMA, COMERCIAL, CRM, FINANZAS | 1 menú SQL activo | `/portal/clientes` en `ComingSoonPage`; sin backend portal externo | Definir alcance Ola 8 reutilizando patrón auth dual | Backend + auth externa + UI real + E2E |
| 19 | `CHEF_IA` | `IA_ASSISTANT` | 1/1 | 7 | **M1** | SISTEMA, IA, INVENTARIOS, COMERCIAL | 1 menú SQL activo | `/chef-ia` en `ComingSoonPage`; 0 tests | Alinear con AI Gateway y Costos/Recetas antes de activar UI | Backend AI Gateway + UI real + RBAC + E2E |
| 20 | `IA` | `IA_ASSISTANT` | 1/1 | 7 | **M3** | SISTEMA, CATALOGOS, COMERCIAL, FINANZAS | `SEM-REQUEST-514E8A690671C548BEDE42C1` (`9934021e`), `7e5df55da9` (AI authority P1C-P4), 22 tests | `autonomous_engineering_governed_provider_agnostic=false` (falta verificador runtime metrado); `HO-JARVIS-WORKERCONTROLP-D425FD76CD0FCB53` | Integrar verificador runtime multi-proveedor y cerrar handoff Jarvis | Evidencia runtime failover/FinOps, E2E `/ia` |
| 21 | `CALIDAD` | `LINE_CHECK` | 0/0 | 6 | **M1** | SISTEMA, CATALOGOS, INVENTARIOS, RH | `backend/modules/production_quality` montado en `server.py`, 3 tests | 0 menús SQL, 0 rutas App.js; handoff ownership `510EFEB9215E3CF2` | Resolver ownership y registrar menú/rutas de Calidad | Menú SQL + UI + RBAC + E2E operativo |
| 22 | `PROYECTOS` | `PLANEACION_GESTION_TRABAJO` | 0/0 | 6 | **M1** | SISTEMA, RH, CATALOGOS | 1 test + `/mis-tareas` transversal bajo `SISTEMA` | 0 menús SQL bajo `PROYECTOS`, 0 ruta `/proyectos`; Gate 3 seguridad (`47AEF2DABC85E4E4`) | Cerrar Gate 3 seguridad reutilizando primitivas de tareas/workflows | Backend dominio + menú SQL + UI + RBAC + E2E |
| 23 | `MARKETING` | `MARKETING` | 0/0 | 7 | **M1** | SISTEMA, COMERCIAL, CRM, IA | Contratos Gates 1-5 `BOS_MARKETING_INTELLIGENCE_CONTENT_FACTORY_*`, 7 RO, 1 test | 0 menús SQL, 0 rutas App.js, sin implementación operativa | Implementar Ola 7 reutilizando AI Gateway y CRM | DDL + Backend + UI + AI Policy + RBAC + E2E |
| 24 | `REPORTES_BI` | `BOS_EXECUTIVE` | 1/1 | 7 | **M2** | SISTEMA, CATALOGOS, COMERCIAL, FINANZAS, INVENTARIOS | 1 menú SQL activo (`/reportes-bi`), `backend/modules/reporteador_bi`, 1 test | Cobertura mínima de pruebas (1 test), sin certificación E2E/carga | Fortalecer contratos NO-LIVE, RBAC y suite de pruebas | Paridad KPIs, RBAC multiunidad, suite + P95 |
| 25 | `INTEGRACIONES` | `CONEXIONES_COMUNICACIONES` | 0/0 | 2 | **M2** | SISTEMA, CATALOGOS | `SEM-REQUEST-36C3F6C0C69896066DBEF5B2` (`834c9931`), 76 tests, 43 jobs integrados | 0 menús SQL bajo `INTEGRACIONES` (UI en `SISTEMA`); 7 handoffs abiertos; handlers re-sync pendientes | Resolver 7 handoffs `CONEXIONES_COMUNICACIONES` y cablear handlers re-sync | Cierre P0/M2 Toast/MPro/SQL, handlers re-sync, E2E |
| 26 | `CATALOGOS` | `MASTER_DATA` | 1/1 | 1 | **M3** | SISTEMA | `SEM-REQUEST-6B7C42BF8E693E2FFA88B138` (`64680d95`), 24 tests, 15 jobs integrados | 2 handoffs `MASTER_DATA` (desfase SoftRestaurant + prerrequisito CFDI/CxP) | Cerrar ambos handoffs y certificar paridad catálogos multiunidad | Paridad productos SoftRestaurant, E2E CRUD + RBAC |
| 27 | `SISTEMA` | `WORKER_CONTROL_PLANE` | 14/14 | 1 | **M3** | *(raíz)* | `SEM-REQUEST-EEF08AD2B95AF426550FA47B` (`dbe96d4f`), `857f72155e`, `11fa61d355`, 105 tests, 74 jobs | 14 handoffs `SEC_RBAC` (2 P0), 4 `SCHEDULER`, 50 `WORKER_CONTROL_PLANE`; 2 menús frontend fuera SQL; M4 scorecard 4/6 P0 | Cerrar P0 RBAC/Scheduler/Control Plane, reconciliar menús SQL y llevar M4 scorecard a 6/6 | 0 handoffs sin ejecutor, cierre P0 RBAC, M4 6/6 + E2E |
| 28 | `POS_GENERICO` | `COMERCIAL_POS` | 2/2 | 4 | **M1** | SISTEMA, CATALOGOS, COMERCIAL, FINANZAS | `SEM-REQUEST-9A69A6FECC3B8AE165F69B6B` (`d4c7b7d2`), 2 menús SQL activos | `/pos/generico` y `/pos/caja` en `ComingSoonPage`; 0 tests | Reemplazar `ComingSoonPage` conectando a motor POS canónico | Backend + UI operativa + corte + RBAC + E2E |
| 29 | `ARBITROA` | `ARQUITECTURA` | 1/1 | 8 | **M1** | SISTEMA, CATALOGOS | Migración `20260918_001_arbitroa_a4_foundation`, 4 docs BOS, 2 tests | Único módulo SQL ausente en `enterpriseNavigationRegistry.json` y única ruta SQL activa (`/arbitroa`) ausente en `App.js` | Mapear `ARBITROA` en registry y montar ruta protegida `/arbitroa` en `App.js` | Mapeo registry + montaje App.js, UI + RBAC + E2E |
