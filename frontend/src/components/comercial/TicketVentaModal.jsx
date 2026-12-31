import React, { useEffect, useState } from 'react';
import api from '../../lib/api';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '../ui/dialog';
import { Receipt, Loader2, Printer } from 'lucide-react';
import { Button } from '../ui/button';
import { toast } from 'sonner';

// Medidas en puntos. La tira conserva las proporciones del comprobante en pantalla.
function ticketPdf(jsPDF, receipt, folio) {
  const width = 304;
  const left = 16;
  const right = width - left;
  const usable = right - left;
  const bottom = 816;
  const lineHeight = 10.5;
  const doc = new jsPDF({ unit: 'pt', format: [width, 842], compress: true });
  const section = name => receipt.querySelector(`[data-ticket-pdf="${name}"]`);
  const cells = row => Array.from(row.children, el => el.innerText.trim());
  const font = (size, bold) => doc.setFont('courier', bold ? 'bold' : 'normal').setFontSize(size);
  const cell = (text, x, max, align = 'left', bold = false, size = 8.15, prefix = '') => ({
    x, align, bold, size, prefix, lines: font(size, bold).splitTextToSize(text, max),
  });
  const centered = (text, size, bold) => cell(text, width / 2, usable, 'center', bold, size);
  // Mantener cada cifra en una línea, incluso si lleva separadores de miles.
  const numeric = (text, x, max, align, bold) => {
    const longest = Math.max(...text.split(/\s+/).map(token => font(8.15, bold).getTextWidth(token)));
    const size = longest > max ? Math.max(6, 8.1 * max / longest) : 8.15;
    return cell(text, x, max, align, bold, size);
  };
  const grid = ([qty, description, price, amount], bold = false) => [
    numeric(qty, left, 32, 'left', bold),
    cell(description, 51.5, 115, 'left', bold),
    numeric(price, 222.5, 51, 'right', bold),
    numeric(amount, right, 62, 'right', bold),
  ];
  const header = grid(cells(section('columns')), true);

  // Medir antes de dibujar para recortar el papel al largo de cada página.
  const pages = [[]];
  let y = 0;
  const newPage = () => {
    if (pages[pages.length - 1].length) pages.push([]);
    y = 8;
  };
  const lineCount = parts => Math.max(1, ...parts.map(part => part.lines.length));
  const row = (parts, gap, rule = null, item = false) => {
    const count = lineCount(parts);
    if (y + gap + (count - 1) * lineHeight > bottom && !(item && pages[pages.length - 1].length === 1)) {
      newPage();
      if (item) row(header, 18);
    }
    y += gap;
    for (let i = 0; i < count; i += 1) {
      if (i) y += lineHeight;
      if (y > bottom) {
        newPage();
        if (item) row(header, 18);
        y += 18;
      }
      pages[pages.length - 1].push({ y, parts, i, rule: i === 0 ? rule : null });
    }
  };
  const [unit, title, status] = cells(section('title'));
  row([centered(unit, 11.7, true)], 33);
  row([centered(title, 8.4, true)], 17);
  row([centered(status, 7.5, false)], 14.5);

  Array.from(section('details').children).forEach((el, i) => {
    const [label, value] = cells(el);
    row([cell(label, left, 64), cell(value, right, usable - 69, 'right', el.children[1].classList.contains('font-bold'))],
      i ? 16 : 32, i ? null : 'dashed');
  });
  Array.from(section('customer').children).forEach((el, i) => {
    const label = el.children[0]?.innerText || '';
    row([cell(el.innerText.trim(), left, usable, 'left', false, 8.15, label)], i ? 16 : 31, i ? null : 'dashed');
  });

  const items = Array.from(section('items').children, el => grid(cells(el)));
  const firstHeight = items.length ? 17.5 + (lineCount(items[0]) - 1) * lineHeight : 0;
  if (y + 31 + firstHeight > bottom) newPage();
  row(header, 31, 'dashed');
  items.forEach((parts, i) => row(parts, i ? 18.35 : 17.5, null, true));

  const totals = Array.from(section('totals').children);
  if (y + 32 + totals.length * 17 > bottom) newPage();
  totals.forEach((el, i) => {
    const [label, value] = cells(el);
    const bold = el.classList.contains('font-bold');
    const size = bold ? 10 : 8.4;
    row([cell(label, left, 149, 'left', bold, size), cell(value, right, 117, 'right', bold, size)],
      i === 0 ? 32 : bold ? 23 : 16, i === 0 ? 'dashed' : bold ? 'solid' : null);
  });
  const notes = cells(section('notes'));
  notes.forEach((text, i) => {
    const note = i === notes.length - 1 ? centered(text, 7.2, false) : cell(text, left, usable);
    row([note], i ? 18 : 32, i ? null : 'dashed');
  });

  const ink = { renderingMode: 'fillThenStroke' };
  pages.forEach((lines, pageIndex) => {
    const height = Math.max(width, Math.ceil(lines[lines.length - 1].y + 26));
    doc.addPage([width, height], 'portrait');
    doc.setTextColor(24, 24, 27);
    lines.forEach(({ parts, y: base, i, rule }) => {
      if (rule) {
        const at = base - (rule === 'solid' ? 15 : 17.5);
        doc.setDrawColor(95).setLineWidth(0.55).setLineDashPattern(rule === 'solid' ? [] : [2, 2], 0);
        doc.line(left, at, right, at);
      }
      doc.setDrawColor(24, 24, 27).setLineWidth(0.16).setLineDashPattern([], 0);
      parts.forEach(({ lines: values, x, align, size, bold, prefix }) => {
        const value = values[i];
        if (!value) return;
        if (i === 0 && prefix && value.startsWith(prefix)) {
          font(size, true).text(prefix, x, base, ink);
          font(size, false).text(value.slice(prefix.length), x + doc.getTextWidth(prefix), base, ink);
        } else {
          font(size, bold).text(value, x, base, { ...ink, align });
        }
      });
    });
    if (pages.length > 1) {
      const number = `${pageIndex + 1} / ${pages.length}`;
      const footer = `Folio ${folio}  ·  ${number}`;
      font(7, false).text(doc.getTextWidth(footer) <= usable ? footer : number, width / 2, height - 8, { align: 'center' });
    }
  });
  doc.deletePage(1); // Hoja vacía utilizada solo para medir la fuente.
  return doc;
}

// Leer solo el comprobante ya autorizado y formateado, sin volver a consultar la venta.
function TicketPdfButton({ ticketRef, folio }) {
  const [busy, setBusy] = useState(false);

  const imprimir = async () => {
    const receipt = ticketRef.current;
    if (busy || !receipt) return;
    setBusy(true);
    try {
      const { jsPDF } = await import('jspdf');
      if (ticketRef.current !== receipt) return;
      const doc = ticketPdf(jsPDF, receipt, folio);
      const safeFolio = String(folio).replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 64);
      await doc.save(`Ticket-${safeFolio}.pdf`, { returnPromise: true });
    } catch {
      toast.error('No se pudo generar el PDF del ticket. Intenta de nuevo.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Button type="button" variant="outline" size="sm" onClick={imprimir}
      disabled={busy} aria-busy={busy} title="Descargar el ticket en PDF para imprimir">
      {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Printer aria-hidden="true" />}
      IMPRIMIR
    </Button>
  );
}

const money = value => new Intl.NumberFormat('es-MX', { style: 'currency', currency: 'MXN', minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(value || 0));

export default function TicketVentaModal({
  open,
  onClose,
  ticketPk,
  serverId,
  sucursal,
  seleccion,
  isOpen,
}) {
  open = open ?? isOpen;
  const [loading, setLoading] = useState(false);
  const [ticket, setTicket] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!open || (!ticketPk && !(serverId && seleccion?.folio && seleccion?.fecha))) return;

    let active = true;

    const cargarTicket = async () => {
      setLoading(true);
      setTicket(null);
      setError('');

      try {
        const response = ticketPk
          ? await api.get(`/v2/comercial/analytics/tickets/${encodeURIComponent(ticketPk)}`, { timeout: 30000 })
          : await api.get('/comercial/ticket-venta/' + serverId, {
              params: { sucursal, folio: seleccion.folio, fecha: seleccion.fecha }, timeout: 30000
            });
        if (!ticketPk) {
          if (active) setTicket(response.data?.ticket || null);
          return;
        }

        const payload = response.data?.data || {};
        const header = payload.ticket || null;
        const lines = Array.isArray(payload.lines)
          ? payload.lines
          : (Array.isArray(payload.lineas) ? payload.lineas : []);

        if (!header) {
          throw new Error('No se encontró información para este folio.');
        }

        if (active) {
          setTicket({
            ...header,
            unidad: header.unidad,
            folio: header.numero_ticket,
            fecha_hora: (
              header.fecha_hora
              || header.fecha
              || header.fecha_operacion
            ),
            pax: header.pax,
            vendedor: header.vendedor || null,
            sistema_origen: header.sistema_origen || null,
            estado: header.estado || 'CERRADA',
            items: lines.map((line) => ({
              ...line,
              cantidad: line.cantidad,
              descripcion: line.producto || line.descripcion,
              precio_unitario: line.precio_unitario,
              importe: line.importe_bruto ?? line.importe,
              descuento_pct: line.descuento_pct ?? 0,
              descuento_importe: (
                line.descuento_importe
                ?? line.descuento
                ?? 0
              ),
              importe_neto: (
                line.importe_neto
                ?? line.importe
                ?? line.importe_bruto
                ?? 0
              ),
            })),
            subtotal: header.subtotal ?? header.total ?? header.ventas,
            descuento_productos: header.descuento_productos ?? 0,
            descuento_cuenta: header.descuento_cuenta ?? 0,
            descuento: header.descuento ?? 0,
            impuesto: header.impuesto ?? null,
            total: header.total ?? header.ventas,
            propina: header.propina ?? 0,
          });
        }
      } catch (err) {
        if (active) {
          setError(
            err?.response?.data?.detail
            || err?.message
            || 'No fue posible cargar el ticket de venta.'
          );
        }
      } finally {
        if (active) setLoading(false);
      }
    };

    cargarTicket();

    return () => {
      active = false;
    };
  }, [
    open,
    ticketPk, serverId, sucursal, seleccion,
  ]);

  const ticketRef = React.useRef(null);
  if (!open) return null;

  return (
    <Dialog open={open} onOpenChange={(nextOpen) => !nextOpen && onClose()}>
      <DialogContent className="max-w-xl max-h-[92vh] overflow-auto bg-zinc-100">
        <DialogHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0 pr-7">
          <DialogTitle className="flex items-center gap-2">
            <Receipt className="h-5 w-5 text-zinc-700" />
            Ticket de Venta
          </DialogTitle>
          {!loading && !error && ticket?.folio != null && String(ticket.folio).trim() !== '' && (
            <TicketPdfButton ticketRef={ticketRef} folio={ticket.folio} />
          )}
        </DialogHeader>

        {loading ? (
          <div className="flex justify-center py-14">
            <Loader2 className="h-8 w-8 animate-spin text-zinc-400" />
          </div>
        ) : ticket ? (
          <div ref={ticketRef} className="mx-auto w-full max-w-md bg-white border border-zinc-300 shadow-sm px-6 py-7 font-mono text-[13px] text-zinc-900">
            <div data-ticket-pdf="title" className="text-center">
              <p className="text-lg font-bold tracking-wide">{ticket.unidad}</p>
              <p className="font-semibold mt-1">TICKET DE SERVICIO</p>
              <p className="text-xs mt-1">
                {ticket.estado === 'ABIERTA' ? 'VENTA EN CURSO' : 'VENTA CERRADA'}
              </p>
            </div>

            <div data-ticket-pdf="details" className="border-t border-dashed border-zinc-500 mt-4 pt-3 space-y-1">
              <div className="flex justify-between gap-3">
                <span>FOLIO:</span>
                <span className="font-bold">{ticket.folio}</span>
              </div>
              {ticket.mesa && (
                <div className="flex justify-between gap-3">
                  <span>MESA:</span>
                  <span className="text-right uppercase">{ticket.mesa}</span>
                </div>
              )}
              <div className="flex justify-between gap-3">
                <span>FECHA:</span>
                <span className="text-right">{String(ticket.fecha_hora || '').replace('T', ' ').slice(0, 19)}</span>
              </div>
              {ticket.vendedor && (
                <div className="flex justify-between gap-3">
                  <span>VENDEDOR:</span>
                  <span className="text-right uppercase">{ticket.vendedor}</span>
                </div>
              )}
              {Number(ticket.pax || 0) > 0 && (
                <div className="flex justify-between gap-3">
                  <span>PAX:</span>
                  <span>{ticket.pax}</span>
                </div>
              )}
            </div>

            <div data-ticket-pdf="customer" className="border-t border-dashed border-zinc-500 mt-3 pt-3 space-y-1 break-words">
              {ticket.cliente_nombre && <p><strong>CLIENTE:</strong> {ticket.cliente_nombre}</p>}
              {ticket.cliente_rfc && <p><strong>RFC:</strong> {ticket.cliente_rfc}</p>}
              {ticket.cliente_direccion && <p><strong>DIRECCIÓN:</strong> {ticket.cliente_direccion}</p>}
            </div>
            <div className="border-t border-dashed border-zinc-500 mt-3 pt-3">
              <div data-ticket-pdf="columns" className="grid grid-cols-[44px_1fr_76px_88px] gap-2 font-bold pb-2">
                <span>CANT</span>
                <span>DESCRIPCIÓN</span>
                <span className="text-right">P.UNIT.</span>
                <span className="text-right">IMPORTE</span>
              </div>

              <div data-ticket-pdf="items" className="space-y-2">
                {(ticket.items || []).map((item, idx) => (
                  <div key={item.partida_origen_id || idx} className="grid grid-cols-[44px_1fr_76px_88px] gap-2 items-start">
                    <span>
                      {Number(item.cantidad || 0).toLocaleString(
                        'es-MX',
                        { maximumFractionDigits: 3 }
                      )}
                    </span>
                    <div>
                      <p className="uppercase leading-tight">{item.descripcion}</p>
                      {item.partida_comentario && <p className="text-xs whitespace-pre-wrap break-words">{item.partida_comentario}</p>}
                      {item.comentario_descuento && <p className="text-xs whitespace-pre-wrap break-words">DESC.: {item.comentario_descuento}</p>}
                    </div>
                    <span className="text-right">
                      {money(item.precio_unitario)}
                    </span>
                    <div className="text-right">
                      <span>{money(item.importe)}</span>
                      {Number(item.descuento_importe || 0) > 0.005 && (
                        <div className="text-[11px] mt-1">
                          <p className="text-zinc-500">
                            DESC. {Number(item.descuento_pct || 0).toLocaleString('es-MX', { maximumFractionDigits: 2 })}%:
                            {' '}
                            <span className="text-red-600 font-semibold">
                              -{money(item.descuento_importe)}
                            </span>
                          </p>
                          <p className="font-semibold">
                            TOTAL PROD. {money(item.importe_neto ?? 0)}
                          </p>
                        </div>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div data-ticket-pdf="totals" className="border-t border-dashed border-zinc-500 mt-4 pt-3 space-y-1">
              <div className="flex justify-between">
                <span>SUBTOTAL</span>
                <span>{money(ticket.subtotal)}</span>
              </div>
              {Number(ticket.descuento_productos || 0) > 0.005 && (
                <div className="flex justify-between">
                  <span>DESC. PRODUCTOS</span>
                  <span className="text-red-600 font-semibold">-{money(ticket.descuento_productos)}</span>
                </div>
              )}
              {Number(ticket.descuento_cuenta || 0) > 0.005 && (
                <div className="flex justify-between">
                  <span>DESC. CUENTA</span>
                  <span className="text-red-600 font-semibold">-{money(ticket.descuento_cuenta)}</span>
                </div>
              )}
              {Number(ticket.descuento || 0) > 0.005 &&
               Number(ticket.descuento_productos || 0) <= 0.005 &&
               Number(ticket.descuento_cuenta || 0) <= 0.005 && (
                <div className="flex justify-between">
                  <span>DESCUENTO</span>
                  <span className="text-red-600 font-semibold">-{money(ticket.descuento)}</span>
                </div>
              )}
              {ticket.impuesto != null && (
                <div className="flex justify-between">
                  <span>IMPUESTO</span>
                  <span>{money(ticket.impuesto)}</span>
                </div>
              )}
              <div className="flex justify-between text-base font-bold border-t border-zinc-900 mt-2 pt-2">
                <span>TOTAL VENTA</span>
                <span>{money(ticket.total)}</span>
              </div>
              {Number(ticket.propina || 0) > 0.005 && (
                <div className="flex justify-between">
                  <span>PROPINA</span>
                  <span>{money(ticket.propina)}</span>
                </div>
              )}
            </div>

            <div data-ticket-pdf="notes" className="border-t border-dashed border-zinc-500 mt-5 pt-4 text-center text-[11px] text-zinc-500">
              {ticket.ticket_comentario_descuento && <p className="text-left whitespace-pre-wrap break-words mb-2">COMENTARIO DESCUENTO: {ticket.ticket_comentario_descuento}</p>}
              {ticket.ticket_comentario && <p className="text-left whitespace-pre-wrap break-words mb-2">COMENTARIO DEL TICKET: {ticket.ticket_comentario}</p>}
              <p>EDARSA HUB · CONSULTA DE VENTA</p>
            </div>
          </div>
        ) : (
          <div className="text-center py-12 text-zinc-500">
            <Receipt className="h-10 w-10 mx-auto mb-3 opacity-30" />
            <p>{error || 'No se encontró información para este folio.'}</p>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

