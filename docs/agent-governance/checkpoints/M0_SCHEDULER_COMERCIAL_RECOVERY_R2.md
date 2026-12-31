# EDARSAHUB — Checkpoint Persistente: M0 Scheduler Comercial Recovery R2

- **WORKSTREAM:** `M0_SCHEDULER_COMERCIAL_RECOVERY_R2`
- **BRANCH:** `Edarsahub_Desarrollo`
- **BASE_HEAD:** `d3470c8ea52b4a816698bb6b8dd0eb2955a8a325`
- **HANDOFF_RECOVERED:** `HO-COMERCIALANALY-SCHEDULER-52156032A88F195A`
- **PRIOR_CERTIFIED_PRESERVED:** `M0-COMERCIAL-KPI-RECOVERY-R4-20261229` (`e769593f877c50aba77fef93d260889a344eb4d7`, NO reiniciado)
- **WORKER_JOB_ID:** `M0-SCHEDULER-COMERCIAL-RECOVERY-R4-20261229`
- **PRODUCTION_TOUCHED:** `NO`
- **DOGHAUS_8018_TOUCHED:** `NO`
- **CXP_CURRENT_MD_PRESERVED:** `YES` (intacto conforme a `AGENT_POLICY.md`)

## Estado de Macromultibloques (MMB1–MMB5)

- **MMB1 (Auditoría de sincronizadores, propietarios, locks, frecuencia, latencia y errores):** `DONE`
  - Ejecutor funcional verificado: GitHub Actions `commercial-open-sales-clock.yml` (`241/241` `Exito=True` `5/5`, avg `30.2s`) y `commercial-closed-sales-clock.yml` (`93` corridas/24h, `5/5` headers OK, `20/20` pagos ISCAM OK, avg `63.8s`, pero `93/93` `PARCIAL` por 4 falsos fallos de detalle).
  - Segundo propietario verificado: Producción `r-3d62892f-c298-4ec6-9783-31bc6ae70ec1-6fdcbc868c-wxkfv:22` (`sync_comercial_abiertas_v2_wake_owner`), `265/265` `partial 2/5` en 24h (SR `OFFLINE` por código previo a `f893046225ad`).
  - `Preview` backend (`PREVIEW_WEB` + `preview_scoped_scheduler`): excluye correctamente ambos jobs comerciales; `0` duplicación local.
  - `dbo.Sys_Scheduler_RuntimeState`: `sync_comercial_v2` `PausadoAdministrativo=False`.
- **MMB2 (Doble propietario + homologación SR/MPRO días inhábiles/horarios especiales):** `CODE_IMPLEMENTED_PROD_AUTH_PENDING`
  - Código delegado vía Universal Worker V4 (`M0-SCHEDULER-COMERCIAL-RECOVERY-R2-20261229`):
    1. `sync_comercial_edarsahub.py`: homologación SR/MPRO omitiendo filas cerradas sin actividad (sin falsos ceros).
    2. `poblar_ventas_detalle_producto_canonico.py`: exclusión `API_LOCAL` en `get_unidades_negocio_pos` y `_es_dia_operativo_abierto_real` vía `get_fecha_operacion` + snapshot abierto (elimina falso `NO_CUADRA_REVISAR` intradía MPRO manteniendo fail-closed en días cerrados pasados).
    3. `sync_comercial_v2_job.py`: clasifica `SIN_RUNTIME` tras header `ONLINE` exitoso como `detalle_producto_omitidos` (elimina falso `PARCIAL` en días inhábiles como 25-dic).
    4. `conciliacion_jarvis.py`: reconoce `SIN_RUNTIME`/`DIA_SIN_VENTAS_CERRADAS` tras `estatus=SUCCESS` sin falsos `pares_sin_evidencia`.
  - Paquete aislado para retirar el doble propietario de Producción (con pruebas, rollback y solicitud única): `docs/operacion/PAQUETE_RESOLUCION_DOBLE_PROPIETARIO_SCHEDULER_COMERCIAL_20261229.md`.
- **MMB3 (Conciliación integral 2026-12-21..2026-12-28):** `DONE`
  - `2026-12-21..2026-12-24`, `2026-12-26..2026-12-27`: `5/5` unidades conciliadas al 100% en KPIs (`ventas_total`, `propinas_total`, `tickets_total`, `pax_total`), `Comercial_Inteligencia_VentasDetalleProducto` y `Finanzas_CortesCaja_DetallePagos` (pagos ISCAM).
  - `2026-12-25` (Navidad): `ESTELAR` abierto conciliado (`$141,568.00`, 89t, 242p, 94 pagos); `130MID`, `CIENFUEGOS`, `130QRO`, `ORIGEN` cerrados sin ventas.
  - `2026-12-28` (día operativo en curso): `5/5` unidades activas en `Comercial_Ventas_Dia_Abiertas_v2`, `0` cuentas rezagadas de días anteriores en `detalle_abiertas_json`.
  - Duplicados desde `2026-12-01`: `0` en `Comercial_KPIs_Diarios_v2` y `0` en `Comercial_Ventas_Dia_Abiertas_v2`.
- **MMB4 (Certificación operativa: 3 ciclos consecutivos en 5 unidades):** `IN_PROGRESS_R5_LIVE_VERIFICATION`
  - **Evidencia R4 certificada:** `M0-SCHEDULER-COMERCIAL-RECOVERY-R4-20261229` (`f3905829dcf72fab5eeb2b8e437b543d493cd1d2`) publicado y certificado en `origin/worker/results` (`d9dfafc74d844bddbaa0e055a60b68f21a81db2c`, `certification=CERTIFIED`, `percent_complete=100`, `production_touched=false`) + atestación SHA-bound `f3905829dcf72fab5eeb2b8e437b543d493cd1d2.json` `PASS`.
  - **Ciclo `02:49:14 UTC` (`runnervmee2he:2214`, `ID=573235`):** corrió sobre checkout `d3470c8ea5` previo a R4 (`Exito=False`, `partial`, `det_fail=4`).
  - **Ciclo #1 en vivo sobre R4 (`ID=573254`, `03:04:27..03:05:07 UTC`, run `52437937217`):** `Exito=True`, `5/5` unidades `SUCCESS`, `det_ok=15`, `det_fail=0`, `det_omit=5`, `pagos_ok=20`, `pagos_fail=0`.
  - **Pruebas no-DML reconciliadas sin reducir cobertura:** `test_sync_comercial_v2_detail_runtime_no_dml.py` y `test_sync_comercial_v2_multi_operational_date_no_dml.py`.
- **MMB5 (Vigilancia permanente JARVIS + Knowledge Loop + Repair Planner):** `IMPLEMENTED_R5_7_DETECTORS`
  - 7 detectores permanentes read-only en `conciliacion_jarvis.py` (`observar_salud_scheduler_comercial` / `evaluar_salud_scheduler_comercial`): doble propietario, sincronizaciones parciales, datos desactualizados, diferencias de conciliación, locks huérfanos, regresiones de KPIs y fallos recurrentes.
  - Taxonomía y evaluación Repair Planner / Knowledge Loop en `worker_repair_auto_loop.py` (`FAILURE_TAXONOMY_RULES`, `assess_knowledge_loop_cycle`, lección actualizada con SHA certificado `f3905829dc`).
  - Cableado persistente en `worker_autonomous_continuity.py` (`jarvis_worker_continuity_watchdog` + `worker_control_plane`, sin servicios paralelos).
  - Verificador fail-closed MB14 para reconciliar `HO-COMERCIALANALY-SCHEDULER-52156032A88F195A` en `worker_cross_domain_handoff.py`.

## NEXT

1. Certificar R5 (`M0-SCHEDULER-COMERCIAL-RECOVERY-R5-20261229`) en `Edarsahub_Desarrollo` y `origin/worker/results`.
2. Completar observación en vivo de Ciclos #2 y #3 consecutivos en `Scheduler_BitacoraJobs` (`sync_comercial_v2` y `sync_comercial_abiertas_v2`), emitir evidencia operativa `ACTIVE_IN_PREVIEW` y reconciliar `HO-COMERCIALANALY-SCHEDULER-52156032A88F195A`.
3. Esperar autorización humana única para ejecutar Opción A u Opción B en Producción (`PAQUETE_RESOLUCION_DOBLE_PROPIETARIO_SCHEDULER_COMERCIAL_20261229.md`) para retirar el segundo propietario productivo `r-3d62892f-...` (`production_touched=false`).
