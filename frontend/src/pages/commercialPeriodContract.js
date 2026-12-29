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

  if (projection && !data?.periodo?.modo_ventas_dia) {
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
    if (Number.isFinite(data?.totales?.proyeccion_al_corte)) {
      return {
        enabled: true,
        status: 'IN_PROGRESS',
        title: 'Proyección al corte',
        subtitle: data.totales.base_corte || 'Sin base',
        value: data.totales.proyeccion_al_corte,
        comparisonValue: null,
        comparisonLabel: null,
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

const coincideCorteDiario = (base, c, fecha) => {
    const corte = c.periodos?.fecha_corte_datos;
    if (!fecha || !corte || String(fecha).slice(0, 10) !== String(corte).slice(0, 10)) return false;
    return ['ventas', 'pax', 'cheques'].every(key => {
      const a = base?.[key], b = c.actual?.[key];
      if (![a, b].every(v => (typeof v === 'number' || (typeof v === 'string' && v.trim())) && Number.isFinite(Number(v)))) return false;
      return key === 'ventas' ? Math.round(a * 100) === Math.round(b * 100) : Number(a) === Number(b);
    });
  };

export const proyeccionComercialHoy = (contrato, codigo, fecha, kpis) => {
  const proy = contrato?.proyeccion;
  const unidad = proy?.por_unidad?.[codigo];
  const base = { ventas: kpis.ventas_periodo, pax: kpis.pax_total, cheques: kpis.cheques_total };
  if (!unidad || !coincideCorteDiario(base, contrato, fecha) ||
      !coincideCorteDiario(base, { actual: unidad.actual, periodos: contrato.periodos }, fecha)) {
    return { estado: 'EN_CONCILIACION' };
  }
  if (!Number.isFinite(unidad.proyeccion_total)) return { estado: 'SIN_BASE' };
  return { estado: 'VIGENTE', base_corte: unidad.base_corte, al_corte: unidad.proyeccion_al_corte ?? null, importe: unidad.proyeccion_total, corte_local: proy.corte_local };
};

export const construirAlcancePresupuesto = (temporalSelection, data = null) => {
  const mode = temporalSelection?.mode || 'current_operational_day';
  const periodo = data?.periodo || null;

  if (mode === 'date_range') {
    const startDate = temporalSelection?.startDate
      ? String(temporalSelection.startDate).slice(0, 10)
      : (periodo?.fecha_inicio ? String(periodo.fecha_inicio).slice(0, 10) : null);
    const endDate = temporalSelection?.endDate
      ? String(temporalSelection.endDate).slice(0, 10)
      : (periodo?.fecha_fin ? String(periodo.fecha_fin).slice(0, 10) : startDate);
    const dataCoincideRango = (
      Boolean(periodo?.modo_rango_fechas)
      && String(periodo?.fecha_inicio || '').slice(0, 10) === startDate
      && String(periodo?.fecha_fin || '').slice(0, 10) === endDate
    );
    const fechaCorte = (
      dataCoincideRango && periodo?.fecha_corte_datos
        ? String(periodo.fecha_corte_datos).slice(0, 10)
        : endDate
    );
    return {
      fechaInicio: startDate,
      fechaFin: endDate,
      fechaCorte,
      incluirDiaActual: false,
      periodos: null,
    };
  }

  if (mode === 'historical_periods') {
    const periodosRaw = Array.isArray(temporalSelection?.periods)
      ? temporalSelection.periods
      : [];
    const claves = [];
    periodosRaw.forEach((entry) => {
      const anio = Number(entry?.year ?? entry?.anio);
      const meses = Array.isArray(entry?.months) ? entry.months : (entry?.meses || []);
      if (!Number.isInteger(anio)) return;
      meses.forEach((mes) => {
        const mNum = Number(mes);
        if (mNum >= 1 && mNum <= 12) {
          claves.push({ anio, mes: mNum, key: `${anio}-${String(mNum).padStart(2, '0')}` });
        }
      });
    });
    claves.sort((a, b) => a.key.localeCompare(b.key));
    const uniqueKeys = [...new Set(claves.map((item) => item.key))];

    if (claves.length > 0) {
      const primero = claves[0];
      const ultimo = claves[claves.length - 1];
      const lastDay = new Date(Date.UTC(ultimo.anio, ultimo.mes, 0)).getUTCDate();
      const fechaInicioSel = `${primero.anio}-${String(primero.mes).padStart(2, '0')}-01`;
      const fechaFinSel = `${ultimo.anio}-${String(ultimo.mes).padStart(2, '0')}-${String(lastDay).padStart(2, '0')}`;
      const dataCoincideHist = Boolean(periodo?.modo_historico_explicito);
      const fechaCorteHist = (
        dataCoincideHist && (periodo?.fecha_corte_datos || periodo?.fecha_fin)
          ? String(periodo.fecha_corte_datos || periodo.fecha_fin).slice(0, 10)
          : fechaFinSel
      );
      return {
        fechaInicio: fechaInicioSel,
        fechaFin: fechaFinSel,
        fechaCorte: fechaCorteHist,
        incluirDiaActual: false,
        periodos: uniqueKeys.length > 1 ? uniqueKeys.join(',') : null,
      };
    }

    return {
      fechaInicio: periodo?.fecha_inicio ? String(periodo.fecha_inicio).slice(0, 10) : null,
      fechaFin: periodo?.fecha_fin ? String(periodo.fecha_fin).slice(0, 10) : null,
      fechaCorte: (periodo?.fecha_corte_datos || periodo?.fecha_fin)
        ? String(periodo.fecha_corte_datos || periodo.fecha_fin).slice(0, 10)
        : null,
      incluirDiaActual: false,
      periodos: null,
    };
  }

  const fechaOp = (
    periodo?.modo_ventas_dia
      ? (
        periodo.fecha_operacion
        || (Array.isArray(periodo.fechas_operacion) && periodo.fechas_operacion.length > 0
          ? [...periodo.fechas_operacion].sort().slice(-1)[0]
          : null)
        || periodo.fecha_corte_datos
        || null
      )
      : null
  );
  return {
    fechaInicio: null,
    fechaFin: null,
    fechaCorte: fechaOp ? String(fechaOp).slice(0, 10) : null,
    incluirDiaActual: true,
    periodos: null,
  };
};


export const aplicarContratoPeriodo = (responseData, contratoGeneral, contratosUnidad = {}) => {
  let contrato = contratoGeneral?.data || contratoGeneral || null;
  if (!responseData) return responseData;
  const hasUnitContracts = contratosUnidad && Object.keys(contratosUnidad).length > 0;
  if (!contrato && !hasUnitContracts) return responseData;

  // El tablero ya calculó ambos promedios con las ventas y los conteos
  // de la operación vigente. El contrato diferido puede traer otro corte.
  const esDia = responseData.periodo?.modo_ventas_dia === true;
  const coincide = coincideCorteDiario;
  const pendiente = base => ({
    ...base, en_conciliacion: true, proyeccion: null, proyeccion_detalle: [],
      proyeccion_al_corte: null,
    proyeccion_metodo: null, proyeccion_confianza: null,
    var_vs_mes_ant: null, var_vs_año_ant: null, var_pax_mes: null, var_pax_año: null,
    var_cheques_mes: null, var_cheques_año: null, var_proy_vs_mes: null, var_proy_vs_año: null,
    ventas_ant: null, ventas_año: null, cheques_ant: null, cheques_año: null, pax_ant: null, pax_año: null,
  });
  if (esDia && contrato && (responseData.periodo.fecha_operacion_multiple ||
      responseData.unidades?.some(u => u.arrastre_pendiente) ||
      !coincide(responseData.totales, contrato, responseData.periodo.fecha_operacion))) {
    responseData.totales = pendiente(responseData.totales);
    delete responseData._contrato_periodo;
    contrato = null;
  }
  const porUnidad = esDia && contrato?.proyeccion?.por_unidad;
  const promediosDelPeriodo = (base, actual) => {
    if (esDia) return { en_conciliacion: false };
    const hasActual = _hasActualMetrics(actual);
    return {
      pax_promedio: _pickPositiveAverage(actual.pax_promedio, base?.pax_promedio, hasActual),
      cheque_promedio: _pickPositiveAverage(actual.cheque_promedio, base?.cheque_promedio, hasActual),
      ticket_promedio: _pickPositiveAverage(actual.cheque_promedio, base?.ticket_promedio, hasActual),
    };
  };

  if (contrato) {
    const inmediato = contrato.comparativos?.inmediato || {};
    const anual = contrato.comparativos?.anual || {};
    const proyeccion = contrato.proyeccion || {};
    const unidadesConDatos = contrato.unidades_con_datos || {};

    responseData.periodo = {
      ...(responseData.periodo || {}),
      modo_periodo: contrato.modo_periodo,
      fecha_corte_datos: contrato.periodos?.fecha_corte_datos,
      periodo_cerrado: contrato.periodos?.periodo_cerrado,
      comparativo_intradia_vs_jornada_completa: Boolean(
        contrato.comparativos?.comparativo_intradia_vs_jornada_completa
        ?? contrato.periodos?.comparativo_intradia_vs_jornada_completa
        ?? (esDia && contrato.periodos?.periodo_cerrado === false)
      ),
      base_comparativa: contrato.comparativos?.base_comparativa || null,
      etiquetas: contrato.etiquetas || {}
    };

    responseData.totales = {
      ...(responseData.totales || {}),
      ...promediosDelPeriodo(responseData.totales, contrato.actual || {}),
      proyeccion: proyeccion.proyeccion_total ?? responseData.totales?.proyeccion ?? null,
      proyeccion_al_corte: proyeccion.proyeccion_al_corte ?? null,
      base_corte: proyeccion.base_corte,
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
    if (esDia && unidad.arrastre_pendiente) return pendiente(unidad);
    if (!contratoUnidad) return porUnidad ? pendiente(unidad) : unidad;
    if (esDia && !coincide(unidad, contratoUnidad, unidad.fecha_operacion || responseData.periodo.fecha_operacion)) return pendiente(unidad);

    const compInmediato = contratoUnidad.comparativos?.inmediato || {};
    const compAnual = contratoUnidad.comparativos?.anual || {};
    const parte = porUnidad && porUnidad[key];
    if (porUnidad && (!parte || parte.proyeccion_total == null ||
        !coincide(unidad, { actual: parte.actual, periodos: contrato.periodos },
          unidad.fecha_operacion || responseData.periodo.fecha_operacion))) return pendiente(unidad);
    const proyUnidad = parte ? { ...contrato.proyeccion, ...parte } : contratoUnidad.proyeccion || {};

    return {
      ...unidad,
      ...promediosDelPeriodo(unidad, contratoUnidad.actual || {}),
      proyeccion: proyUnidad.proyeccion_total ?? unidad.proyeccion ?? null,
      proyeccion_al_corte: parte?.proyeccion_al_corte ?? null,
      base_corte: parte?.base_corte,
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

  if (porUnidad) {
    const filas = responseData.unidades;
    const ids = new Set(filas.map(u => u.unidad_negocio_codigo || u.unidad_negocio_id || u.id || u.server_id));
    if (ids.size !== filas.length || ids.size !== Object.keys(porUnidad).length ||
        contrato.proyeccion.proyeccion_total == null ||
        filas.some(u => u.en_conciliacion || u.proyeccion == null) ||
        filas.reduce((s,u) => s + Math.round(u.proyeccion * 100), 0) !==
          Math.round(contrato.proyeccion.proyeccion_total * 100)) {
      responseData.totales = pendiente(responseData.totales);
      delete responseData._contrato_periodo;
      contrato = null;
    }
  }
  if (contrato) {
    responseData._contrato_periodo = contrato;
  }
  return responseData;
};
