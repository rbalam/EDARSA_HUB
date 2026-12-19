// Contrato canónico puro para periodos comerciales.
// Sin dependencias externas ni efectos secundarios.

export const normalizarModoContratoPeriodo = (modo) => {
  if (modo === 'historico') {
    return 'mensual';
  }

  if (modo === 'ventas_dia' || modo === 'mensual') {
    return modo;
  }

  throw new Error(
    `Modo de contrato comercial no soportado: ${String(modo)}`
  );
};

const _hasActualMetrics = (actual) => (
  Boolean(actual)
  && (
    Number(actual.dias || 0) > 0
    || Number(actual.ventas || 0) > 0
  )
);

const _pickPositiveAverage = (actualValue, fallbackValue, hasActual) => {
  if (
    hasActual
    && actualValue !== null
    && actualValue !== undefined
    && Number(actualValue) > 0
  ) {
    return actualValue;
  }
  if (fallbackValue !== null && fallbackValue !== undefined) {
    return fallbackValue;
  }
  return actualValue ?? null;
};

export const construirParametrosContratoDia = (responseData) => {
  const unidades = Array.isArray(responseData?.unidades) ? responseData.unidades : [];
  const fechasPorUnidad = {};
  const unitKeys = [];

  unidades.forEach((unidad) => {
    const key = unidad.unidad_negocio_codigo || unidad.unidad_negocio_id || unidad.id || unidad.server_id;
    if (!key) return;
    unitKeys.push(key);
    const fechaUnidad = unidad.fecha_operacion ? String(unidad.fecha_operacion).slice(0, 10) : null;
    if (fechaUnidad) {
      fechasPorUnidad[key] = fechaUnidad;
    }
  });

  const singleDate = responseData?.periodo?.fecha_operacion
    ? String(responseData.periodo.fecha_operacion).slice(0, 10)
    : null;
  const fechasUnicas = [...new Set(Object.values(fechasPorUnidad))].sort();
  const fechaGeneral = singleDate || (fechasUnicas.length > 0 ? fechasUnicas[fechasUnicas.length - 1] : null);

  return {
    modo: 'ventas_dia',
    fechaInicio: fechaGeneral,
    fechaFin: fechaGeneral,
    fechaCorteDatos: fechaGeneral,
    unidades: unitKeys,
    fechasPorUnidad,
  };
};

export const construirParametrosContratoHistorico = (periodosHistoricos = [], totals = {}, units = []) => {
  const unitKeys = (units || [])
    .map((unidad) => (
      unidad.unidad_negocio_codigo
      || unidad.unidad_negocio_id
      || unidad.id
      || unidad.server_id
    ))
    .filter(Boolean);

  const esUnSoloMes = (
    Array.isArray(periodosHistoricos)
    && periodosHistoricos.length === 1
    && Array.isArray(periodosHistoricos[0]?.months)
    && periodosHistoricos[0].months.length === 1
  );

  if (esUnSoloMes) {
    const year = Number(periodosHistoricos[0].year);
    const month = Number(periodosHistoricos[0].months[0]);
    const lastDay = new Date(Date.UTC(year, month, 0)).getUTCDate();
    const mm = String(month).padStart(2, '0');
    const dd = String(lastDay).padStart(2, '0');
    const fechaInicio = `${year}-${mm}-01`;
    const fechaFin = `${year}-${mm}-${dd}`;
    const fechaCorteDatos = totals?.fecha_max
      ? String(totals.fecha_max).slice(0, 10)
      : fechaFin;
    return {
      modo: 'historico',
      fechaInicio,
      fechaFin,
      fechaCorteDatos,
      unidades: unitKeys,
    };
  }

  return {
    modo: 'historico',
    fechaInicio: totals?.fecha_min ? String(totals.fecha_min).slice(0, 10) : null,
    fechaFin: totals?.fecha_max ? String(totals.fecha_max).slice(0, 10) : null,
    fechaCorteDatos: totals?.fecha_max ? String(totals.fecha_max).slice(0, 10) : null,
    unidades: unitKeys,
  };
};

export const resolverPresentacionProyeccion = (data, esMultiMes = false) => {
  const projection = data?.projection_semantics
    || data?.proyeccion_semantica
    || null;

  if (projection) {
    return {
      enabled: Boolean(projection.enabled),
      status: projection.status || 'NOT_APPLICABLE',
      title: projection.title || 'No aplica',
      subtitle: projection.subtitle || null,
      value: projection.value ?? null,
      comparisonValue: projection.comparison_value ?? null,
      comparisonLabel: projection.comparison_label || null,
    };
  }

  const isCurrentOperation = Boolean(data?.periodo?.modo_ventas_dia);
  const isHistorical = Boolean(data?.periodo?.modo_historico_explicito);
  const isDateRange = Boolean(data?.periodo?.modo_rango_fechas);
  const periodoCerrado = data?.periodo?.periodo_cerrado;
  const backendProjection = data?.totales?.proyeccion;
  const hasBackendProjection = backendProjection !== null && backendProjection !== undefined;

  if (isCurrentOperation) {
    if (hasBackendProjection) {
      return {
        enabled: true,
        status: 'IN_PROGRESS',
        title: data?.periodo?.etiquetas?.titulo_proyeccion || 'Proyección del día',
        subtitle: data?.totales?.proyeccion_confianza
          ? `Estimador canónico (${data.totales.proyeccion_confianza})`
          : 'Estimador canónico por días equivalentes',
        value: backendProjection,
        comparisonValue: data?.totales?.var_proy_vs_año ?? data?.totales?.var_proy_vs_mes ?? null,
        comparisonLabel: data?.totales?.var_proy_vs_año != null ? 'vs Día Año Ant.' : 'vs Día Ant.',
      };
    }

    return {
      enabled: false,
      status: 'IN_PROGRESS_NO_PROJECTION',
      title: 'Operación en curso',
      subtitle: 'Venta acumulada vigente',
      value: data?.totales?.ventas ?? 0,
      comparisonValue: null,
      comparisonLabel: null,
    };
  }

  if (esMultiMes || (isHistorical && periodoCerrado === true)) {
    return {
      enabled: false,
      status: 'FINAL',
      title: 'Venta final',
      subtitle: 'Periodo cerrado',
      value: data?.totales?.ventas ?? 0,
      comparisonValue: null,
      comparisonLabel: null,
    };
  }

  if (hasBackendProjection && periodoCerrado === false) {
    return {
      enabled: true,
      status: 'IN_PROGRESS',
      title: data?.periodo?.etiquetas?.titulo_proyeccion || 'Proyección del periodo',
      subtitle: data?.totales?.proyeccion_confianza
        ? `Estimador canónico (${data.totales.proyeccion_confianza})`
        : 'Calculada por el backend',
      value: backendProjection,
      comparisonValue: data?.totales?.var_proy_vs_año ?? null,
      comparisonLabel: 'vs periodo comparable',
    };
  }

  if (isHistorical || isDateRange) {
    return {
      enabled: false,
      status: 'NOT_APPLICABLE',
      title: 'Venta del periodo',
      subtitle: 'Resultado real',
      value: data?.totales?.ventas ?? 0,
      comparisonValue: null,
      comparisonLabel: null,
    };
  }

  if (hasBackendProjection) {
    return {
      enabled: true,
      status: 'IN_PROGRESS',
      title: data?.periodo?.etiquetas?.titulo_proyeccion || 'Proyección del periodo',
      subtitle: 'Calculada por el backend',
      value: backendProjection,
      comparisonValue: data?.totales?.var_proy_vs_año ?? null,
      comparisonLabel: 'vs periodo comparable',
    };
  }

  return {
    enabled: false,
    status: 'FINAL',
    title: 'Venta final',
    subtitle: 'Periodo cerrado',
    value: data?.totales?.ventas ?? 0,
    comparisonValue: null,
    comparisonLabel: null,
  };
};

export const aplicarContratoPeriodo = (responseData, contratoGeneral, contratosUnidad = {}) => {
  const contrato = contratoGeneral?.data || contratoGeneral || null;
  if (!responseData) return responseData;
  const hasUnitContracts = contratosUnidad && Object.keys(contratosUnidad).length > 0;
  if (!contrato && !hasUnitContracts) return responseData;

  if (contrato) {
    const actual = contrato.actual || {};
    const inmediato = contrato.comparativos?.inmediato || {};
    const anual = contrato.comparativos?.anual || {};
    const proyeccion = contrato.proyeccion || {};
    const unidadesConDatos = contrato.unidades_con_datos || {};
    const hasActual = _hasActualMetrics(actual);

    responseData.periodo = {
      ...(responseData.periodo || {}),
      modo_periodo: contrato.modo_periodo,
      fecha_corte_datos: contrato.periodos?.fecha_corte_datos,
      periodo_cerrado: contrato.periodos?.periodo_cerrado,
      etiquetas: contrato.etiquetas || {}
    };

    responseData.totales = {
      ...(responseData.totales || {}),
      pax_promedio: _pickPositiveAverage(actual.pax_promedio, responseData.totales?.pax_promedio, hasActual),
      cheque_promedio: _pickPositiveAverage(actual.cheque_promedio, responseData.totales?.cheque_promedio, hasActual),
      ticket_promedio: _pickPositiveAverage(actual.cheque_promedio, responseData.totales?.ticket_promedio, hasActual),
      proyeccion: proyeccion.proyeccion_total ?? responseData.totales?.proyeccion ?? null,
      var_vs_mes_ant: inmediato.var_ventas ?? responseData.totales?.var_vs_mes_ant ?? null,
      var_vs_año_ant: anual.var_ventas ?? responseData.totales?.var_vs_año_ant ?? null,
      var_pax_mes: inmediato.var_pax ?? responseData.totales?.var_pax_mes ?? null,
      var_pax_año: anual.var_pax ?? responseData.totales?.var_pax_año ?? null,
      var_cheques_mes: inmediato.var_cheques ?? responseData.totales?.var_cheques_mes ?? null,
      var_cheques_año: anual.var_cheques ?? responseData.totales?.var_cheques_año ?? null,
      var_proy_vs_mes: inmediato.var_proyeccion ?? responseData.totales?.var_proy_vs_mes ?? null,
      var_proy_vs_año: anual.var_proyeccion ?? responseData.totales?.var_proy_vs_año ?? null,
      ventas_ant: inmediato.ventas ?? responseData.totales?.ventas_ant ?? null,
      ventas_año: anual.ventas ?? responseData.totales?.ventas_año ?? null,
      pax_ant: inmediato.pax ?? responseData.totales?.pax_ant ?? null,
      pax_año: anual.pax ?? responseData.totales?.pax_año ?? null,
      cheques_ant: inmediato.cheques ?? responseData.totales?.cheques_ant ?? null,
      cheques_año: anual.cheques ?? responseData.totales?.cheques_año ?? null,
      unidades_periodo_ant: unidadesConDatos.periodo_anterior ?? null,
      unidades_año_ant: unidadesConDatos.anio_anterior ?? null,
      proyeccion_detalle: proyeccion.detalle || [],
      proyeccion_metodo: proyeccion.metodo || null,
      proyeccion_confianza: proyeccion.nivel_confianza || null
    };

    responseData.status_summary = {
      ...(responseData.status_summary || {}),
      unidades_data_ok: unidadesConDatos.actual ?? responseData.status_summary?.unidades_data_ok ?? responseData.unidades?.length ?? 0
    };
  }

  responseData.unidades = (responseData.unidades || []).map((unidad) => {
    const key = unidad.unidad_negocio_codigo || unidad.unidad_negocio_id || unidad.id || unidad.server_id;
    const contratoUnidad = contratosUnidad[key]?.data || contratosUnidad[key] || null;
    if (!contratoUnidad) return unidad;

    const actualUnidad = contratoUnidad.actual || {};
    const compInmediato = contratoUnidad.comparativos?.inmediato || {};
    const compAnual = contratoUnidad.comparativos?.anual || {};
    const proyUnidad = contratoUnidad.proyeccion || {};
    const hasActualUnidad = _hasActualMetrics(actualUnidad);

    return {
      ...unidad,
      pax_promedio: _pickPositiveAverage(actualUnidad.pax_promedio, unidad.pax_promedio, hasActualUnidad),
      cheque_promedio: _pickPositiveAverage(actualUnidad.cheque_promedio, unidad.cheque_promedio, hasActualUnidad),
      ticket_promedio: _pickPositiveAverage(actualUnidad.cheque_promedio, unidad.ticket_promedio, hasActualUnidad),
      proyeccion: proyUnidad.proyeccion_total ?? unidad.proyeccion ?? null,
      var_vs_mes_ant: compInmediato.var_ventas ?? unidad.var_vs_mes_ant ?? null,
      var_vs_año_ant: compAnual.var_ventas ?? unidad.var_vs_año_ant ?? null,
      var_pax_mes: compInmediato.var_pax ?? unidad.var_pax_mes ?? null,
      var_pax_año: compAnual.var_pax ?? unidad.var_pax_año ?? null,
      var_cheques_mes: compInmediato.var_cheques ?? unidad.var_cheques_mes ?? null,
      var_cheques_año: compAnual.var_cheques ?? unidad.var_cheques_año ?? null,
      var_proy_vs_mes: compInmediato.var_proyeccion ?? unidad.var_proy_vs_mes ?? null,
      var_proy_vs_año: compAnual.var_proyeccion ?? unidad.var_proy_vs_año ?? null,
      ventas_ant: compInmediato.ventas ?? unidad.ventas_ant ?? null,
      ventas_año: compAnual.ventas ?? unidad.ventas_año ?? null,
      pax_ant: compInmediato.pax ?? unidad.pax_ant ?? null,
      pax_año: compAnual.pax ?? unidad.pax_año ?? null,
      cheques_ant: compInmediato.cheques ?? unidad.cheques_ant ?? null,
      cheques_año: compAnual.cheques ?? unidad.cheques_año ?? null,
      proyeccion_detalle: proyUnidad.detalle || [],
      proyeccion_metodo: proyUnidad.metodo || null,
      proyeccion_confianza: proyUnidad.nivel_confianza || null
    };
  });

  if (contrato) {
    responseData._contrato_periodo = contrato;
  }
  return responseData;
};
