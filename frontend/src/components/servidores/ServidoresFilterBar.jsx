import React from 'react';
import { Input } from '@/components/ui/input';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Search, X, Shield, CheckCircle2, AlertCircle, HelpCircle, Server } from 'lucide-react';

/**
 * Barra de resumen de salud real y filtros canónicos (Empresa / Unidad / Sucursal / Estado / Salud)
 * para la pantalla Conexiones Universales de Servidores.
 */
const ServidoresFilterBar = ({
  summary,
  filters,
  onFilterChange,
  onClearFilters,
  catalogOptions,
  totalCount,
  filteredCount,
  loadingCatalog = false,
  testIdPrefix = 'servidores',
}) => {
  const hasActiveFilters = Boolean(
    (filters.search && filters.search.trim())
    || (filters.empresaId && filters.empresaId !== 'all')
    || (filters.unidadId && filters.unidadId !== 'all')
    || (filters.sucursalId && filters.sucursalId !== 'all')
    || (filters.activeState && filters.activeState !== 'all')
    || (filters.healthState && filters.healthState !== 'all')
  );

  return (
    <div className="space-y-3 mb-4" data-testid={`${testIdPrefix}-filter-bar`}>
      {/* Tarjetas de resumen de salud real (nunca inferida por activo=true) */}
      {summary && (
        <div
          className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3"
          data-testid={`${testIdPrefix}-health-summary`}
        >
          <div className="rounded-lg border border-zinc-200 bg-white p-3">
            <div className="flex items-center justify-between text-xs text-zinc-500">
              <span>Total</span>
              <Server className="h-3.5 w-3.5 text-zinc-400" />
            </div>
            <p className="text-xl font-bold text-zinc-900 mt-1">{summary.total}</p>
            <p className="text-[11px] text-zinc-500">
              {summary.active} activas · {summary.inactive} inactivas
            </p>
          </div>

          <div className="rounded-lg border border-green-200 bg-green-50/50 p-3">
            <div className="flex items-center justify-between text-xs text-green-700">
              <span>Saludable (evidencia)</span>
              <CheckCircle2 className="h-3.5 w-3.5 text-green-600" />
            </div>
            <p className="text-xl font-bold text-green-800 mt-1">{summary.healthy}</p>
            <p className="text-[11px] text-green-700/80">Con última prueba exitosa</p>
          </div>

          <div className="rounded-lg border border-red-200 bg-red-50/50 p-3">
            <div className="flex items-center justify-between text-xs text-red-700">
              <span>Con error</span>
              <AlertCircle className="h-3.5 w-3.5 text-red-600" />
            </div>
            <p className="text-xl font-bold text-red-800 mt-1">{summary.error + summary.warning}</p>
            <p className="text-[11px] text-red-700/80">Requieren revisión</p>
          </div>

          <div className="rounded-lg border border-zinc-200 bg-zinc-50/70 p-3">
            <div className="flex items-center justify-between text-xs text-zinc-600">
              <span>Sin evidencia</span>
              <HelpCircle className="h-3.5 w-3.5 text-zinc-400" />
            </div>
            <p className="text-xl font-bold text-zinc-800 mt-1">{summary.noEvidence}</p>
            <p className="text-[11px] text-zinc-500">Aún sin prueba registrada</p>
          </div>

          <div className="rounded-lg border border-amber-200 bg-amber-50/50 p-3 col-span-2 sm:col-span-1">
            <div className="flex items-center justify-between text-xs text-amber-800">
              <span>CORE protegidas</span>
              <Shield className="h-3.5 w-3.5 text-amber-600" />
            </div>
            <p className="text-xl font-bold text-amber-900 mt-1">{summary.coreProtected}</p>
            <p className="text-[11px] text-amber-800/80">Solo lectura en interfaz</p>
          </div>
        </div>
      )}

      {/* Controles de filtrado canónico */}
      <div className="rounded-lg border border-zinc-200 bg-zinc-50/70 p-3 space-y-3">
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-2.5">
          {/* Búsqueda libre */}
          <div className="relative">
            <Search className="h-4 w-4 text-zinc-400 absolute left-2.5 top-2.5 pointer-events-none" />
            <Input
              type="search"
              value={filters.search}
              onChange={(e) => onFilterChange({ search: e.target.value })}
              placeholder="Buscar nombre, host, URL..."
              aria-label="Buscar conexiones por nombre, host o URL"
              className="pl-8 bg-white h-9 text-sm"
              data-testid={`${testIdPrefix}-search-input`}
            />
          </div>

          {/* Empresa */}
          <Select
            value={filters.empresaId}
            onValueChange={(value) => onFilterChange({
              empresaId: value,
              unidadId: 'all',
              sucursalId: 'all',
            })}
            disabled={loadingCatalog}
          >
            <SelectTrigger
              className="bg-white h-9 text-sm"
              aria-label="Filtrar por empresa"
              data-testid={`${testIdPrefix}-filter-empresa`}
            >
              <SelectValue placeholder="Empresa: Todas" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Todas las empresas</SelectItem>
              {(catalogOptions?.empresas || []).map((emp) => (
                <SelectItem key={emp.id} value={emp.id}>
                  {emp.nombre}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          {/* Unidad de Negocio */}
          <Select
            value={filters.unidadId}
            onValueChange={(value) => onFilterChange({
              unidadId: value,
              sucursalId: 'all',
            })}
            disabled={loadingCatalog}
          >
            <SelectTrigger
              className="bg-white h-9 text-sm"
              aria-label="Filtrar por unidad de negocio"
              data-testid={`${testIdPrefix}-filter-unidad`}
            >
              <SelectValue placeholder="Unidad: Todas" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Todas las unidades</SelectItem>
              {(catalogOptions?.unidades || []).map((unit) => (
                <SelectItem key={unit.id} value={unit.id}>
                  {unit.nombre}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          {/* Sucursal */}
          <Select
            value={filters.sucursalId}
            onValueChange={(value) => onFilterChange({ sucursalId: value })}
            disabled={loadingCatalog}
          >
            <SelectTrigger
              className="bg-white h-9 text-sm"
              aria-label="Filtrar por sucursal"
              data-testid={`${testIdPrefix}-filter-sucursal`}
            >
              <SelectValue placeholder="Sucursal: Todas" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Todas las sucursales</SelectItem>
              {(catalogOptions?.sucursales || []).map((suc) => (
                <SelectItem key={suc.id} value={suc.id}>
                  {suc.nombre}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          {/* Estado Activo/Inactivo */}
          <Select
            value={filters.activeState}
            onValueChange={(value) => onFilterChange({ activeState: value })}
          >
            <SelectTrigger
              className="bg-white h-9 text-sm"
              aria-label="Filtrar por estado activo o inactivo"
              data-testid={`${testIdPrefix}-filter-active`}
            >
              <SelectValue placeholder="Estado: Todos" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Activas e inactivas</SelectItem>
              <SelectItem value="active">Solo activas</SelectItem>
              <SelectItem value="inactive">Solo inactivas</SelectItem>
            </SelectContent>
          </Select>

          {/* Estado de Salud */}
          <Select
            value={filters.healthState}
            onValueChange={(value) => onFilterChange({ healthState: value })}
          >
            <SelectTrigger
              className="bg-white h-9 text-sm"
              aria-label="Filtrar por estado de salud"
              data-testid={`${testIdPrefix}-filter-health`}
            >
              <SelectValue placeholder="Salud: Todas" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Cualquier salud</SelectItem>
              <SelectItem value="healthy">Saludable (con evidencia)</SelectItem>
              <SelectItem value="error">Con error</SelectItem>
              <SelectItem value="warning">Conexión parcial</SelectItem>
              <SelectItem value="no_evidence">Sin evidencia</SelectItem>
            </SelectContent>
          </Select>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-zinc-600">
          <span data-testid={`${testIdPrefix}-filter-count`}>
            Mostrando <strong>{filteredCount}</strong> de <strong>{totalCount}</strong> conexiones
          </span>
          {hasActiveFilters && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={onClearFilters}
              className="h-7 px-2 text-xs text-zinc-700 hover:bg-zinc-200/70"
              data-testid={`${testIdPrefix}-clear-filters`}
            >
              <X className="h-3.5 w-3.5 mr-1" />
              Limpiar filtros
            </Button>
          )}
        </div>
      </div>
    </div>
  );
};

export default ServidoresFilterBar;
