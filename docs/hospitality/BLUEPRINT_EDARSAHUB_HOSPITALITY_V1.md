# BLUEPRINT EDARSAHUB HOSPITALITY V1

## Principio
EDARSAHUB Hospitality es un satélite nativo del ERP EDARSAHUB. No es sistema separado.

## Máximas
- No romper producción.
- No MongoDB.
- No conexión LIVE operativa.
- SQL Server como fuente única.
- No duplicar usuarios, RBAC, catálogos, conexiones, endpoints ni lógica.
- Usar unidad_negocio_pk.
- Reutilizar filtros corporativos.
- Reutilizar scheduler/jobs.
- Reutilizar notificaciones.
- Reutilizar Comandero/POS para Room Service.
- Reutilizar Finanzas, Contabilidad, Nómina, Compras, Inventarios y Proveedores.
- Automatizar todo lo que pueda ejecutar el sistema con seguridad.
- Multidioma transversal a todo EDARSAHUB.
- Multiconectividad mundial configurable por cliente.
- Activar solo servicios usados por cada cliente para evitar ruido operativo.

## Módulos propuestos
- Dashboard Hospitality
- Reservas
- Calendario Maestro
- Huéspedes / Guest 360
- Recursos Reservables
- Habitaciones
- Camping / Glamping
- Tours / Experiencias
- Marina / Embarcaciones
- Sky / Heli / Trekking
- Spa / Gimnasio / Estética
- Room Service
- Housekeeping
- Mantenimiento
- Guest Success
- Encuestas
- Reputación
- Revenue Management
- Conectores
- Configuración

## UX
Debe conservar estilo EDARSAHUB:
- mismos colores
- mismas fuentes
- mismo sidebar
- mismas cards KPI
- mismos filtros corporativos
- patrón Portal Proveedores
- patrón Inteligencia Comercial
- multiventanas
- tabs simples
- permisos por candado y menú contextual

## Permisos contextuales
No solo menús. También:
- editar compra
- imprimir
- autorizar
- cancelar
- alta catálogo
- cambio de precios
- activar conector
- ver datos sensibles
- cerrar incidencia crítica
- modificar tarifa
- reasignar recurso
- aprobar descuento

## Fase 1 permitida
Solo crear estructura base, rutas stub, páginas stub y blueprint.
No crear tablas.
No modificar lógica existente.
No conectar APIs externas.
No activar menú global sin revisión.

## Especialización: Agroturismo y Turismo Rural
Se incorpora como configuración y línea de negocio dentro de Tours / Experiencias y Recursos Reservables. No es un módulo ERP independiente ni un catálogo agropecuario alternativo.

### Tipos de operador y experiencia
- Granjas, ranchos y haciendas turísticas.
- Actividades agrícolas/ganaderas guiadas y demostraciones productivas.
- Visitas escolares, familiares, grupos y talleres.
- Cosecha participativa, huertos, degustaciones y experiencias del campo a la mesa.
- Turismo de naturaleza/comunitario, camping y glamping relacionados con experiencias.

### Responsabilidades de dominio
- PRIMARY: recursos y hechos biológicos/productivos (animales, cultivos, unidades productivas, sanidad, bioseguridad y bienestar animal), según sus contratos canónicos.
- HOSPITALITY: producto turístico, calendario, cupos, disponibilidad ofertada, tarifas, reservas, visitante, estancia, paquete, prestación y experiencia posvisita.
- La relación entre ambos dominios usa identificadores canónicos y sincronización autorizada. No duplicar animales, cultivos, existencias, propietarios, terceros ni expedientes productivos.
- Inventarios conserva existencias y movimientos; RRHH conserva empleados/turnos; Finanzas conserva cuentas, anticipos y asientos; Comercial/TPV conserva ventas; Comunicaciones conserva canales; RBAC corporativo conserva permisos.

### Configuración mínima de una experiencia
Operador y propiedad/unidad de negocio; experiencia y categoría; recurso requerido; fecha/temporada; horario y duración; capacidad y cupos; edad/requisitos; guía/supervisor; tarifa e impuestos aplicables; política de anticipo/cancelación/no-show; requisitos de seguridad, consentimiento, higiene, bioseguridad y bienestar animal; contingencia por clima.

### Flujos obligatorios
1. Configurar operador y experiencia, verificando ownership del recurso.
2. Publicar disponibilidad solo después de comprobar capacidad y calendario del recurso y personal.
3. Reservar para individuo o grupo con bloqueo transaccional de cupo, idempotencia y confirmación.
4. Validar prerequisitos, consentimientos, supervisión y condiciones operativas antes de iniciar.
5. Registrar prestación, incidencias y consumos; enviar cargos por contrato a POS/Finanzas.
6. Conciliar anticipo, saldo, cancelación o reembolso con la fuente corporativa.
7. Cerrar la experiencia, capturar satisfacción y habilitar seguimiento/retención en CRM.

### Reglas fail-closed
- No sobreventa: concurrencia y cupo se validan en la transacción canónica.
- No publicar ni confirmar recurso PRIMARY sin referencia válida y disponibilidad sincronizada.
- No ejecutar actividades con animales sin responsable, revisión sanitaria/bioseguridad y protocolo de bienestar aplicable.
- No confirmar grupos de menores sin responsable y consentimiento conforme a política.
- Si clima, seguridad, personal o recurso dejan de cumplir condiciones, bloquear nuevas reservas y activar el flujo de contingencia; nunca auto-reabrir sin autorización definida.
- Precios, cupos, temporadas, impuestos y restricciones son configurables; prohibido hardcode.

### Gates y criterios
- G3 documental: arquitectura, fronteras de ownership, alcance y criterios incorporados a este Blueprint y al Architecture Book rector.
- Gate de contratos: verificar interfaces reales de PRIMARY y Hospitality; el Gate Primary de diseño no prueba por sí solo implementación operativa.
- Gate P0: disponibilidad, cupos, reservas, cancelaciones, seguridad, RBAC, concurrencia e idempotencia.
- Gate P1: grupos, paquetes, personal, POS, productos y rentabilidad.
- Gate P2: distribución, CRM, lealtad, comunicaciones y satisfacción.
- Gate P3: predicción y optimización IA con intervención humana.

No crear tablas, endpoints, servicios, catálogos ni menús hasta cerrar la auditoría de contratos y sus autorizaciones específicas. Este Blueprint está subordinado al Architecture Book y no puede contradecirlo.
