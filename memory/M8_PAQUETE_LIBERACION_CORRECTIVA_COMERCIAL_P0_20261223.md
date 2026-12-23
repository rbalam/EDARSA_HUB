# M8 — Paquete de Liberación Correctiva P0 Comercial SoftRestaurant (2026-12-23)

- **Incidente:** `INC-P0-COMERCIAL-SR-REGRESSION-20261223`
- **Rama origen:** `Edarsahub_Desarrollo` (`rbalam/EDARSA_HUB`)
- **Commit de corrección de código:** `f893046225ad5717cb2c1109f1935c3ec4cc7c62` (`P0-COMERCIAL-SR-POS-RUNTIME-ISOLATION-R1-20261223`)
- **Estado de certificación:**
  - Código: `INTEGRATED` + `CERTIFIED_CODE` (`93/93` pytest PASS, `py_compile` PASS, `git_diff_check` PASS, guardrails PASS, `CERTIFIED_GIT_SYNC`).
  - Preview: `ACTIVE_IN_PREVIEW` (`build_sha=f893046225ad5717cb2c1109f1935c3ec4cc7c62`, verificación live solo lectura 5/5 unidades POS + 3/3 SR `ConnectionStatus.ONLINE` + `DOGHAUS_MERIDA` fail-closed).
  - Recuperación de ventas en BD compartida (`EDARSAHUB`): `PENDING_HUMAN_AUTHORIZATION` (`production_touched=false`, `production_allowed=false`).
  - Producción (`Edarsahub_Produccion` / `stock-tracker-990`): **INTACTA** (`production_touched=false`).

## Causa raíz demostrada

El `2026-12-22 05:06:41.067 UTC` (`2026-12-21 23:06:41.067` MX), la asignación operativa de `DOGHAUS 8017` insertó `DOGHAUS_MERIDA` (`system_type='ENTERPRISE'`, `server_id='c834810b-9425-48d1-8304-4dce8da96f98'`, `tipo_conexion='API_LOCAL'`, `host/database_name/username/password_encrypted=NULL`) en `dbo.Unidades_Negocio`.
Doce segundos después (`05:08:25 UTC`), `PosRuntimeResolver.list_pos_runtime_contexts()` en `backend/core/connections/pos_runtime_resolver.py` intentó validar todas las filas activas de `Unidades_Negocio INNER JOIN Servidores_Conexiones` **antes** de filtrar por `tipo_conexion` o `system_types`, lanzando `PosRuntimeMappingError` global por `DOGHAUS_MERIDA` y derribando la resolución de `130MID`, `CIENFUEGOS`, `ESTELAR` (y `pagos_iscam` de `130QRO`/`ORIGEN`). El commit `246c20e80fb33044059042877c0f00ac2ea50f66` quedó exonerado con evidencia (operó >52h sin errores antes de `05:06:41 UTC`).

## Cambios incluidos (atómicos y reversibles)

1. `backend/core/connections/pos_runtime_resolver.py`: Excluir `API_LOCAL`, filtrar por `system_types` antes de `_row_to_context()`, y aislar fallas por unidad preservando fail-closed individual.
2. `backend/modules/comercial_v2/repository_comercial_edarsahub.py`: Omitir con advertencia sistemas no POS SQL (`ENTERPRISE`) en `get_unidades_negocio_config()` preservando validaciones fail-closed de SR/MPRO.
3. `backend/modules/comercial_v2/repository_readonly.py`: Corregir `where_clauses = ["1=1"]` en `get_unidades_disponibles()` cuando `unidades_permitidas is None`.
4. `backend/tests/test_p0_comercial_sr_pos_runtime_isolation.py`: 8 pruebas deterministas de regresión.

## Plan de Rollback

- **Código:** `git revert f893046225ad5717cb2c1109f1935c3ec4cc7c62` (100% limpio, sin DDL ni cambios de esquema SQL).
- **Datos (si se ejecuta M6):** Restaurar filas preimagen de `2026-12-21..2026-12-23` tomadas en paso 2 de `memory/M6_RECUPERACION_VENTAS_SOFTRESTAURANT_20261223.md`.

## Autorización humana consolidada pendiente (única solicitud)

1. **Promoción a Producción (`stock-tracker-990`):** Autorizar la liberación del commit `f893046225ad5717cb2c1109f1935c3ec4cc7c62` (con ventana congelada y manifiesto `edarsahub.release-manifest.v1`, verificando que `.emergent/system_deps.txt` conserve la línea `git`) para restablecer automáticamente los jobs productivos `sync_comercial_abiertas_v2` (5/5) y `sync_comercial_v2` (5/5 + recuperación incremental de `2026-12-21..2026-12-23`).
2. **Alternativa de recuperación anticipada en BD compartida `EDARSAHUB`:** Si se desea recuperar las ventas del `21-23 dic` antes del redeploy productivo, autorizar explícitamente la ejecución controlada de `memory/M6_RECUPERACION_VENTAS_SOFTRESTAURANT_20261223.md` sobre `EDARSAHUB` usando perfil writer validado (`GptEscritura`/`HUB_Escritura`).
3. **Diagnóstico separado de `DOGHAUS_MERIDA`:** Mantener en frente independiente el diseño del adaptador comercial `API_LOCAL`/`ENTERPRISE` para `DOGHAUS 8017` y horarios operativos (`Sistema_TurnosOperativosUnidad`), sin tocar `DOGHAUS 8018`.
