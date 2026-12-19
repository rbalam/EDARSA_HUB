/**
 * FASE 1C-3F: Pantalla de Costos y Márgenes + Simulación y Solicitudes de Precio
 * ==============================================================================
 * Consume endpoints NO-LIVE de EDARSAHUB SQL
 * 
 * Endpoints utilizados:
 * - GET /api/costos-margenes/resumen
 * - GET /api/costos-margenes/productos
 * - GET /api/costos-margenes/productos/{id}/receta
 * - GET /api/costos-margenes/productos/{id}/insumos
 * - GET /api/costos-margenes/sync-status
 * - POST /api/costos-margenes/simulacion (NUEVO FASE 1C-3F)
 * - GET/POST /api/costos-margenes/solicitudes-precio (NUEVO FASE 1C-3F)
 * - POST /api/costos-margenes/solicitudes-precio/{id}/enviar|aprobar|rechazar|aplicar
 */

import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import {
  Package, DollarSign, BarChart2, RefreshCw, Search, Filter,
  ChevronLeft, ChevronRight, Eye, List, AlertCircle, CheckCircle,
  Clock, Database, Percent, TrendingUp, TrendingDown, X, Calculator,
  FileText, Send, Check, XCircle, Play, AlertTriangle, History, Info,
  ChevronDown, ChevronUp, Building2, Layers, Wine, Settings, Sparkles,
  Target, ArrowUpRight, ArrowDownRight, Minus, Edit, Trash2, Plus,
  Maximize2, Minimize2
} from 'lucide-react';
import api from '@/lib/api';
import TabReglasMargen from './TabReglasMargen';
import { ExportButtons } from '../../portal-inteligencia/components/ExportButtons';
import { CorporateFiltersProvider, useCorporateFilters, CorporateFilterSelect } from '../../filters';

// ==================== UTILIDADES ====================

const formatCurrency = (value) => {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return 'Sin dato';
  const num = Number(value);
  if (num === 0) return '$0.00';
  return new Intl.NumberFormat('es-MX', {
    style: 'currency',
    currency: 'MXN',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2
  }).format(num);
};

const formatUnitCurrency = (value) => {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return 'Sin dato';
  const num = Number(value);
  if (num === 0) return '$0.00';
  const abs = Math.abs(num);
  const maxFrac = abs > 0 && abs < 10 ? 4 : 2;
  return new Intl.NumberFormat('es-MX', {
    style: 'currency',
    currency: 'MXN',
    minimumFractionDigits: 2,
    maximumFractionDigits: maxFrac
  }).format(num);
};

const formatCantidad = (value) => {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '-';
  const num = Number(value);
  if (num === 0) return '0';
  const fixed = num.toFixed(6);
  const trimmed = fixed.replace(/0+$/, '').replace(/\.$/, '');
  if (!trimmed.includes('.')) return trimmed;
  const [, dec] = trimmed.split('.');
  return dec.length < 3 ? num.toFixed(3) : trimmed;
};

const isRequestCanceled = (err) => (
  err?.code === 'ERR_CANCELED'
  || err?.name === 'CanceledError'
  || err?.name === 'AbortError'
);

const formatApiError = (err, fallback = 'No fue posible consultar los datos') => {
  const status = err?.response?.status;
  const cfRay = err?.response?.headers?.['cf-ray'] || err?.response?.headers?.['CF-Ray'];
  const raySuffix = cfRay ? ` (Ray ID: ${cfRay})` : '';
  if (status === 524 || status === 504 || err?.code === 'ECONNABORTED') {
    return `Tiempo de espera agotado al consultar el servidor${raySuffix}. Puede reintentar sin perder sus filtros.`;
  }
  if (status === 502 || status === 503) {
    return `Servicio temporalmente no disponible (HTTP ${status})${raySuffix}. Reintente en unos segundos.`;
  }
  const detail = err?.response?.data?.detail;
  if (typeof detail === 'object' && detail !== null) {
    return `${detail.mensaje || detail.message || detail.error || JSON.stringify(detail)}${raySuffix}`;
  }
  return `${detail || err?.message || fallback}${raySuffix}`;
};

const getMarginStatus = (actual, efectivo) => {
  if (actual === null || actual === undefined || !Number.isFinite(Number(actual))) return 'SIN_DATOS';
  if (efectivo === null || efectivo === undefined || !Number.isFinite(Number(efectivo))) return 'SIN_CONFIGURAR';
  return Number(actual) < Number(efectivo) ? 'BAJO' : 'CUMPLE';
};

const formatPercent = (value) => {
  if (value === null || value === undefined) return 'Sin dato';
  return `${value.toFixed(1)}%`;
};

const formatDate = (dateStr) => {
  if (!dateStr) return 'Sin fecha';
  try {
    return new Date(dateStr).toLocaleString('es-MX', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit'
    });
  } catch {
    return dateStr;
  }
};

// ==================== COMPONENTES AUXILIARES ====================

const SummaryCard = ({ title, value, icon: Icon, color = 'blue', subtitle }) => (
  <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-4">
    <div className="flex items-center justify-between">
      <div>
        <p className="text-sm text-gray-500">{title}</p>
        <p className={`text-2xl font-bold text-${color}-600`}>{value}</p>
        {subtitle && <p className="text-xs text-gray-400 mt-1">{subtitle}</p>}
      </div>
      <div className={`p-3 bg-${color}-100 rounded-full`}>
        <Icon className={`w-6 h-6 text-${color}-600`} />
      </div>
    </div>
  </div>
);

const SyncStatusBadge = ({
  status,
  lastSync,
  syncRunId,
  fechaOrigenDato,
  antiguedadHoras,
  antiguedadDias,
  costoDesactualizado,
  advertenciaFrescura,
  procesosFrescura = [],
  errores = [],
  error = null,
  onRetry = null,
}) => {
  const statusConfig = {
    'EDARSAHUB_SQL': { color: 'green', text: 'Sincronizado al día', icon: CheckCircle },
    'STALE_EDARSAHUB_SQL': { color: 'yellow', text: 'Costo desactualizado', icon: Clock },
    'SIN_DATOS_EDARSAHUB': { color: 'red', text: 'Sin datos', icon: AlertCircle }
  };

  const effectiveStatus = costoDesactualizado && status === 'EDARSAHUB_SQL' ? 'STALE_EDARSAHUB_SQL' : status;
  const config = statusConfig[effectiveStatus] || statusConfig['SIN_DATOS_EDARSAHUB'];
  const StatusIcon = config.icon;

  if (error) {
    return (
      <div className="flex items-center gap-2 text-xs text-red-600">
        <AlertCircle className="w-4 h-4" />
        <span>{error}</span>
        {onRetry && (
          <button type="button" onClick={onRetry} className="underline font-medium">Reintentar</button>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-1.5 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <StatusIcon className={`w-4 h-4 text-${config.color}-500`} />
        <span className={`text-${config.color}-600 font-medium`}>{config.text}</span>
        {lastSync && (
          <span className="text-gray-500 text-xs">
            | Última sync: {new Date(lastSync).toLocaleString('es-MX')}
          </span>
        )}
        <span className="text-gray-400 text-xs">
          | Origen: {fechaOrigenDato ? new Date(fechaOrigenDato).toLocaleString('es-MX') : 'Sin fecha de origen en fuente'}
        </span>
        {antiguedadHoras != null && (
          <span className="text-gray-500 text-xs font-mono">
            | Antigüedad máx: {antiguedadDias >= 1 ? `${antiguedadDias} d` : `${antiguedadHoras} h`}
          </span>
        )}
        {syncRunId && (
          <span className="text-gray-400 text-[11px] font-mono">({syncRunId})</span>
        )}
      </div>

      {Array.isArray(procesosFrescura) && procesosFrescura.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {procesosFrescura.map((proc) => (
            <span
              key={proc.proceso}
              className={`px-2 py-0.5 rounded text-[11px] border ${
                proc.desactualizado
                  ? 'bg-amber-50 border-amber-300 text-amber-800'
                  : 'bg-emerald-50 border-emerald-200 text-emerald-700'
              }`}
              title={proc.advertencia || `${proc.proceso}: ${proc.total_registros} registros`}
            >
              {proc.proceso}: {proc.desactualizado ? 'Vencido' : 'Vigente'}
              {proc.antiguedad_horas != null ? ` (${proc.antiguedad_dias >= 1 ? `${proc.antiguedad_dias}d` : `${proc.antiguedad_horas}h`})` : ' (sin sync)'}
            </span>
          ))}
        </div>
      )}

      {(costoDesactualizado || advertenciaFrescura || (errores && errores.length > 0)) && (
        <div className="text-xs bg-amber-50 border border-amber-300 text-amber-900 rounded px-2.5 py-1.5">
          <strong>Advertencia de frescura:</strong>{' '}
          {advertenciaFrescura || 'Existen costos o recetas desactualizados; valide sincronización antes de tomar decisiones de precio.'}
          {errores && errores.length > 0 && (
            <span className="block text-red-700 mt-0.5">Último fallo: {errores[0]}</span>
          )}
        </div>
      )}
    </div>
  );
};

const EstatusBadge = ({ estatus }) => {
  const estatusConfig = {
    'BORRADOR': { bg: 'bg-gray-100', text: 'text-gray-700', label: 'Borrador' },
    'SOLICITADA': { bg: 'bg-blue-100', text: 'text-blue-700', label: 'Solicitada' },
    'EN_REVISION': { bg: 'bg-yellow-100', text: 'text-yellow-700', label: 'En Revisión' },
    'APROBADA': { bg: 'bg-green-100', text: 'text-green-700', label: 'Aprobada' },
    'RECHAZADA': { bg: 'bg-red-100', text: 'text-red-700', label: 'Rechazada' },
    'CANCELADA': { bg: 'bg-gray-200', text: 'text-gray-600', label: 'Cancelada' },
    'APLICADA': { bg: 'bg-emerald-100', text: 'text-emerald-700', label: 'Aplicada' },
    'ERROR_APLICACION': { bg: 'bg-orange-100', text: 'text-orange-700', label: 'Error' },
  };
  
  const config = estatusConfig[estatus] || estatusConfig['BORRADOR'];
  
  return (
    <span className={`px-2 py-1 rounded text-xs font-medium ${config.bg} ${config.text}`}>
      {config.label}
    </span>
  );
};

// ==================== MODAL RECETA ====================

const RecetaModal = ({ isOpen, onClose, productoId, serverId, unidad, onVerSubReceta }) => {
  const [receta, setReceta] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [historialProductos, setHistorialProductos] = useState([]);
  const [productoActual, setProductoActual] = useState({ id: productoId, serverId });
  
  // Estado para drag del modal
  const [isDragging, setIsDragging] = useState(false);
  const [position, setPosition] = useState({ x: 0, y: 0 });
  const [dragStart, setDragStart] = useState({ x: 0, y: 0 });
  
  // Estado para ordenamiento
  const [sortConfig, setSortConfig] = useState({ key: null, direction: 'asc' });
  const recetaAbortRef = useRef(null);

  const cargarReceta = useCallback(async (id, srvId, esElaborado = false) => {
    if (!id) return;

    if (recetaAbortRef.current) {
      recetaAbortRef.current.abort();
    }
    const controller = new AbortController();
    recetaAbortRef.current = controller;

    setLoading(true);
    setError(null);

    try {
      let url = `/costos-margenes/productos/${encodeURIComponent(id)}/receta`;
      const params = new URLSearchParams();
      if (unidad) params.append('unidad', unidad);
      if (srvId) params.append('server_id', srvId);
      if (esElaborado) params.append('es_elaborado', 'true');
      if (params.toString()) url += `?${params.toString()}`;

      const res = await api.get(url, { signal: controller.signal });
      setReceta(res.data);
      setSortConfig({ key: null, direction: 'asc' });
    } catch (err) {
      if (isRequestCanceled(err)) return;
      setError(formatApiError(err, 'No fue posible cargar la receta'));
    } finally {
      if (recetaAbortRef.current === controller) {
        setLoading(false);
      }
    }
  }, [unidad]);

  useEffect(() => {
    if (isOpen && productoId) {
      setProductoActual({ id: productoId, serverId });
      setHistorialProductos([]);
      setPosition({ x: 0, y: 0 });
      cargarReceta(productoId, serverId);
    }
    return () => {
      if (recetaAbortRef.current) {
        recetaAbortRef.current.abort();
      }
    };
  }, [isOpen, productoId, serverId, unidad, cargarReceta]);
  
  // Manejar doble click en elaborado para ver su sub-receta
  const handleVerSubReceta = (componente) => {
    if (componente.es_elaborado && componente.codigo_fuente) {
      // Guardar producto actual en historial para poder volver
      setHistorialProductos(prev => [...prev, { 
        id: productoActual.id, 
        serverId: productoActual.serverId,
        nombre: receta?.producto_nombre 
      }]);
      const nuevoId = componente.codigo_fuente;
      const nuevoServerId = receta?.server_id || productoActual.serverId;
      setProductoActual({ id: nuevoId, serverId: nuevoServerId });
      cargarReceta(nuevoId, nuevoServerId, true);
    }
  };
  
  // Volver al producto anterior
  const handleVolver = () => {
    if (historialProductos.length > 0) {
      const anterior = historialProductos[historialProductos.length - 1];
      setHistorialProductos(prev => prev.slice(0, -1));
      setProductoActual({ id: anterior.id, serverId: anterior.serverId });
      cargarReceta(anterior.id, anterior.serverId);
    }
  };
  
  // Handlers para drag
  const handleMouseDown = (e) => {
    if (e.target.closest('button')) return; // No drag si es un botón
    setIsDragging(true);
    setDragStart({ x: e.clientX - position.x, y: e.clientY - position.y });
  };
  
  const handleMouseMove = useCallback((e) => {
    if (!isDragging) return;
    setPosition({
      x: e.clientX - dragStart.x,
      y: e.clientY - dragStart.y
    });
  }, [isDragging, dragStart]);
  
  const handleMouseUp = useCallback(() => {
    setIsDragging(false);
  }, []);
  
  useEffect(() => {
    if (isDragging) {
      window.addEventListener('mousemove', handleMouseMove);
      window.addEventListener('mouseup', handleMouseUp);
      return () => {
        window.removeEventListener('mousemove', handleMouseMove);
        window.removeEventListener('mouseup', handleMouseUp);
      };
    }
  }, [isDragging, handleMouseMove, handleMouseUp]);
  
  // Función para ordenar
  const handleSort = (key) => {
    setSortConfig(prev => ({
      key,
      direction: prev.key === key && prev.direction === 'asc' ? 'desc' : 'asc'
    }));
  };
  
  // Componentes ordenados
  const sortedComponentes = useMemo(() => {
    if (!receta?.componentes || !sortConfig.key) return receta?.componentes || [];
    
    return [...receta.componentes].sort((a, b) => {
      let aVal = a[sortConfig.key];
      let bVal = b[sortConfig.key];
      
      // Manejar strings
      if (typeof aVal === 'string') {
        aVal = aVal.toLowerCase();
        bVal = (bVal || '').toLowerCase();
      }
      
      // Manejar números/null
      if (aVal === null || aVal === undefined) aVal = 0;
      if (bVal === null || bVal === undefined) bVal = 0;
      
      if (aVal < bVal) return sortConfig.direction === 'asc' ? -1 : 1;
      if (aVal > bVal) return sortConfig.direction === 'asc' ? 1 : -1;
      return 0;
    });
  }, [receta?.componentes, sortConfig]);
  
  // Icono de ordenamiento
  const SortIcon = ({ columnKey }) => {
    if (sortConfig.key !== columnKey) return <ChevronDown className="w-3 h-3 opacity-30" />;
    return sortConfig.direction === 'asc' 
      ? <ChevronUp className="w-3 h-3 text-blue-600" />
      : <ChevronDown className="w-3 h-3 text-blue-600" />;
  };
  
  if (!isOpen) return null;
  
  return (
    <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50">
      <div 
        className="bg-white rounded-lg shadow-xl w-full max-w-4xl max-h-[80vh] overflow-hidden"
        style={{ 
          transform: `translate(${position.x}px, ${position.y}px)`,
          cursor: isDragging ? 'grabbing' : 'default'
        }}
      >
        <div 
          className="p-4 border-b flex justify-between items-center bg-gray-50 cursor-grab select-none"
          onMouseDown={handleMouseDown}
          style={{ cursor: isDragging ? 'grabbing' : 'grab' }}
        >
          <div className="flex items-center gap-2">
            {historialProductos.length > 0 && (
              <button 
                onClick={handleVolver}
                className="p-1 hover:bg-gray-200 rounded text-blue-600"
                title="Volver a receta anterior"
              >
                <ChevronLeft className="w-5 h-5" />
              </button>
            )}
            <h3 className="text-lg font-semibold text-gray-800">
              Receta Expandida
              {historialProductos.length > 0 && (
                <span className="ml-2 text-sm font-normal text-gray-500">
                  (Sub-receta nivel {historialProductos.length + 1})
                </span>
              )}
            </h3>
            <span className="text-xs text-gray-400 ml-2">(Arrastre para mover)</span>
          </div>
          <button onClick={onClose} className="p-1 hover:bg-gray-200 rounded">
            <X className="w-5 h-5" />
          </button>
        </div>
        
        {/* Breadcrumb de navegación */}
        {historialProductos.length > 0 && (
          <div className="px-4 py-2 bg-blue-50 border-b flex items-center gap-1 text-sm text-blue-600 overflow-x-auto">
            {historialProductos.map((p, idx) => (
              <span key={idx} className="flex items-center">
                <button 
                  onClick={() => {
                    const nuevosHistorial = historialProductos.slice(0, idx);
                    setHistorialProductos(nuevosHistorial);
                    setProductoActual({ id: p.id, serverId: p.serverId });
                    cargarReceta(p.id, p.serverId);
                  }}
                  className="hover:underline truncate max-w-[150px]"
                  title={p.nombre}
                >
                  {p.nombre}
                </button>
                <ChevronRight className="w-4 h-4 mx-1 flex-shrink-0" />
              </span>
            ))}
            <span className="font-medium truncate">{receta?.producto_nombre}</span>
          </div>
        )}
        
        <div className="p-4 overflow-y-auto max-h-[calc(80vh-120px)]">
          {loading && (
            <div className="flex justify-center py-8">
              <RefreshCw className="w-8 h-8 animate-spin text-blue-500" />
            </div>
          )}
          
          {error && (
            <div className="bg-red-50 border border-red-200 rounded p-4 text-red-700">
              Error: {error}
            </div>
          )}
          
          {receta && !loading && (
            <div className="space-y-4">
              <div className="bg-blue-50 rounded-lg p-4">
                <h4 className="font-bold text-lg text-blue-800">{receta.producto_nombre}</h4>
                <div className="flex gap-4 mt-2 text-sm text-gray-600">
                  <span>Código: {receta.producto_codigo}</span>
                  <span>Sistema: {receta.sistema_origen}</span>
                  <span>Componentes: {receta.total_componentes}</span>
                </div>
                <div className="mt-2 flex flex-wrap items-baseline gap-4">
                  <div className="text-lg font-semibold text-green-700">
                    Costo Total ({receta.metodo_costo_aplicado || 'VIGENTE'}): {formatCurrency(receta.costo_total_receta)}
                  </div>
                  {receta.costo_total_receta_snapshot != null && Math.abs((receta.costo_total_receta || 0) - receta.costo_total_receta_snapshot) > 0.005 && (
                    <div className="text-xs text-gray-600">
                      Snapshot receta: {formatCurrency(receta.costo_total_receta_snapshot)}
                    </div>
                  )}
                  {receta.ultima_actualizacion_costos && (
                    <div className="text-xs text-gray-500">
                      Costos actualizados: {formatDate(receta.ultima_actualizacion_costos)}
                    </div>
                  )}
                </div>
                {receta.componentes_con_alerta_homologacion > 0 && (
                  <div className="mt-2 text-xs text-amber-800 bg-amber-100 px-2 py-1 rounded inline-flex items-center gap-1">
                    <AlertTriangle className="w-3.5 h-3.5" />
                    {receta.componentes_con_alerta_homologacion} componente(s) con alerta de homologación o presentación
                  </div>
                )}
              </div>
              
              <div className="text-xs text-gray-500 bg-yellow-50 p-2 rounded flex items-center gap-1">
                <Info className="w-4 h-4" />
                Haga doble click en los insumos <span className="bg-purple-100 text-purple-700 px-1 rounded">Elaborado</span> para ver su receta
              </div>
              
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-gray-100">
                    <tr>
                      <th 
                        className="p-2 text-left cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('nombre')}
                      >
                        <div className="flex items-center gap-1">
                          Componente <SortIcon columnKey="nombre" />
                        </div>
                      </th>
                      <th 
                        className="p-2 text-left cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('tipo_componente')}
                      >
                        <div className="flex items-center gap-1">
                          Tipo <SortIcon columnKey="tipo_componente" />
                        </div>
                      </th>
                      <th 
                        className="p-2 text-right cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('cantidad')}
                      >
                        <div className="flex items-center justify-end gap-1">
                          Cantidad <SortIcon columnKey="cantidad" />
                        </div>
                      </th>
                      <th className="p-2 text-left">Unidad</th>
                      <th 
                        className="p-2 text-right cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('costo_unitario')}
                      >
                        <div className="flex items-center justify-end gap-1">
                          Costo Unit. <SortIcon columnKey="costo_unitario" />
                        </div>
                      </th>
                      <th 
                        className="p-2 text-right cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('costo_total')}
                      >
                        <div className="flex items-center justify-end gap-1">
                          Costo Total <SortIcon columnKey="costo_total" />
                        </div>
                      </th>
                      <th 
                        className="p-2 text-right cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('porcentaje_costo_total')}
                      >
                        <div className="flex items-center justify-end gap-1">
                          % del Total <SortIcon columnKey="porcentaje_costo_total" />
                        </div>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {sortedComponentes?.map((comp, idx) => (
                      <tr 
                        key={idx} 
                        className={`border-b hover:bg-gray-50 ${comp.es_elaborado ? 'cursor-pointer hover:bg-purple-50' : ''}`}
                        onDoubleClick={() => comp.es_elaborado && handleVerSubReceta(comp)}
                        title={comp.es_elaborado ? 'Doble click para ver receta' : ''}
                      >
                        <td className="p-2">
                          <span className={comp.es_elaborado ? 'text-purple-600 font-medium' : ''}>
                            {comp.nombre}
                          </span>
                          {comp.es_elaborado && (
                            <span className="ml-2 text-xs bg-purple-100 text-purple-700 px-1 rounded cursor-pointer">
                              Elaborado
                            </span>
                          )}
                          {comp.diferencia_homologacion && (
                            <span
                              className="ml-2 text-xs bg-amber-100 text-amber-800 px-1.5 py-0.5 rounded"
                              title={comp.motivo_homologacion || 'Revisar homologación/unidad'}
                            >
                              {comp.motivo_homologacion || 'Revisar unidad'}
                            </span>
                          )}
                        </td>
                        <td className="p-2 text-gray-500 text-xs">
                          <div>{comp.tipo_componente}</div>
                          {comp.fuente_costo && (
                            <div className="text-[10px] text-gray-400">{comp.fuente_costo}</div>
                          )}
                        </td>
                        <td className="p-2 text-right font-mono">{formatCantidad(comp.cantidad)}</td>
                        <td className="p-2">{comp.unidad_medida}</td>
                        <td className="p-2 text-right font-mono">{formatUnitCurrency(comp.costo_unitario)}</td>
                        <td className="p-2 text-right font-mono font-medium">{formatCurrency(comp.costo_total)}</td>
                        <td className="p-2 text-right">
                          {comp.porcentaje_costo_total != null ? (
                            <div className="flex items-center justify-end gap-1">
                              <div 
                                className="h-2 bg-blue-500 rounded" 
                                style={{ width: `${Math.min(comp.porcentaje_costo_total, 100)}px` }}
                              />
                              <span>{comp.porcentaje_costo_total?.toFixed(1)}%</span>
                            </div>
                          ) : '-'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              
              <div className="text-xs text-gray-400 flex justify-between">
                <span>source_type: {receta.source_type}</span>
                <span>sync_run_id: {receta.sync_run_id?.substring(0, 30)}...</span>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

// ==================== MODAL INSUMOS ====================

const InsumosModal = ({ isOpen, onClose, productoId, serverId, unidad }) => {
  const [insumos, setInsumos] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [sortConfig, setSortConfig] = useState({ key: null, direction: 'asc' });
  
  useEffect(() => {
    if (!isOpen || !productoId) return undefined;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setSortConfig({ key: null, direction: 'asc' });

    const params = new URLSearchParams();
    if (unidad) params.append('unidad', unidad);
    if (serverId) params.append('server_id', serverId);
    const qs = params.toString();
    api.get(`/costos-margenes/productos/${encodeURIComponent(productoId)}/insumos${qs ? `?${qs}` : ''}`, {
      signal: controller.signal,
    })
      .then(res => {
        setInsumos(res.data);
      })
      .catch(err => {
        if (isRequestCanceled(err)) return;
        setError(formatApiError(err, 'No fue posible cargar los insumos'));
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      });

    return () => controller.abort();
  }, [isOpen, productoId, serverId, unidad]);
  
  const handleSort = (key) => {
    setSortConfig(prev => ({
      key,
      direction: prev.key === key && prev.direction === 'asc' ? 'desc' : 'asc'
    }));
  };
  
  const sortedInsumos = useMemo(() => {
    if (!insumos?.insumos || !sortConfig.key) return insumos?.insumos || [];
    
    return [...insumos.insumos].sort((a, b) => {
      let aVal = a[sortConfig.key];
      let bVal = b[sortConfig.key];
      
      if (typeof aVal === 'string') {
        aVal = aVal.toLowerCase();
        bVal = (bVal || '').toLowerCase();
      }
      
      if (aVal === null || aVal === undefined) aVal = 0;
      if (bVal === null || bVal === undefined) bVal = 0;
      
      if (aVal < bVal) return sortConfig.direction === 'asc' ? -1 : 1;
      if (aVal > bVal) return sortConfig.direction === 'asc' ? 1 : -1;
      return 0;
    });
  }, [insumos?.insumos, sortConfig]);
  
  const SortIcon = ({ columnKey }) => {
    if (sortConfig.key !== columnKey) return <ChevronDown className="w-3 h-3 opacity-30" />;
    return sortConfig.direction === 'asc' 
      ? <ChevronUp className="w-3 h-3 text-green-600" />
      : <ChevronDown className="w-3 h-3 text-green-600" />;
  };
  
  if (!isOpen) return null;
  
  return (
    <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50">
      <div className="bg-white rounded-lg shadow-xl w-full max-w-3xl max-h-[80vh] overflow-hidden">
        <div className="p-4 border-b flex justify-between items-center bg-gray-50">
          <h3 className="text-lg font-semibold text-gray-800">Insumos Consolidados</h3>
          <button onClick={onClose} className="p-1 hover:bg-gray-200 rounded">
            <X className="w-5 h-5" />
          </button>
        </div>
        
        <div className="p-4 overflow-y-auto max-h-[calc(80vh-120px)]">
          {loading && (
            <div className="flex justify-center py-8">
              <RefreshCw className="w-8 h-8 animate-spin text-blue-500" />
            </div>
          )}
          
          {error && (
            <div className="bg-red-50 border border-red-200 rounded p-4 text-red-700">
              Error: {error}
            </div>
          )}
          
          {insumos && !loading && (
            <div className="space-y-4">
              <div className="bg-green-50 rounded-lg p-4">
                <h4 className="font-bold text-lg text-green-800">{insumos.producto_nombre}</h4>
                <div className="flex gap-4 mt-2 text-sm">
                  <span>Total Insumos: {insumos.total_insumos}</span>
                  <span className="font-semibold">
                    Costo Total: {formatCurrency(insumos.costo_total_insumos)}
                  </span>
                </div>
              </div>
              
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-gray-100">
                    <tr>
                      <th 
                        className="p-2 text-left cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('nombre')}
                      >
                        <div className="flex items-center gap-1">
                          Insumo <SortIcon columnKey="nombre" />
                        </div>
                      </th>
                      <th 
                        className="p-2 text-right cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('cantidad_total')}
                      >
                        <div className="flex items-center justify-end gap-1">
                          Cantidad <SortIcon columnKey="cantidad_total" />
                        </div>
                      </th>
                      <th className="p-2 text-left">Unidad</th>
                      <th 
                        className="p-2 text-right cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('costo_unitario')}
                      >
                        <div className="flex items-center justify-end gap-1">
                          Costo Unit. <SortIcon columnKey="costo_unitario" />
                        </div>
                      </th>
                      <th 
                        className="p-2 text-right cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('costo_total')}
                      >
                        <div className="flex items-center justify-end gap-1">
                          Costo Total <SortIcon columnKey="costo_total" />
                        </div>
                      </th>
                      <th 
                        className="p-2 text-right cursor-pointer hover:bg-gray-200 select-none"
                        onClick={() => handleSort('porcentaje_costo_total')}
                      >
                        <div className="flex items-center justify-end gap-1">
                          % Costo <SortIcon columnKey="porcentaje_costo_total" />
                        </div>
                      </th>
                      <th className="p-2 text-center">Origen</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sortedInsumos?.map((ins, idx) => (
                      <tr key={idx} className="border-b hover:bg-gray-50">
                        <td className="p-2">{ins.nombre}</td>
                        <td className="p-2 text-right font-mono">{formatCantidad(ins.cantidad_total)}</td>
                        <td className="p-2">{ins.unidad_medida}</td>
                        <td className="p-2 text-right font-mono">{formatUnitCurrency(ins.costo_unitario)}</td>
                        <td className="p-2 text-right font-mono font-medium">{formatCurrency(ins.costo_total)}</td>
                        <td className="p-2 text-right">
                          {ins.porcentaje_costo_total != null ? (
                            <span className={ins.porcentaje_costo_total > 20 ? 'text-red-600 font-medium' : ''}>
                              {ins.porcentaje_costo_total?.toFixed(1)}%
                            </span>
                          ) : '-'}
                        </td>
                        <td className="p-2 text-center">
                          <span className={`text-xs px-2 py-1 rounded ${
                            ins.origen === 'INSUMO_DIRECTO' 
                              ? 'bg-blue-100 text-blue-700' 
                              : 'bg-purple-100 text-purple-700'
                          }`}>
                            {ins.origen === 'INSUMO_DIRECTO' ? 'Directo' : 'SubReceta'}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              
              <div className="text-xs text-gray-400">
                source_type: {insumos.source_type}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

// ==================== MODAL SIMULACIÓN DE PRECIO (FASE 1C-3F) ====================

const SimulacionPrecioModal = ({ isOpen, onClose, producto, unidad, onCrearSolicitud }) => {
  const [precioNuevo, setPrecioNuevo] = useState('');
  const [simulacion, setSimulacion] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [motivo, setMotivo] = useState('');
  const [justificacion, setJustificacion] = useState('');
  const [creandoSolicitud, setCreandoSolicitud] = useState(false);
  
  // Reset state when modal opens with new product
  useEffect(() => {
    if (isOpen && producto) {
      setPrecioNuevo('');
      setSimulacion(null);
      setError(null);
      setMotivo('');
      setJustificacion('');
    }
  }, [isOpen, producto?.producto_id]);
  
  // Calcular simulación en tiempo real
  useEffect(() => {
    if (!precioNuevo || !producto || isNaN(parseFloat(precioNuevo))) {
      setSimulacion(null);
      return;
    }
    
    const precio = parseFloat(precioNuevo);
    if (precio <= 0) {
      setSimulacion(null);
      return;
    }
    
    const costo = Number(producto.costo_receta);
    const costoDisponible = Number.isFinite(costo) && costo > 0;
    const precioActual = Number(producto.precio_venta) || 0;
    const precioActualNeto = Number(producto.precio_sin_impuestos);
    const tasaImpuesto = producto.tasa_impuesto === null || producto.tasa_impuesto === undefined
      ? null
      : Number(producto.tasa_impuesto);
    const tasaDisponible = tasaImpuesto !== null
      && Number.isFinite(tasaImpuesto)
      && tasaImpuesto >= 0
      && producto.estado_impuesto !== 'IMPUESTO_NO_CONFIGURADO';
    const factorImpuesto = tasaDisponible ? 1 + (tasaImpuesto / 100) : null;

    // El margen real y el simulado se calculan sobre precio neto sin impuestos.
    const margenActualCalculable = costoDisponible
      && Number.isFinite(precioActualNeto)
      && precioActualNeto > 0;
    const margenActualPesos = margenActualCalculable ? precioActualNeto - costo : null;
    const margenActualPct = margenActualCalculable
      ? (margenActualPesos / precioActualNeto) * 100
      : null;

    const simulacionCalculable = costoDisponible && factorImpuesto !== null && factorImpuesto > 0;
    const precioNuevoNeto = simulacionCalculable ? precio / factorImpuesto : null;
    const margenSimuladoPesos = simulacionCalculable ? precioNuevoNeto - costo : null;
    const margenSimuladoPct = simulacionCalculable
      ? (margenSimuladoPesos / precioNuevoNeto) * 100
      : null;

    // La variación se expresa sobre precio público y no determina el margen.
    const variacionPesos = precio - precioActual;
    const variacionPct = precioActual > 0 ? (variacionPesos / precioActual) * 100 : 0;

    const advertencias = [];
    if (!simulacionCalculable) {
      advertencias.push({ tipo: 'warning', mensaje: 'SIN_DATOS: Se requiere costo real y tasa de impuesto configurada para calcular el margen neto.' });
    } else if (margenSimuladoPesos < 0) {
      advertencias.push({ tipo: 'error', mensaje: 'MARGEN NEGATIVO: El precio neto está por debajo del costo.' });
    } else if (producto.margen_efectivo === null || producto.margen_efectivo === undefined) {
      advertencias.push({ tipo: 'warning', mensaje: 'SIN_CONFIGURAR: No existe un margen efectivo aplicable; no se evalúa un umbral.' });
    } else if (margenSimuladoPct < Number(producto.margen_efectivo)) {
      advertencias.push({ tipo: 'warning', mensaje: `MARGEN_BAJO: El margen simulado (${margenSimuladoPct.toFixed(1)}%) está por debajo del margen efectivo (${Number(producto.margen_efectivo).toFixed(1)}%).` });
    }
    if (Math.abs(variacionPct) > 15) {
      advertencias.push({ tipo: 'info', mensaje: `Variación significativa: ${variacionPct.toFixed(1)}%` });
    }
    
    setSimulacion({
      precio_actual: precioActual,
      costo_actual: costo,
      margen_actual_pesos: margenActualPesos,
      margen_actual_porcentaje: margenActualPct,
      precio_simulado: precio,
      margen_simulado_pesos: margenSimuladoPesos,
      margen_simulado_porcentaje: margenSimuladoPct,
      margen_efectivo: producto.margen_efectivo ?? null,
      fuente_margen_efectivo: producto.fuente_margen_efectivo ?? null,
      variacion_pesos: variacionPesos,
      variacion_porcentaje: variacionPct,
      advertencias
    });
    
  }, [precioNuevo, producto]);
  
  const handleCrearSolicitud = async () => {
    if (!motivo || motivo.length < 5) {
      setError('El motivo es obligatorio (mínimo 5 caracteres)');
      return;
    }
    
    if (!precioNuevo || parseFloat(precioNuevo) <= 0) {
      setError('El precio debe ser mayor a cero');
      return;
    }
    
    setCreandoSolicitud(true);
    setError(null);
    
    try {
      const response = await api.post('/costos-margenes/solicitudes-precio', {
        producto_id: producto.producto_id,
        unidad: unidad || null,
        server_id: producto.server_id || null,
        precio_solicitado: parseFloat(precioNuevo),
        motivo: motivo,
        justificacion: justificacion || null
      });
      
      onCrearSolicitud && onCrearSolicitud(response.data);
      onClose();
      
    } catch (err) {
      setError(err.response?.data?.detail?.mensaje || err.response?.data?.detail || err.message);
    } finally {
      setCreandoSolicitud(false);
    }
  };
  
  if (!isOpen || !producto) return null;
  
  const tieneReceta = producto.tiene_receta;
  const costoNull = producto.costo_receta === null || producto.costo_receta === undefined;
  const precioNull = producto.precio_venta === null || producto.precio_venta === undefined;
  
  return (
    <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50">
      <div className="bg-white rounded-lg shadow-xl w-full max-w-2xl max-h-[90vh] overflow-hidden">
        <div className="p-4 border-b flex justify-between items-center bg-gradient-to-r from-blue-600 to-blue-700">
          <div className="flex items-center gap-2 text-white">
            <Calculator className="w-5 h-5" />
            <h3 className="text-lg font-semibold">Simular Precio</h3>
          </div>
          <button onClick={onClose} className="p-1 hover:bg-blue-800 rounded text-white">
            <X className="w-5 h-5" />
          </button>
        </div>
        
        <div className="p-6 overflow-y-auto max-h-[calc(90vh-180px)]">
          {/* Información del producto */}
          <div className="bg-gray-50 rounded-lg p-4 mb-6">
            <h4 className="font-bold text-gray-800">{producto.nombre}</h4>
            <div className="flex gap-4 mt-2 text-sm text-gray-600">
              <span>Código: {producto.id_producto_origen}</span>
              <span className={`px-2 py-0.5 rounded text-xs ${
                producto.sistema_origen === 'SOFTRESTAURANT_PRO'
                  ? 'bg-blue-100 text-blue-700'
                  : 'bg-purple-100 text-purple-700'
              }`}>
                {producto.sistema_origen === 'SOFTRESTAURANT_PRO' ? 'SoftRestaurant' : 'MPRO'}
              </span>
            </div>
            {producto.familia && (
              <div className="text-xs text-gray-500 mt-1">Familia: {producto.familia}</div>
            )}
          </div>
          
          {/* Datos actuales */}
          <div className="grid grid-cols-2 gap-4 mb-6">
            <div className="bg-white border rounded-lg p-4">
              <div className="text-sm text-gray-500 mb-1">Precio Actual</div>
              <div className="text-2xl font-bold text-gray-800">
                {precioNull ? 'Sin precio' : formatCurrency(producto.precio_venta)}
              </div>
            </div>
            <div className="bg-white border rounded-lg p-4">
              <div className="text-sm text-gray-500 mb-1">Costo Actual</div>
              <div className="text-2xl font-bold text-gray-800">
                {costoNull ? 'Sin costo' : formatCurrency(producto.costo_receta)}
              </div>
              {!tieneReceta && (
                <div className="text-xs text-orange-600 mt-1 flex items-center gap-1">
                  <AlertTriangle className="w-3 h-3" />
                  Sin receta registrada
                </div>
              )}
            </div>
            <div className="bg-white border rounded-lg p-4">
              <div className="text-sm text-gray-500 mb-1">Margen Actual ($)</div>
              <div className={`text-xl font-bold ${
                producto.margen_pesos < 0 ? 'text-red-600' : 'text-green-600'
              }`}>
                {producto.margen_pesos !== null ? formatCurrency(producto.margen_pesos) : 'Sin dato'}
              </div>
            </div>
            <div className="bg-white border rounded-lg p-4">
              <div className="text-sm text-gray-500 mb-1">Margen Actual (%)</div>
              <div className={`text-xl font-bold ${
                getMarginStatus(producto.margen_porcentaje, producto.margen_efectivo) === 'BAJO'
                  ? 'text-red-600'
                  : getMarginStatus(producto.margen_porcentaje, producto.margen_efectivo) === 'CUMPLE'
                    ? 'text-green-600'
                    : 'text-gray-500'
              }`}>
                {producto.margen_porcentaje !== null ? formatPercent(producto.margen_porcentaje) : 'Sin dato'}
              </div>
            </div>
          </div>
          
          {/* Input de nuevo precio */}
          <div className="mb-6">
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Nuevo Precio Propuesto
            </label>
            <div className="relative">
              <span className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-500">$</span>
              <input
                type="number"
                value={precioNuevo}
                onChange={(e) => setPrecioNuevo(e.target.value)}
                placeholder="0.00"
                min="0"
                step="0.01"
                className="w-full pl-8 pr-4 py-3 border rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500 text-lg"
                data-testid="input-precio-nuevo"
              />
            </div>
          </div>
          
          {/* Resultados de simulación */}
          {simulacion && (
            <div className="bg-blue-50 rounded-lg p-4 mb-6">
              <h5 className="font-semibold text-blue-800 mb-3 flex items-center gap-2">
                <BarChart2 className="w-4 h-4" />
                Resultado de Simulación
              </h5>
              
              <div className="grid grid-cols-2 gap-4 mb-4">
                <div>
                  <div className="text-xs text-gray-500">Nuevo Margen ($)</div>
                  <div className={`text-lg font-bold ${
                    simulacion.margen_simulado_pesos < 0 ? 'text-red-600' : 'text-green-600'
                  }`}>
                    {formatCurrency(simulacion.margen_simulado_pesos)}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-gray-500">Nuevo Margen (%)</div>
                  <div className={`text-lg font-bold ${
                    getMarginStatus(simulacion.margen_simulado_porcentaje, simulacion.margen_efectivo) === 'BAJO'
                      ? 'text-red-600'
                      : getMarginStatus(simulacion.margen_simulado_porcentaje, simulacion.margen_efectivo) === 'CUMPLE'
                        ? 'text-green-600'
                        : 'text-gray-500'
                  }`}>
                    {formatPercent(simulacion.margen_simulado_porcentaje)}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-gray-500">Variación ($)</div>
                  <div className={`text-lg font-bold ${
                    simulacion.variacion_pesos < 0 ? 'text-red-600' : simulacion.variacion_pesos > 0 ? 'text-green-600' : ''
                  }`}>
                    {simulacion.variacion_pesos > 0 ? '+' : ''}{formatCurrency(simulacion.variacion_pesos)}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-gray-500">Variación (%)</div>
                  <div className={`text-lg font-bold ${
                    simulacion.variacion_porcentaje < 0 ? 'text-red-600' : simulacion.variacion_porcentaje > 0 ? 'text-green-600' : ''
                  }`}>
                    {simulacion.variacion_porcentaje > 0 ? '+' : ''}{formatPercent(simulacion.variacion_porcentaje)}
                  </div>
                </div>
              </div>
              
              {/* Advertencias */}
              {simulacion.advertencias?.length > 0 && (
                <div className="space-y-2">
                  {simulacion.advertencias.map((adv, idx) => (
                    <div key={idx} className={`flex items-center gap-2 text-sm p-2 rounded ${
                      adv.tipo === 'error' ? 'bg-red-100 text-red-700' :
                      adv.tipo === 'warning' ? 'bg-yellow-100 text-yellow-700' :
                      'bg-blue-100 text-blue-700'
                    }`}>
                      <AlertTriangle className="w-4 h-4 flex-shrink-0" />
                      {adv.mensaje}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
          
          {/* Campos para solicitud */}
          <div className="border-t pt-4 space-y-4">
            <h5 className="font-semibold text-gray-800">Crear Solicitud de Cambio</h5>
            
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                Motivo <span className="text-red-500">*</span>
              </label>
              <input
                type="text"
                value={motivo}
                onChange={(e) => setMotivo(e.target.value)}
                placeholder="Ej: Ajuste por competencia, promoción, revisión de costos..."
                maxLength={200}
                className="w-full px-3 py-2 border rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500"
                data-testid="input-motivo"
              />
              <div className="text-xs text-gray-400 mt-1">{motivo.length}/200 caracteres</div>
            </div>
            
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                Justificación Detallada (Opcional)
              </label>
              <textarea
                value={justificacion}
                onChange={(e) => setJustificacion(e.target.value)}
                placeholder="Proporcione información adicional que respalde esta solicitud..."
                rows={3}
                maxLength={2000}
                className="w-full px-3 py-2 border rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500 resize-none"
                data-testid="input-justificacion"
              />
            </div>
          </div>
          
          {/* Error */}
          {error && (
            <div className="mt-4 bg-red-50 border border-red-200 rounded p-3 text-red-700 text-sm flex items-center gap-2">
              <AlertCircle className="w-4 h-4 flex-shrink-0" />
              {error}
            </div>
          )}
        </div>
        
        {/* Footer */}
        <div className="p-4 border-t bg-gray-50 flex justify-end gap-3">
          <button
            onClick={onClose}
            className="px-4 py-2 border rounded-lg hover:bg-gray-100 transition-colors"
          >
            Cancelar
          </button>
          <button
            onClick={handleCrearSolicitud}
            disabled={creandoSolicitud || !simulacion || !motivo || motivo.length < 5}
            className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2 transition-colors"
            data-testid="btn-crear-solicitud"
          >
            {creandoSolicitud ? (
              <RefreshCw className="w-4 h-4 animate-spin" />
            ) : (
              <FileText className="w-4 h-4" />
            )}
            Crear Solicitud
          </button>
        </div>
      </div>
    </div>
  );
};

// ==================== MODAL DETALLE SOLICITUD (FASE 1C-3F) ====================

const DetalleSolicitudModal = ({ isOpen, onClose, solicitudId, onAccionRealizada }) => {
  const [solicitud, setSolicitud] = useState(null);
  const [historial, setHistorial] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [ejecutandoAccion, setEjecutandoAccion] = useState(null);
  const [comentarioAccion, setComentarioAccion] = useState('');
  
  const cargarDatos = useCallback(async () => {
    if (!solicitudId) return;
    
    setLoading(true);
    setError(null);
    
    try {
      const [resSol, resHist] = await Promise.all([
        api.get(`/costos-margenes/solicitudes-precio/${solicitudId}`),
        api.get(`/costos-margenes/solicitudes-precio/${solicitudId}/historial`)
      ]);
      
      setSolicitud(resSol.data);
      setHistorial(resHist.data.historial || []);
      
    } catch (err) {
      setError(err.response?.data?.detail?.mensaje || err.response?.data?.detail || err.message);
    } finally {
      setLoading(false);
    }
  }, [solicitudId]);
  
  useEffect(() => {
    if (isOpen && solicitudId) {
      cargarDatos();
    }
  }, [isOpen, solicitudId, cargarDatos]);
  
  const ejecutarAccion = async (accion) => {
    if (accion === 'rechazar' && !comentarioAccion) {
      setError('El motivo de rechazo es obligatorio');
      return;
    }
    
    setEjecutandoAccion(accion);
    setError(null);
    
    try {
      const response = await api.post(
        `/costos-margenes/solicitudes-precio/${solicitudId}/${accion}`,
        comentarioAccion ? { comentario: comentarioAccion } : {}
      );
      
      setComentarioAccion('');
      await cargarDatos();
      onAccionRealizada && onAccionRealizada(response.data);
      
    } catch (err) {
      setError(err.response?.data?.detail?.mensaje || err.response?.data?.detail || `Error al ${accion}`);
    } finally {
      setEjecutandoAccion(null);
    }
  };
  
  if (!isOpen) return null;
  
  return (
    <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50">
      <div className="bg-white rounded-lg shadow-xl w-full max-w-3xl max-h-[90vh] overflow-hidden">
        <div className="p-4 border-b flex justify-between items-center bg-gradient-to-r from-indigo-600 to-indigo-700">
          <div className="flex items-center gap-2 text-white">
            <FileText className="w-5 h-5" />
            <h3 className="text-lg font-semibold">Detalle de Solicitud</h3>
          </div>
          <button onClick={onClose} className="p-1 hover:bg-indigo-800 rounded text-white">
            <X className="w-5 h-5" />
          </button>
        </div>
        
        <div className="p-6 overflow-y-auto max-h-[calc(90vh-180px)]">
          {loading && (
            <div className="flex justify-center py-8">
              <RefreshCw className="w-8 h-8 animate-spin text-blue-500" />
            </div>
          )}
          
          {error && (
            <div className="bg-red-50 border border-red-200 rounded p-3 text-red-700 text-sm mb-4 flex items-center gap-2">
              <AlertCircle className="w-4 h-4 flex-shrink-0" />
              {error}
            </div>
          )}
          
          {solicitud && !loading && (
            <div className="space-y-6">
              {/* Header solicitud */}
              <div className="flex justify-between items-start">
                <div>
                  <div className="text-sm text-gray-500">Folio</div>
                  <div className="text-lg font-bold text-gray-800">{solicitud.folio_solicitud}</div>
                </div>
                <EstatusBadge estatus={solicitud.estatus} />
              </div>
              
              {/* Producto */}
              <div className="bg-gray-50 rounded-lg p-4">
                <h5 className="font-semibold text-gray-800 mb-2">{solicitud.nombre_producto}</h5>
                <div className="flex flex-wrap gap-3 text-sm text-gray-600">
                  <span>Código: {solicitud.codigo_producto}</span>
                  <span className={`px-2 py-0.5 rounded text-xs ${
                    solicitud.system_type === 'SOFTRESTAURANT_PRO'
                      ? 'bg-blue-100 text-blue-700'
                      : 'bg-purple-100 text-purple-700'
                  }`}>
                    {solicitud.system_type === 'SOFTRESTAURANT_PRO' ? 'SoftRestaurant' : 'MPRO'}
                  </span>
                  {solicitud.familia_nombre && <span>Familia: {solicitud.familia_nombre}</span>}
                </div>
              </div>
              
              {/* Comparación de precios */}
              <div className="grid grid-cols-3 gap-4">
                <div className="bg-white border rounded-lg p-4 text-center">
                  <div className="text-xs text-gray-500 mb-1">Precio Actual</div>
                  <div className="text-xl font-bold text-gray-800">{formatCurrency(solicitud.precio_actual)}</div>
                </div>
                <div className="bg-blue-50 border border-blue-200 rounded-lg p-4 text-center">
                  <div className="text-xs text-blue-600 mb-1">Precio Solicitado</div>
                  <div className="text-xl font-bold text-blue-700">{formatCurrency(solicitud.precio_solicitado)}</div>
                </div>
                <div className={`rounded-lg p-4 text-center ${
                  solicitud.variacion_pesos >= 0 ? 'bg-green-50 border border-green-200' : 'bg-red-50 border border-red-200'
                }`}>
                  <div className="text-xs text-gray-500 mb-1">Variación</div>
                  <div className={`text-xl font-bold ${
                    solicitud.variacion_pesos >= 0 ? 'text-green-700' : 'text-red-700'
                  }`}>
                    {solicitud.variacion_pesos >= 0 ? '+' : ''}{formatPercent(solicitud.variacion_porcentaje)}
                  </div>
                </div>
              </div>
              
              {/* Márgenes */}
              <div className="grid grid-cols-2 gap-4">
                <div className="bg-white border rounded-lg p-4">
                  <div className="text-xs text-gray-500 mb-1">Margen Actual</div>
                  <div className="text-lg font-semibold">
                    {formatCurrency(solicitud.margen_actual_pesos)} ({formatPercent(solicitud.margen_actual_porcentaje)})
                  </div>
                </div>
                <div className="bg-white border rounded-lg p-4">
                  <div className="text-xs text-gray-500 mb-1">Margen Solicitado</div>
                  <div className={`text-lg font-semibold ${
                    solicitud.margen_solicitado_pesos < 0 ? 'text-red-600' : 'text-gray-600'
                  }`}>
                    {formatCurrency(solicitud.margen_solicitado_pesos)} ({formatPercent(solicitud.margen_solicitado_porcentaje)})
                  </div>
                </div>
              </div>
              
              {/* Motivo y justificación */}
              <div className="space-y-3">
                <div>
                  <div className="text-sm font-medium text-gray-700">Motivo</div>
                  <div className="text-gray-600 mt-1">{solicitud.motivo}</div>
                </div>
                {solicitud.justificacion && (
                  <div>
                    <div className="text-sm font-medium text-gray-700">Justificación</div>
                    <div className="text-gray-600 mt-1 whitespace-pre-wrap">{solicitud.justificacion}</div>
                  </div>
                )}
              </div>
              
              {/* Usuarios involucrados */}
              <div className="grid grid-cols-3 gap-4 text-sm">
                <div>
                  <div className="text-gray-500">Solicitante</div>
                  <div className="font-medium">{solicitud.solicitante_nombre || solicitud.solicitante_email}</div>
                  {solicitud.fecha_solicitud && (
                    <div className="text-xs text-gray-400">{formatDate(solicitud.fecha_solicitud)}</div>
                  )}
                </div>
                {solicitud.autorizador_email && (
                  <div>
                    <div className="text-gray-500">Autorizador</div>
                    <div className="font-medium">{solicitud.autorizador_nombre || solicitud.autorizador_email}</div>
                    {solicitud.fecha_autorizacion && (
                      <div className="text-xs text-gray-400">{formatDate(solicitud.fecha_autorizacion)}</div>
                    )}
                  </div>
                )}
                {solicitud.modificador_email && (
                  <div>
                    <div className="text-gray-500">Modificador</div>
                    <div className="font-medium">{solicitud.modificador_nombre || solicitud.modificador_email}</div>
                    {solicitud.fecha_aplicacion && (
                      <div className="text-xs text-gray-400">{formatDate(solicitud.fecha_aplicacion)}</div>
                    )}
                  </div>
                )}
              </div>
              
              {/* Comentario autorización/aplicación */}
              {solicitud.comentario_autorizacion && (
                <div className="bg-yellow-50 border border-yellow-200 rounded-lg p-3">
                  <div className="text-sm font-medium text-yellow-800">Comentario de Autorización</div>
                  <div className="text-yellow-700 mt-1">{solicitud.comentario_autorizacion}</div>
                </div>
              )}
              
              {/* Historial */}
              {historial.length > 0 && (
                <div>
                  <h5 className="font-semibold text-gray-800 mb-3 flex items-center gap-2">
                    <History className="w-4 h-4" />
                    Historial de Acciones
                  </h5>
                  <div className="space-y-2">
                    {historial.map((h, idx) => (
                      <div key={idx} className="flex items-start gap-3 text-sm border-l-2 border-gray-200 pl-3 py-1">
                        <div className="flex-1">
                          <div className="font-medium text-gray-700">
                            {h.accion} → {h.estatus_nuevo}
                          </div>
                          <div className="text-gray-500">
                            {h.usuario_nombre || h.usuario_email}
                          </div>
                          {h.comentario && (
                            <div className="text-gray-600 mt-1 italic">"{h.comentario}"</div>
                          )}
                        </div>
                        <div className="text-xs text-gray-400 whitespace-nowrap">
                          {formatDate(h.fecha_accion)}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
              
              {/* Campo de comentario para acciones */}
              {solicitud.acciones_disponibles?.length > 0 && 
               (solicitud.acciones_disponibles.includes('aprobar') || 
                solicitud.acciones_disponibles.includes('rechazar') ||
                solicitud.acciones_disponibles.includes('aplicar')) && (
                <div>
                  <label className="block text-sm font-medium text-gray-700 mb-1">
                    Comentario {solicitud.acciones_disponibles.includes('rechazar') ? '(Obligatorio para rechazar)' : '(Opcional)'}
                  </label>
                  <textarea
                    value={comentarioAccion}
                    onChange={(e) => setComentarioAccion(e.target.value)}
                    placeholder="Agregue un comentario..."
                    rows={2}
                    className="w-full px-3 py-2 border rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500 resize-none"
                  />
                </div>
              )}
              
              {/* Acciones */}
              {solicitud.acciones_disponibles?.length > 0 && (
                <div className="flex flex-wrap gap-2 pt-4 border-t">
                  {solicitud.acciones_disponibles.includes('enviar') && (
                    <button
                      onClick={() => ejecutarAccion('enviar')}
                      disabled={ejecutandoAccion !== null}
                      className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:opacity-50 flex items-center gap-2"
                    >
                      {ejecutandoAccion === 'enviar' ? <RefreshCw className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
                      Enviar a Revisión
                    </button>
                  )}
                  
                  {solicitud.acciones_disponibles.includes('aprobar') && (
                    <button
                      onClick={() => ejecutarAccion('aprobar')}
                      disabled={ejecutandoAccion !== null}
                      className="px-4 py-2 bg-green-600 text-white rounded-lg hover:bg-green-700 disabled:opacity-50 flex items-center gap-2"
                    >
                      {ejecutandoAccion === 'aprobar' ? <RefreshCw className="w-4 h-4 animate-spin" /> : <Check className="w-4 h-4" />}
                      Aprobar
                    </button>
                  )}
                  
                  {solicitud.acciones_disponibles.includes('rechazar') && (
                    <button
                      onClick={() => ejecutarAccion('rechazar')}
                      disabled={ejecutandoAccion !== null || !comentarioAccion}
                      className="px-4 py-2 bg-red-600 text-white rounded-lg hover:bg-red-700 disabled:opacity-50 flex items-center gap-2"
                    >
                      {ejecutandoAccion === 'rechazar' ? <RefreshCw className="w-4 h-4 animate-spin" /> : <XCircle className="w-4 h-4" />}
                      Rechazar
                    </button>
                  )}
                  
                  {solicitud.acciones_disponibles.includes('aplicar') && (
                    <button
                      onClick={() => ejecutarAccion('aplicar')}
                      disabled={ejecutandoAccion !== null}
                      className="px-4 py-2 bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 disabled:opacity-50 flex items-center gap-2"
                    >
                      {ejecutandoAccion === 'aplicar' ? <RefreshCw className="w-4 h-4 animate-spin" /> : <Play className="w-4 h-4" />}
                      Aplicar Cambio
                    </button>
                  )}
                  
                  {solicitud.acciones_disponibles.includes('cancelar') && (
                    <button
                      onClick={() => ejecutarAccion('cancelar')}
                      disabled={ejecutandoAccion !== null}
                      className="px-4 py-2 bg-gray-600 text-white rounded-lg hover:bg-gray-700 disabled:opacity-50 flex items-center gap-2"
                    >
                      {ejecutandoAccion === 'cancelar' ? <RefreshCw className="w-4 h-4 animate-spin" /> : <X className="w-4 h-4" />}
                      Cancelar
                    </button>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
        
        <div className="p-4 border-t bg-gray-50 flex justify-end">
          <button
            onClick={onClose}
            className="px-4 py-2 border rounded-lg hover:bg-gray-100 transition-colors"
          >
            Cerrar
          </button>
        </div>
      </div>
    </div>
  );
};

// ==================== TAB PRODUCTOS (MEJORADO) ====================

function ExportacionPorUnidad({ unidad, children }) {
  const [estado, setEstado] = useState('inicio');
  const pending = useRef(null);
  useEffect(() => () => pending.current?.abort(), []);
  const verificar = async () => {
    if (!unidad || estado === 'cargando') return;
    const controller = new AbortController();
    pending.current = controller;
    setEstado('cargando');
    try {
      const res = await api.get('/costos-margenes/exportar', {
        params: { unidad, solo_validar_permiso: true }, signal: controller.signal
      });
      if (!controller.signal.aborted) setEstado(res.data?.permitido === true ? 'listo' : 'error');
    } catch (err) {
      if (!controller.signal.aborted) setEstado(err.response?.status === 403 ? 'denegado' : 'error');
    }
  };
  if (estado === 'listo') return children;
  if (!unidad) return <span className="text-xs text-gray-500">Selecciona una unidad para exportar</span>;
  if (estado === 'denegado') return <span role="status" className="text-xs text-gray-600">Sin permiso de exportación en esta unidad</span>;
  return <button type="button" onClick={verificar} disabled={estado === 'cargando'}
    className="rounded-lg border px-3 py-2 text-sm hover:bg-gray-50 disabled:opacity-60">
    {estado === 'cargando' ? 'Verificando permiso…' : estado === 'error' ? 'Reintentar verificación' : 'Exportar filas visibles'}
  </button>;
}

function AlertasRentabilidad({ unidad, soloConReceta }) {
  const [datos, setDatos] = useState(null);
  const [error, setError] = useState('');
  const [cargando, setCargando] = useState(false);
  const pending = useRef(null);
  useEffect(() => () => pending.current?.abort(), []);
  const consultar = async () => {
    if (!unidad || cargando) return;
    const controller = new AbortController();
    pending.current = controller;
    setCargando(true);
    setError('');
    setDatos(null);
    try {
      const { data } = await api.get('/costos-margenes/alertas-rentabilidad/impacto-economico', {
        params: { unidad, solo_con_receta: soloConReceta }, signal: controller.signal
      });
      if (controller.signal.aborted) return;
      if (!Array.isArray(data?.productos_priorizados) || data.source_type !== 'EDARSAHUB_SQL' ||
          !data.fecha_inicio || !data.fecha_fin || !data.unidad ||
          ![data.unidad, data.unidad_negocio_pk].some(id => id != null && String(id).toLowerCase() === String(unidad).toLowerCase())) {
        setError('No se pudo verificar el periodo o la unidad de las alertas.');
        return;
      }
      setDatos(data);
    } catch (err) {
      if (!controller.signal.aborted) setError(err.response?.status === 403 ?
        'Sin acceso a las alertas de esta unidad.' : 'No se pudieron consultar las alertas. Intenta de nuevo.');
    } finally {
      if (!controller.signal.aborted) setCargando(false);
    }
  };
  if (!unidad) return null;
  const filas = datos?.productos_priorizados?.filter(p => p.alertas?.length) || [];
  return (
    <section aria-label="Alertas de rentabilidad" className="mb-4 rounded-xl border bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="font-semibold text-gray-900">Alertas de rentabilidad</h3>
          <p className="text-xs text-gray-600">Por unidad · {soloConReceta ? 'Solo con receta' : 'Con y sin receta'} · Sin los demás filtros de la tabla</p>
        </div>
        <button type="button" onClick={consultar} disabled={cargando} className="rounded-lg border px-3 py-2 text-sm font-medium hover:bg-gray-50">
          {cargando ? 'Consultando…' : datos ? 'Actualizar alertas' : 'Consultar impacto'}
        </button>
      </div>
      {error && <p role="alert" className="mt-3 text-sm text-red-700">{error}</p>}
      {datos && <div className="mt-3 text-sm">
        <p>{datos.unidad} · {datos.fecha_inicio} a {datos.fecha_fin} · {datos.total_productos_evaluados} productos evaluados (máximo 2,000)</p>
        {datos.conteo_por_alerta?.DATOS_DESACTUALIZADOS > 0 &&
          <p role="status" className="mt-2 text-amber-800">Datos desactualizados. Verifica la sincronización antes de tomar decisiones.</p>}
        <p className="my-2">Impacto histórico del conjunto evaluado <strong>{formatCurrency(datos.total_impacto_historico_real)}</strong></p>
        <details>
          <summary className="cursor-pointer">Productos con alertas entre los primeros {datos.productos_priorizados.length} por prioridad ({filas.length})</summary>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead><tr><th>Producto</th><th>Alertas</th><th>Histórico</th><th>Estimación a {datos.horizonte_estimacion_dias} días</th></tr></thead>
              <tbody>{filas.map(p => <tr key={p.prioridad_rank} className="border-t align-top">
                <td className="py-2 pr-3">{p.nombre || p.codigo}</td>
                <td className="py-2 pr-3">{p.alertas.map(a => <div key={a.tipo_alerta}>{a.severidad} · {a.detalle || a.tipo_alerta}</div>)}</td>
                <td className="py-2 pr-3">{formatCurrency(p.impacto_economico_historico?.monto)}</td>
                <td className="py-2">{p.estimacion_impacto_futuro?.monto == null ? 'Sin estimación' : formatCurrency(p.estimacion_impacto_futuro.monto)}</td>
              </tr>)}</tbody>
            </table>
          </div>
        </details>
      </div>}
    </section>
  );
}

const TabProductos = ({ onSimularPrecio }) => {
  const { selected: corpSelected } = useCorporateFilters();
  const unidadNegocio = corpSelected?.unidades_negocio || '';
  const [soloConReceta, setSoloConReceta] = useState(true);
  const [vistaAgrupada, setVistaAgrupada] = useState(true);

  // La unidad delimita todos los datos, modales y permisos de la tabla.
  return (
    <ProductosPorUnidad
      key={unidadNegocio}
      unidadNegocio={unidadNegocio}
      onSimularPrecio={onSimularPrecio}
      soloConReceta={soloConReceta}
      setSoloConReceta={setSoloConReceta}
      vistaAgrupada={vistaAgrupada}
      setVistaAgrupada={setVistaAgrupada}
    />
  );
};

const ProductosPorUnidad = ({
  unidadNegocio, onSimularPrecio, soloConReceta, setSoloConReceta,
  vistaAgrupada, setVistaAgrupada
}) => {
  const [resumen, setResumen] = useState(null);
  const [resumenError, setResumenError] = useState(null);
  const [productos, setProductos] = useState([]);
  const [syncStatus, setSyncStatus] = useState(null);
  const [syncError, setSyncError] = useState(null);
  const [page, setPage] = useState(1);
  const [pageSize] = useState(20);
  const [pageSizeAgrupado] = useState(50);
  const [totalPages, setTotalPages] = useState(1);
  const [totalProductos, setTotalProductos] = useState(0);
  const [busqueda, setBusqueda] = useState('');
  const [busquedaDebounced, setBusquedaDebounced] = useState('');
  const [familia, setFamilia] = useState('');
  const [subfamilia, setSubfamilia] = useState('');
  // Macrolote C: predeterminados ON, desactivables temporalmente (4 combinaciones)
  const [margenBajo, setMargenBajo] = useState(false);
  const [configuracionEfectiva, setConfiguracionEfectiva] = useState(null);
  const [incluirInactivos, setIncluirInactivos] = useState(false); // BUG-COSTOS-001
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [recetaModal, setRecetaModal] = useState({ open: false, productoId: null, serverId: null });
  const [insumosModal, setInsumosModal] = useState({ open: false, productoId: null, serverId: null });

  // Estado para ordenamiento de tabla principal
  const [sortConfig, setSortConfig] = useState({ key: null, direction: 'asc' });

  // Datos para filtros y agrupación eficiente en servidor
  const [familias, setFamilias] = useState([]);
  const [subfamilias, setSubfamilias] = useState([]);
  const [loadingFamilias, setLoadingFamilias] = useState(false);

  // Vista agrupada (predeterminada ON, carga perezosa por familia sin bucle exhaustivo)
  const [familiasExpandidas, setFamiliasExpandidas] = useState(new Set());
  const [gruposProductos, setGruposProductos] = useState({});

  // AbortControllers dedicados para cancelar peticiones obsoletas
  const resumenAbortRef = useRef(null);
  const syncAbortRef = useRef(null);
  const familiasAbortRef = useRef(null);
  const subfamiliasAbortRef = useRef(null);
  const productosAbortRef = useRef(null);
  const gruposAbortRef = useRef({});

  const usarAcordeonLazyFamilias = vistaAgrupada && !familia && !subfamilia && !margenBajo;

  // Debounce de búsqueda para evitar ráfagas por tecla
  useEffect(() => {
    const timer = setTimeout(() => {
      setBusquedaDebounced(busqueda.trim());
    }, 250);
    return () => clearTimeout(timer);
  }, [busqueda]);

  // Limpiar peticiones activas al desmontar
  useEffect(() => () => {
    resumenAbortRef.current?.abort();
    syncAbortRef.current?.abort();
    familiasAbortRef.current?.abort();
    subfamiliasAbortRef.current?.abort();
    productosAbortRef.current?.abort();
    Object.values(gruposAbortRef.current).forEach((ctrl) => ctrl?.abort());
  }, []);
  
  // Función para ordenar
  const handleSort = (key) => {
    setSortConfig(prev => ({
      key,
      direction: prev.key === key && prev.direction === 'asc' ? 'desc' : 'asc'
    }));
  };
  
  // Productos ordenados
  const sortedProductos = useMemo(() => {
    if (!productos || !sortConfig.key) return productos;
    
    return [...productos].sort((a, b) => {
      let aVal = a[sortConfig.key];
      let bVal = b[sortConfig.key];
      
      if (typeof aVal === 'string') {
        aVal = (aVal || '').toLowerCase();
        bVal = (bVal || '').toLowerCase();
      }
      
      if (aVal === null || aVal === undefined) aVal = sortConfig.key.includes('margen') || sortConfig.key.includes('costo') || sortConfig.key.includes('precio') ? -Infinity : '';
      if (bVal === null || bVal === undefined) bVal = sortConfig.key.includes('margen') || sortConfig.key.includes('costo') || sortConfig.key.includes('precio') ? -Infinity : '';
      
      if (aVal < bVal) return sortConfig.direction === 'asc' ? -1 : 1;
      if (aVal > bVal) return sortConfig.direction === 'asc' ? 1 : -1;
      return 0;
    });
  }, [productos, sortConfig]);
  
  // Icono de ordenamiento
  const SortIcon = ({ columnKey }) => {
    if (sortConfig.key !== columnKey) return <ChevronDown className="w-3 h-3 opacity-30" />;
    return sortConfig.direction === 'asc' 
      ? <ChevronUp className="w-3 h-3 text-blue-600" />
      : <ChevronDown className="w-3 h-3 text-blue-600" />;
  };
  

  // Limpiar caché de familias expandidas cuando cambien los filtros globales
  useEffect(() => {
    setFamiliasExpandidas(new Set());
    setGruposProductos({});
    Object.values(gruposAbortRef.current).forEach((ctrl) => ctrl?.abort());
    gruposAbortRef.current = {};
  }, [soloConReceta, busquedaDebounced, incluirInactivos, vistaAgrupada, margenBajo]);

  // Cargar familias (también alimenta el acordeón eficiente cuando Agrupar=ON)
  const loadFamilias = useCallback(async () => {
    familiasAbortRef.current?.abort();
    const controller = new AbortController();
    familiasAbortRef.current = controller;

    setLoadingFamilias(true);
    try {
      const params = new URLSearchParams();
      if (unidadNegocio) params.append('unidad', unidadNegocio);
      if (soloConReceta) params.append('solo_con_receta', 'true');
      if (busquedaDebounced) params.append('busqueda', busquedaDebounced);
      if (incluirInactivos) params.append('incluir_inactivos', 'true');
      const qs = params.toString();
      const res = await api.get(`/costos-margenes/familias${qs ? `?${qs}` : ''}`, {
        signal: controller.signal,
      });
      if (controller.signal.aborted || familiasAbortRef.current !== controller) return;
      const list = res.data.familias || [];
      setFamilias(list);
      if (usarAcordeonLazyFamilias) {
        const totalSum = list.reduce((acc, item) => acc + Number(item.total_productos || 0), 0);
        setTotalProductos(totalSum);
        setTotalPages(1);
        setError(null);
      }
    } catch (err) {
      if (controller.signal.aborted || familiasAbortRef.current !== controller || isRequestCanceled(err)) return;
      console.error('Error cargando familias:', err);
      if (usarAcordeonLazyFamilias) {
        setError(formatApiError(err, 'No fue posible cargar las familias de productos'));
      }
    } finally {
      if (familiasAbortRef.current === controller) {
        setLoadingFamilias(false);
        if (usarAcordeonLazyFamilias) {
          setLoading(false);
        }
      }
    }
  }, [unidadNegocio, soloConReceta, busquedaDebounced, incluirInactivos, usarAcordeonLazyFamilias]);

  useEffect(() => {
    loadFamilias();
  }, [loadFamilias]);

  // Cargar subfamilias cuando cambie la familia
  useEffect(() => {
    subfamiliasAbortRef.current?.abort();
    if (familia) {
      const controller = new AbortController();
      subfamiliasAbortRef.current = controller;
      const params = new URLSearchParams({ familia });
      if (unidadNegocio) params.append('unidad', unidadNegocio);

      api.get(`/costos-margenes/subfamilias?${params}`, { signal: controller.signal })
        .then(res => {
          if (controller.signal.aborted || subfamiliasAbortRef.current !== controller) return;
          setSubfamilias(res.data.subfamilias || []);
        })
        .catch(err => {
          if (!controller.signal.aborted && subfamiliasAbortRef.current === controller && !isRequestCanceled(err)) {
            console.error('Error cargando subfamilias:', err);
          }
        });
    } else {
      setSubfamilias([]);
      setSubfamilia('');
    }
  }, [familia, unidadNegocio]);

  const loadResumen = useCallback(async () => {
    resumenAbortRef.current?.abort();
    const controller = new AbortController();
    resumenAbortRef.current = controller;
    setResumenError(null);
    try {
      const params = unidadNegocio ? `?unidad=${encodeURIComponent(unidadNegocio)}` : '';
      const res = await api.get(`/costos-margenes/resumen${params}`, { signal: controller.signal });
      if (controller.signal.aborted || resumenAbortRef.current !== controller) return;
      setResumen(res.data);
    } catch (err) {
      if (controller.signal.aborted || resumenAbortRef.current !== controller || isRequestCanceled(err)) return;
      console.error('Error cargando resumen:', err);
      setResumenError(formatApiError(err, 'No fue posible actualizar los indicadores de resumen'));
    }
  }, [unidadNegocio]);

  const loadSyncStatus = useCallback(async () => {
    syncAbortRef.current?.abort();
    const controller = new AbortController();
    syncAbortRef.current = controller;
    setSyncError(null);
    try {
      const params = unidadNegocio ? `?unidad=${encodeURIComponent(unidadNegocio)}` : '';
      const res = await api.get(`/costos-margenes/sync-status${params}`, { signal: controller.signal });
      if (controller.signal.aborted || syncAbortRef.current !== controller) return;
      setSyncStatus(res.data);
    } catch (err) {
      if (controller.signal.aborted || syncAbortRef.current !== controller || isRequestCanceled(err)) return;
      console.error('Error cargando sync status:', err);
      setSyncError(formatApiError(err, 'No fue posible consultar el estado de sincronización'));
    }
  }, [unidadNegocio]);

  const buildProductosParams = useCallback((targetPage, targetPageSize, familiaOverride = null, exacta = false) => {
    const params = new URLSearchParams({
      page: targetPage.toString(),
      page_size: targetPageSize.toString(),
    });
    if (busquedaDebounced) params.append('busqueda', busquedaDebounced);
    if (unidadNegocio) params.append('unidad', unidadNegocio);
    const famTarget = familiaOverride !== null ? familiaOverride : familia;
    if (famTarget) params.append('familia', famTarget);
    if (exacta) params.append('familia_exacta', 'true');
    if (subfamilia && familiaOverride === null) params.append('subfamilia', subfamilia);
    if (soloConReceta) params.append('solo_con_receta', 'true');
    if (margenBajo && unidadNegocio) params.append('margen_bajo', 'true');
    if (incluirInactivos) params.append('incluir_inactivos', 'true');
    return params;
  }, [busquedaDebounced, unidadNegocio, familia, subfamilia, soloConReceta, margenBajo, incluirInactivos]);

  const loadFamiliaProductos = useCallback(async (famName, targetPage = 1, append = false) => {
    gruposAbortRef.current[famName]?.abort();
    const controller = new AbortController();
    gruposAbortRef.current[famName] = controller;

    setGruposProductos(prev => ({
      ...prev,
      [famName]: {
        items: append ? (prev[famName]?.items || []) : [],
        total: prev[famName]?.total || 0,
        page: targetPage,
        totalPages: prev[famName]?.totalPages || 1,
        loading: true,
        error: null,
      },
    }));

    try {
      const params = buildProductosParams(targetPage, pageSizeAgrupado, famName, true);
      const res = await api.get(`/costos-margenes/productos?${params}`, { signal: controller.signal });
      if (controller.signal.aborted || gruposAbortRef.current[famName] !== controller) return;
      const fetched = res.data.productos || [];
      if (res.data.configuracion_efectiva) {
        setConfiguracionEfectiva(res.data.configuracion_efectiva);
      }
      setGruposProductos(prev => {
        const existing = append ? (prev[famName]?.items || []) : [];
        return {
          ...prev,
          [famName]: {
            items: append ? existing.concat(fetched) : fetched,
            total: res.data.total || 0,
            page: res.data.page || targetPage,
            totalPages: res.data.total_pages || 1,
            loading: false,
            error: null,
          },
        };
      });
    } catch (err) {
      if (controller.signal.aborted || gruposAbortRef.current[famName] !== controller || isRequestCanceled(err)) return;
      setGruposProductos(prev => ({
        ...prev,
        [famName]: {
          ...(prev[famName] || { items: [], total: 0, page: targetPage, totalPages: 1 }),
          loading: false,
          error: formatApiError(err, `No fue posible cargar productos de ${famName}`),
        },
      }));
    }
  }, [buildProductosParams, pageSizeAgrupado]);

  const loadProductos = useCallback(async () => {
    productosAbortRef.current?.abort();
    if (usarAcordeonLazyFamilias) {
      setLoading(false);
      return;
    }

    const controller = new AbortController();
    productosAbortRef.current = controller;
    setProductos([]);
    setLoading(true);
    setError(null);

    try {
      const activePageSize = vistaAgrupada ? pageSizeAgrupado : pageSize;
      const params = buildProductosParams(page, activePageSize);
      const res = await api.get(`/costos-margenes/productos?${params}`, {
        signal: controller.signal,
      });

      if (controller.signal.aborted || productosAbortRef.current !== controller) return;
      setProductos(res.data.productos || []);
      setTotalProductos(res.data.total || 0);
      setTotalPages(res.data.total_pages || 1);
      setConfiguracionEfectiva(res.data.configuracion_efectiva || null);
    } catch (err) {
      if (controller.signal.aborted || productosAbortRef.current !== controller || isRequestCanceled(err)) return;
      setError(formatApiError(err, 'No fue posible cargar el listado de productos'));
    } finally {
      if (productosAbortRef.current === controller) {
        setLoading(false);
      }
    }
  }, [usarAcordeonLazyFamilias, vistaAgrupada, page, pageSize, pageSizeAgrupado, buildProductosParams]);

  useEffect(() => {
    loadResumen();
    loadSyncStatus();
  }, [loadResumen, loadSyncStatus]);

  useEffect(() => {
    loadProductos();
  }, [loadProductos]);

  const handleSearch = (e) => {
    setBusqueda(e.target.value);
    setPage(1);
  };
  
  const sortListaProductos = useCallback((lista) => {
    if (!lista || !sortConfig.key) return lista || [];
    return [...lista].sort((a, b) => {
      let aVal = a[sortConfig.key];
      let bVal = b[sortConfig.key];

      if (typeof aVal === 'string') {
        aVal = (aVal || '').toLowerCase();
        bVal = (bVal || '').toLowerCase();
      }

      if (aVal === null || aVal === undefined) aVal = sortConfig.key.includes('margen') || sortConfig.key.includes('costo') || sortConfig.key.includes('precio') ? -Infinity : '';
      if (bVal === null || bVal === undefined) bVal = sortConfig.key.includes('margen') || sortConfig.key.includes('costo') || sortConfig.key.includes('precio') ? -Infinity : '';

      if (aVal < bVal) return sortConfig.direction === 'asc' ? -1 : 1;
      if (aVal > bVal) return sortConfig.direction === 'asc' ? 1 : -1;
      return 0;
    });
  }, [sortConfig]);

  // Agrupar productos por familia (servidor-lazy o página actual)
  const productosAgrupados = useMemo(() => {
    if (!vistaAgrupada) return null;

    if (usarAcordeonLazyFamilias) {
      return (familias || []).map((f) => {
        const famName = f.familia || 'Sin clasificar';
        const grupo = gruposProductos[famName];
        return {
          familia: famName,
          totalCount: Number(f.total_productos || 0),
          items: sortListaProductos(grupo?.items || []),
          loading: Boolean(grupo?.loading),
          error: grupo?.error || null,
          page: grupo?.page || 1,
          totalPages: grupo?.totalPages || 1,
          lazy: true,
        };
      });
    }

    const productosOrdenados = sortListaProductos(productos);
    const grupos = {};
    productosOrdenados.forEach(p => {
      const fam = p.familia || 'Sin clasificar';
      if (!grupos[fam]) {
        grupos[fam] = [];
      }
      grupos[fam].push(p);
    });

    return Object.entries(grupos)
      .sort((a, b) => a[0].localeCompare(b[0]))
      .map(([famName, prods]) => ({
        familia: famName,
        totalCount: prods.length,
        items: prods,
        loading: false,
        error: null,
        page: 1,
        totalPages: 1,
        lazy: false,
      }));
  }, [productos, vistaAgrupada, usarAcordeonLazyFamilias, familias, gruposProductos, sortListaProductos]);

  const productosVisiblesExport = useMemo(() => {
    if (usarAcordeonLazyFamilias) {
      return Object.values(gruposProductos).flatMap((g) => g?.items || []);
    }
    return sortedProductos || [];
  }, [usarAcordeonLazyFamilias, gruposProductos, sortedProductos]);

  const toggleFamilia = (fam) => {
    const isExpanding = !familiasExpandidas.has(fam);
    setFamiliasExpandidas(prev => {
      const next = new Set(prev);
      if (next.has(fam)) {
        next.delete(fam);
      } else {
        next.add(fam);
      }
      return next;
    });
    if (isExpanding && usarAcordeonLazyFamilias && !gruposProductos[fam]) {
      loadFamiliaProductos(fam, 1, false);
    }
  };
  
  return (
    <div className="space-y-6">
      {/* Tarjetas de Resumen — siempre visibles incluso si falla otra sección */}
      <div className="space-y-2" data-testid="costos-kpi-resumen">
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
          <SummaryCard
            title="Total Productos"
            value={resumen?.total_productos != null ? resumen.total_productos.toLocaleString() : '-'}
            icon={Package}
            color="blue"
          />
          <SummaryCard
            title="Con Receta"
            value={resumen?.productos_con_receta != null ? resumen.productos_con_receta.toLocaleString() : '-'}
            icon={List}
            color="green"
            subtitle={resumen ? `${resumen.total_productos > 0 ? ((resumen.productos_con_receta / resumen.total_productos) * 100).toFixed(1) : '0.0'}% del total` : ''}
          />
          <SummaryCard
            title="Total Recetas"
            value={resumen?.total_recetas != null ? resumen.total_recetas.toLocaleString() : '-'}
            icon={BarChart2}
            color="purple"
          />
          <SummaryCard
            title="Total Insumos"
            value={resumen?.total_insumos != null ? resumen.total_insumos.toLocaleString() : '-'}
            icon={Database}
            color="orange"
          />
        </div>
        {resumenError && (
          <div className="bg-amber-50 border border-amber-200 rounded-lg px-3 py-2 text-xs text-amber-800 flex items-center justify-between gap-2" data-testid="resumen-error-banner">
            <span><AlertTriangle className="w-3.5 h-3.5 inline mr-1" />{resumenError}</span>
            <button type="button" onClick={loadResumen} className="underline font-medium hover:text-amber-950">
              Reintentar KPIs
            </button>
          </div>
        )}
      </div>

      {/* Sync Status */}
      <div className="flex justify-end">
        <div className="bg-white rounded-lg shadow-sm border p-3">
          <div className="text-xs text-gray-500 mb-1">Estado de Sincronización</div>
          {syncStatus || syncError ? (
            <SyncStatusBadge
              status={syncStatus?.estado}
              lastSync={syncStatus?.fecha_ultima_sincronizacion}
              syncRunId={syncStatus?.ultimo_sync_run_id}
              fechaOrigenDato={syncStatus?.fecha_origen_dato}
              antiguedadHoras={syncStatus?.antiguedad_horas}
              antiguedadDias={syncStatus?.antiguedad_dias}
              costoDesactualizado={syncStatus?.costo_desactualizado}
              advertenciaFrescura={syncStatus?.advertencia_frescura}
              procesosFrescura={syncStatus?.procesos_frescura || []}
              errores={syncStatus?.errores || []}
              error={syncError}
              onRetry={loadSyncStatus}
            />
          ) : (
            <span className="text-gray-400 text-sm">Cargando...</span>
          )}
        </div>
      </div>
      
      {/* Filtros */}
      <div className="bg-white rounded-lg shadow-sm border p-4">
        <div className="flex flex-wrap gap-4 items-center">
          <div className="relative flex-1 min-w-[200px]">
            <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 w-4 h-4 text-gray-400" />
            <input
              type="text"
              placeholder="Buscar producto..."
              value={busqueda}
              onChange={handleSearch}
              className="w-full pl-10 pr-4 py-2 border rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500"
              data-testid="search-productos"
            />
          </div>
          
          {/* Filtro por Unidad de Negocio — CANÓNICO (Corporate Filters) */}
          <div className="min-w-[200px]" data-testid="filtro-unidad">
            <CorporateFilterSelect
              filterKey="unidades_negocio"
              placeholder="Todas las unidades"
            />
          </div>
          
          {/* Filtro por Familia */}
          <select
            value={familia}
            onChange={(e) => { setFamilia(e.target.value); setSubfamilia(''); setPage(1); }}
            className="border rounded-lg px-3 py-2 focus:outline-none focus:ring-2 focus:ring-blue-500 min-w-[180px]"
            data-testid="filtro-familia"
          >
            <option value="">Todas las familias</option>
            {familias.map(f => (
              <option key={f.familia} value={f.familia}>{f.familia} ({f.total_productos})</option>
            ))}
          </select>
          
          {/* Filtro por Subfamilia (solo si hay familia seleccionada) */}
          {subfamilias.length > 0 && (
            <select
              value={subfamilia}
              onChange={(e) => { setSubfamilia(e.target.value); setPage(1); }}
              className="border rounded-lg px-3 py-2 focus:outline-none focus:ring-2 focus:ring-blue-500 min-w-[180px]"
              data-testid="filtro-subfamilia"
            >
              <option value="">Todas las subfamilias</option>
              {subfamilias.map(sf => (
                <option key={sf.subfamilia} value={sf.subfamilia}>{sf.subfamilia} ({sf.total_productos})</option>
              ))}
            </select>
          )}
          
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={soloConReceta}
              onChange={(e) => { setSoloConReceta(e.target.checked); setPage(1); }}
              className="rounded border-gray-300 text-blue-600 focus:ring-blue-500"
            />
            <span className="text-sm text-gray-600">Solo con receta</span>
          </label>
          
          <label
            className={`flex items-center gap-2 ${unidadNegocio ? 'cursor-pointer' : 'cursor-not-allowed opacity-60'}`}
            title={unidadNegocio ? 'Filtrar productos con margen inferior al esperado' : 'Seleccione una unidad de negocio para filtrar por margen bajo'}
          >
            <input
              type="checkbox"
              checked={margenBajo && Boolean(unidadNegocio)}
              disabled={!unidadNegocio}
              onChange={(e) => { setMargenBajo(e.target.checked); setPage(1); }}
              className="rounded border-gray-300 text-blue-600 focus:ring-blue-500 disabled:opacity-50"
            />
            <span className="text-sm text-gray-600 flex items-center gap-1">
              Margen bajo
              {configuracionEfectiva?.margen_minimo_porcentaje != null && (
                <span className="text-xs text-gray-500">
                  (ref. {Number(configuracionEfectiva.margen_minimo_porcentaje).toFixed(2)}%)
                </span>
              )}
            </span>
          </label>
          
          {/* BUG-COSTOS-001: Checkbox para mostrar inactivos */}
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={incluirInactivos}
              onChange={(e) => { setIncluirInactivos(e.target.checked); setPage(1); }}
              className="rounded border-gray-300 text-orange-600 focus:ring-orange-500"
            />
            <span className="text-sm text-gray-500">Incluir inactivos/baja</span>
          </label>
          
          {/* Toggle vista agrupada */}
          <button
            type="button"
            onClick={() => { setVistaAgrupada(prev => !prev); setPage(1); }}
            className={`px-3 py-2 border rounded-lg flex items-center gap-2 transition-colors ${
              vistaAgrupada ? 'bg-blue-100 border-blue-300 text-blue-700' : 'hover:bg-gray-100'
            }`}
            title={vistaAgrupada ? 'Cambiar a vista lista plana' : 'Agrupar por familia'}
            data-testid="toggle-vista-agrupada"
          >
            <Layers className="w-4 h-4" />
            <span className="text-sm hidden sm:inline">
              {vistaAgrupada ? 'Agrupado' : 'Agrupar'}
            </span>
          </button>

          <button
            type="button"
            onClick={() => {
              loadResumen();
              loadSyncStatus();
              loadFamilias();
              if (!usarAcordeonLazyFamilias) {
                loadProductos();
              } else {
                familiasExpandidas.forEach((fam) => loadFamiliaProductos(fam, 1, false));
              }
            }}
            className="p-2 border rounded-lg hover:bg-gray-100"
            title="Actualizar"
          >
            <RefreshCw className="w-4 h-4" />
          </button>

          <ExportacionPorUnidad key={unidadNegocio} unidad={unidadNegocio}>
          <ExportButtons
            filename="costos_margenes"
            title="Costos y Márgenes por Producto"
            testid="costos-export"
            columns={[
              { key: 'producto', label: 'Producto' },
              { key: 'codigo', label: 'Código' },
              { key: 'sistema', label: 'Sistema' },
              { key: 'familia', label: 'Familia' },
              { key: 'precio_venta', label: 'Precio Venta' },
              { key: 'costo_receta', label: 'Costo Receta' },
              { key: 'margen_pesos', label: 'Margen $' },
              { key: 'margen_porcentaje', label: 'Margen %' },
            ]}
            rows={(productosVisiblesExport || []).map(p => ({
              producto: p.nombre,
              codigo: p.id_producto_origen || '',
              sistema: p.sistema_origen === 'SOFTRESTAURANT_PRO' ? 'SR' : 'MPRO',
              familia: p.familia || 'Sin clasificar',
              precio_venta: Number(p.precio_venta) || 0,
              costo_receta: Number(p.costo_receta) || 0,
              margen_pesos: p.margen_pesos != null ? Number(p.margen_pesos) : '',
              margen_porcentaje: p.margen_porcentaje != null ? Number(p.margen_porcentaje) : '',
            }))}
          />
          </ExportacionPorUnidad>
        </div>
      </div>

      <AlertasRentabilidad key={JSON.stringify([unidadNegocio, soloConReceta])} unidad={unidadNegocio} soloConReceta={soloConReceta} />
      {/* Tabla de Productos */}
      <div className="bg-white rounded-lg shadow-sm border overflow-hidden">
        {(loading || (usarAcordeonLazyFamilias && loadingFamilias)) ? (
          <div className="flex justify-center items-center py-12">
            <RefreshCw className="w-8 h-8 animate-spin text-blue-500" />
            <span className="ml-2 text-gray-500">Cargando productos...</span>
          </div>
        ) : error ? (
          <div className="p-4 bg-red-50 text-red-700 flex flex-wrap items-center justify-between gap-2" data-testid="productos-error-banner">
            <div>
              <AlertCircle className="w-5 h-5 inline mr-2" />
              Error: {error}
            </div>
            <button
              type="button"
              onClick={() => (usarAcordeonLazyFamilias ? loadFamilias() : loadProductos())}
              className="px-3 py-1 bg-white border border-red-300 rounded text-xs font-medium hover:bg-red-100"
            >
              Reintentar
            </button>
          </div>
        ) : vistaAgrupada && productosAgrupados ? (
          /* Vista agrupada por familia (eficiente, sin bucle exhaustivo de páginas) */
          <div className="divide-y">
            {productosAgrupados.length === 0 ? (
              <div className="p-8 text-center text-gray-500">
                No se encontraron familias con los filtros actuales
              </div>
            ) : (
              productosAgrupados.map((grupo) => (
                <div key={grupo.familia}>
                  <button
                    type="button"
                    onClick={() => toggleFamilia(grupo.familia)}
                    className="w-full px-4 py-3 flex items-center justify-between bg-gray-50 hover:bg-gray-100 transition-colors"
                    data-testid={`grupo-familia-${grupo.familia}`}
                  >
                    <div className="flex items-center gap-2">
                      {familiasExpandidas.has(grupo.familia) ? (
                        <ChevronUp className="w-5 h-5 text-gray-500" />
                      ) : (
                        <ChevronDown className="w-5 h-5 text-gray-500" />
                      )}
                      <span className="font-semibold text-gray-800">{grupo.familia}</span>
                      <span className="text-sm text-gray-500">({grupo.totalCount} productos)</span>
                    </div>
                  </button>

                  {familiasExpandidas.has(grupo.familia) && (
                    <div className="overflow-x-auto">
                      {grupo.loading && grupo.items.length === 0 ? (
                        <div className="flex items-center justify-center py-6 text-sm text-gray-500">
                          <RefreshCw className="w-4 h-4 animate-spin mr-2 text-blue-500" />
                          Cargando productos de {grupo.familia}...
                        </div>
                      ) : grupo.error ? (
                        <div className="p-3 bg-red-50 text-red-700 text-sm flex items-center justify-between">
                          <span>{grupo.error}</span>
                          <button
                            type="button"
                            onClick={() => loadFamiliaProductos(grupo.familia, 1, false)}
                            className="underline text-xs font-medium"
                          >
                            Reintentar
                          </button>
                        </div>
                      ) : (
                        <>
                          <table className="w-full text-sm">
                            <thead className="bg-gray-100 text-gray-700">
                              <tr>
                                <th
                                  className="p-3 text-left cursor-pointer hover:bg-gray-200 select-none"
                                  onClick={() => handleSort('nombre')}
                                >
                                  <div className="flex items-center gap-1">
                                    Producto <SortIcon columnKey="nombre" />
                                  </div>
                                </th>
                                <th className="p-3 text-left">Unidad</th>
                                <th
                                  className="p-3 text-right cursor-pointer hover:bg-gray-200 select-none"
                                  onClick={() => handleSort('precio_venta')}
                                >
                                  <div className="flex items-center justify-end gap-1">
                                    Precio Venta <SortIcon columnKey="precio_venta" />
                                  </div>
                                </th>
                                <th
                                  className="p-3 text-right cursor-pointer hover:bg-gray-200 select-none"
                                  onClick={() => handleSort('costo_receta')}
                                >
                                  <div className="flex items-center justify-end gap-1">
                                    Costo Receta <SortIcon columnKey="costo_receta" />
                                  </div>
                                </th>
                                <th
                                  className="p-3 text-right cursor-pointer hover:bg-gray-200 select-none"
                                  onClick={() => handleSort('margen_pesos')}
                                >
                                  <div className="flex items-center justify-end gap-1">
                                    Margen $ <SortIcon columnKey="margen_pesos" />
                                  </div>
                                </th>
                                <th
                                  className="p-3 text-right cursor-pointer hover:bg-gray-200 select-none"
                                  onClick={() => handleSort('margen_porcentaje')}
                                >
                                  <div className="flex items-center justify-end gap-1">
                                    Margen % <SortIcon columnKey="margen_porcentaje" />
                                  </div>
                                </th>
                                <th className="p-3 text-center">Receta</th>
                                <th className="p-3 text-center">Acciones</th>
                              </tr>
                            </thead>
                            <tbody>
                              {grupo.items.map((prod) => (
                                <tr key={prod.producto_id} className="border-b hover:bg-gray-50">
                                  <td className="p-3">
                                    <div className="flex items-center gap-2">
                                      <div>
                                        <div className="font-medium text-gray-800">{prod.nombre}</div>
                                        <div className="text-xs text-gray-400">{prod.id_producto_origen}</div>
                                      </div>
                                      {/* BUG-COSTOS-001-R2: Badges de estado */}
                                      {prod.activo === false && (
                                        <span className="text-xs px-1.5 py-0.5 bg-red-100 text-red-700 rounded" title="Producto suspendido/baja">
                                          {prod.sistema_origen === 'SOFTRESTAURANT_PRO' ? 'SUSPENDIDO' : 'BAJA'}
                                        </span>
                                      )}
                                      {prod.activo !== false && (prod.precio_venta === 0 || prod.precio_venta === null) && (
                                        <span className="text-xs px-1.5 py-0.5 bg-yellow-100 text-yellow-700 rounded" title="Producto activo sin precio configurado">
                                          Precio $0
                                        </span>
                                      )}
                                    </div>
                                  </td>
                                  <td className="p-3">
                                    <span className={`text-xs px-2 py-1 rounded ${
                                      prod.sistema_origen === 'SOFTRESTAURANT_PRO'
                                        ? 'bg-blue-100 text-blue-700'
                                        : 'bg-purple-100 text-purple-700'
                                    }`}>
                                      {prod.sistema_origen === 'SOFTRESTAURANT_PRO' ? 'SR' : 'MPRO'}
                                    </span>
                                  </td>
                                  <td className="p-3 text-right font-mono">{formatCurrency(prod.precio_venta)}</td>
                                  <td className="p-3 text-right font-mono">
                                    {prod.tiene_receta && Number(prod.costo_receta || 0) <= 0 ? (
                                      <span className="text-red-600 font-semibold" title="Receta registrada sin costo calculado">
                                        {formatCurrency(prod.costo_receta)}
                                      </span>
                                    ) : (
                                      formatCurrency(prod.costo_receta)
                                    )}
                                  </td>
                                  <td className="p-3 text-right font-mono">
                                    {prod.margen_pesos != null ? (
                                      <span className={prod.margen_pesos < 0 ? 'text-red-600' : 'text-green-600'}>
                                        {formatCurrency(prod.margen_pesos)}
                                      </span>
                                    ) : <span className="text-gray-400">Sin dato</span>}
                                  </td>
                                  <td className="p-3 text-right">
                                    {prod.margen_porcentaje != null ? (
                                      <span className={
                                        getMarginStatus(prod.margen_porcentaje, prod.margen_efectivo) === 'BAJO'
                                          ? 'text-red-600 font-medium'
                                          : getMarginStatus(prod.margen_porcentaje, prod.margen_efectivo) === 'CUMPLE'
                                            ? 'text-green-600'
                                            : 'text-gray-500'
                                      }>
                                        {formatPercent(prod.margen_porcentaje)}
                                      </span>
                                    ) : <span className="text-gray-400">Sin dato</span>}
                                  </td>
                                  <td className="p-3 text-center">
                                    {prod.tiene_receta ? (
                                      Number(prod.costo_receta || 0) <= 0 ? (
                                        <span className="inline-flex items-center justify-center rounded bg-red-100 px-2 py-1 text-xs font-semibold text-red-700" title="Receta registrada sin costo calculado">
                                          Receta sin costo ({prod.numero_insumos})
                                        </span>
                                      ) : (
                                        <span className="text-green-600">
                                          <CheckCircle className="w-4 h-4 inline" />
                                          <span className="ml-1 text-xs">{prod.numero_insumos}</span>
                                        </span>
                                      )
                                    ) : <span className="text-gray-400">-</span>}
                                  </td>
                                  <td className="p-3">
                                    <div className="flex justify-center gap-1">
                                      <button
                                        onClick={() => setRecetaModal({ open: true, productoId: prod.producto_id, serverId: prod.server_id })}
                                        disabled={!prod.tiene_receta}
                                        className={`p-1 rounded ${prod.tiene_receta ? 'hover:bg-blue-100 text-blue-600' : 'text-gray-300 cursor-not-allowed'}`}
                                        title="Ver receta"
                                      >
                                        <Eye className="w-4 h-4" />
                                      </button>
                                      <button
                                        onClick={() => setInsumosModal({ open: true, productoId: prod.producto_id, serverId: prod.server_id })}
                                        disabled={!prod.tiene_receta}
                                        className={`p-1 rounded ${prod.tiene_receta ? 'hover:bg-green-100 text-green-600' : 'text-gray-300 cursor-not-allowed'}`}
                                        title="Ver insumos"
                                      >
                                        <List className="w-4 h-4" />
                                      </button>
                                      <button
                                        onClick={() => onSimularPrecio(prod)}
                                        className="p-1 rounded hover:bg-yellow-100 text-yellow-600"
                                        title="Simular precio"
                                      >
                                        <Calculator className="w-4 h-4" />
                                      </button>
                                    </div>
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                          {grupo.lazy && grupo.page < grupo.totalPages && (
                            <div className="p-3 bg-gray-50 border-t flex items-center justify-between text-xs text-gray-600">
                              <span>
                                Mostrando {grupo.items.length} de {grupo.totalCount} productos en {grupo.familia}
                              </span>
                              <button
                                type="button"
                                disabled={grupo.loading}
                                onClick={() => loadFamiliaProductos(grupo.familia, grupo.page + 1, true)}
                                className="px-3 py-1 bg-white border rounded hover:bg-gray-100 disabled:opacity-50"
                              >
                                {grupo.loading ? 'Cargando...' : 'Cargar más'}
                              </button>
                            </div>
                          )}
                        </>
                      )}
                    </div>
                  )}
                </div>
              ))
            )}
            {!usarAcordeonLazyFamilias && totalPages > 1 && (
              <div className="p-4 bg-gray-50 flex justify-between items-center">
                <div className="text-sm text-gray-500">
                  Mostrando {productos.length} de {totalProductos.toLocaleString()} productos
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setPage(p => Math.max(1, p - 1))}
                    disabled={page === 1}
                    className="p-2 border rounded hover:bg-gray-100 disabled:opacity-50"
                  >
                    <ChevronLeft className="w-4 h-4" />
                  </button>
                  <span className="text-sm text-gray-600">
                    Página {page} de {totalPages}
                  </span>
                  <button
                    type="button"
                    onClick={() => setPage(p => Math.min(totalPages, p + 1))}
                    disabled={page === totalPages}
                    className="p-2 border rounded hover:bg-gray-100 disabled:opacity-50"
                  >
                    <ChevronRight className="w-4 h-4" />
                  </button>
                </div>
              </div>
            )}
          </div>
        ) : (
          /* Vista lista (original) */
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="bg-gray-100 text-gray-700">
                  <tr>
                    <th 
                      className="p-3 text-left cursor-pointer hover:bg-gray-200 select-none"
                      onClick={() => handleSort('nombre')}
                    >
                      <div className="flex items-center gap-1">
                        Producto <SortIcon columnKey="nombre" />
                      </div>
                    </th>
                    <th className="p-3 text-left">Unidad</th>
                    <th 
                      className="p-3 text-left cursor-pointer hover:bg-gray-200 select-none"
                      onClick={() => handleSort('familia')}
                    >
                      <div className="flex items-center gap-1">
                        Familia <SortIcon columnKey="familia" />
                      </div>
                    </th>
                    <th 
                      className="p-3 text-right cursor-pointer hover:bg-gray-200 select-none"
                      onClick={() => handleSort('precio_venta')}
                    >
                      <div className="flex items-center justify-end gap-1">
                        Precio Venta <SortIcon columnKey="precio_venta" />
                      </div>
                    </th>
                    <th 
                      className="p-3 text-right cursor-pointer hover:bg-gray-200 select-none"
                      onClick={() => handleSort('costo_receta')}
                    >
                      <div className="flex items-center justify-end gap-1">
                        Costo Receta <SortIcon columnKey="costo_receta" />
                      </div>
                    </th>
                    <th 
                      className="p-3 text-right cursor-pointer hover:bg-gray-200 select-none"
                      onClick={() => handleSort('margen_pesos')}
                    >
                      <div className="flex items-center justify-end gap-1">
                        Margen $ <SortIcon columnKey="margen_pesos" />
                      </div>
                    </th>
                    <th 
                      className="p-3 text-right cursor-pointer hover:bg-gray-200 select-none"
                      onClick={() => handleSort('margen_porcentaje')}
                    >
                      <div className="flex items-center justify-end gap-1">
                        Margen % <SortIcon columnKey="margen_porcentaje" />
                      </div>
                    </th>
                    <th className="p-3 text-center">Receta</th>
                    <th className="p-3 text-center">Acciones</th>
                  </tr>
                </thead>
                <tbody>
                  {sortedProductos.length === 0 ? (
                    <tr>
                      <td colSpan="9" className="p-8 text-center text-gray-500">
                        No se encontraron productos con los filtros actuales
                      </td>
                    </tr>
                  ) : (
                    sortedProductos.map((prod) => (
                      <tr key={prod.producto_id} className="border-b hover:bg-gray-50" data-testid={`producto-row-${prod.producto_id}`}>
                        <td className="p-3">
                          <div className="flex items-center gap-2">
                            <div>
                              <div className="font-medium text-gray-800">{prod.nombre}</div>
                              <div className="text-xs text-gray-400">{prod.id_producto_origen}</div>
                            </div>
                            {/* BUG-COSTOS-001-R2: Badges de estado */}
                            {prod.activo === false && (
                              <span className="text-xs px-1.5 py-0.5 bg-red-100 text-red-700 rounded" title="Producto suspendido/baja">
                                {prod.sistema_origen === 'SOFTRESTAURANT_PRO' ? 'SUSPENDIDO' : 'BAJA'}
                              </span>
                            )}
                            {prod.activo !== false && (prod.precio_venta === 0 || prod.precio_venta === null) && (
                              <span className="text-xs px-1.5 py-0.5 bg-yellow-100 text-yellow-700 rounded" title="Producto activo sin precio configurado">
                                Precio $0
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="p-3">
                          <span className={`text-xs px-2 py-1 rounded ${
                            prod.sistema_origen === 'SOFTRESTAURANT_PRO'
                              ? 'bg-blue-100 text-blue-700'
                              : 'bg-purple-100 text-purple-700'
                          }`}>
                            {prod.sistema_origen === 'SOFTRESTAURANT_PRO' ? 'SR' : 'MPRO'}
                          </span>
                        </td>
                        <td className="p-3 text-gray-600 text-xs">
                          {prod.familia || 'Sin clasificar'}
                        </td>
                        <td className="p-3 text-right font-mono">
                          {formatCurrency(prod.precio_venta)}
                        </td>
                        <td className="p-3 text-right font-mono">
                          {prod.tiene_receta && Number(prod.costo_receta || 0) <= 0 ? (
                            <span className="text-red-600 font-semibold" title="Receta registrada sin costo calculado">
                              {formatCurrency(prod.costo_receta)}
                            </span>
                          ) : (
                            formatCurrency(prod.costo_receta)
                          )}
                        </td>
                        <td className="p-3 text-right font-mono">
                          {prod.margen_pesos != null ? (
                            <span className={prod.margen_pesos < 0 ? 'text-red-600' : 'text-green-600'}>
                              {formatCurrency(prod.margen_pesos)}
                            </span>
                          ) : (
                            <span className="text-gray-400">Sin dato</span>
                          )}
                        </td>
                        <td className="p-3 text-right">
                          {prod.margen_porcentaje != null ? (
                            <div className="flex items-center justify-end gap-1">
                              {getMarginStatus(prod.margen_porcentaje, prod.margen_efectivo) === 'BAJO' ? (
                                <TrendingDown className="w-4 h-4 text-red-500" />
                              ) : getMarginStatus(prod.margen_porcentaje, prod.margen_efectivo) === 'CUMPLE' ? (
                                <TrendingUp className="w-4 h-4 text-green-500" />
                              ) : null}
                              <span className={
                                getMarginStatus(prod.margen_porcentaje, prod.margen_efectivo) === 'BAJO'
                                  ? 'text-red-600 font-medium'
                                  : getMarginStatus(prod.margen_porcentaje, prod.margen_efectivo) === 'CUMPLE'
                                    ? 'text-green-600'
                                    : 'text-gray-500'
                              }>
                                {formatPercent(prod.margen_porcentaje)}
                              </span>
                            </div>
                          ) : (
                            <span className="text-gray-400">Sin dato</span>
                          )}
                        </td>
                        <td className="p-3 text-center">
                          {prod.tiene_receta ? (
                            Number(prod.costo_receta || 0) <= 0 ? (
                              <span className="inline-flex items-center justify-center rounded bg-red-100 px-2 py-1 text-xs font-semibold text-red-700" title="Receta registrada sin costo calculado">
                                Receta sin costo ({prod.numero_insumos})
                              </span>
                            ) : (
                              <span className="text-green-600">
                                <CheckCircle className="w-4 h-4 inline" />
                                <span className="ml-1 text-xs">{prod.numero_insumos}</span>
                              </span>
                            )
                          ) : (
                            <span className="text-gray-400">-</span>
                          )}
                        </td>
                        <td className="p-3">
                          <div className="flex justify-center gap-1">
                            <button
                              onClick={() => setRecetaModal({ open: true, productoId: prod.producto_id, serverId: prod.server_id })}
                              disabled={!prod.tiene_receta}
                              className={`p-1 rounded ${
                                prod.tiene_receta 
                                  ? 'hover:bg-blue-100 text-blue-600' 
                                  : 'text-gray-300 cursor-not-allowed'
                              }`}
                              title="Ver receta"
                            >
                              <Eye className="w-4 h-4" />
                            </button>
                            <button
                              onClick={() => setInsumosModal({ open: true, productoId: prod.producto_id, serverId: prod.server_id })}
                              disabled={!prod.tiene_receta}
                              className={`p-1 rounded ${
                                prod.tiene_receta 
                                  ? 'hover:bg-green-100 text-green-600' 
                                  : 'text-gray-300 cursor-not-allowed'
                              }`}
                              title="Ver insumos"
                            >
                              <List className="w-4 h-4" />
                            </button>
                            <button
                              onClick={() => onSimularPrecio(prod)}
                              className="p-1 rounded hover:bg-yellow-100 text-yellow-600"
                              title="Simular precio"
                              data-testid={`btn-simular-${prod.producto_id}`}
                            >
                              <Calculator className="w-4 h-4" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
            
            {/* Paginación */}
            <div className="p-4 border-t bg-gray-50 flex justify-between items-center">
              <div className="text-sm text-gray-500">
                Mostrando {productos.length} de {totalProductos.toLocaleString()} productos
              </div>
              <div className="flex items-center gap-2">
                <button
                  onClick={() => setPage(p => Math.max(1, p - 1))}
                  disabled={page === 1}
                  className="p-2 border rounded hover:bg-gray-100 disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <ChevronLeft className="w-4 h-4" />
                </button>
                <span className="text-sm text-gray-600">
                  Página {page} de {totalPages}
                </span>
                <button
                  onClick={() => setPage(p => Math.min(totalPages, p + 1))}
                  disabled={page === totalPages}
                  className="p-2 border rounded hover:bg-gray-100 disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <ChevronRight className="w-4 h-4" />
                </button>
              </div>
            </div>
          </>
        )}
      </div>
      
      {/* Source Type Footer */}
      <div className="text-xs text-gray-400 text-right">
        Fuente: {resumen?.source_type || 'EDARSAHUB_SQL'} | 
        Sync ID: {resumen?.sync_run_id?.substring(0, 30) || '-'}...
      </div>
      
      {/* Modales */}
      <RecetaModal
        isOpen={recetaModal.open}
        onClose={() => setRecetaModal({ open: false, productoId: null, serverId: null })}
        productoId={recetaModal.productoId}
        serverId={recetaModal.serverId}
        unidad={unidadNegocio}
      />
      
      <InsumosModal
        isOpen={insumosModal.open}
        onClose={() => setInsumosModal({ open: false, productoId: null, serverId: null })}
        productoId={insumosModal.productoId}
        serverId={insumosModal.serverId}
        unidad={unidadNegocio}
      />
    </div>
  );
};

// ==================== TAB PRECIOS SUGERIDOS (FASE 1C-3G-F) ====================

const FuenteBadge = ({ fuente }) => {
  const config = {
    'VINOS_RANGOS': { bg: 'bg-amber-100', text: 'text-amber-700', label: 'Vinos Rangos' },
    'COSTO_MARGEN': { bg: 'bg-blue-100', text: 'text-blue-700', label: 'Costo/Margen' },
    'IA_COMPETENCIA': { bg: 'bg-purple-100', text: 'text-purple-700', label: 'IA Competencia' },
    'MARGEN_OBJETIVO': { bg: 'bg-green-100', text: 'text-green-700', label: 'Margen Obj.' },
    'SIN_DATOS': { bg: 'bg-gray-100', text: 'text-gray-500', label: 'Sin datos' }
  };
  const c = config[fuente] || config['SIN_DATOS'];
  return (
    <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${c.bg} ${c.text}`}>
      {c.label}
    </span>
  );
};

const EstadoBadge = ({ estado }) => {
  const config = {
    'DENTRO_RANGO': { bg: 'bg-green-100', text: 'text-green-700', icon: Check },
    'FUERA_RANGO': { bg: 'bg-red-100', text: 'text-red-700', icon: AlertTriangle },
    'REQUIERE_REVISION': { bg: 'bg-yellow-100', text: 'text-yellow-700', icon: AlertCircle },
    'SIN_DATOS': { bg: 'bg-gray-100', text: 'text-gray-500', icon: Minus },
    'PRECIO_NEGATIVO': { bg: 'bg-red-100', text: 'text-red-700', icon: XCircle }
  };
  const c = config[estado] || config['SIN_DATOS'];
  const Icon = c.icon;
  return (
    <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium ${c.bg} ${c.text}`}>
      <Icon className="w-3 h-3" />
      {estado?.replace(/_/g, ' ')}
    </span>
  );
};

const DiferenciaBadge = ({ diferencia }) => {
  if (diferencia === null || diferencia === undefined) return <span className="text-gray-400">-</span>;
  const isPositive = diferencia > 0;
  const isNegative = diferencia < 0;
  const Icon = isPositive ? ArrowUpRight : isNegative ? ArrowDownRight : Minus;
  const color = isPositive ? 'text-green-600' : isNegative ? 'text-red-600' : 'text-gray-500';
  return (
    <span className={`inline-flex items-center gap-0.5 font-medium ${color}`}>
      <Icon className="w-3 h-3" />
      {Math.abs(diferencia).toFixed(1)}%
    </span>
  );
};

const TabPreciosSugeridos = () => {
  const [productos, setProductos] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [page, setPage] = useState(1);
  const [pageSize] = useState(30);
  const [total, setTotal] = useState(0);
  const [totalPages, setTotalPages] = useState(1);
  const [search, setSearch] = useState('');
  const [filters, setFilters] = useState({
    soloVinos: false,
    soloFueraRango: false,
    soloRequiereRevision: false,
    fuente: '',
    incluirInactivos: false // BUG-COSTOS-001
  });
  const [detalleModal, setDetalleModal] = useState({ open: false, producto: null });
  
  // Vista agrupada por familia
  const [vistaAgrupada, setVistaAgrupada] = useState(false);
  const [familiasExpandidas, setFamiliasExpandidas] = useState(new Set());

  // CANÓNICO: unidad seleccionada desde Corporate Filters (fuente única)
  const { selected: corpSel } = useCorporateFilters();
  const unidadNegocio = corpSel?.unidades_negocio || '';

  const fetchProductos = useCallback(async () => {
    if (!unidadNegocio) {
      setProductos([]);
      setTotal(0);
      setTotalPages(1);
      setError('Seleccione una unidad de negocio para consultar precios sugeridos');
      setLoading(false);
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const params = new URLSearchParams({
        page: vistaAgrupada ? '1' : page.toString(),
        page_size: vistaAgrupada ? '500' : pageSize.toString(),
        unidad: unidadNegocio,
      });
      if (search) params.append('search', search);
      if (filters.soloVinos) params.append('solo_vinos', 'true');
      if (filters.soloFueraRango) params.append('solo_fuera_rango', 'true');
      if (filters.soloRequiereRevision) params.append('solo_requiere_revision', 'true');
      if (filters.fuente) params.append('fuente', filters.fuente);
      if (filters.incluirInactivos) params.append('incluir_inactivos', 'true'); // BUG-COSTOS-001
      
      const res = await api.get(`/comercial/pricing/precios-sugeridos?${params}`);
      setProductos(res.data.productos || []);
      setTotal(res.data.total || 0);
      setTotalPages(vistaAgrupada ? 1 : (res.data.total_pages || 1));
    } catch (err) {
      const detail = err.response?.data?.detail;
      const msg = typeof detail === 'object' && detail !== null
        ? (detail.mensaje || detail.message || detail.error || JSON.stringify(detail))
        : (detail || err.message);
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, search, filters, vistaAgrupada, unidadNegocio]);

  useEffect(() => {
    fetchProductos();
  }, [fetchProductos]);
  
  // Agrupar productos por familia
  const productosAgrupados = useMemo(() => {
    if (!vistaAgrupada || !productos.length) return null;
    
    const grupos = {};
    productos.forEach(p => {
      const familia = p.familia || 'Sin clasificar';
      if (!grupos[familia]) {
        grupos[familia] = {
          familia,
          productos: [],
          totalProductos: 0,
          promedioMargen: 0,
          productosConSugerencia: 0
        };
      }
      grupos[familia].productos.push(p);
      grupos[familia].totalProductos++;
      if (p.precio_sugerido) grupos[familia].productosConSugerencia++;
    });
    
    // Calcular promedios
    Object.values(grupos).forEach(g => {
      const margenes = g.productos.filter(p => p.margen_porcentaje != null).map(p => p.margen_porcentaje);
      g.promedioMargen = margenes.length > 0 ? margenes.reduce((a, b) => a + b, 0) / margenes.length : 0;
    });
    
    return Object.values(grupos).sort((a, b) => a.familia.localeCompare(b.familia));
  }, [productos, vistaAgrupada]);
  
  const toggleFamilia = (familia) => {
    setFamiliasExpandidas(prev => {
      const next = new Set(prev);
      if (next.has(familia)) next.delete(familia);
      else next.add(familia);
      return next;
    });
  };

  return (
    <div className="space-y-4">
      {/* Banner informativo */}
      <div className="bg-purple-50 border border-purple-200 rounded-lg p-3 flex items-start gap-3">
        <Info className="w-5 h-5 text-purple-600 flex-shrink-0 mt-0.5" />
        <div className="text-sm text-purple-700">
          <p className="font-medium">Precios Sugeridos = Recomendaciones</p>
          <p>Los precios mostrados son sugerencias basadas en costos, margenes y reglas configuradas. <strong>No modifican precios oficiales.</strong></p>
        </div>
      </div>
      
      {/* Filtros */}
      <div className="bg-white rounded-lg shadow-sm border p-4">
        <div className="flex flex-wrap gap-4 items-end">
          <div className="flex-1 min-w-[200px]">
            <label className="block text-xs font-medium text-gray-500 mb-1">Buscar</label>
            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Nombre o codigo..."
                className="w-full pl-9 pr-3 py-2 border rounded-lg text-sm"
              />
            </div>
          </div>
          
          <div className="min-w-[180px]">
            <label className="block text-xs font-medium text-gray-500 mb-1">Unidad de Negocio</label>
            <CorporateFilterSelect filterKey="unidades_negocio" placeholder="Todas las unidades" />
          </div>
          
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">Fuente</label>
            <select
              value={filters.fuente}
              onChange={(e) => setFilters(f => ({ ...f, fuente: e.target.value }))}
              className="px-3 py-2 border rounded-lg text-sm"
            >
              <option value="">Todas</option>
              <option value="VINOS_RANGOS">Vinos Rangos</option>
              <option value="COSTO_MARGEN">Costo/Margen</option>
              <option value="IA_COMPETENCIA">IA Competencia</option>
              <option value="SIN_DATOS">Sin datos</option>
            </select>
          </div>
          

          <div className="flex gap-3">
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={filters.soloVinos}
                onChange={(e) => setFilters(f => ({ ...f, soloVinos: e.target.checked }))}
                className="rounded"
              />
              <Wine className="w-4 h-4 text-amber-600" />
              Solo vinos
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={filters.soloFueraRango}
                onChange={(e) => setFilters(f => ({ ...f, soloFueraRango: e.target.checked }))}
                className="rounded"
              />
              <AlertTriangle className="w-4 h-4 text-red-500" />
              Fuera de rango
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={filters.soloRequiereRevision}
                onChange={(e) => setFilters(f => ({ ...f, soloRequiereRevision: e.target.checked }))}
                className="rounded"
              />
              <AlertCircle className="w-4 h-4 text-yellow-500" />
              Requiere revision
            </label>
          </div>
          
          {/* Botón Agrupar por Familia */}
          <button
            onClick={() => setVistaAgrupada(!vistaAgrupada)}
            className={`px-3 py-2 border rounded-lg flex items-center gap-2 transition-colors ${
              vistaAgrupada ? 'bg-purple-100 border-purple-300 text-purple-700' : 'hover:bg-gray-100'
            }`}
            title={vistaAgrupada ? 'Vista lista' : 'Vista agrupada por familia'}
          >
            <Layers className="w-4 h-4" />
            <span className="text-sm">
              {vistaAgrupada ? 'Vista lista' : 'Agrupar'}
            </span>
          </button>
          
          <button
            onClick={fetchProductos}
            disabled={loading}
            className="px-4 py-2 bg-purple-600 text-white rounded-lg hover:bg-purple-700 flex items-center gap-2 text-sm"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
            Actualizar
          </button>
        </div>
      </div>
      
      {/* Error */}
      {error && (
        <div className="bg-red-50 border border-red-200 rounded-lg p-3 text-red-700 text-sm">
          {error}
        </div>
      )}
      
      {/* Tabla */}
      <div className="bg-white rounded-lg shadow-sm border overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 border-b">
              <tr>
                <th className="px-4 py-3 text-left font-medium text-gray-600">Producto</th>
                <th className="px-4 py-3 text-right font-medium text-gray-600">Precio Actual</th>
                <th className="px-4 py-3 text-right font-medium text-gray-600">Costo</th>
                <th className="px-4 py-3 text-right font-medium text-gray-600">Margen %</th>
                <th className="px-4 py-3 text-right font-medium text-gray-600">Precio Sugerido</th>
                <th className="px-4 py-3 text-center font-medium text-gray-600">Fuente</th>
                <th className="px-4 py-3 text-center font-medium text-gray-600">Diferencia</th>
                <th className="px-4 py-3 text-center font-medium text-gray-600">Estado</th>
                <th className="px-4 py-3 text-center font-medium text-gray-600">Acciones</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {loading ? (
                <tr>
                  <td colSpan={9} className="px-4 py-8 text-center text-gray-500">
                    <RefreshCw className="w-6 h-6 animate-spin mx-auto mb-2" />
                    Cargando precios sugeridos...
                  </td>
                </tr>
              ) : productos.length === 0 ? (
                <tr>
                  <td colSpan={9} className="px-4 py-8 text-center text-gray-500">
                    No se encontraron productos con los filtros seleccionados
                  </td>
                </tr>
              ) : vistaAgrupada && productosAgrupados ? (
                /* Vista agrupada por familia */
                productosAgrupados.map(grupo => (
                  <React.Fragment key={grupo.familia}>
                    {/* Fila de familia (header de grupo) */}
                    <tr 
                      className="bg-purple-50 hover:bg-purple-100 cursor-pointer"
                      onClick={() => toggleFamilia(grupo.familia)}
                    >
                      <td colSpan={9} className="px-4 py-3">
                        <div className="flex items-center justify-between">
                          <div className="flex items-center gap-3">
                            {familiasExpandidas.has(grupo.familia) ? (
                              <ChevronDown className="w-5 h-5 text-purple-600" />
                            ) : (
                              <ChevronRight className="w-5 h-5 text-purple-600" />
                            )}
                            <span className="font-semibold text-purple-800">{grupo.familia}</span>
                            <span className="text-sm text-purple-600">
                              ({grupo.totalProductos} productos)
                            </span>
                          </div>
                          <div className="flex items-center gap-6 text-sm">
                            <span className="text-gray-600">
                              Margen prom: <span className="font-medium text-gray-700">
                                {grupo.promedioMargen.toFixed(1)}%
                              </span>
                            </span>
                            <span className="text-gray-600">
                              Con sugerencia: <span className="font-medium text-purple-600">{grupo.productosConSugerencia}</span>
                            </span>
                          </div>
                        </div>
                      </td>
                    </tr>
                    {/* Productos de la familia (si está expandida) */}
                    {familiasExpandidas.has(grupo.familia) && grupo.productos.map((p, idx) => (
                      <tr key={`${p.producto_id}-${idx}`} className="hover:bg-gray-50 bg-white">
                        <td className="px-4 py-3 pl-12">
                          <div className="flex items-center gap-2">
                            <div>
                              <p className="font-medium text-gray-900 truncate max-w-[220px]" title={p.nombre}>
                                {p.nombre}
                              </p>
                              <p className="text-xs text-gray-500">{p.clave} | {p.subfamilia || '-'}</p>
                            </div>
                            {p.activo === false && (
                              <span className="text-xs px-1.5 py-0.5 bg-red-100 text-red-700 rounded">INACTIVO</span>
                            )}
                            {p.activo !== false && (p.precio_actual === 0 || p.precio_actual === null) && (
                              <span className="text-xs px-1.5 py-0.5 bg-yellow-100 text-yellow-700 rounded">$0</span>
                            )}
                          </div>
                        </td>
                        <td className="px-4 py-3 text-right font-mono">
                          {p.precio_actual > 0 ? formatCurrency(p.precio_actual) : <span className="text-gray-400">-</span>}
                        </td>
                        <td className="px-4 py-3 text-right font-mono">
                          {p.costo_receta > 0 ? formatCurrency(p.costo_receta) : <span className="text-gray-400">-</span>}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <span className={`text-xs font-medium ${
                            getMarginStatus(p.margen_porcentaje, p.margen_efectivo) === 'BAJO'
                              ? 'text-red-600'
                              : getMarginStatus(p.margen_porcentaje, p.margen_efectivo) === 'CUMPLE'
                                ? 'text-green-600'
                                : 'text-gray-500'
                          }`}>
                            {p.margen_porcentaje != null ? `${p.margen_porcentaje.toFixed(1)}%` : '-'}
                          </span>
                        </td>
                        <td className="px-4 py-3 text-right font-mono font-medium text-purple-700">
                          {p.precio_sugerido ? formatCurrency(p.precio_sugerido) : <span className="text-gray-400">-</span>}
                        </td>
                        <td className="px-4 py-3 text-center">
                          <span className={`text-xs px-2 py-1 rounded-full ${
                            p.fuente_sugerencia === 'VINOS_RANGOS' ? 'bg-amber-100 text-amber-700' :
                            p.fuente_sugerencia === 'COSTO_MARGEN' ? 'bg-blue-100 text-blue-700' :
                            p.fuente_sugerencia === 'IA_COMPETENCIA' ? 'bg-purple-100 text-purple-700' :
                            'bg-gray-100 text-gray-600'
                          }`}>
                            {p.fuente_sugerencia || 'N/A'}
                          </span>
                        </td>
                        <td className="px-4 py-3 text-center">
                          {p.diferencia_porcentaje != null ? (
                            <span className={`font-medium ${p.diferencia_porcentaje > 0 ? 'text-green-600' : p.diferencia_porcentaje < 0 ? 'text-red-600' : 'text-gray-500'}`}>
                              {p.diferencia_porcentaje > 0 ? '+' : ''}{p.diferencia_porcentaje.toFixed(1)}%
                            </span>
                          ) : '-'}
                        </td>
                        <td className="px-4 py-3 text-center">
                          {p.estado_revision === 'OK' && <CheckCircle className="w-5 h-5 text-green-500 mx-auto" />}
                          {p.estado_revision === 'FUERA_RANGO' && <AlertTriangle className="w-5 h-5 text-red-500 mx-auto" />}
                          {p.estado_revision === 'REQUIERE_REVISION' && <AlertCircle className="w-5 h-5 text-yellow-500 mx-auto" />}
                          {!p.estado_revision && <span className="text-gray-400">-</span>}
                        </td>
                        <td className="px-4 py-3 text-center">
                          <button
                            onClick={() => setDetalleModal({ open: true, producto: p })}
                            className="p-1 hover:bg-gray-100 rounded"
                            title="Ver detalle"
                          >
                            <Eye className="w-4 h-4 text-gray-500" />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </React.Fragment>
                ))
              ) : (
                /* Vista lista normal */
                productos.map((p, idx) => (
                  <tr key={`${p.producto_id}-${idx}`} className="hover:bg-gray-50">
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-2">
                        <div>
                          <p className="font-medium text-gray-900 truncate max-w-[220px]" title={p.nombre}>
                            {p.nombre}
                          </p>
                          <p className="text-xs text-gray-500">{p.clave} | {p.familia}</p>
                        </div>
                        {/* BUG-COSTOS-001-R2: Badges de estado */}
                        {p.activo === false && (
                          <span className="text-xs px-1.5 py-0.5 bg-red-100 text-red-700 rounded" title="Producto suspendido/baja">
                            INACTIVO
                          </span>
                        )}
                        {p.activo !== false && (p.precio_actual === 0 || p.precio_actual === null) && (
                          <span className="text-xs px-1.5 py-0.5 bg-yellow-100 text-yellow-700 rounded" title="Revisar precio">
                            $0
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-4 py-3 text-right font-mono">
                      {p.precio_actual > 0 ? formatCurrency(p.precio_actual) : <span className="text-gray-400">-</span>}
                    </td>
                    <td className="px-4 py-3 text-right font-mono">
                      {p.costo_receta > 0 ? formatCurrency(p.costo_receta) : <span className="text-gray-400">-</span>}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <span className={`text-xs ${
                        getMarginStatus(p.margen_porcentaje, p.margen_efectivo) === 'BAJO'
                          ? 'text-red-600 font-medium'
                          : getMarginStatus(p.margen_porcentaje, p.margen_efectivo) === 'CUMPLE'
                            ? 'text-green-600'
                            : 'text-gray-500'
                      }`}>
                        {p.margen_porcentaje != null ? `${p.margen_porcentaje.toFixed(1)}%` : '-'}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-right font-mono font-medium text-purple-700">
                      {p.precio_sugerido ? formatCurrency(p.precio_sugerido) : <span className="text-gray-400">-</span>}
                    </td>
                    <td className="px-4 py-3 text-center">
                      <FuenteBadge fuente={p.fuente_sugerencia} />
                    </td>
                    <td className="px-4 py-3 text-center">
                      <DiferenciaBadge diferencia={p.diferencia_porcentaje} />
                    </td>
                    <td className="px-4 py-3 text-center">
                      <EstadoBadge estado={p.estado_revision} />
                    </td>
                    <td className="px-4 py-3 text-center">
                      <button
                        onClick={() => setDetalleModal({ open: true, producto: p })}
                        className="p-1.5 hover:bg-gray-100 rounded text-gray-600"
                        title="Ver detalle"
                      >
                        <Eye className="w-4 h-4" />
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
        
        {/* Paginacion */}
        <div className="px-4 py-3 border-t bg-gray-50 flex items-center justify-between text-sm">
          <span className="text-gray-600">
            Mostrando {productos.length} de {total} productos
          </span>
          <div className="flex items-center gap-2">
            <button
              onClick={() => setPage(p => Math.max(1, p - 1))}
              disabled={page === 1}
              className="p-1.5 border rounded hover:bg-gray-100 disabled:opacity-50"
            >
              <ChevronLeft className="w-4 h-4" />
            </button>
            <span>Pagina {page} de {totalPages}</span>
            <button
              onClick={() => setPage(p => Math.min(totalPages, p + 1))}
              disabled={page === totalPages}
              className="p-1.5 border rounded hover:bg-gray-100 disabled:opacity-50"
            >
              <ChevronRight className="w-4 h-4" />
            </button>
          </div>
        </div>
      </div>
      
      {/* Modal de detalle */}
      {detalleModal.open && detalleModal.producto && (
        <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50">
          <div className="bg-white rounded-lg shadow-xl w-full max-w-lg">
            <div className="p-4 border-b flex justify-between items-center">
              <h3 className="font-semibold text-lg">Detalle de Precio Sugerido</h3>
              <button onClick={() => setDetalleModal({ open: false, producto: null })} className="p-1 hover:bg-gray-100 rounded">
                <X className="w-5 h-5" />
              </button>
            </div>
            <div className="p-4 space-y-4">
              <div>
                <p className="text-lg font-medium">{detalleModal.producto.nombre}</p>
                <p className="text-sm text-gray-500">{detalleModal.producto.clave} | {detalleModal.producto.familia}</p>
              </div>
              
              <div className="grid grid-cols-2 gap-4">
                <div className="bg-gray-50 rounded-lg p-3">
                  <p className="text-xs text-gray-500">Precio Actual</p>
                  <p className="text-xl font-bold">{formatCurrency(detalleModal.producto.precio_actual)}</p>
                </div>
                <div className="bg-purple-50 rounded-lg p-3">
                  <p className="text-xs text-purple-600">Precio Sugerido</p>
                  <p className="text-xl font-bold text-purple-700">{formatCurrency(detalleModal.producto.precio_sugerido)}</p>
                </div>
              </div>
              
              <div className="grid grid-cols-2 gap-4 text-sm">
                <div>
                  <p className="text-gray-500">Costo Receta</p>
                  <p className="font-medium">{formatCurrency(detalleModal.producto.costo_receta)}</p>
                </div>
                <div>
                  <p className="text-gray-500">Margen Actual</p>
                  <p className="font-medium">{detalleModal.producto.margen_porcentaje != null
                    ? `${detalleModal.producto.margen_porcentaje.toFixed(1)}%`
                    : '-'}</p>
                </div>
                <div>
                  <p className="text-gray-500">Fuente Sugerencia</p>
                  <FuenteBadge fuente={detalleModal.producto.fuente_sugerencia} />
                </div>
                <div>
                  <p className="text-gray-500">Estado</p>
                  <EstadoBadge estado={detalleModal.producto.estado_revision} />
                </div>
              </div>
              
              {detalleModal.producto.rango_vinos_aplicado && (
                <div className="bg-amber-50 border border-amber-200 rounded-lg p-3">
                  <p className="text-xs text-amber-600 font-medium mb-1">Regla VINOS_RANGOS aplicada</p>
                  <p className="text-sm">Rango: <strong>{detalleModal.producto.rango_vinos_aplicado}</strong></p>
                  {detalleModal.producto.multiplicador && (
                    <p className="text-sm">Multiplicador: <strong>x{detalleModal.producto.multiplicador}</strong></p>
                  )}
                </div>
              )}
              
              {detalleModal.producto.diferencia_monto && (
                <div className={`rounded-lg p-3 ${detalleModal.producto.diferencia_monto > 0 ? 'bg-green-50' : 'bg-red-50'}`}>
                  <p className="text-xs text-gray-600 mb-1">Diferencia vs precio actual</p>
                  <p className="text-lg font-bold">
                    {detalleModal.producto.diferencia_monto > 0 ? '+' : ''}{formatCurrency(detalleModal.producto.diferencia_monto)}
                    <span className="text-sm ml-2">({detalleModal.producto.diferencia_porcentaje > 0 ? '+' : ''}{detalleModal.producto.diferencia_porcentaje?.toFixed(1)}%)</span>
                  </p>
                </div>
              )}
              
              <div className="bg-yellow-50 border border-yellow-200 rounded-lg p-3 text-sm text-yellow-700">
                <p><strong>Importante:</strong> Este precio es una <strong>recomendacion</strong>. No modifica el precio oficial del producto.</p>
              </div>
            </div>
            <div className="p-4 border-t bg-gray-50 flex justify-end">
              <button
                onClick={() => setDetalleModal({ open: false, producto: null })}
                className="px-4 py-2 bg-gray-600 text-white rounded-lg hover:bg-gray-700"
              >
                Cerrar
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

// ==================== TAB RANGOS VINOS (FASE 1C-3G-F) ====================

const TabRangosVinos = () => {
  const [rangos, setRangos] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [traslapes, setTraslapes] = useState([]);
  const [editModal, setEditModal] = useState({ open: false, rango: null, isNew: false });
  const [formData, setFormData] = useState({
    limite_inferior: 0,
    limite_superior: 0,
    multiplicador: 1,
    descripcion: '',
    orden: 1
  });

  const fetchRangos = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.get('/comercial/pricing/reglas/vinos/rangos');
      setRangos(res.data.rangos || []);
      setTraslapes(res.data.traslapes || []);
    } catch (err) {
      const detail = err.response?.data?.detail;
      const msg = typeof detail === 'object' && detail !== null
        ? (detail.mensaje || detail.message || detail.error || JSON.stringify(detail))
        : (detail || err.message);
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchRangos();
  }, [fetchRangos]);

  const handleSave = async () => {
    try {
      const usuario = 'admin@inventario.com';
      if (editModal.isNew) {
        await api.post(`/comercial/pricing/reglas/vinos/rangos?usuario=${encodeURIComponent(usuario)}`, formData);
      } else {
        await api.put(`/comercial/pricing/reglas/vinos/rangos/${editModal.rango.rango_id}?usuario=${encodeURIComponent(usuario)}`, formData);
      }
      setEditModal({ open: false, rango: null, isNew: false });
      fetchRangos();
    } catch (err) {
      alert(err.response?.data?.detail || err.message);
    }
  };

  const handleDesactivar = async (rangoId) => {
    if (!window.confirm('Desactivar este rango?')) return;
    try {
      await api.patch(`/comercial/pricing/reglas/vinos/rangos/${rangoId}/desactivar?usuario=admin@inventario.com`);
      fetchRangos();
    } catch (err) {
      alert(err.response?.data?.detail || err.message);
    }
  };

  const handleActivar = async (rangoId) => {
    try {
      await api.patch(`/comercial/pricing/reglas/vinos/rangos/${rangoId}/activar?usuario=admin@inventario.com`);
      fetchRangos();
    } catch (err) {
      alert(err.response?.data?.detail || err.message);
    }
  };

  const openEdit = (rango) => {
    setFormData({
      limite_inferior: rango.limite_inferior,
      limite_superior: rango.limite_superior,
      multiplicador: rango.multiplicador,
      descripcion: rango.descripcion || '',
      orden: rango.orden || 1
    });
    setEditModal({ open: true, rango, isNew: false });
  };

  const openNew = () => {
    const maxOrden = rangos.reduce((max, r) => Math.max(max, r.orden || 0), 0);
    setFormData({
      limite_inferior: 0,
      limite_superior: 0,
      multiplicador: 1.5,
      descripcion: '',
      orden: maxOrden + 1
    });
    setEditModal({ open: true, rango: null, isNew: true });
  };

  return (
    <div className="space-y-4">
      {/* Banner informativo */}
      <div className="bg-amber-50 border border-amber-200 rounded-lg p-3 flex items-start gap-3">
        <Wine className="w-5 h-5 text-amber-600 flex-shrink-0 mt-0.5" />
        <div className="text-sm text-amber-700">
          <p className="font-medium">Configuracion de Rangos de Precios para Vinos</p>
          <p>Estos rangos definen el multiplicador a aplicar segun el costo de la botella. <strong>Regla: VINOS_RANGOS_MX</strong></p>
        </div>
      </div>
      
      {/* Alerta de traslapes */}
      {traslapes.length > 0 && (
        <div className="bg-red-50 border border-red-200 rounded-lg p-3 text-red-700 text-sm">
          <p className="font-medium flex items-center gap-2">
            <AlertTriangle className="w-4 h-4" />
            Se detectaron traslapes entre rangos activos:
          </p>
          <ul className="mt-2 list-disc list-inside">
            {traslapes.map((t, i) => (
              <li key={i}>{t.rango1} se traslapa con {t.rango2}</li>
            ))}
          </ul>
        </div>
      )}
      
      {/* Header con boton crear */}
      <div className="flex justify-between items-center">
        <h3 className="font-semibold text-lg">Rangos Configurados</h3>
        <button
          onClick={openNew}
          className="px-4 py-2 bg-amber-600 text-white rounded-lg hover:bg-amber-700 flex items-center gap-2 text-sm"
        >
          <Plus className="w-4 h-4" />
          Nuevo Rango
        </button>
      </div>
      
      {/* Error */}
      {error && (
        <div className="bg-red-50 border border-red-200 rounded-lg p-3 text-red-700 text-sm">
          {error}
        </div>
      )}
      
      {/* Tabla de rangos */}
      <div className="bg-white rounded-lg shadow-sm border overflow-hidden">
        <table className="w-full text-sm">
          <thead className="bg-amber-50 border-b">
            <tr>
              <th className="px-4 py-3 text-left font-medium text-amber-700">Orden</th>
              <th className="px-4 py-3 text-right font-medium text-amber-700">Limite Inferior</th>
              <th className="px-4 py-3 text-right font-medium text-amber-700">Limite Superior</th>
              <th className="px-4 py-3 text-center font-medium text-amber-700">Multiplicador</th>
              <th className="px-4 py-3 text-left font-medium text-amber-700">Descripcion</th>
              <th className="px-4 py-3 text-center font-medium text-amber-700">Estado</th>
              <th className="px-4 py-3 text-center font-medium text-amber-700">Acciones</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {loading ? (
              <tr>
                <td colSpan={7} className="px-4 py-8 text-center text-gray-500">
                  <RefreshCw className="w-6 h-6 animate-spin mx-auto mb-2" />
                  Cargando rangos...
                </td>
              </tr>
            ) : rangos.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-4 py-8 text-center text-gray-500">
                  No hay rangos configurados
                </td>
              </tr>
            ) : (
              rangos.map((r) => (
                <tr key={r.rango_id} className={`hover:bg-gray-50 ${!r.activo ? 'opacity-50' : ''}`}>
                  <td className="px-4 py-3 text-center font-medium">{r.orden}</td>
                  <td className="px-4 py-3 text-right font-mono">{formatCurrency(r.limite_inferior)}</td>
                  <td className="px-4 py-3 text-right font-mono">{formatCurrency(r.limite_superior)}</td>
                  <td className="px-4 py-3 text-center">
                    <span className="px-2 py-1 bg-amber-100 text-amber-700 rounded font-bold">
                      x{r.multiplicador}
                    </span>
                  </td>
                  <td className="px-4 py-3">{r.descripcion}</td>
                  <td className="px-4 py-3 text-center">
                    {r.activo ? (
                      <span className="px-2 py-0.5 bg-green-100 text-green-700 rounded-full text-xs">Activo</span>
                    ) : (
                      <span className="px-2 py-0.5 bg-gray-100 text-gray-500 rounded-full text-xs">Inactivo</span>
                    )}
                  </td>
                  <td className="px-4 py-3 text-center">
                    <div className="flex items-center justify-center gap-1">
                      <button
                        onClick={() => openEdit(r)}
                        className="p-1.5 hover:bg-gray-100 rounded text-gray-600"
                        title="Editar"
                      >
                        <Edit className="w-4 h-4" />
                      </button>
                      {r.activo ? (
                        <button
                          onClick={() => handleDesactivar(r.rango_id)}
                          className="p-1.5 hover:bg-red-100 rounded text-red-600"
                          title="Desactivar"
                        >
                          <XCircle className="w-4 h-4" />
                        </button>
                      ) : (
                        <button
                          onClick={() => handleActivar(r.rango_id)}
                          className="p-1.5 hover:bg-green-100 rounded text-green-600"
                          title="Activar"
                        >
                          <Check className="w-4 h-4" />
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      
      {/* Modal editar/crear rango */}
      {editModal.open && (
        <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50">
          <div className="bg-white rounded-lg shadow-xl w-full max-w-md">
            <div className="p-4 border-b flex justify-between items-center bg-amber-50">
              <h3 className="font-semibold text-lg text-amber-800">
                {editModal.isNew ? 'Crear Nuevo Rango' : 'Editar Rango'}
              </h3>
              <button onClick={() => setEditModal({ open: false, rango: null, isNew: false })} className="p-1 hover:bg-amber-100 rounded">
                <X className="w-5 h-5" />
              </button>
            </div>
            <div className="p-4 space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-medium text-gray-700 mb-1">Limite Inferior ($)</label>
                  <input
                    type="number"
                    value={formData.limite_inferior}
                    onChange={(e) => setFormData(f => ({ ...f, limite_inferior: parseFloat(e.target.value) || 0 }))}
                    className="w-full px-3 py-2 border rounded-lg"
                    min="0"
                    step="0.01"
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-700 mb-1">Limite Superior ($)</label>
                  <input
                    type="number"
                    value={formData.limite_superior}
                    onChange={(e) => setFormData(f => ({ ...f, limite_superior: parseFloat(e.target.value) || 0 }))}
                    className="w-full px-3 py-2 border rounded-lg"
                    min="0"
                    step="0.01"
                  />
                </div>
              </div>
              
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-medium text-gray-700 mb-1">Multiplicador</label>
                  <input
                    type="number"
                    value={formData.multiplicador}
                    onChange={(e) => setFormData(f => ({ ...f, multiplicador: parseFloat(e.target.value) || 1 }))}
                    className="w-full px-3 py-2 border rounded-lg"
                    min="0.1"
                    step="0.1"
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-700 mb-1">Orden</label>
                  <input
                    type="number"
                    value={formData.orden}
                    onChange={(e) => setFormData(f => ({ ...f, orden: parseInt(e.target.value) || 1 }))}
                    className="w-full px-3 py-2 border rounded-lg"
                    min="1"
                  />
                </div>
              </div>
              
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">Descripcion</label>
                <input
                  type="text"
                  value={formData.descripcion}
                  onChange={(e) => setFormData(f => ({ ...f, descripcion: e.target.value }))}
                  className="w-full px-3 py-2 border rounded-lg"
                  placeholder="Ej: 0 a 500"
                />
              </div>
              
              {/* Preview */}
              <div className="bg-gray-50 rounded-lg p-3 text-sm">
                <p className="text-gray-600">Vista previa del calculo:</p>
                <p className="font-mono mt-1">
                  Costo ${formData.limite_inferior.toFixed(2)} - ${formData.limite_superior.toFixed(2)}
                  <br />
                  Precio sugerido = Costo x {formData.multiplicador}
                </p>
              </div>
            </div>
            <div className="p-4 border-t bg-gray-50 flex justify-end gap-3">
              <button
                onClick={() => setEditModal({ open: false, rango: null, isNew: false })}
                className="px-4 py-2 border rounded-lg hover:bg-gray-100"
              >
                Cancelar
              </button>
              <button
                onClick={handleSave}
                className="px-4 py-2 bg-amber-600 text-white rounded-lg hover:bg-amber-700"
              >
                {editModal.isNew ? 'Crear' : 'Guardar'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

// ==================== TAB SOLICITUDES DE PRECIO (FASE 1C-3F) ====================

const TabSolicitudesPrecio = () => {
  const { selected: corpSelected } = useCorporateFilters();
  const unidadNegocio = corpSelected?.unidades_negocio || '';
  const [solicitudes, setSolicitudes] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [page, setPage] = useState(1);
  const [pageSize] = useState(20);
  const [totalPages, setTotalPages] = useState(1);
  const [total, setTotal] = useState(0);
  const [filtroEstatus, setFiltroEstatus] = useState('');
  const [misSolicitudes, setMisSolicitudes] = useState(false);
  const [detalleModal, setDetalleModal] = useState({ open: false, solicitudId: null });
  
  const loadSolicitudes = useCallback(async () => {
    setLoading(true);
    setError(null);
    
    try {
      const params = new URLSearchParams({
        page: page.toString(),
        page_size: pageSize.toString()
      });
      
      if (filtroEstatus) params.append('estatus', filtroEstatus);
      if (unidadNegocio) params.append('unidad', unidadNegocio);
      if (misSolicitudes) params.append('mis_solicitudes', 'true');
      
      const res = await api.get(`/costos-margenes/solicitudes-precio?${params}`);
      
      setSolicitudes(res.data.solicitudes || []);
      setTotal(res.data.total || 0);
      setTotalPages(res.data.total_pages || 1);
      
    } catch (err) {
      setError(err.response?.data?.detail?.mensaje || err.response?.data?.detail || err.message);
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, filtroEstatus, unidadNegocio, misSolicitudes]);
  
  useEffect(() => {
    loadSolicitudes();
  }, [loadSolicitudes]);
  
  return (
    <div className="space-y-6">
      {/* Filtros */}
      <div className="bg-white rounded-lg shadow-sm border p-4">
        <div className="flex flex-wrap gap-4 items-center">
          <select
            value={filtroEstatus}
            onChange={(e) => { setFiltroEstatus(e.target.value); setPage(1); }}
            className="border rounded-lg px-3 py-2 focus:outline-none focus:ring-2 focus:ring-blue-500"
            data-testid="filtro-estatus"
          >
            <option value="">Todos los estados</option>
            <option value="BORRADOR">Borrador</option>
            <option value="SOLICITADA">Solicitada</option>
            <option value="EN_REVISION">En Revisión</option>
            <option value="APROBADA">Aprobada</option>
            <option value="RECHAZADA">Rechazada</option>
            <option value="APLICADA">Aplicada</option>
            <option value="CANCELADA">Cancelada</option>
          </select>
          
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={misSolicitudes}
              onChange={(e) => { setMisSolicitudes(e.target.checked); setPage(1); }}
              className="rounded border-gray-300 text-blue-600 focus:ring-blue-500"
            />
            <span className="text-sm text-gray-600">Solo mis solicitudes</span>
          </label>
          
          <button
            onClick={loadSolicitudes}
            className="p-2 border rounded-lg hover:bg-gray-100"
            title="Actualizar"
          >
            <RefreshCw className="w-4 h-4" />
          </button>
          
          <div className="flex-1" />
          
          <div className="text-sm text-gray-500">
            {total} solicitud{total !== 1 ? 'es' : ''}
          </div>
        </div>
      </div>
      
      {/* Tabla de Solicitudes */}
      <div className="bg-white rounded-lg shadow-sm border overflow-hidden">
        {loading ? (
          <div className="flex justify-center items-center py-12">
            <RefreshCw className="w-8 h-8 animate-spin text-blue-500" />
            <span className="ml-2 text-gray-500">Cargando solicitudes...</span>
          </div>
        ) : error ? (
          <div className="p-4 bg-red-50 text-red-700">
            <AlertCircle className="w-5 h-5 inline mr-2" />
            Error: {error}
          </div>
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="bg-gray-100 text-gray-700">
                  <tr>
                    <th className="p-3 text-left">Folio</th>
                    <th className="p-3 text-left">Producto</th>
                    <th className="p-3 text-left">Sistema</th>
                    <th className="p-3 text-right">Precio Actual</th>
                    <th className="p-3 text-right">Precio Solicitado</th>
                    <th className="p-3 text-right">Variación</th>
                    <th className="p-3 text-center">Estado</th>
                    <th className="p-3 text-left">Solicitante</th>
                    <th className="p-3 text-left">Fecha</th>
                    <th className="p-3 text-center">Acciones</th>
                  </tr>
                </thead>
                <tbody>
                  {solicitudes.length === 0 ? (
                    <tr>
                      <td colSpan="10" className="p-8 text-center text-gray-500">
                        <FileText className="w-12 h-12 mx-auto mb-2 text-gray-300" />
                        No hay solicitudes de cambio de precio
                      </td>
                    </tr>
                  ) : (
                    solicitudes.map((sol) => (
                      <tr key={sol.solicitud_id} className="border-b hover:bg-gray-50" data-testid={`solicitud-row-${sol.solicitud_id}`}>
                        <td className="p-3 font-mono text-xs">{sol.folio_solicitud}</td>
                        <td className="p-3">
                          <div className="font-medium text-gray-800 truncate max-w-[200px]" title={sol.nombre_producto}>
                            {sol.nombre_producto}
                          </div>
                          <div className="text-xs text-gray-400">{sol.codigo_producto}</div>
                        </td>
                        <td className="p-3">
                          <span className={`text-xs px-2 py-1 rounded ${
                            sol.system_type === 'SOFTRESTAURANT_PRO'
                              ? 'bg-blue-100 text-blue-700'
                              : 'bg-purple-100 text-purple-700'
                          }`}>
                            {sol.system_type === 'SOFTRESTAURANT_PRO' ? 'SR' : 'MPRO'}
                          </span>
                        </td>
                        <td className="p-3 text-right font-mono">{formatCurrency(sol.precio_actual)}</td>
                        <td className="p-3 text-right font-mono font-medium">{formatCurrency(sol.precio_solicitado)}</td>
                        <td className="p-3 text-right">
                          <span className={`font-medium ${
                            sol.variacion_porcentaje < 0 ? 'text-red-600' : 
                            sol.variacion_porcentaje > 0 ? 'text-green-600' : ''
                          }`}>
                            {sol.variacion_porcentaje > 0 ? '+' : ''}{formatPercent(sol.variacion_porcentaje)}
                          </span>
                        </td>
                        <td className="p-3 text-center">
                          <EstatusBadge estatus={sol.estatus} />
                        </td>
                        <td className="p-3 text-xs text-gray-600">{sol.solicitante_email}</td>
                        <td className="p-3 text-xs text-gray-500">{formatDate(sol.fecha_solicitud)}</td>
                        <td className="p-3 text-center">
                          <button
                            onClick={() => setDetalleModal({ open: true, solicitudId: sol.solicitud_id })}
                            className="p-1 rounded hover:bg-blue-100 text-blue-600"
                            title="Ver detalle"
                            data-testid={`btn-detalle-${sol.solicitud_id}`}
                          >
                            <Eye className="w-4 h-4" />
                          </button>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
            
            {/* Paginación */}
            {totalPages > 1 && (
              <div className="p-4 border-t bg-gray-50 flex justify-between items-center">
                <div className="text-sm text-gray-500">
                  Mostrando {solicitudes.length} de {total} solicitudes
                </div>
                <div className="flex items-center gap-2">
                  <button
                    onClick={() => setPage(p => Math.max(1, p - 1))}
                    disabled={page === 1}
                    className="p-2 border rounded hover:bg-gray-100 disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <ChevronLeft className="w-4 h-4" />
                  </button>
                  <span className="text-sm text-gray-600">
                    Página {page} de {totalPages}
                  </span>
                  <button
                    onClick={() => setPage(p => Math.min(totalPages, p + 1))}
                    disabled={page === totalPages}
                    className="p-2 border rounded hover:bg-gray-100 disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <ChevronRight className="w-4 h-4" />
                  </button>
                </div>
              </div>
            )}
          </>
        )}
      </div>
      
      {/* Modal de detalle */}
      <DetalleSolicitudModal
        isOpen={detalleModal.open}
        onClose={() => setDetalleModal({ open: false, solicitudId: null })}
        solicitudId={detalleModal.solicitudId}
        onAccionRealizada={loadSolicitudes}
      />
    </div>
  );
};

const UNIDADES_SENTINEL = new Set(['ALL', '__ALL__', 'TODAS', '__TODAS__', 'TODOS', '__TODOS__', 'TODAS LAS UNIDADES', '*']);

const extraerMensajeError = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const mensajes = detail
      .map(item => (typeof item === 'string' ? item : (item?.msg || item?.mensaje || item?.message || '')))
      .filter(Boolean);
    if (mensajes.length) return mensajes.join(' ');
  }
  if (detail && typeof detail === 'object') {
    const msg = detail.mensaje || detail.message || detail.error;
    if (typeof msg === 'string' && msg.trim()) return msg;
  }
  return fallback;
};

const TabConfiguracionMargenPersonal = ({ unidad }) => {
  const [configuracion, setConfiguracion] = useState(null);
  const [draft, setDraft] = useState({});
  const [dirty, setDirty] = useState({});
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [mensaje, setMensaje] = useState('');
  const unidadTexto = String(unidad || '').trim();
  const unidadCanonValida = Boolean(unidadTexto && !UNIDADES_SENTINEL.has(unidadTexto.toUpperCase()));

  const campos = [
    { key: 'margen_minimo_porcentaje', label: 'Margen mínimo', description: 'Porcentaje mínimo para evaluar el margen neto', type: 'number', min: '0.01', max: '99.99', step: '0.01', suffix: '%' },
    { key: 'multiplo_redondeo', label: 'Múltiplo de redondeo', description: 'Incremento al que se ajustan los precios sugeridos', type: 'number', min: '0.0001', step: '0.0001', suffix: '' },
    { key: 'metodo_redondeo', label: 'Método de redondeo', description: 'Regla utilizada al ajustar los precios sugeridos', type: 'select', options: [
      { value: 'MAS_CERCANO', label: 'Al más cercano' },
      { value: 'HACIA_ARRIBA', label: 'Siempre hacia arriba' },
      { value: 'HACIA_ABAJO', label: 'Siempre hacia abajo' }
    ] }
  ];

  const aplicarConfiguracion = (value) => {
    const efectiva = value || null;
    setConfiguracion(efectiva);
    setDraft({
      margen_minimo_porcentaje: efectiva?.margen_minimo_porcentaje == null ? '' : String(efectiva.margen_minimo_porcentaje),
      multiplo_redondeo: efectiva?.multiplo_redondeo == null ? '' : String(efectiva.multiplo_redondeo),
      metodo_redondeo: efectiva?.metodo_redondeo || ''
    });
    setDirty({});
  };

  const cargarConfiguracion = useCallback(async () => {
    if (!unidadCanonValida) {
      aplicarConfiguracion(null);
      setError('Selecciona una unidad de negocio para consultar la configuración efectiva.');
      return;
    }
    setLoading(true);
    setError('');
    setMensaje('');
    try {
      const params = new URLSearchParams({ page: '1', page_size: '1', unidad: unidadTexto });
      const response = await api.get('/costos-margenes/productos?' + params.toString());
      aplicarConfiguracion(response.data?.configuracion_efectiva || null);
    } catch (err) {
      aplicarConfiguracion(null);
      if (err.response?.status === 403) {
        setError('No tienes permiso para consultar la configuración de Costos y Márgenes en esta unidad.');
      } else {
        setError(extraerMensajeError(err, 'No fue posible consultar la configuración efectiva.'));
      }
    } finally {
      setLoading(false);
    }
  }, [unidadCanonValida, unidadTexto]);

  useEffect(() => { cargarConfiguracion(); }, [cargarConfiguracion]);

  const cambiarCampo = (key, value) => {
    setDraft(prev => ({ ...prev, [key]: value }));
    setDirty(prev => ({ ...prev, [key]: true }));
    setMensaje('');
  };

  const guardarCambios = async () => {
    if (!unidadCanonValida) return;
    const payload = {};
    for (const campo of campos) {
      if (!dirty[campo.key]) continue;
      const value = draft[campo.key];
      if (campo.type === 'number') {
        const numberValue = Number(value);
        if (value === '' || !Number.isFinite(numberValue) || numberValue <= 0) {
          setError('Captura un valor numérico mayor que cero para ' + campo.label + '.');
          return;
        }
        if (campo.key === 'margen_minimo_porcentaje' && numberValue >= 100) {
          setError('El margen mínimo debe ser menor que 100%.');
          return;
        }
        payload[campo.key] = numberValue;
      } else {
        if (!campo.options.some(option => option.value === value)) {
          setError('Selecciona un método de redondeo válido.');
          return;
        }
        payload[campo.key] = value;
      }
    }
    if (!Object.keys(payload).length) return;
    setSaving(true);
    setError('');
    setMensaje('');
    try {
      const response = await api.patch('/costos-margenes/configuracion/usuario?unidad=' + encodeURIComponent(unidadTexto), payload);
      aplicarConfiguracion(response.data?.configuracion_efectiva || null);
      setMensaje('Tu configuración personal se guardó correctamente.');
    } catch (err) {
      if (err.response?.status === 403) {
        setError('Acceso denegado. Tu usuario no tiene el permiso efectivo para configurar Costos y Márgenes en esta unidad.');
      } else if (err.response?.status === 401) {
        setError('No se pudo identificar tu usuario en la identidad SQL corporativa. No se guardaron cambios.');
      } else {
        setError(extraerMensajeError(err, 'No fue posible guardar la configuración. No se confirmó ningún cambio.'));
      }
    } finally {
      setSaving(false);
    }
  };

  const restaurarHerencia = async (campo) => {
    if (!unidadCanonValida || configuracion?.fuentes?.[campo] !== 'USUARIO') return;
    setSaving(true);
    setError('');
    setMensaje('');
    try {
      const response = await api.patch('/costos-margenes/configuracion/usuario?unidad=' + encodeURIComponent(unidadTexto), { [campo]: null });
      aplicarConfiguracion(response.data?.configuracion_efectiva || null);
      setMensaje('Se retiró tu override personal. El valor vuelve a heredarse de la unidad o empresa.');
    } catch (err) {
      if (err.response?.status === 403) setError('Acceso denegado. No se modificó la configuración personal.');
      else setError(extraerMensajeError(err, 'No fue posible restaurar la herencia.'));
    } finally {
      setSaving(false);
    }
  };

  const fuenteLabel = (fuente) => {
    if (fuente === 'USUARIO') return 'Personal';
    if (fuente === 'UNIDAD') return 'Unidad de negocio';
    if (fuente === 'EMPRESA') return 'Empresa';
    return 'Sin configurar';
  };

  return (
    <div className="space-y-5">
      <div className="bg-white border border-gray-200 rounded-lg p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="max-w-2xl">
            <h2 className="text-lg font-semibold text-gray-800">Mi configuración de márgenes</h2>
            <p className="mt-1 text-sm text-gray-500">Consulta el valor efectivo y, cuando tu permiso lo permita, guarda preferencias personales. Los valores no configurados permanecen sin configurar; no se asignan porcentajes automáticos.</p>
            <p className="mt-2 text-xs text-gray-500">Unidad seleccionada: {unidadCanonValida ? unidadTexto : 'Sin seleccionar'}</p>
          </div>
          <div className="flex flex-wrap items-end gap-3">
            <div className="min-w-[220px]">
              <CorporateFilterSelect filterKey="unidades_negocio" label="Unidad de negocio" placeholder="Selecciona una unidad..." />
            </div>
            <button type="button" onClick={cargarConfiguracion} disabled={loading || saving || !unidadCanonValida} className="inline-flex items-center gap-2 px-3 py-2 border rounded-lg text-sm hover:bg-gray-50 disabled:opacity-50" data-testid="btn-recargar-config-margen">
              <RefreshCw className={'w-4 h-4' + (loading ? ' animate-spin' : '')} />
              Actualizar
            </button>
          </div>
        </div>
      </div>

      {error && <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700"><AlertCircle className="w-4 h-4 inline mr-2" />{error}</div>}
      {mensaje && <div role="status" className="rounded-lg border border-green-200 bg-green-50 p-3 text-sm text-green-700"><CheckCircle className="w-4 h-4 inline mr-2" />{mensaje}</div>}

      {loading ? (
        <div className="bg-white border rounded-lg p-8 text-center text-gray-500"><RefreshCw className="w-6 h-6 animate-spin mx-auto mb-2" />Consultando configuración efectiva...</div>
      ) : (
        <div className="bg-white border border-gray-200 rounded-lg divide-y">
          {campos.map(campo => {
            const fuente = configuracion?.fuentes?.[campo.key] || null;
            const valorEfectivo = configuracion?.[campo.key];
            const sinConfigurar = valorEfectivo === null || valorEfectivo === undefined;
            return (
              <div key={campo.key} className="p-5 grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_minmax(260px,360px)] gap-4">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="font-medium text-gray-800">{campo.label}</h3>
                    <span className="text-xs rounded-full border px-2 py-1 text-gray-600">Origen: {fuenteLabel(fuente)}</span>
                  </div>
                  <p className="mt-1 text-sm text-gray-500">{campo.description}</p>
                  <p className="mt-2 text-sm text-gray-700">Valor efectivo: <strong>{sinConfigurar ? 'SIN_CONFIGURAR' : String(valorEfectivo) + (campo.suffix || '')}</strong></p>
                  {fuente && fuente !== 'USUARIO' && <p className="mt-1 text-xs text-gray-500">Este valor se hereda. Al guardar un cambio crearás un override exclusivamente personal.</p>}
                  {sinConfigurar && <p className="mt-1 text-xs text-amber-700">No existe un valor definido en la empresa, la unidad ni tu usuario.</p>}
                </div>
                <div className="space-y-2">
                  {campo.type === 'select' ? (
                    <select value={draft[campo.key] || ''} onChange={event => cambiarCampo(campo.key, event.target.value)} disabled={saving || !unidadCanonValida} className="w-full border rounded-lg px-3 py-2 text-sm bg-white disabled:bg-gray-100" data-testid={'config-margen-' + campo.key}>
                      <option value="">Sin configurar / heredar</option>
                      {campo.options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
                    </select>
                  ) : (
                    <div className="flex items-center gap-2">
                      <input type="number" min={campo.min} max={campo.max} step={campo.step} value={draft[campo.key] ?? ''} onChange={event => cambiarCampo(campo.key, event.target.value)} disabled={saving || !unidadCanonValida} className="w-full border rounded-lg px-3 py-2 text-sm disabled:bg-gray-100" placeholder="Capturar valor personal" data-testid={'config-margen-' + campo.key} />
                      {campo.suffix && <span className="text-sm text-gray-500">{campo.suffix}</span>}
                    </div>
                  )}
                  <div className="flex flex-wrap gap-2">
                    <button type="button" onClick={() => restaurarHerencia(campo.key)} disabled={saving || fuente !== 'USUARIO'} className="px-3 py-2 border rounded-lg text-xs hover:bg-gray-50 disabled:opacity-40" data-testid={'btn-restaurar-' + campo.key}>Restaurar herencia</button>
                    {dirty[campo.key] && <span className="self-center text-xs text-blue-700">Cambio sin guardar</span>}
                  </div>
                </div>
              </div>
            );
          })}
          <div className="p-5 flex flex-wrap items-center justify-between gap-3 bg-gray-50">
            <p className="text-xs text-gray-500">Solo se guardan los campos que modificaste. La API valida tu permiso y el alcance de la unidad.</p>
            <button type="button" onClick={guardarCambios} disabled={saving || loading || !Object.values(dirty).some(Boolean) || !unidadCanonValida} className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-blue-600 text-white text-sm font-medium hover:bg-blue-700 disabled:opacity-50" data-testid="btn-guardar-config-margen">
              {saving ? <RefreshCw className="w-4 h-4 animate-spin" /> : <Check className="w-4 h-4" />}
              Guardar mi configuración
            </button>
          </div>
        </div>
      )}
    </div>
  );
};

// ==================== COMPONENTE PRINCIPAL ====================

const CostosMargenesContent = () => {
  const { selected: corpSelected } = useCorporateFilters();
  const unidadNegocio = corpSelected?.unidades_negocio || '';
  const [activeTab, setActiveTab] = useState('productos');
  const [pantallaCompleta, setPantallaCompleta] = useState(false);
  const [simulacionModal, setSimulacionModal] = useState({ open: false, producto: null });

  useEffect(() => {
    if (!pantallaCompleta) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') setPantallaCompleta(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [pantallaCompleta]);

  const handleSimularPrecio = (producto) => {
    setSimulacionModal({ open: true, producto });
  };

  const handleSolicitudCreada = (solicitud) => {
    // Cambiar a tab de solicitudes
    setActiveTab('solicitudes');
  };

  return (
    <div
      className={pantallaCompleta ? 'fixed inset-0 z-40 overflow-y-auto bg-gray-50 p-4' : 'p-6 bg-gray-50 min-h-screen'}
      data-testid="costos-margenes-container"
      data-fullscreen={pantallaCompleta ? 'true' : 'false'}
    >
      {/* Header */}
      <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-gray-800">Costos y Márgenes</h1>
          <p className="text-gray-500 text-sm mt-1">
            Análisis de recetas, insumos, márgenes y gestión de precios
          </p>
        </div>
        <button
          type="button"
          onClick={() => setPantallaCompleta(prev => !prev)}
          className="inline-flex items-center gap-2 px-3 py-2 bg-white border border-gray-200 rounded-lg text-sm text-gray-700 hover:bg-gray-100 shadow-sm transition-colors"
          title={pantallaCompleta ? 'Salir de pantalla completa (Esc)' : 'Ver en pantalla completa'}
          data-testid="btn-toggle-fullscreen"
        >
          {pantallaCompleta ? <Minimize2 className="w-4 h-4" /> : <Maximize2 className="w-4 h-4" />}
          <span>{pantallaCompleta ? 'Pantalla normal' : 'Pantalla completa'}</span>
        </button>
      </div>
      
      {/* Tabs */}
      <div className="mb-6">
        <div className="border-b border-gray-200">
          <nav className="flex gap-4">
            <button
              onClick={() => setActiveTab('productos')}
              className={`py-3 px-1 border-b-2 font-medium text-sm transition-colors ${
                activeTab === 'productos'
                  ? 'border-blue-600 text-blue-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300'
              }`}
              data-testid="tab-productos"
            >
              <div className="flex items-center gap-2">
                <Package className="w-4 h-4" />
                Resumen / Productos
              </div>
            </button>
            <button
              onClick={() => setActiveTab('precios-sugeridos')}
              className={`py-3 px-1 border-b-2 font-medium text-sm transition-colors ${
                activeTab === 'precios-sugeridos'
                  ? 'border-purple-600 text-purple-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300'
              }`}
              data-testid="tab-precios-sugeridos"
            >
              <div className="flex items-center gap-2">
                <Target className="w-4 h-4" />
                Precios Sugeridos
              </div>
            </button>
            <button
              onClick={() => setActiveTab('rangos-vinos')}
              className={`py-3 px-1 border-b-2 font-medium text-sm transition-colors ${
                activeTab === 'rangos-vinos'
                  ? 'border-amber-600 text-amber-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300'
              }`}
              data-testid="tab-rangos-vinos"
            >
              <div className="flex items-center gap-2">
                <Wine className="w-4 h-4" />
                Rangos Vinos
              </div>
            </button>
            <button
              onClick={() => setActiveTab('solicitudes')}
              className={`py-3 px-1 border-b-2 font-medium text-sm transition-colors ${
                activeTab === 'solicitudes'
                  ? 'border-blue-600 text-blue-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300'
              }`}
              data-testid="tab-solicitudes"
            >
              <div className="flex items-center gap-2">
                <FileText className="w-4 h-4" />
                Solicitudes de Precio
              </div>
            </button>
            <button
              onClick={() => setActiveTab('reglas-margen')}
              className={`py-3 px-1 border-b-2 font-medium text-sm transition-colors ${
                activeTab === 'reglas-margen'
                  ? 'border-orange-600 text-orange-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300'
              }`}
              data-testid="tab-reglas-margen"
            >
              <div className="flex items-center gap-2">
                <AlertTriangle className="w-4 h-4" />
                Reglas de Margen
              </div>
            </button>
            <button
              onClick={() => setActiveTab('configuracion')}
              className={`py-3 px-1 border-b-2 font-medium text-sm transition-colors ${
                activeTab === 'configuracion'
                  ? 'border-slate-600 text-slate-700'
                  : 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300'
              }`}
              data-testid="tab-configuracion-margenes"
            >
              <div className="flex items-center gap-2">
                <Settings className="w-4 h-4" />
                Mi Configuración
              </div>
            </button>
          </nav>
        </div>
      </div>
      
      {/* Contenido del Tab */}
      {activeTab === 'productos' && (
        <TabProductos onSimularPrecio={handleSimularPrecio} />
      )}
      
      {activeTab === 'precios-sugeridos' && (
        <TabPreciosSugeridos />
      )}
      
      {activeTab === 'rangos-vinos' && (
        <TabRangosVinos />
      )}
      
      {activeTab === 'solicitudes' && (
        <TabSolicitudesPrecio />
      )}
      
      {activeTab === 'reglas-margen' && (
        <TabReglasMargen unidad={unidadNegocio} />
      )}

      {activeTab === 'configuracion' && (
        <TabConfiguracionMargenPersonal unidad={unidadNegocio} />
      )}
      
      {/* Modal de simulación */}
      <SimulacionPrecioModal
        isOpen={simulacionModal.open}
        onClose={() => setSimulacionModal({ open: false, producto: null })}
        producto={simulacionModal.producto}
        unidad={unidadNegocio}
        onCrearSolicitud={handleSolicitudCreada}
      />
    </div>
  );
};

// CANÓNICO: provee Corporate Filters (unidad de negocio) a todo el módulo,
// igual que Finanzas/Propinas/DashboardIA. Fuente única, sin filtros duplicados.
const CostosMargenes = () => (
  <CorporateFiltersProvider scope="comercial.costos_margenes">
    <CostosMargenesContent />
  </CorporateFiltersProvider>
);

export default CostosMargenes;
