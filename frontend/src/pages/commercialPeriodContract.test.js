import fs from 'fs';
import path from 'path';
import {
  aplicarContratoPeriodo,
  construirParametrosContratoDia,
  construirParametrosContratoHistorico,
  normalizarModoContratoPeriodo,
  resolverPresentacionProyeccion,
} from './commercialPeriodContract';


describe('contrato canonico historico', () => {
  test('aplica proyeccion y comparativos del backend', () => {
    const responseData = {
      totales: {
        ventas: 1465947.63,
        pax_promedio: null,
        cheque_promedio: null,
        ticket_promedio: null,
        proyeccion: null,
        var_vs_mes_ant: null,
        var_vs_año_ant: null,
      },
      periodo: {
        modo_historico_explicito: true,
        fecha_inicio: '2026-08-01',
        fecha_fin: '2026-08-03',
      },
      unidades: [{
        unidad_negocio_codigo: '130MID',
        ventas: 300000,
        pax_promedio: null,
        cheque_promedio: null,
        ticket_promedio: null,
        proyeccion: null,
        var_vs_mes_ant: null,
        var_vs_año_ant: null,
      }],
    };

    const contratoGeneral = {
      actual: {
        dias: 3,
        ventas: 1465947.63,
        pax_promedio: 1465.94763,
        cheque_promedio: 2931.89526,
      },
      comparativos: {
        inmediato: {
          var_ventas: 10.5,
          var_pax: 4.5,
          var_cheques: 3.5,
          var_proyeccion: 8.5,
          ventas: 1320000,
          pax: 950,
          cheques: 480,
        },
        anual: {
          var_ventas: 20.5,
          var_pax: 14.5,
          var_cheques: 13.5,
          var_proyeccion: 18.5,
          ventas: 1210000,
          pax: 900,
          cheques: 450,
        },
      },
      proyeccion: {
        proyeccion_total: 15100000,
        metodo: 'CANONICO_BACKEND',
        nivel_confianza: 'ALTA',
        detalle: [],
      },
      unidades_con_datos: {
        actual: 5,
        periodo_anterior: 5,
        anio_anterior: 5,
      },
      modo_periodo: 'historico',
      periodos: {
        fecha_corte_datos: '2026-08-03',
        periodo_cerrado: true,
      },
      etiquetas: {
        actual: 'Agosto 2026',
      },
    };

    const contratosUnidad = {
      '130MID': {
        actual: {
          dias: 3,
          ventas: 300000,
          pax_promedio: 1200,
          cheque_promedio: 2400,
        },
        comparativos: {
          inmediato: {
            var_ventas: 11,
            var_pax: 6,
            var_cheques: 5,
            var_proyeccion: 9,
            ventas: 270000,
            pax: 240,
            cheques: 120,
          },
          anual: {
            var_ventas: 21,
            var_pax: 16,
            var_cheques: 15,
            var_proyeccion: 19,
            ventas: 250000,
            pax: 220,
            cheques: 110,
          },
        },
        proyeccion: {
          proyeccion_total: 3100000,
          metodo: 'CANONICO_UNIDAD',
          nivel_confianza: 'MEDIA',
          detalle: [],
        },
      },
    };

    const result = aplicarContratoPeriodo(
      responseData,
      contratoGeneral,
      contratosUnidad,
    );

    expect(result.totales.ventas).toBe(1465947.63);
    expect(result.totales.proyeccion).toBe(15100000);
    expect(result.totales.var_vs_mes_ant).toBe(10.5);
    expect(result.totales.var_vs_año_ant).toBe(20.5);
    expect(result.totales.pax_promedio).toBe(1465.94763);
    expect(result.totales.cheque_promedio).toBe(2931.89526);
    expect(result.totales.ticket_promedio).toBe(2931.89526);
    expect(result.totales.proyeccion_metodo).toBe('CANONICO_BACKEND');
    expect(result.totales.proyeccion_confianza).toBe('ALTA');

    expect(result.unidades[0].ventas).toBe(300000);
    expect(result.unidades[0].proyeccion).toBe(3100000);
    expect(result.unidades[0].var_vs_mes_ant).toBe(11);
    expect(result.unidades[0].var_vs_año_ant).toBe(21);
    expect(result.unidades[0].pax_promedio).toBe(1200);
    expect(result.unidades[0].cheque_promedio).toBe(2400);
    expect(result.unidades[0].ticket_promedio).toBe(2400);
    expect(result.unidades[0].proyeccion_metodo).toBe('CANONICO_UNIDAD');

    expect(result.periodo.modo_historico_explicito).toBe(true);
    expect(result.periodo.modo_periodo).toBe('historico');
    expect(result.periodo.fecha_corte_datos).toBe('2026-08-03');
    expect(result._contrato_periodo).toBe(contratoGeneral);
  });
});


describe('recuperacion P0 ventas_dia en las cinco unidades', () => {
  const CINCO_UNIDADES = ['130MID', '130QRO', 'CIENFUEGOS', 'ESTELAR', 'ORIGEN'];

  test('restaura proyeccion, vs dia anterior y vs dia anio anterior en 5 unidades preservando promedios validos', () => {
    const responseData = {
      totales: {
        ventas: 520000,
        pax: 650,
        cheques: 260,
        pax_promedio: 800,
        cheque_promedio: 2000,
        ticket_promedio: 2000,
        proyeccion: null,
        var_vs_mes_ant: null,
        var_vs_año_ant: null,
      },
      periodo: {
        modo_ventas_dia: true,
        fecha_operacion: null,
        fecha_operacion_multiple: true,
        fechas_operacion: ['2026-12-14', '2026-12-15'],
      },
      unidades: CINCO_UNIDADES.map((code, idx) => ({
        unidad_negocio_codigo: code,
        unidad_negocio_id: code,
        fecha_operacion: idx === 4 ? '2026-12-15' : '2026-12-14',
        ventas: 100000 + idx * 5000,
        pax: 120,
        cheques: 50,
        pax_promedio: 850 + idx,
        cheque_promedio: 2050 + idx,
        ticket_promedio: 2050 + idx,
        proyeccion: null,
        var_vs_mes_ant: null,
        var_vs_año_ant: null,
      })),
    };

    const dayParams = construirParametrosContratoDia(responseData);
    expect(dayParams.modo).toBe('ventas_dia');
    expect(dayParams.unidades).toEqual(CINCO_UNIDADES);
    expect(dayParams.fechasPorUnidad['130MID']).toBe('2026-12-14');
    expect(dayParams.fechasPorUnidad['ORIGEN']).toBe('2026-12-15');

    const mixto = aplicarContratoPeriodo({ ...responseData }, { actual: responseData.totales });
    expect(mixto.totales.en_conciliacion).toBe(true);
    responseData.periodo = { modo_ventas_dia: true, fecha_operacion: '2026-12-15' };
    responseData.unidades.forEach(u => { u.fecha_operacion = '2026-12-15'; });
    const contratoGeneral = {
      modo_periodo: 'ventas_dia',
      etiquetas: { titulo_proyeccion: 'Proyección del día' },
      periodos: { fecha_corte_datos: '2026-12-15', periodo_cerrado: false },
      actual: { dias: 1, ventas: 520000, pax: 650, cheques: 260, pax_promedio: 0, cheque_promedio: 0 },
      comparativos: {
        inmediato: { var_ventas: 6.4, ventas: 488000, var_proyeccion: 12.1 },
        anual: { var_ventas: 9.2, ventas: 476000, var_proyeccion: 15.0 },
      },
      proyeccion: {
        proyeccion_total: 615000,
        metodo: 'PROMEDIO_ULTIMOS_3_DIAS_EQUIVALENTES',
        nivel_confianza: 'ALTA',
      },
      unidades_con_datos: { actual: 5, periodo_anterior: 5, anio_anterior: 5 },
    };

    const contratosUnidad = Object.fromEntries(
      CINCO_UNIDADES.map((code, idx) => [
        code,
        {
          periodos: { fecha_corte_datos: '2026-12-15' },
          actual: { dias: idx === 0 ? 0 : 1, ventas: 100000 + idx * 5000, pax: 120, cheques: 50, pax_promedio: idx === 0 ? 0 : 860, cheque_promedio: idx === 0 ? 0 : 2100 },
          comparativos: {
            inmediato: { var_ventas: 5.0 + idx, ventas: 95000, var_proyeccion: 8.0 + idx },
            anual: { var_ventas: idx === 4 ? null : 10.0 + idx, ventas: idx === 4 ? 0 : 90000, var_proyeccion: idx === 4 ? null : 11.0 + idx },
          },
          proyeccion: {
            proyeccion_total: 125000 + idx * 5000,
            metodo: 'PROMEDIO_ULTIMOS_3_DIAS_EQUIVALENTES',
            nivel_confianza: 'ALTA',
          },
        },
      ]),
    );

    const applied = aplicarContratoPeriodo(responseData, contratoGeneral, contratosUnidad);

    // Consolidado recupera proyeccion y ambos comparativos sin degradar promedios a 0
    expect(applied.totales.proyeccion).toBe(615000);
    expect(applied.totales.var_vs_mes_ant).toBe(6.4);
    expect(applied.totales.var_vs_año_ant).toBe(9.2);
    expect(applied.totales.pax_promedio).toBe(800);
    expect(applied.totales.cheque_promedio).toBe(2000);

    // Todas las 5 unidades recuperan proyeccion y comparativo dia anterior; sin base anual conserva null honesto
    applied.unidades.forEach((u, idx) => {
      expect(u.proyeccion).toBe(125000 + idx * 5000);
      expect(u.var_vs_mes_ant).toBe(5.0 + idx);
      if (idx === 4) {
        expect(u.var_vs_año_ant).toBeNull();
      } else {
        expect(u.var_vs_año_ant).toBe(10.0 + idx);
      }
    });
    // Unidad con actual.dias === 0 en runtime view conserva sus promedios validos de operacion-en-curso
    expect(applied.unidades[0].pax_promedio).toBe(850);
    expect(applied.unidades[0].cheque_promedio).toBe(2050);

    // Presentacion ejecutiva superior muestra Proyeccion del dia (no Operacion en curso sin proyeccion)
    const presentation = resolverPresentacionProyeccion(applied, false);
    expect(presentation.enabled).toBe(true);
    expect(presentation.title).toBe('Proyección del día');
    expect(presentation.value).toBe(615000);
  });

  test('distingue mes unico abierto de historico multimes para el estimador canonico', () => {
    const abierto = construirParametrosContratoHistorico(
      [{ year: 2026, months: [12] }],
      { fecha_min: '2026-12-01', fecha_max: '2026-12-06' },
      [{ unidad_negocio_codigo: '130MID' }],
    );
    expect(abierto.fechaInicio).toBe('2026-12-01');
    expect(abierto.fechaFin).toBe('2026-12-31');
    expect(abierto.fechaCorteDatos).toBe('2026-12-06');

    const multimes = construirParametrosContratoHistorico(
      [{ year: 2026, months: [10, 11] }],
      { fecha_min: '2026-10-01', fecha_max: '2026-11-30' },
      [{ unidad_negocio_codigo: '130MID' }],
    );
    expect(multimes.fechaInicio).toBe('2026-10-01');
    expect(multimes.fechaFin).toBe('2026-11-30');
    expect(multimes.fechaCorteDatos).toBe('2026-11-30');
  });

  test('antirregresion: TableroEjecutivo no usa formula lineal calcularProyeccion, elimina hardcode enero=30 y propaga fechaCorteDatos', () => {
    const src = fs.readFileSync(path.join(__dirname, 'TableroEjecutivo.js'), 'utf-8');
    expect(src).not.toContain('const calcularProyeccion =');
    expect(src).not.toContain('diasProyectables');
    expect(src).not.toContain('(mesSeleccionado === 1) ? 30');
    expect(src).not.toContain('(venta_acumulada / dias_transcurridos)');
    expect(src).toContain('fechaCorteDatos: fechaCorteRango');
    expect(src).toContain('construirParametrosContratoDia(responseData)');
    expect(src).toContain('construirParametrosContratoHistorico(');
    expect(src).toContain('resolverPresentacionProyeccion(data, esMultiMes)');
  });
});


describe('normalizacion del modo del contrato comercial', () => {
  test('traduce historico al enum mensual del backend', () => {
    expect(normalizarModoContratoPeriodo('historico')).toBe('mensual');
  });

  test('conserva ventas_dia', () => {
    expect(normalizarModoContratoPeriodo('ventas_dia')).toBe('ventas_dia');
  });

  test('conserva mensual', () => {
    expect(normalizarModoContratoPeriodo('mensual')).toBe('mensual');
  });

  test('rechaza modos no soportados', () => {
    expect(() => {
      normalizarModoContratoPeriodo('otro');
    }).toThrow('Modo de contrato comercial no soportado: otro');
  });
});

describe('promedios de la operación vigente', () => {
  const corteAnterior = {
    actual: { dias: 1, ventas: 360, pax: 3, cheques: 1, pax_promedio: 120, cheque_promedio: 360 },
    proyeccion: { proyeccion_total: 1800 },
    comparativos: { inmediato: { var_ventas: 12 } },
  };

  test('un contrato positivo de otro corte conserva razones y alias del día en totales y unidad', () => {
    const base = {
      periodo: { modo_ventas_dia: true },
      totales: {
        ventas: 1200, pax: 8, cheques: 3,
        pax_promedio: 150, cheque_promedio: 400, ticket_promedio: 400,
      },
      unidades: [{
        unidad_negocio_codigo: 'A', ventas: 900, pax: 6, cheques: 2,
        pax_promedio: 150, cheque_promedio: 450, ticket_promedio: 450,
      }, {
        unidad_negocio_codigo: 'B', ventas: 300, pax: 2, cheques: 1,
        pax_promedio: 150, cheque_promedio: 300, ticket_promedio: 300,
      }],
    };
    const sinContrato = base.unidades[1];
    const result = aplicarContratoPeriodo(base, { data: corteAnterior }, { A: corteAnterior });
    for (const row of [result.totales, result.unidades[0]]) {
      expect(row.pax_promedio).toBe(row.ventas / row.pax);
      expect(row.cheque_promedio).toBe(row.ventas / row.cheques);
      expect(row.ticket_promedio).toBe(row.cheque_promedio);
      expect(row.proyeccion).toBeNull();
      expect(row.var_vs_mes_ant).toBeNull();
    }
    expect(result.unidades[1]).toBe(sinContrato);
  });

  test('sin contrato general tampoco importa promedios de otra fecha sobre cero o nulo', () => {
    const base = {
      periodo: { modo_ventas_dia: true, fecha_operacion_multiple: true },
      unidades: [{
        unidad_negocio_codigo: 'A', ventas: 0, pax: 0, cheques: 1,
        pax_promedio: null, cheque_promedio: 0, ticket_promedio: 0,
      }],
    };
    const [row] = aplicarContratoPeriodo(base, null, { A: { data: corteAnterior } }).unidades;
    expect(row.pax_promedio).toBeNull();
    expect(row.cheque_promedio).toBe(0);
    expect(row.ticket_promedio).toBe(0);
    expect(row.proyeccion).toBeNull();
  });

  test('Cienfuegos rechaza porcentajes de otra venta aun con fecha y conteos iguales', () => {
    const fecha = '2026-12-19';
    const unidad = { id: 'CIENFUEGOS', fecha_operacion: fecha, ventas: 0, pax: 0, cheques: 0 };
    const contrato = { periodos: { fecha_corte_datos: fecha }, actual: { ...unidad, ventas: 1 },
      comparativos: { inmediato: { var_ventas: -32.9 }, anual: { var_ventas: -49.6 } } };
    const [row] = aplicarContratoPeriodo({ periodo: { modo_ventas_dia: true }, unidades: [unidad] },
      null, { CIENFUEGOS: contrato }).unidades;
    expect(row.en_conciliacion).toBe(true);
    expect(row.var_vs_mes_ant).toBeNull();
    expect(row.var_vs_año_ant).toBeNull();
  });

  test('en rango histórico conserva la prioridad del contrato de periodo', () => {
    const base = {
      periodo: { modo_ventas_dia: false, modo_rango_fechas: true },
      totales: { pax_promedio: 100, cheque_promedio: 200, ticket_promedio: 200 },
      unidades: [],
    };
    const { totales } = aplicarContratoPeriodo(base, corteAnterior);
    expect(totales.pax_promedio).toBe(120);
    expect(totales.cheque_promedio).toBe(360);
    expect(totales.ticket_promedio).toBe(360);
  });
});
