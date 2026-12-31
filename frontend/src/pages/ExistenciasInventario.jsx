/**
 * ExistenciasInventario.jsx — Consulta SQL-First y NO-LIVE de Existencias de Inventario (M6 Ola 2C)
 *
 * Sustituye ComingSoonPage en /inventarios/existencias.
 * - Fuente única: /api/v2/existencias/* (SQL EDARSAHUB, NO-LIVE, cero MongoDB).
 * - Unidades canónicas desde unidadesNegocioService (dbo.Unidades_Negocio).
 * - Preserva SKUs con cantidad cero por defecto (regla #6).
 * - KPIs autoritativos calculados por el backend (el frontend solo presenta).
 */

import { useState, useEffect, useCallback } from 'react';
import {
  Package,
  RefreshCw,
  Search,
  Building2,
  Warehouse,
  AlertTriangle,
  Database,
  CheckCircle2,
  XCircle,
} from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { fetchUnidadesNegocio } from '@/services/unidadesNegocioService';
import { getExistencias, getExistenciasAlmacenes } from '@/services/operativoApi';

const formatCurrency = (value) =>
  new Intl.NumberFormat('es-MX', {
    style: 'currency',
    currency: 'MXN',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(Number(value || 0));

const formatNumber = (value) =>
  new Intl.NumberFormat('es-MX', {
    minimumFractionDigits: 0,
    maximumFractionDigits: 3,
  }).format(Number(value || 0));

const ExistenciasInventario = () => {
  const [unidades, setUnidades] = useState([]);
  const [unidadSeleccionada, setUnidadSeleccionada] = useState('');
  const [almacenes, setAlmacenes] = useState([]);
  const [almacenId, setAlmacenId] = useState('');
  const [busqueda, setBusqueda] = useState('');
  const [incluirCero, setIncluirCero] = useState(true);
  const [soloCero, setSoloCero] = useState(false);
  const [soloNegativas, setSoloNegativas] = useState(false);

  const [items, setItems] = useState([]);
  const [resumen, setResumen] = useState(null);
  const [fuenteTabla, setFuenteTabla] = useState('dbo.Inventario_Existencias');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    let active = true;
    fetchUnidadesNegocio()
      .then((list) => {
        if (!active) return;
        const rows = Array.isArray(list) ? list : [];
        setUnidades(rows);
        if (rows.length > 0 && !unidadSeleccionada) {
          setUnidadSeleccionada(String(rows[0].unidad_negocio_pk || rows[0].id || rows[0].codigo || ''));
        }
      })
      .catch((err) => {
        if (active) setError(err?.message || 'No se pudieron cargar las unidades de negocio.');
      });
    return () => {
      active = false;
    };
  }, []);

  const cargarAlmacenes = useCallback(async (unidadRef) => {
    if (!unidadRef) {
      setAlmacenes([]);
      return;
    }
    try {
      const res = await getExistenciasAlmacenes(unidadRef);
      setAlmacenes(Array.isArray(res?.almacenes) ? res.almacenes : []);
    } catch (_err) {
      setAlmacenes([]);
    }
  }, []);

  const cargarExistencias = useCallback(async () => {
    if (!unidadSeleccionada) return;
    setLoading(true);
    setError(null);
    try {
      const data = await getExistencias({
        unidad: unidadSeleccionada,
        almacen_id: almacenId || undefined,
        q: busqueda.trim() || undefined,
        incluir_cero: incluirCero,
        solo_cero: soloCero,
        solo_negativas: soloNegativas,
        limit: 250,
      });
      setItems(Array.isArray(data?.items) ? data.items : []);
      setResumen(data?.resumen || null);
      if (data?.fuente_tabla) setFuenteTabla(data.fuente_tabla);
    } catch (err) {
      setError(err?.message || 'Error al consultar existencias canónicas.');
      setItems([]);
      setResumen(null);
    } finally {
      setLoading(false);
    }
  }, [unidadSeleccionada, almacenId, busqueda, incluirCero, soloCero, soloNegativas]);

  useEffect(() => {
    setAlmacenId('');
    cargarAlmacenes(unidadSeleccionada);
  }, [unidadSeleccionada, cargarAlmacenes]);

  useEffect(() => {
    cargarExistencias();
  }, [cargarExistencias]);

  return (
    <div className="space-y-6" data-testid="existencias-inventario-page">
      <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-zinc-900 flex items-center gap-2">
            <Package className="h-6 w-6 text-blue-600" />
            Existencias de Inventario
          </h1>
          <p className="text-sm text-zinc-500 mt-1 flex items-center gap-2">
            <Database className="h-4 w-4 text-emerald-600" />
            <span>Fuente SQL-First · NO-LIVE · {fuenteTabla}</span>
          </p>
        </div>

        <Button
          onClick={cargarExistencias}
          disabled={loading || !unidadSeleccionada}
          data-testid="existencias-refresh-btn"
        >
          <RefreshCw className={`h-4 w-4 mr-2 ${loading ? 'animate-spin' : ''}`} />
          Actualizar
        </Button>
      </div>

      {/* Filtros canónicos */}
      <Card>
        <CardContent className="pt-6">
          <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
            <div>
              <label className="text-xs font-medium text-zinc-600 mb-1 flex items-center gap-1">
                <Building2 className="h-3.5 w-3.5" />
                Unidad de Negocio
              </label>
              <select
                value={unidadSeleccionada}
                onChange={(e) => setUnidadSeleccionada(e.target.value)}
                className="w-full h-10 px-3 rounded-md border border-zinc-200 bg-white text-sm"
                data-testid="existencias-unidad-select"
              >
                <option value="">Seleccione unidad...</option>
                {unidades.map((u) => {
                  const val = String(u.unidad_negocio_pk || u.id || u.codigo);
                  return (
                    <option key={val} value={val}>
                      {u.nombre || u.unidad_negocio_nombre || u.codigo}
                    </option>
                  );
                })}
              </select>
            </div>

            <div>
              <label className="text-xs font-medium text-zinc-600 mb-1 flex items-center gap-1">
                <Warehouse className="h-3.5 w-3.5" />
                Almacén
              </label>
              <select
                value={almacenId}
                onChange={(e) => setAlmacenId(e.target.value)}
                className="w-full h-10 px-3 rounded-md border border-zinc-200 bg-white text-sm"
                data-testid="existencias-almacen-select"
              >
                <option value="">Todos los almacenes</option>
                {almacenes.map((a) => (
                  <option key={a.almacen_id} value={a.almacen_id}>
                    {a.nombre_almacen || a.codigo_almacen || a.almacen_id}
                  </option>
                ))}
              </select>
            </div>

            <div className="md:col-span-2">
              <label className="text-xs font-medium text-zinc-600 mb-1 block">
                Buscar SKU o producto
              </label>
              <div className="relative">
                <Search className="h-4 w-4 text-zinc-400 absolute left-3 top-1/2 -translate-y-1/2" />
                <Input
                  value={busqueda}
                  onChange={(e) => setBusqueda(e.target.value)}
                  placeholder="Código o descripción de insumo..."
                  className="pl-9"
                  data-testid="existencias-search-input"
                />
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-6 mt-4 pt-3 border-t border-zinc-100 text-sm">
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={incluirCero}
                onChange={(e) => {
                  setIncluirCero(e.target.checked);
                  if (!e.target.checked) setSoloCero(false);
                }}
                data-testid="existencias-incluir-cero"
              />
              <span>Preservar SKUs con cantidad 0</span>
            </label>
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={soloCero}
                onChange={(e) => {
                  setSoloCero(e.target.checked);
                  if (e.target.checked) {
                    setIncluirCero(true);
                    setSoloNegativas(false);
                  }
                }}
                data-testid="existencias-solo-cero"
              />
              <span>Solo en cero</span>
            </label>
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={soloNegativas}
                onChange={(e) => {
                  setSoloNegativas(e.target.checked);
                  if (e.target.checked) setSoloCero(false);
                }}
                data-testid="existencias-solo-negativas"
              />
              <span>Solo existencias negativas</span>
            </label>
          </div>
        </CardContent>
      </Card>

      {/* KPIs autoritativos calculados por backend */}
      {resumen && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4" data-testid="existencias-kpi-grid">
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-xs font-medium text-zinc-500">Total SKUs</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="text-2xl font-bold text-zinc-900">{resumen.total_skus ?? 0}</div>
              <p className="text-xs text-zinc-500 mt-1">
                Con existencia positiva: {resumen.skus_con_existencia ?? 0}
              </p>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-xs font-medium text-zinc-500">SKUs en Cero</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="text-2xl font-bold text-amber-600">{resumen.skus_en_cero ?? 0}</div>
              <p className="text-xs text-zinc-500 mt-1">Preservados por regla canónica #6</p>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-xs font-medium text-zinc-500">Existencias Negativas</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="text-2xl font-bold text-red-600">{resumen.skus_negativos ?? 0}</div>
              <p className="text-xs text-zinc-500 mt-1">
                Sesiones provisionales activas: {resumen.sesiones_provisionales_activas ?? 0}
              </p>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-xs font-medium text-zinc-500">Valor Inventario (MXN)</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="text-2xl font-bold text-emerald-700">
                {formatCurrency(resumen.valor_total_mxn)}
              </div>
              <p className="text-xs text-zinc-500 mt-1">Cálculo autoritativo en backend</p>
            </CardContent>
          </Card>
        </div>
      )}

      {/* Error con reintento */}
      {error && (
        <div
          className="rounded-lg border border-red-200 bg-red-50 p-4 flex items-center justify-between gap-4"
          data-testid="existencias-error-banner"
        >
          <div className="flex items-center gap-2 text-sm text-red-700">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
          <Button variant="outline" size="sm" onClick={cargarExistencias}>
            Reintentar
          </Button>
        </div>
      )}

      {/* Tabla de existencias */}
      <Card>
        <CardContent className="p-0 overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-zinc-50 border-b border-zinc-200 text-zinc-600">
              <tr>
                <th className="text-left px-4 py-3 font-medium">SKU</th>
                <th className="text-left px-4 py-3 font-medium">Producto</th>
                <th className="text-left px-4 py-3 font-medium">Almacén</th>
                <th className="text-left px-4 py-3 font-medium">Unidad</th>
                <th className="text-right px-4 py-3 font-medium">Existencia</th>
                <th className="text-right px-4 py-3 font-medium">Costo Prom.</th>
                <th className="text-right px-4 py-3 font-medium">Valor MXN</th>
                <th className="text-center px-4 py-3 font-medium">Estado</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100">
              {loading && (
                <tr>
                  <td colSpan={8} className="px-4 py-10 text-center text-zinc-500">
                    Consultando existencias SQL-First...
                  </td>
                </tr>
              )}
              {!loading && items.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-4 py-10 text-center text-zinc-500">
                    No se encontraron existencias para el alcance y filtros seleccionados.
                  </td>
                </tr>
              )}
              {!loading &&
                items.map((item, idx) => (
                  <tr key={`${item.almacen_id}-${item.codigo_producto}-${idx}`} className="hover:bg-zinc-50">
                    <td className="px-4 py-2.5 font-mono text-xs text-zinc-700">{item.codigo_producto}</td>
                    <td className="px-4 py-2.5 text-zinc-900">{item.nombre_producto}</td>
                    <td className="px-4 py-2.5 text-zinc-600">{item.almacen_nombre || item.almacen_id}</td>
                    <td className="px-4 py-2.5 text-zinc-600">{item.unidad_base}</td>
                    <td
                      className={`px-4 py-2.5 text-right font-semibold ${
                        item.es_negativa
                          ? 'text-red-600'
                          : item.es_cero
                          ? 'text-amber-600'
                          : 'text-zinc-900'
                      }`}
                    >
                      {formatNumber(item.existencia_actual)}
                    </td>
                    <td className="px-4 py-2.5 text-right text-zinc-700">{formatCurrency(item.costo_promedio)}</td>
                    <td className="px-4 py-2.5 text-right font-medium text-zinc-900">
                      {formatCurrency(item.valor_total_mxn)}
                    </td>
                    <td className="px-4 py-2.5 text-center">
                      {item.es_negativa ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs bg-red-100 text-red-700">
                          <XCircle className="h-3 w-3" /> Negativa
                        </span>
                      ) : item.es_cero ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs bg-amber-100 text-amber-700">
                          En cero
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs bg-emerald-100 text-emerald-700">
                          <CheckCircle2 className="h-3 w-3" /> {item.sync_status || 'ACTIVE'}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </div>
  );
};

export default ExistenciasInventario;
