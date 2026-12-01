"use client";
import { FormEvent, useCallback, useState } from "react";
import { z } from "zod";
import { api, query, request } from "@/lib/api";
import { auditSchema, page } from "@/lib/schemas";
import { date, Empty, ErrorState, More, Skeleton, useResource } from "./ui";
type Filters = Record<string, string>;
export function Audit() {
  const [filters, setFilters] = useState<Filters>({}); const [cursor, setCursor] = useState(""); const [selected, setSelected] = useState<z.infer<typeof auditSchema>>(); const [error, setError] = useState<unknown>(); const [exportStatus, setExportStatus] = useState(""); const [exporting, setExporting] = useState(false);
  const events = useResource(useCallback(signal => api(`/v1/events${query({ ...filters, cursor, limit: "50" })}`, page(auditSchema), { signal }), [filters, cursor]));
  function filter(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const values = new FormData(event.currentTarget); const result: Filters = {};
    for (const [key, value] of values.entries()) { if (typeof value === "string" && value) result[key] = ["from", "to"].includes(key) ? new Date(value).toISOString() : value; }
    if (result.from && result.to && result.from > result.to) { setError(new Error("Начало периода должно быть раньше конца.")); return; }
    setError(undefined); setCursor(""); setFilters(result); setExportStatus("");
  }
  async function detail(id: string) { setError(undefined); try { setSelected(await api(`/v1/events/${encodeURIComponent(id)}`, auditSchema)); } catch (e) { setError(e); } }
  async function exportCsv() {
    setError(undefined); setExportStatus(""); if (!filters.from || !filters.to) { setError(new Error("Для экспорта укажите и примените начало и конец периода.")); return; }
    setExporting(true);
    try { const response = await request(`/v1/events/export${query({ from: filters.from, to: filters.to })}`);
      if (response.status === 202) { const result = z.object({ export_id: z.string() }).parse(await response.json()); setExportStatus(`Экспорт поставлен в очередь. Номер: ${result.export_id}`); return; }
      const url = URL.createObjectURL(await response.blob()); const link = document.createElement("a"); link.href = url; link.download = "consultant-audit.csv"; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); setExportStatus("CSV выгружен за выбранный период.");
    } catch (e) { setError(e); } finally { setExporting(false); }
  }
  return <><header className="page-header"><div><h1>Журнал аудита</h1><p className="intro">Действия пользователей и сервисов, их время и результат.</p></div><button onClick={exportCsv} disabled={exporting}>{exporting ? "Готовим экспорт…" : "Экспорт CSV за период"}</button></header><form className="panel" onSubmit={filter}><div className="detail-grid"><label>Кто (actor_id)<input name="actor_id" /></label><label>Действие<input name="action" placeholder="document.deleted" /></label><label>Тип объекта<select name="entity_type"><option value="">Все</option>{["document", "version", "user", "space", "session", "job", "policy"].map(v => <option key={v}>{v}</option>)}</select></label><label>ID объекта<input name="entity_id" /></label><label>Результат<select name="outcome"><option value="">Все</option><option value="success">Успех</option><option value="denied">Отказ в доступе</option><option value="failure">Ошибка</option></select></label><label>С (местное время)<input name="from" type="datetime-local" /></label><label>По (местное время)<input name="to" type="datetime-local" /></label></div><div className="composer-actions"><button>Применить фильтры</button><button type="reset" className="secondary" onClick={() => { setFilters({}); setCursor(""); }}>Сбросить</button></div><p className="meta">Экспорт включает все события за применённый период.</p></form><ErrorState error={error} />{exportStatus && <p role="status">{exportStatus}</p>}<ErrorState error={events.error} retry={events.retry} />{events.loading && <Skeleton />}{events.data && <div className="panel table-frame"><table><caption className="sr-only">Журнал событий</caption><thead><tr><th>Время</th><th>Действие</th><th>Кто</th><th>Объект</th><th>Результат</th></tr></thead><tbody>{events.data.items.map(event => <tr key={event.event_id}><td>{date(event.occurred_at)}</td><td><button className="text-button" onClick={() => detail(event.event_id)}>{event.action}</button></td><td>{event.actor?.display_name || event.actor?.id || "—"}</td><td>{event.entity_type || "—"}<span className="meta block">{event.entity_id}</span></td><td>{event.outcome}</td></tr>)}</tbody></table>{events.data.items.length === 0 && <Empty>Событий по выбранным фильтрам нет.</Empty>}</div>}<More cursor={events.data?.next_cursor} onClick={setCursor} />{cursor && <button className="text-button" onClick={() => setCursor("")}>К началу списка</button>}{selected && <section className="panel mt-6"><div className="page-header"><h2>Событие {selected.action}</h2><button className="secondary" onClick={() => setSelected(undefined)}>Закрыть</button></div><dl className="stack wrap"><div><dt>ID</dt><dd>{selected.event_id}</dd></div><div><dt>Время</dt><dd>{date(selected.occurred_at)}</dd></div><div><dt>Trace ID</dt><dd>{selected.trace_id || "—"}</dd></div></dl><pre className="wrap whitespace-pre-wrap mt-4">{JSON.stringify(selected, null, 2)}</pre></section>}</>;
}
