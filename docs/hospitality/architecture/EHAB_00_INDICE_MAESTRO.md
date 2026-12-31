# EDARSAHUB Hospitality Architecture Book

## Objetivo
Diseñar EDARSAHUB Hospitality como satélite nativo del ERP EDARSAHUB: global, configurable, multiconector, SQL-first, sin MongoDB, sin LIVE operativo y sin duplicar lógica existente.

## Tomos

1. Visión Estratégica
2. Máximas de Arquitectura
3. Arquitectura Empresarial
4. Arquitectura Funcional
5. Arquitectura Backend
6. Arquitectura Frontend / UX
7. Arquitectura SQL Canónica
8. Arquitectura RBAC y Autorizaciones Contextuales
9. Arquitectura Multiventanas
10. Arquitectura Multidioma Global
11. Arquitectura de Conectores
12. Arquitectura de Automatización
13. Arquitectura IA / Agentes
14. Arquitectura Guest Success
15. Arquitectura Room Service / Comandero
16. Arquitectura Finanzas / Contabilidad / Nómina
17. Arquitectura Operación Global de Servicios
18. Arquitectura Seguridad / Auditoría
19. Roadmap de Implementación
20. Criterios de Aceptación

## Regla
Ninguna implementación puede avanzar si no cumple este Architecture Book.

## Especialización transversal: Agroturismo y Turismo Rural
Esta especialización pertenece al dominio Hospitality existente. No crea Hospitality V2, un ERP independiente ni un bounded context paralelo. Se integra dentro de Tours / Experiencias y Recursos Reservables, reutilizando Reservas, Calendario Maestro, Guest 360, Guest Success, Revenue Management, Finanzas, Inventarios, Comercial, RRHH, Documentos, Comunicaciones y RBAC corporativos.

### Segmentos atendidos
- Granjas, ranchos y haciendas que reciben visitantes.
- Experiencias agrícolas y ganaderas supervisadas.
- Visitas guiadas, demostraciones productivas y talleres rurales.
- Grupos escolares, corporativos y familiares con cupos y horarios.
- Experiencias gastronómicas de origen, cosecha participativa y venta de productos.
- Estancias rurales, camping y glamping vinculados a actividades reservables.
- Turismo comunitario y de naturaleza, cuando el operador y las autorizaciones lo permitan.

### Frontera de ownership PRIMARY / HOSPITALITY
- PRIMARY conserva la propiedad semántica de los recursos y procesos biológicos/productivos que pertenezcan a su dominio: animales, especies, razas, cultivos, unidades productivas, bioseguridad, sanidad, bienestar animal y ejecución productiva, de acuerdo con sus contratos canónicos.
- HOSPITALITY conserva la propiedad de la oferta turística: experiencia vendible, descripción comercial, calendario, horarios, capacidad/cupos, tarifa turística, reserva, visitante/huésped, paquete, prestación del servicio, satisfacción y seguimiento.
- Hospitality referencia los recursos PRIMARY mediante identificadores canónicos y contratos de consulta/sincronización autorizada. No replica catálogos biológicos, existencias productivas, expedientes sanitarios ni transacciones de PRIMARY.
- Si un recurso no existe o no está habilitado en PRIMARY, Hospitality no debe inventarlo como recurso productivo. Se registra como brecha de integración y se mantiene bloqueada la operación dependiente.
- El handoff Hospitality → PRIMARY debe cerrarse solo con evidencia semántica verificable de ownership y contratos; un resultado genérico de auditoría no acredita esa integración.

### Capacidades funcionales
1. Catálogo configurable de experiencias rurales, operador responsable, propiedad/unidad de negocio, ubicación y temporadas.
2. Programación por fecha, franja horaria, duración, capacidad máxima, cupos, edades, tamaño de grupo y personal requerido.
3. Reservas individuales, familiares, escolares, corporativas, paquetes y operadores/agencias, con confirmación, anticipo, cancelación, no-show y lista de espera.
4. Reglas de elegibilidad y restricciones por clima, temporada, accesibilidad, edad, equipo, condición física y disponibilidad real del recurso.
5. Protocolos de seguridad del visitante, consentimiento informado, supervisión, emergencias, higiene, bioseguridad y bienestar animal, con responsable y evidencia.
6. Paquetes que combinen hospedaje, alimentos/bebidas, room service, talleres y productos; los cargos y cobros se integran a Finanzas y POS canónicos.
7. Venta de productos y souvenirs mediante Comercial, TPV e Inventarios existentes; la experiencia no se convierte en un inventario paralelo.
8. Asignación de guías, instructores y personal mediante RRHH/SmartShift; no mantener una segunda plantilla.
9. Costeo y margen por experiencia, visitante, grupo, temporada y propiedad mediante Costos/Márgenes y Finanzas existentes.
10. Encuestas, reputación, recuperación de incidencias, recompra y personalización mediante Guest Success/CRM corporativo.

### Reglas operativas y de control
- Capacidad reservable nunca supera la capacidad aprobada del recurso y del personal; cambios concurrentes deben impedir sobreventa.
- Toda reserva y cargo usa claves idempotentes, trazabilidad y reversos explícitos; cancelaciones y reembolsos siguen las políticas corporativas.
- Las tarifas, restricciones, cupos, temporadas y reglas de seguridad son configurables por propiedad y autorizadas por RBAC; no hardcode.
- No se confirma una actividad que requiera disponibilidad PRIMARY no verificada o sincronización desactualizada.
- Los menores y grupos requieren reglas de supervisión y responsables definidos; las actividades con animales requieren controles de bienestar y bioseguridad previos.
- Las métricas comerciales deben reconciliarse con Comercial y Finanzas; no crear KPIs ni catálogos duplicados.
- SQL Server EDARSAHUB conserva la autoridad de datos; no MongoDB operativo, no conexiones LIVE operativas y ninguna mutación en Producción sin autorización expresa.

### Prioridad de implementación
- P0: propiedad/unidad, experiencias, recursos reservables, cupos, disponibilidad, reservas, seguridad, cancelaciones y trazabilidad.
- P1: grupos, personal, paquetes, POS, productos rurales, costos, conciliación y rentabilidad.
- P2: agencias, reservas directas, CRM, lealtad, upselling, encuestas y seguimiento posestancia.
- P3: pronóstico de demanda, tarifas recomendadas, estacionalidad y optimización asistida por IA, con aprobación humana para decisiones comerciales sensibles.

### Criterios de aceptación
- Pruebas de concurrencia sin sobreventa y de idempotencia sin cargos/reservas duplicados.
- Aislamiento multiempresa/multipropiedad y RBAC por propiedad, recurso y acción.
- Evidencia de ownership PRIMARY/HOSPITALITY sin catálogos ni transacciones duplicadas.
- Bloqueo fail-closed si faltan disponibilidad, consentimiento, seguridad o datos necesarios.
- Cancelaciones, anticipos, reembolsos y cargos conciliados contra Finanzas/POS.
- Operación degradada segura cuando IA o conectores no estén disponibles.
- Pruebas E2E de reserva, confirmación, prestación, cobro, cancelación y posvisita.
- Cada Gate declara por separado SUBMITTED, COMPLETE, INTEGRATED y CERTIFIED; no se infiere certificación desde diseño.

Esta especialización amplía el alcance del dominio Hospitality existente y queda subordinada a sus veinte tomos y Máximas de Arquitectura.
