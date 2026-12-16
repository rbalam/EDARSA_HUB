/**
 * OperativoDashboard.jsx - Contenedor Principal del Dashboard Operativo
 * CAB-003 | Fase 2A - Subfase 2A.8
 * EDARSA HUB
 *
 * Centraliza filtros y orquesta los componentes hijos.
 * Consume únicamente operativoApi.js para llamadas HTTP.
 */

import { useState, useEffect, useCallback } from 'react';
import {
  RefreshCw,
  Search,
  Filter,
  X,
  Activity,
  Building2,
  Smartphone
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { fetchUnidadesNegocio } from '@/services/unidadesNegocioService';
import KPICards from './KPICards';
import SLACard from './SLACard';
import ResponsabilidadCard from './ResponsabilidadCard';
import ResponsabilidadPendientesPanel from './ResponsabilidadPendientesPanel';
import AlertasBanner from './AlertasBanner';
import WorkflowList from './WorkflowList';
import TareaList from './TareaList';
import WorkflowDetailDrawer from './WorkflowDetailDrawer';
import CapturaMovilPanel from './CapturaMovilPanel';
import {
  getDashboardResumen,
  getDashboardAlertas,
  getWorkflows,
  getTareas,
} from '@/services/operativoApi';

const OperativoDashboard = () => {
  // ============================================
  // ESTADOS
  // ============================================

  // Datos
  const [resumen, setResumen] = useState(null);
  const [alertas, setAlertas] = useState([]);
  const [workflows, setWorkflows] = useState([]);
  const [tareas, setTareas] = useState([]);

  // Unidad de Negocio (filtro canónico). El frontend envía SOLO la unidad
  // (unidad_codigo). NO resuelve server_id: eso lo hace el backend.
  const [unidadesNegocio, setUnidadesNegocio] = useState([]);
  const [selectedUnidad, setSelectedUnidad] = useState('');

  // Estados de carga
  const [loadingResumen, setLoadingResumen] = useState(true);
  const [loadingAlertas, setLoadingAlertas] = useState(true);
  const [loadingWorkflows, setLoadingWorkflows] = useState(true);
  const [loadingTareas, setLoadingTareas] = useState(true);

  // Errores
  const [errorResumen, setErrorResumen] = useState(null);
  const [errorAlertas, setErrorAlertas] = useState(null);
  const [errorWorkflows, setErrorWorkflows] = useState(null);
  const [errorTareas, setErrorTareas] = useState(null);

  // Filtros
  const [filtros, setFiltros] = useState({
    busquedaId: '',
    estadoWorkflow: '',
    usuarioAsignado: '',
    soloVencidas: false,
  });

  const [mostrarFiltros, setMostrarFiltros] = useState(false);
  const [ultimaActualizacion, setUltimaActualizacion] = useState(null);
  const [selectedWorkflowId, setSelectedWorkflowId] = useState(null);
  const [mostrarCapturaMovil, setMostrarCapturaMovil] = useState(false);

  // ============================================
  // FUNCIONES DE CARGA
  // ============================================

  const cargarResumen = useCallback(async () => {
    setLoadingResumen(true);
    setErrorResumen(null);
    try {
      const data = await getDashboardResumen(selectedUnidad || null);
      setResumen(data);
    } catch (err) {
      setErrorResumen(err.message || 'Error desconocido');
    } finally {
      setLoadingResumen(false);
    }
  }, [selectedUnidad]);

  const cargarAlertas = useCallback(async () => {
    setLoadingAlertas(true);
    setErrorAlertas(null);
    try {
      const data = await getDashboardAlertas(selectedUnidad || null);
      setAlertas(Array.isArray(data) ? data : data.alertas || []);
    } catch (err) {
      setErrorAlertas(err.message || 'Error desconocido');
    } finally {
      setLoadingAlertas(false);
    }
  }, [selectedUnidad]);

  const cargarWorkflows = useCallback(async () => {
    setLoadingWorkflows(true);
    setErrorWorkflows(null);
    try {
      const params = {};
      if (filtros.estadoWorkflow) params.estado = filtros.estadoWorkflow;
      if (filtros.busquedaId) params.procesado_id = filtros.busquedaId;
      if (selectedUnidad) params.unidad = selectedUnidad;
      params.limit = 50;

      const data = await getWorkflows(params);
      setWorkflows(Array.isArray(data) ? data : data.items || data.workflows || []);
    } catch (err) {
      setErrorWorkflows(err.message || 'Error desconocido');
    } finally {
      setLoadingWorkflows(false);
    }
  }, [filtros.estadoWorkflow, filtros.busquedaId, selectedUnidad]);

  const cargarTareas = useCallback(async () => {
    setLoadingTareas(true);
    setErrorTareas(null);
    try {
      const params = {};
      if (filtros.usuarioAsignado) params.usuario_id = filtros.usuarioAsignado;
      if (filtros.soloVencidas) params.vencidas = true;
      if (selectedUnidad) params.unidad = selectedUnidad;
      params.limit = 50;

      const data = await getTareas(params);
      setTareas(Array.isArray(data) ? data : data.items || data.tareas || []);
    } catch (err) {
      setErrorTareas(err.message || 'Error desconocido');
    } finally {
      setLoadingTareas(false);
    }
  }, [filtros.usuarioAsignado, filtros.soloVencidas, selectedUnidad]);

  const cargarTodo = useCallback(async () => {
    await Promise.all([
      cargarResumen(),
      cargarAlertas(),
      cargarWorkflows(),
      cargarTareas(),
    ]);
    setUltimaActualizacion(new Date());
  }, [cargarResumen, cargarAlertas, cargarWorkflows, cargarTareas]);

  // ============================================
  // EFECTOS
  // ============================================

  // Carga inicial
  useEffect(() => {
    cargarTodo();
  }, []);

  // Cargar unidades de negocio (filtro visible)
  useEffect(() => {
    (async () => {
      try {
        const unidades = await fetchUnidadesNegocio();
        setUnidadesNegocio(unidades);
        // Auto-seleccionar si el usuario sólo tiene una unidad
        if (unidades.length === 1) {
          setSelectedUnidad(unidades[0].codigo);
        }
      } catch (e) {
        setUnidadesNegocio([]);
      }
    })();
  }, []);

  // Recargar KPIs y alertas cuando cambie la unidad (o filtros relevantes)
  useEffect(() => {
    cargarResumen();
  }, [cargarResumen]);

  useEffect(() => {
    cargarAlertas();
  }, [cargarAlertas]);

  // Recargar workflows y tareas cuando cambien filtros
  useEffect(() => {
    cargarWorkflows();
  }, [cargarWorkflows]);

  useEffect(() => {
    cargarTareas();
  }, [cargarTareas]);

  // ============================================
  // HANDLERS
  // ============================================

  const handleFiltroChange = (campo, valor) => {
    setFiltros(prev => ({ ...prev, [campo]: valor }));
  };

  const limpiarFiltros = () => {
    setFiltros({
      busquedaId: '',
      estadoWorkflow: '',
      usuarioAsignado: '',
      soloVencidas: false,
    });
  };

  const hayFiltrosActivos =
    filtros.busquedaId ||
    filtros.estadoWorkflow ||
    filtros.usuarioAsignado ||
    filtros.soloVencidas;

  // ============================================
  // RENDER
  // ============================================

  return (
    <div className="space-y-6" data-testid="operativo-dashboard">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-zinc-900 flex items-center gap-2">
            <Activity className="h-7 w-7 text-blue-600" />
            Dashboard Operativo
          </h1>
          <p className="text-sm text-zinc-500 mt-1">
            Seguimiento de Inventarios Físicos · Diferencias, Justificaciones, Auditoría y Responsabilidad
          </p>
        </div>

        <div className="flex items-center gap-2">
          {/* Selector de Unidad de Negocio */}
          <div className="flex items-center gap-2" data-testid="operativo-unidad-filter">
            <Building2 className="h-4 w-4 text-zinc-500" />
            <select
              value={selectedUnidad}
              onChange={(e) => setSelectedUnidad(e.target.value)}
              className="h-9 px-3 rounded-md border border-zinc-200 bg-white text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
              data-testid="operativo-unidad-select"
            >
              <option value="">Todas las unidades</option>
              {unidadesNegocio.map((u) => (
                <option key={u.id} value={u.codigo}>{u.nombre}</option>
              ))}
            </select>
          </div>
          {ultimaActualizacion && (
            <span className="text-xs text-zinc-400">
              Actualizado: {ultimaActualizacion.toLocaleTimeString('es-MX')}
            </span>
          )}
          <Button
            variant={mostrarCapturaMovil ? 'default' : 'outline'}
            size="sm"
            onClick={() => setMostrarCapturaMovil((prev) => !prev)}
            data-testid="toggle-captura-movil"
          >
            <Smartphone className="h-4 w-4 mr-1" />
            Captura Móvil
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setMostrarFiltros(!mostrarFiltros)}
            className={hayFiltrosActivos ? 'border-blue-300 bg-blue-50' : ''}
            data-testid="toggle-filtros"
          >
            <Filter className="h-4 w-4 mr-1" />
            Filtros
            {hayFiltrosActivos && (
              <span className="ml-1 px-1.5 py-0.5 bg-blue-500 text-white text-xs rounded-full">
                !
              </span>
            )}
          </Button>
          <Button
            variant="default"
            size="sm"
            onClick={cargarTodo}
            disabled={loadingResumen || loadingAlertas || loadingWorkflows || loadingTareas}
            data-testid="refresh-all"
          >
            <RefreshCw className={`h-4 w-4 mr-1 ${loadingResumen ? 'animate-spin' : ''}`} />
            Actualizar
          </Button>
        </div>
      </div>

      {/* Captura Móvil y Sesiones Recuperables (M5-C) */}
      {mostrarCapturaMovil && (
        <CapturaMovilPanel
          unidadSeleccionada={selectedUnidad}
          unidadesNegocio={unidadesNegocio}
          onClose={() => setMostrarCapturaMovil(false)}
          onUpdated={cargarTodo}
        />
      )}

      {/* Panel de Filtros */}
      {mostrarFiltros && (
        <div
          className="rounded-lg border border-zinc-200 bg-white p-4 space-y-4"
          data-testid="filtros-panel"
        >
          <div className="flex items-center justify-between">
            <h3 className="font-medium text-zinc-700">Filtros</h3>
            {hayFiltrosActivos && (
              <button
                onClick={limpiarFiltros}
                className="text-sm text-red-600 hover:text-red-800 flex items-center gap-1"
                data-testid="limpiar-filtros"
              >
                <X className="h-3 w-3" />
                Limpiar
              </button>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            {/* Búsqueda por ID */}
            <div>
              <label className="text-xs font-medium text-zinc-600 mb-1 block">
                Buscar por ID
              </label>
              <div className="relative">
                <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-zinc-400" />
                <Input
                  type="text"
                  placeholder="ID workflow o procesado..."
                  value={filtros.busquedaId}
                  onChange={(e) => handleFiltroChange('busquedaId', e.target.value)}
                  className="pl-9"
                  data-testid="filtro-busqueda-id"
                />
              </div>
            </div>

            {/* Estado Workflow */}
            <div>
              <label className="text-xs font-medium text-zinc-600 mb-1 block">
                Estado Workflow
              </label>
              <select
                value={filtros.estadoWorkflow}
                onChange={(e) => handleFiltroChange('estadoWorkflow', e.target.value)}
                className="w-full h-10 px-3 rounded-md border border-zinc-200 bg-white text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                data-testid="filtro-estado-workflow"
              >
                <option value="">Todos</option>
                <option value="PENDIENTE_ASIGNACION">Pendiente de Asignación</option>
                <option value="EN_REVISION">En Revisión</option>
                <option value="PENDIENTE_JUSTIFICACION">Pendiente de Justificación</option>
                <option value="JUSTIFICADO">Justificado</option>
                <option value="EN_AUDITORIA">En Auditoría</option>
                <option value="ESCALADO">Escalado</option>
                <option value="CERRADO">Cerrado</option>
              </select>
            </div>

            {/* Usuario Asignado */}
            <div>
              <label className="text-xs font-medium text-zinc-600 mb-1 block">
                Usuario Asignado
              </label>
              <Input
                type="text"
                placeholder="ID de usuario..."
                value={filtros.usuarioAsignado}
                onChange={(e) => handleFiltroChange('usuarioAsignado', e.target.value)}
                data-testid="filtro-usuario-asignado"
              />
            </div>

            {/* Solo Vencidas */}
            <div className="flex items-end">
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={filtros.soloVencidas}
                  onChange={(e) => handleFiltroChange('soloVencidas', e.target.checked)}
                  className="h-4 w-4 rounded border-zinc-300 text-blue-600 focus:ring-blue-500"
                  data-testid="filtro-solo-vencidas"
                />
                <span className="text-sm text-zinc-700">Solo tareas vencidas</span>
              </label>
            </div>
          </div>
        </div>
      )}

      {/* KPIs y SLA */}
      <div className="grid grid-cols-1 lg:grid-cols-4 gap-4">
        <div className="lg:col-span-3">
          <KPICards
            data={resumen}
            loading={loadingResumen}
            error={errorResumen}
          />
        </div>
        <div className="lg:col-span-1">
          <SLACard />
        </div>
      </div>

      {/* Responsabilidad Económica - Fase 2C.1 y 2C.2 */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-1">
          <ResponsabilidadCard />
        </div>
        <div className="lg:col-span-1">
          <ResponsabilidadPendientesPanel />
        </div>
        <div className="lg:col-span-1">
          {/* Alertas */}
          <AlertasBanner
            alertas={alertas}
            loading={loadingAlertas}
            error={errorAlertas}
            onRefresh={cargarAlertas}
          />
        </div>
      </div>

      {/* Grid de Workflows y Tareas */}
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        <WorkflowList
          workflows={workflows}
          loading={loadingWorkflows}
          error={errorWorkflows}
          onRefresh={cargarWorkflows}
          onWorkflowClick={(wf) => setSelectedWorkflowId(wf.id || wf._id)}
          emptyMessage={
            hayFiltrosActivos
              ? 'No hay workflows que coincidan con los filtros'
              : 'No hay workflows disponibles'
          }
        />

        <TareaList
          tareas={tareas}
          loading={loadingTareas}
          error={errorTareas}
          onRefresh={cargarTareas}
          onTareaClick={(t) => {
            if (t?.workflow_id) setSelectedWorkflowId(t.workflow_id);
          }}
          emptyMessage={
            hayFiltrosActivos
              ? 'No hay tareas que coincidan con los filtros'
              : 'No hay tareas disponibles'
          }
        />
      </div>

      {selectedWorkflowId && (
        <WorkflowDetailDrawer
          workflowId={selectedWorkflowId}
          onClose={() => setSelectedWorkflowId(null)}
          onUpdated={cargarTodo}
        />
      )}
    </div>
  );
};

export default OperativoDashboard;
