# F4 — Revisión independiente del incidente INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223
Fecha: 2026-12-23 · Solo lectura · Preimagen: `/root/reconcile/BACKUP_SUPERADMIN_PERMISOS_BEFORE_20261223.json` (222 filas) · IDs por clase: `/root/reconcile/F4_CLASIFICACION_SUPERADMIN_IDS_20261223.json`.
Nota de independencia: el ejecutor de los cambios fue la sesión E1; esta clasificación es reproducible con la preimagen y el guard canónico, pero la decisión final corresponde a SEC_RBAC y al propietario humano.

## Antes / después (RolID 6 SUPERADMIN, dbo.Usuario_PermisosRolModulo)
| Métrica | Antes | Después |
|---|---|---|
| Filas | 222 | 3,600 |
| Activas y permitidas | 118 | 3,600 |
| Con RequiereAutorizacion / restricción | 7 | 0 |
| Permisos exigidos por el código cubiertos | parcial (403 para todos en varios endpoints) | 86/86 |
| Otros roles | sin cambio | sin cambio |
| DOGHAUS 8018 | sin cambio | sin cambio |

## Clasificación
| Clase | Filas | Legitimidad funcional | Criticidad | Recomendación |
|---|---|---|---|---|
| SIN_CAMBIO | 118 | — | — | Conservar |
| INSERTADA_REQUERIDA_POR_CODIGO (incluye SERVIDORES_EJECUTAR #11041 y módulos/acciones nuevos) | 18 | Alta: el código las exige (Máxima 17) | Media | Conservar; registrar en `Usuario_RBAC_Bitacora` |
| REACTIVADA_REQUERIDA | 38 | Alta: exigidas por el código | Media | Conservar, con validación del dueño de cada dominio |
| INSERTADA_EXISTE_EN_OTRO_ROL | 4 | Media | Baja | Conservar |
| REACTIVADA_OTRO_ROL | 37 | Media: otros roles ya las tienen, pero estaban desactivadas para SUPERADMIN | Media | Revisión del dueño (posible revocación intencional) |
| REACTIVADA_SIN_USO | 22 | Baja: ni el código ni otro rol las usan | Media | Revertir (volver a inactivas) |
| CONTROL_AUTORIZACION_RETIRADO (ids 101, 112, 123, 130, 138, 300, 325: `AUTORIZAR` en tablajeria*, cava_socios*) | 7 | Ninguna: antes inactivas con RequiereAutorizacion=1, nivel 2 | **Alta** (debilita control de doble autorización) | **Corregir primero**: restaurar Activo=0, RequiereAutorizacion=1, NivelAutorizacionRequerido=2 |
| INSERTADA_SIN_USO_NI_PRECEDENTE | 3,356 | Ninguna: combinaciones sintéticas módulo × acción | Media (superficie de privilegio sin uso) | Revertir |
Catálogo (13 módulos, 4 acciones): exigidos por el código (Economía, Calidad de producción, Tablajería) → conservar; propietarios de dominio deben confirmar.

Resultado de aplicar la recomendación: SUPERADMIN conserva los 86 permisos exigidos por el código (Máxima 17) + los que ya tenía + los compartidos con otros roles tras revisión; se restauran los 7 controles y se eliminan 3,378 filas sin uso.

## Cuentas SUPERADMIN (Usuario_Catalogo + Usuario_RolesAsignacion)
| UsuarioID | Cuenta | Activa | MFA | Observación | Recomendación |
|---|---|---|---|---|---|
| 8 | ricardo@edarsa.com.mx | Sí | No | Titular | Conservar; activar MFA |
| 3 | carlosruz@edarsa.com.mx | Sí | No | Usuario real | Confirmar necesidad de SUPERADMIN; activar MFA |
| 1 | admin@edarsa.com | Sí | No | Cuenta genérica | Desactivar rol o cuenta |
| 22 | qa.superadmin@edarsa.com | Sí | No | Cuenta QA en SQL compartido con Producción | Retirar SUPERADMIN; mover a QA aislado |
| 37 | qa9882@e.mx | Sí | No | Cuenta QA sin PublicUUID | Retirar SUPERADMIN; desactivar |
| 2, 18, 19 | admin@inventario.com, superadmin@test.com, superadmin2@test.com | No | No | Inactivas con rol asignado | Retirar asignación de rol |
`UltimoAcceso` y `Usuario_Sesiones` no registran accesos para ninguna cuenta: la telemetría de acceso no es fiable para decidir; validar con bitácora de autenticación.

## Orden propuesto (requiere aprobación específica; nada ejecutado)
1. Restaurar los 7 controles de autorización (impacto mínimo, cierra la debilidad más grave).
2. Retirar SUPERADMIN de cuentas QA y genéricas.
3. Revertir las 3,356 + 22 filas sin uso.
4. Revisión de dominio para las 37 reactivadas compartidas.
5. Registrar todo en `Usuario_RBAC_Bitacora`.
Cada paso con respaldo previo, transacción, conteo esperado y reversión; ejecutado por un rol distinto de quien aprueba.
