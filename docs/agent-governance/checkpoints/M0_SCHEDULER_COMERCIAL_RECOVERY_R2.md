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
- **MMB4 (Certificación operativa: 3 ciclos consecutivos en 5 unidades):** `IN_PROGRESS_AFTER_INTEGRATION`
- **MMB5 (Vigilancia permanente JARVIS + Knowledge Loop + Repair Planner):** `IMPLEMENTED_VERIFYING`
  - Lección registrada en `tools/mirror_sync/worker_repair_auto_loop.py` y `docs/agent-governance/lessons/ARCHITECTURAL_FAILURES_AND_LESSONS.md`.
  - `jarvis_worker_continuity_watchdog` activo en `preview_scoped_scheduler` (cada 30 min) y `worker_control_plane` (`cycle_count >= 7401`).

## NEXT

1. Verificar integración y atestación de `M0-SCHEDULER-COMERCIAL-RECOVERY-R2-20261229` en `Edarsahub_Desarrollo` y `origin/worker/results`.
2. Verificar 3 ciclos consecutivos exitosos en `sync_comercial_abiertas_v2` (ejecutor funcional GitHub Actions) y `sync_comercial_v2` (`Exito=True`, `COMPLETADO`, `Detalle fallido: 0`, `Pagos fallidos: 0`) tras integración.
3. Confirmar observación limpia de JARVIS (`conciliacion_jarvis`) y actualizar evidencia de `HO-COMERCIALANALY-SCHEDULER-52156032A88F195A`.
4. Esperar autorización humana única para ejecutar Opción A u Opción B en Producción (`PAQUETE_RESOLUCION_DOBLE_PROPIETARIO_SCHEDULER_COMERCIAL_20261229.md`) para eliminar el doble propietario al 100%.
