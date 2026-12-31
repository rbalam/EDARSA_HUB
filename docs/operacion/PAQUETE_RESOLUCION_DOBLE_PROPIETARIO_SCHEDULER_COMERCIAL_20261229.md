# Paquete Aislado de Resolución de Doble Propietario — Scheduler Comercial (`M0-SCHEDULER-COMERCIAL-RECOVERY-R2`)

- **Fecha:** 2026-12-29
- **Handoff vinculado:** `HO-COMERCIALANALY-SCHEDULER-52156032A88F195A` (`COMERCIAL_ANALYTICS -> SCHEDULER`)
- **Estado de Producción:** **INTACTA** (`production_touched=false`, `production_allowed=false`, `doghaus_8018_touched=false`)
- **Base de datos compartida:** `EDARSAHUB` (`54.39.104.176`, compartida entre Preview y Producción; `EDARSAHUB_QA` no existe)

## 1. Evidencia verificada del doble propietario (solo lectura `HRLectura`, 2026-12-29 02:27–02:32 UTC)

| Propietario | Lock en `dbo.Scheduler_DistributedLocks` | Código / Rama | Frecuencia | Resultado últimas 24h | Latencia promedio |
|---|---|---|---|---|---|
| **Ejecutor funcional (GitHub Actions)** `.github/workflows/commercial-open-sales-clock.yml` | `preview_sync_comercial_abiertas_v2_wake_owner` | `Edarsahub_Desarrollo` (parcheado `f8930462`+) | Cada 5 min (`*/5`) | **241 / 241 `Exito=True` (`5/5` unidades OK)** | `30.2 s` (máx `48.9 s`) |
| **Segundo propietario roto (Producción)** pod `r-3d62892f-c298-4ec6-9783-31bc6ae70ec1-6fdcbc868c-wxkfv:22` (`wake_loop.py`) | `sync_comercial_abiertas_v2_wake_owner` (adquirido `2026-12-28 15:23:45`, heartbeat vivo cada `30s`) | Producción (`stock-tracker-990`, previo a `f8930462`) | Cada 5 min exactos (`:x3:47`, `:x8:47`) | **265 / 265 `Exito=False` (`partial 2/5`, SR `OFFLINE`)** | `29.8 s` (máx `33.4 s`) |

**Causa exacta de colisión sin bloqueo mutuo:**
1. Producción utiliza `OWNER_LOCK_ID = "sync_comercial_abiertas_v2_wake_owner"`, mientras GitHub Actions (`preview_sales_wake.py`) utiliza `OWNER_LOCK_ID = "preview_sync_comercial_abiertas_v2_wake_owner"`.
2. El lock de ejecución `sync_comercial_abiertas_v2` dura solo los ~30–48s de ejecución; al disparar desfasados ~2.5 min, **ambos ejecutan cada 5 minutos** (`506` ejecuciones en 24h).
3. Producción falla en las 3 unidades SoftRestaurant (`130MID`, `CIENFUEGOS`, `ESTELAR`) con `No se encontró config para server_id ...` porque todavía corre `PosRuntimeResolver` previo a `f893046225ad5717cb2c1109f1935c3ec4cc7c62`, contaminando `Scheduler_BitacoraJobs` y `Comercial_SyncLog_v2` y compitiendo sobre `130QRO`/`ORIGEN`.
4. Preview backend (`PREVIEW_WEB` + `preview_scoped_scheduler`) excluye correctamente `sync_comercial_abiertas_v2` y `sync_comercial_v2` (`19` jobs activos incluyendo `jarvis_worker_continuity_watchdog`), por lo que **no** es causa del doble propietario.

## 2. Opciones autorizables (elegir UNA en la solicitud única)

### Opción A (Recomendada — Mínimo riesgo, cero redeploy de código productivo)
Mantener como **único propietario funcional** a GitHub Actions (`commercial-open-sales-clock.yml` y `commercial-closed-sales-clock.yml`, ya probados `5/5` y con homologación R2):
1. En configuración de entorno de Producción (`stock-tracker-990`), establecer `EDARSA_SCHEDULER_TRIGGER_ENABLED=false` y reiniciar controladamente el pod para detener `start_production_sales_wake()` y liberar el lock `sync_comercial_abiertas_v2_wake_owner`.
2. En `Edarsahub_Desarrollo`, deshabilitar el cron de `.github/workflows/prod-sync-comercial-abiertas-trigger.yml` (mantener solo `workflow_dispatch`) para evitar disparos HTTP redundantes hacia Producción.

### Opción B (Promoción completa a Producción + unificación de propietario)
1. Generar y validar manifiesto canónico `edarsahub.release-manifest.v1` con ventana congelada (verificando `.emergent/system_deps.txt` limpio con `git`).
2. Promover a Producción el código certificado de `Edarsahub_Desarrollo` (incluyendo `f893046225ad`, `e769593f877c`, `d3470c8ea52b` y el commit de `M0-SCHEDULER-COMERCIAL-RECOVERY-R2-20261229`).
3. Desactivar el relay de GitHub Actions (`vars.EDARSA_COMMERCIAL_RELAY_ENABLED=false`) para que Producción quede como único propietario de `sync_comercial_abiertas_v2` (o mantener `sync_comercial_v2` en GitHub Actions sin duplicidad).

## 3. Plan de pruebas de verificación post-autorización

1. Verificar en `dbo.Scheduler_DistributedLocks` que exista **exactamente 1 propietario** activo para `sync_comercial_abiertas_v2` (sin `r-3d62892f-...` si Opción A, o sin relay GitHub si Opción B).
2. Observar **3 ciclos consecutivos completos** (15 min para `sync_comercial_abiertas_v2`, 45 min para `sync_comercial_v2`) en `dbo.Scheduler_BitacoraJobs` con:
   - `sync_comercial_abiertas_v2`: `3/3` consecutivos `Exito=True`, `Unidades: 5/5`, `0` corridas `partial 2/5`.
   - `sync_comercial_v2`: `3/3` consecutivos `Exito=True`, `Unidades: 5/5`, `Detalle fallido: 0`, `Pagos fallidos: 0`.
3. Verificar `0` duplicados en `dbo.Comercial_KPIs_Diarios_v2` y `dbo.Comercial_Ventas_Dia_Abiertas_v2`.
4. Confirmar `JARVIS` (`jarvis_worker_continuity_watchdog` / `autonomous_continuity_state.json`) en estado `CONCILIADO` sin falsos `ESCALAR`.

## 4. Plan de Rollback (100% reversible, sin DDL)

- **Rollback Opción A:** Restaurar `EDARSA_SCHEDULER_TRIGGER_ENABLED=true` en Producción y reiniciar el pod; el wake productivo readquiere `sync_comercial_abiertas_v2_wake_owner` en <= 30s sin cambios de código ni base de datos.
- **Rollback Opción B:** Reactivar `vars.EDARSA_COMMERCIAL_RELAY_ENABLED=true` en GitHub Actions y revertir el release en Emergent conforme a `docs/operacion/GOBERNANZA_DESPLIEGUE_Y_MANIFIESTO_LIBERACION_P0.md`.

## 5. Solicitud única de autorización humana específica

> **AUTORIZACIÓN SOLICITADA (ÚNICA):**
> Aprobar la ejecución de la **Opción A** (recomendada: establecer `EDARSA_SCHEDULER_TRIGGER_ENABLED=false` en Producción `stock-tracker-990` para retirar el segundo propietario roto `r-3d62892f-...`, preservando intacto el ejecutor funcional de GitHub Actions `5/5`, y desactivar el cron en `.github/workflows/prod-sync-comercial-abiertas-trigger.yml`) **o** indicar si prefiere **Opción B** (promoción completa de `Edarsahub_Desarrollo` a Producción mediante `edarsahub.release-manifest.v1`).
