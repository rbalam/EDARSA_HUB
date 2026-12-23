# EDARSAHUB BOS — Gates G4 y G5: Orden Maestro de Terminación y Gobierno de Tres Carriles

- **Estados:** `G4 = CERTIFIED` | `G5 = CERTIFIED` (validados por `backend/tests/test_bos_architecture_g3_g8_governance.py`, DAG acíclico con 0 ciclos y enlaces verificados sobre infraestructura existente)
- **Rama:** `Edarsahub_Desarrollo`
- **Producción tocada:** `production_touched=false`
- **Fuente canónica máquina:** `docs/BOS/architecture/bos_architecture_program_manifest.json`
- **Principio rector:** Reutilizar exclusivamente la infraestructura de gobierno existente (`worker_scheduling.py`, `worker_cross_domain_handoff.py`, `worker_control_plane.py`, `git_divergence_guard.py`, `gate_chain_publisher.py`, `semantic_capabilities.py`, `autonomous_engineering.py`, `bos_evidence_collector.py`). **Cero motores, colas, catálogos ni arquitecturas paralelas.**

---

## 1. Gate G4 — Orden Maestro de Terminación por Dependencias Reales (DAG Acíclico)

La secuencia prioriza fundamentos transversales y luego habilita **ejecución paralela de módulos independientes con alcance de archivos disjunto**, evitando que un bloqueo localizado detenga todo el programa.

| Ola | Dominio / Enfoque | Módulos SQL Canónicos | Pistas no-SQL / Expansión | Carriles Paralelos Autorizados | Criterio de Salida |
|---:|---|---|---|---|---|
| **1** | SQL, RBAC, Conexiones Base y Catálogos Maestros | `SISTEMA`, `CATALOGOS` | `CATALOGO_AMPLIADO` | **1A** (`SEC_RBAC` + `WORKER_CONTROL_PLANE`) ∥ **1B** (`MASTER_DATA` + `CATALOGO_AMPLIADO_NOTIFICATIONS`) | 0 handoffs P0 en `SEC_RBAC`/`MASTER_DATA`; paridad SQL/Frontend `SISTEMA`/`CATALOGOS` |
| **2** | Navegación Unificada, Scheduler, Sincronizaciones e Integraciones | `INTEGRACIONES` | — | **2A** (`CONEXIONES_COMUNICACIONES`) ∥ **2B** (`SCHEDULER` + consolidación menú Enterprise sin legacy `Layout.js`) | Conectores críticos saludables; handlers reales en `Sistema_Sync_Catalogo`; menú único |
| **3** | Compras, Inventarios, Producción y Costos | `COMPRAS`, `INVENTARIOS`, `TABLAJERIA` | — | **3A** (`COMPRAS`) ∥ **3B** (`INVENTARIOS_FISICOS` M5C L4) ∥ **3C** (`TABLAJERIA`) | Cero endpoints LIVE en operación; ciclo Compra → Inventario → Tablajería certificado E2E |
| **4** | Comercial, POS, CRM y Cajas | `COMERCIAL`, `COMANDERO_RESTAURANTERO`, `POS_GENERICO`, `CRM`, `CAVA_SOCIOS` | `CAVAS_CORPORATIVAS` | **4A** (`COMERCIAL_ANALYTICS` / `FIN_MARGENES`) ∥ **4B** (`COMERCIAL_POS`) ∥ **4C** (`CRM`) ∥ **4D** (`CAVA_SOCIOS` / `CAVAS_CORPORATIVAS`) | KPIs 100% canónicos backend (`ventas_total` con IVA); RBAC CRM/POS/Cavas E2E |
| **5** | Finanzas, Tesorería, Bancos, Comisiones y Contabilidad | `FINANZAS`, `HOST_TO_HOST`, `COMISIONES`, `CONTABILIDAD` | `COA` | **5A** (`FINANZAS_CXP` Slice 3 + Super Caja) ∥ **5B** (Universal Banking `HOST_TO_HOST` + alineación `COA`) ∥ **5C** (`COMISIONES` / `CONTABILIDAD` Gate 1+) | CxP 5/5 unidades con matriz contextual real; trazabilidad financiera sin datos demo |
| **6** | Recursos Humanos, Calidad, Activos y Operación | `RH`, `CALIDAD`, `PROYECTOS`, `ACTIVOS_FIJOS` | — | **6A** (`RH` asistencia/nómina/custodia) ∥ **6B** (`LINE_CHECK` / `PLANEACION_GESTION_TRABAJO` / `OPERACIONES`) | RH certificado M4; módulos operativos con menús SQL y RBAC |
| **7** | Dirección, Inteligencia Comercial, BI, IA y Marketing | `DIRECCION`, `REPORTES_BI`, `IA`, `CHEF_IA`, `MARKETING` | `INTELIGENCIA_COMERCIAL` | **7A** (`BOS_EXECUTIVE` + `COMERCIAL_ANALYTICS`) ∥ **7B** (`IA_ASSISTANT` + `MARKETING`) | Dirección consolidada NO-LIVE; AI Gateway con verificador runtime metrado |
| **8** | Portales Externos, ARBITROA y Expansión Vertical | `PORTAL_PROVEEDORES`, `PORTAL_COMISIONISTAS`, `PORTAL_CLIENTES`, `EDARSA_GO`, `ARBITROA` | `HOSPITALITY`, `EDARSAHUB_SERVICES`, `LOGISTICS`, `PRIMARY_INDUSTRIES` | **8A** (`PORTAL_PROVEEDORES` + `COMUNICACIONES_CFDI`) ∥ **8B** (`ARQUITECTURA` `/arbitroa` + `EDARSA_GO` + portales + verticales) | Portales externos certificados OWASP/E2E; `/arbitroa` montado y validado |

### Regla de Desbloqueo Paralelo (Anti-Parálisis)
- Un bloqueo en un módulo (por ejemplo, decisión humana de aprovisionamiento de roles CxP Slice 3 en Ola 5) **no detiene** los frentes independientes de Olas 1–4 ni las pistas paralelas sin dependencia de ese recurso.
- Las dependencias reales del DAG están validadas automáticamente por prueba unitaria (`0` ciclos permitidos).

---

## 2. Gate G5 — Gobierno de Tres Carriles y Límites de Simultaneidad

Todo trabajo que entra al Universal Worker V4 se clasifica exactamente en uno de tres carriles reutilizando las clases de prioridad existentes (`P0`, `HIGH`, `NORMAL`) en `tools/mirror_sync/worker_scheduling.py`:

| Carril | Clase de Prioridad | Cuota de Capacidad | Máx. Mutaciones Simultáneas | Alcance | Regla de Admisión |
|---|---|---:|---:|---|---|
| **Carril 1 — Infraestructura y estabilidad** | `P0` | **35%** | **2** | Convergencia runtime, SQL/RBAC P0, conexiones críticas, Scheduler, seguridad auth/WS, self-healing, guardrails Worker | Incidentes P0 o bloqueos transversales con evidencia terminal verificable |
| **Carril 2 — Terminación y certificación empresarial** | `HIGH` | **55%** | **3** | Avance de módulos existentes `M1/M2 → M3 → M4` en el orden G4 (Olas 1–8), priorizando cierre de módulos M3/M2 antes de abrir desarrollos nuevos | Alcance disjunto (`git_divergence_guard`), reutilización de handoffs/paquetes existentes, sin duplicar trabajos |
| **Carril 3 — Excepciones operativas justificadas** | `NORMAL` | **10%** | **1** | Urgencias operativas acotadas fuera de ola (ajuste comercial/fiscal inmediato o piloto expresamente autorizado) | Justificación de negocio explícita, alcance mínimo, TTL definido, plan de reversión; **prohibido** bloquear Carril 1 o debilitar RBAC/NO-LIVE |

### Límites de Simultaneidad y Seguridad Operativa
1. **Máximo global de mutaciones simultáneas:** `4` (sujeto a slots activos del Universal Worker V4).
2. **Máximo de writers simultáneos por dominio (`bounded_context`):** `1`.
3. **Aislamiento obligatorio de rutas:** `disjoint_scope_required = true`; cualquier solapamiento entre paquetes concurrentes falla cerrado (`GIT_WORKTREE_CONCURRENT_SCOPE_CONFLICT`).
4. **Cero escrituras directas a Producción:** `production_direct_writes_allowed = false`.
5. **Reutilización obligatoria de infraestructura existente:**
   - Cola y prioridades: `tools/mirror_sync/worker_scheduling.py` y `tools/mirror_sync/gate_chain_publisher.py`
   - Comunicación entre dominios: `tools/mirror_sync/worker_cross_domain_handoff.py`
   - Control de concurrencia: `tools/mirror_sync/git_divergence_guard.py`
   - Autorizaciones y consentimientos: `tools/mirror_sync/worker_lifecycle_recovery.py` y `backend/modules/worker_ingress/semantic_capabilities.py`
   - Certificación y separación de funciones: `backend/core/bos_evidence_collector.py` y `backend/modules/agent_harness/autonomous_engineering.py`
