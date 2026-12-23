# M6 — Procedimiento de Recuperación Idempotente de Ventas SoftRestaurant (2026-12-23)

- **Estado de ejecución:** `PREPARED_NOT_EXECUTED_ON_PRODUCTION` (`production_touched=false`, `production_allowed=false`)
- **Base de datos afectada:** `EDARSAHUB` (compartida entre Preview y Producción; `EDARSAHUB_QA` no existe — `shared_production_risk=true`)
- **Causa raíz corregida en Desarrollo:** commit `f893046225ad5717cb2c1109f1935c3ec4cc7c62` (`P0-COMERCIAL-SR-POS-RUNTIME-ISOLATION-R1-20261223`)
- **Unidades SoftRestaurant afectadas:** `130MID` (`a5547321-1139-4d2b-9d53-182ca737b6b6`), `CIENFUEGOS` (`6d053c22-523e-48c0-b72b-96081e2d781b`), `ESTELAR` (`a5ff0e25-f029-43db-b634-d4ac814c904f`)
- **Impacto secundario MPRO:** `pagos_iscam` de `130QRO` y `ORIGEN` falló con `PosRuntimeMappingError` desde `2026-12-22 05:06:41 UTC` (sus ventas abiertas/cerradas vía `API_LOCAL` continuaron operando).
- **DOGHAUS_MERIDA / DOGHAUS 8018:** `DOGHAUS_MERIDA` (`ENTERPRISE` / `API_LOCAL` 8017) requiere diagnóstico y onboarding de adaptador propio separado; `DOGHAUS 8018` no fue tocado (`doghaus_8018_touched=false`).

## Conciliación verificada en solo lectura (2026-12-23 ~06:50 UTC / 00:50 MX)

### 2026-12-21 (Ventas cerradas faltantes en `dbo.Comercial_KPIs_Diarios_v2`)

| Unidad | En EDARSAHUB `KPIs_Diarios_v2` (Antes) | En SoftRestaurant Cerradas (Real) | Propinas | Cheques | PAX | Cancelados | Descuentos | Cortesías |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `130MID` | `$0.00` (0 chq, 0 pax) | `$173,282.00` | `$17,101.91` | 32 | 109 | 2 | `$100.00` | `$25,862.07` |
| `CIENFUEGOS` | `$0.00` (0 chq, 0 pax) | `$131,586.00` | `$12,366.75` | 36 | 105 | 0 | `$6,705.23` | `$0.00` |
| `ESTELAR` | `$4,800.00` (2 chq, 2 pax) | `$57,881.00` | `$4,044.69` | 45 | 109 | 1 | `$1,473.26` | `$413.79` |
| **Subtotal SR 2026-12-21** | **`$4,800.00`** | **`$362,749.00`** | **`$33,513.35`** | **113** | **323** | **3** | **`$8,278.49`** | **`$26,275.86`** |

### 2026-12-22 (Ventas cerradas y abiertas faltantes en `Comercial_KPIs_Diarios_v2` y `Comercial_Ventas_Dia_Abiertas_v2`)

| Unidad | En EDARSAHUB (Antes) | SR Cerradas | SR Abiertas (`tempcheques`) | Total Estimado SR | Propinas | Cheques (Cerr/Ab) | PAX (Cerr/Ab) |
|---|---|---:|---:|---:|---:|---:|---:|
| `130MID` | AUSENTE | `$211,426.00` | `$0.00` | `$211,426.00` | `$16,847.81` | 38 / 0 | 128 / 0 |
| `CIENFUEGOS` | AUSENTE | `$11,400.00` (`$12,480` corte hoy) | `$206,232.88` | `$218,712.88` | `$17,007.12` | 5 / 54 | 5 / 150 |
| `ESTELAR` | AUSENTE | `$7,200.00` | `$90,912.75` | `$98,112.75` | `$8,372.25` | 2 / 59 | 2 / 191 |
| **Subtotal SR 2026-12-22** | **AUSENTE** | **`$230,026.00`** | **`$297,145.63`** | **`$528,251.63`** | **`$42,227.18`** | **45 / 113** | **135 / 341** |
| `130QRO` (MPRO OK) | `$169,570.00` | `$155,625.00` | `$13,945.00` | `$169,570.00` | `$17,638.00` | 30 / 3 | 91 / 10 |
| `ORIGEN` (MPRO OK) | `$67,883.94` | `$67,883.94` | `$0.00` | `$67,883.94` | `$7,763.20` | 29 / 0 | 92 / 0 |
| **Total 5 Unidades 2026-12-22** | **`$237,453.94`** | — | — | **`$765,705.57`** | **`$67,628.38`** | — | — |

### 2026-12-23 (Cuentas abiertas post-medianoche en turno nocturno)

- `130MID`: `$0.00` (0 abiertas, 0 cerradas)
- `CIENFUEGOS`: `$300.00` abiertas (2 tickets, 2 pax, última venta `2026-12-23 00:45:09`)
- `ESTELAR`: `$1,885.00` abiertas (2 tickets, 3 pax, última venta `2026-12-23 00:24:56`)

## Procedimiento de recuperación productiva (requiere autorización humana explícita)

1. **Prerrequisito de código:** Desplegar el commit `f893046225ad5717cb2c1109f1935c3ec4cc7c62` (paquete de liberación M8) en Producción (`stock-tracker-990`) para que el Scheduler propietario (`r-7e246c37-...`) resuelva las 3 unidades SR y `pagos_iscam` de MPRO sin `PosRuntimeMappingError`.
2. **Preimagen / Respaldo lógico de filas afectadas (solo lectura previa):** Exportar snapshot JSON de las filas actuales de `dbo.Comercial_KPIs_Diarios_v2` y `dbo.Comercial_Ventas_Dia_Abiertas_v2` para `fecha_operacion BETWEEN '2026-12-21' AND '2026-12-23'` y unidades `('130MID','CIENFUEGOS','ESTELAR','130QRO','ORIGEN')` hacia evidencia segura antes de escribir.
3. **Ejecución idempotente autorizada (vía Scheduler canónico tras despliegue en Producción):**
   - `sync_comercial_abiertas_v2` (ciclo automático cada 5 min): actualiza por `MERGE`/upsert canónico la fila vigente de `dbo.Comercial_Ventas_Dia_Abiertas_v2` para `130MID`, `CIENFUEGOS`, `ESTELAR`, `130QRO`, `ORIGEN` sin duplicar.
   - `sync_comercial_v2` (ventana incremental `SYNC_INCREMENTAL_DAYS=4`, cubre automáticamente `2026-12-20` a `2026-12-23`): actualiza idempotente por llave canónica `(unidad_negocio_pk, fecha_operacion)` las filas de `2026-12-21`, `2026-12-22` y `2026-12-23` en `dbo.Comercial_KPIs_Diarios_v2`, repone `Comercial_Inteligencia_VentasDetalleProducto` y recupera `pagos_iscam` para las 5 unidades sin sobrescribir históricos anteriores a `2026-12-21` (omitiendo días con `hash_origen` intacto).
   - **Segregación de identidades SQL:** Evitar escrituras manuales con `HRLectura`; ejecutar únicamente a través del job canónico autorizado tras despliegue en Producción (o con perfil writer validado `GptEscritura`/`HUB_Escritura` si se autoriza ejecución manual anticipada).
4. **Verificación post-recuperación obligatoria:**
   - Confirmar en `dbo.Scheduler_BitacoraJobs` que `sync_comercial_abiertas_v2` retorne `Unidades: 5/5` (`status=success`, `failed_count=0`) y `sync_comercial_v2` retorne `Unidades: 5/5` sin errores `PosRuntimeMappingError`.
   - Verificar `0` duplicados en `dbo.Comercial_KPIs_Diarios_v2` (`GROUP BY unidad_negocio_pk, fecha_operacion HAVING COUNT(*) > 1`) y `dbo.Comercial_Ventas_Dia_Abiertas_v2`.
   - Conciliar totales de `2026-12-21` y `2026-12-22` en los 3 módulos comerciales (`Comercial`, `Tablero Ejecutivo`, `Inteligencia Comercial`) con diferencia `$0.00`.
