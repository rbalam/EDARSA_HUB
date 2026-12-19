# EDARSAHUB BOS — Gobernanza de Despliegue y Manifiesto Canónico de Liberación (P0)

- **Esquema canónico:** `edarsahub.release-manifest.v1`
- **Contrato de ejecución:** `edarsahub.megamultiblocks-contract.v1`
- **Validador ejecutable:** `tools/mirror_sync/release_manifest.py`
- **Alcance:** Exclusivamente `Edarsahub_Desarrollo` / `Preview`. Toda promoción a Producción requiere ventana congelada, manifiesto validado y autorización humana explícita.

## 1. Hallazgos Vinculantes de la Plataforma Emergent (Reglas Permanentes)

1. **Republicar toma el contenido completo de `/app`, incluso cambios sin commit.**
   - Emergent no despliega desde una rama ni desde un commit de GitHub. Todo archivo modificado, temporal, sin commit o dependencia agregada en `.emergent/system_deps.txt` dentro de `/app` se empaqueta en la imagen productiva.
2. **La rama `Edarsahub_Produccion` no acredita el deployment efectivo.**
   - El estado real servido en `hub.edarsa.com.mx` se acredita únicamente mediante `deployment_id`, `active_run_id`, `image_digest` y marcador de build en `/api/health` (`build_sha`), no por el puntero histórico de `origin/Edarsahub_Produccion`.
3. **El rollback conserva los secretos actuales.**
   - Ejecutar rollback desde Manage Publishing (`↺`) restaura únicamente la imagen anterior sin revertir ni restaurar secretos/variables de entorno.
4. **Solo están disponibles las últimas tres publicaciones exitosas.**
   - La ventana de reversión rápida en Emergent está estrictamente limitada a las 3 publicaciones exitosas más recientes; cualquier publicación intermedia errónea desplaza un punto seguro de rollback.
5. **El rollback de código no revierte efectos SQL.**
   - Dado que Preview y Producción comparten `EDARSAHUB` salvo aislamiento LAB explícito, ningún rollback de imagen revierte DDL o DML aplicado en SQL Server. Todo cambio SQL requiere script de rollback independiente y prohibición fail-closed de DDL en arranque, login o endpoints `GET`.

## 2. Reglas Operativas Antes de Generar un Candidato de Publicación

1. **Congelamiento de cambios (Freeze Window):** Coordinar pausa del `universal_job_worker` / congelamiento de escrituras en `/app`, preservando worktrees ajenos y reservas activas (`file_reservations`).
2. **Integridad de `.emergent/system_deps.txt`:** Verificar que solo contenga dependencias productivas mínimas (`git`) sin paquetes GUI/WebKit/GStreamer/GTK4 ni versiones Debian fijas que rompan o inflen el contenedor `tier_0`.
3. **Candidato limpio e inmutable:** `git status --porcelain` vacío, `HEAD == origin/Edarsahub_Desarrollo`, `tree_sha` registrado y `manifest_sha256` sellado.
4. **Criterios obligatorios del validador `validate_release_manifest()`:**
   - Causa raíz de reinicios demostrada y mitigada.
   - `GET /api/health` con `p95 < 1000 ms` bajo carga representativa y `0` reinicios inesperados.
   - `0` escrituras SQL no autorizadas y `EDARSAHUB_ALLOW_RUNTIME_DDL=false` por defecto.
   - Pruebas backend, RBAC, Scheduler, Comercial V2, Toast, portales, `yarn validate:navigation`, `validate_no_demo_credentials.js`, `validate_ux_accessibility.js`, `yarn build` y continuidad móvil Chromium + WebKit/Safari en `PASS`.
   - `production_touched=false` hasta autorización humana explícita de publicación.
5. **Post-publicación autorizada:** Tras una promoción humana explícita, registrar el `run_id`, `image_digest` y alinear `Edarsahub_Produccion` como bitácora auditable sin perder la trazabilidad del manifiesto.

## 3. Referencias Canónicas (Sin Duplicación)

- `AGENTS.md`
- `docs/agent-governance/AGENT_POLICY.md`
- `docs/operacion/MODO_TRABAJO_CAMBIOS_ATOMICOS.md`
- `docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md`
- `docs/operacion/MEGAMULTIBLOQUES_CANONICAL_CONTRACT_V1.md`
- `docs/operacion/RECONCILIACION_MOVIL_PREVIEW_VS_PRODUCCION_P0.md`
