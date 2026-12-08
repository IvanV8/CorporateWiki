"use client";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { z } from "zod";
import { Icon } from "./icon";
import { api, query, request } from "@/lib/api";
import { auditSchema, page } from "@/lib/schemas";
import { date, Empty, ErrorState, More, Skeleton, useResource } from "./ui";
import "./admin.css";
type Filters = Record<string, string>;
export function Audit() {
  const [filters, setFilters] = useState<Filters>({}); const [cursor, setCursor] = useState(""); const [selectedId, setSelectedId] = useState(""); const [error, setError] = useState<unknown>(); const [exportStatus, setExportStatus] = useState(""); const [exporting, setExporting] = useState(false);
  const events = useResource(useCallback(signal => api(`/v1/events${query({ ...filters, cursor, limit: "50" })}`, page(auditSchema), { signal }), [filters, cursor]));
  function filter(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const values = new FormData(event.currentTarget); const result: Filters = {};
    for (const [key, value] of values.entries()) { if (typeof value === "string" && value) result[key] = ["from", "to"].includes(key) ? new Date(value).toISOString() : value; }
    if (result.from && result.to && result.from > result.to) { setError(new Error("Начало периода должно быть раньше конца.")); return; }
    setError(undefined); setCursor(""); setFilters(result); setExportStatus(""); setSelectedId("");
  }
  const selected = useResource(useCallback(signal => selectedId ? api(`/v1/events/${encodeURIComponent(selectedId)}`, auditSchema, { signal }) : Promise.resolve(undefined), [selectedId]));
  const detailRef = useRef<HTMLElement>(null);
  useEffect(() => { if (selectedId) { detailRef.current?.focus(); detailRef.current?.scrollIntoView({ block: "start" }); } }, [selectedId]);
  async function exportCsv() {
    setError(undefined); setExportStatus(""); if (!filters.from || !filters.to) { setError(new Error("Для экспорта укажите и примените начало и конец периода.")); return; }
    setExporting(true);
    try { const response = await request(`/v1/events/export${query({ from: filters.from, to: filters.to })}`);
      if (response.status === 202) { const result = z.object({ export_id: z.string() }).parse(await response.json()); setExportStatus(`Экспорт поставлен в очередь. Номер: ${result.export_id}`); return; }
      const url = URL.createObjectURL(await response.blob()); const link = document.createElement("a"); link.href = url; link.download = "consultant-audit.csv"; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); setExportStatus("CSV выгружен за выбранный период.");
    } catch (e) { setError(e); } finally { setExporting(false); }
  }
  return <>
    <header className="page-header">
      <div>
        <h1>Журнал аудита</h1>
        <p className="intro">Действия пользователей и сервисов, их время и результат.</p>
      </div>
      <button onClick={exportCsv} disabled={exporting}><Icon name="download" size={16} />{exporting ? "Готовим экспорт…" : "Экспорт CSV за период"}</button>
    </header>
    <form className="panel admin-audit-filters" onSubmit={filter}>
      <div className="admin-filters">
        <label>Кто (actor_id)<input name="actor_id" /></label>
        <label>Действие<input name="action" placeholder="document.deleted" /></label>
        <label>Тип объекта<select name="entity_type"><option value="">Все</option>{["document", "version", "user", "space", "session", "job", "policy"].map(v => <option key={v}>{v}</option>)}</select></label>
        <label>ID объекта<input name="entity_id" /></label>
        <label>Результат<select name="outcome"><option value="">Все</option><option value="success">Успех</option><option value="denied">Отказ в доступе</option><option value="failure">Ошибка</option></select></label>
        <label>С (местное время)<input name="from" type="datetime-local" /></label>
        <label>По (местное время)<input name="to" type="datetime-local" /></label>
      </div>
      <div className="admin-inline-actions">
        <button>Применить фильтры</button>
        <button type="reset" className="secondary" onClick={() => { setFilters({}); setCursor(""); setSelectedId(""); setError(undefined); setExportStatus(""); }}>Сбросить</button>
      </div>
      <p className="meta">Экспорт включает все события за применённый период.</p>
    </form>
    <ErrorState error={error} />
    {exportStatus && <p role="status">{exportStatus}</p>}
    <div className={selectedId ? "split admin-split" : undefined}>
      <section className="panel admin-records" aria-labelledby="audit-events">
        <header className="admin-table-title">
          <h2 id="audit-events">События аудита</h2>
        </header>
        <ErrorState error={events.error} retry={events.retry} />
        {events.loading && <Skeleton />}
        {events.data && <div className="table-frame">
          <table>
            <caption className="sr-only">Журнал событий</caption>
            <thead><tr><th>Время</th><th>Действие</th><th>Кто</th><th>Объект</th><th>Результат</th></tr></thead>
            <tbody>{events.data.items.map(event => <tr key={event.event_id} className={event.event_id === selectedId ? "admin-table-row-active" : undefined}>
              <td>{date(event.occurred_at)}</td>
              <td><button className="text-button" aria-current={event.event_id === selectedId || undefined} onClick={() => setSelectedId(event.event_id)}>{event.action}</button></td>
              <td>{event.actor?.display_name || event.actor?.id || "—"}</td>
              <td>{event.entity_type || "—"}<span className="meta block">{event.entity_id}</span></td>
              <td><span className={`status ${event.outcome === "success" ? "" : "negative"}`}>{{ success: "Успех", denied: "Отказ в доступе", failure: "Ошибка" }[event.outcome]}</span></td>
            </tr>)}</tbody>
          </table>
          {events.data.items.length === 0 && <Empty>Событий по выбранным фильтрам нет.</Empty>}
        </div>}
        {(events.data?.next_cursor || cursor) && <div className="admin-pagination">
          <div>
            <More cursor={events.data?.next_cursor} onClick={setCursor} />
            {cursor && <button className="text-button" onClick={() => setCursor("")}>К началу списка</button>}
          </div>
        </div>}
      </section>
      {selectedId && <section className="panel admin-rail admin-audit-detail" ref={detailRef} tabIndex={-1} aria-label="Детали события">
        <div className="section-heading">
          <h2>Детали события</h2>
          <button className="secondary" onClick={() => setSelectedId("")}>Закрыть</button>
        </div>
        <ErrorState error={selected.error} retry={selected.retry} />
        {selected.loading && <Skeleton />}
        {selected.data && <>
          <dl className="detail-grid wrap">
            <div><dt>ID</dt><dd>{selected.data.event_id}</dd></div>
            <div><dt>Время</dt><dd>{date(selected.data.occurred_at)}</dd></div>
            <div><dt>Действие</dt><dd>{selected.data.action}</dd></div>
            <div><dt>Актор</dt><dd>{selected.data.actor?.display_name || selected.data.actor?.id || "—"}</dd></div>
            <div><dt>Trace ID</dt><dd>{selected.data.trace_id || "—"}</dd></div>
          </dl>
          <pre className="wrap whitespace-pre-wrap">{JSON.stringify(selected.data, null, 2)}</pre>
        </>}
      </section>}
    </div>
  </>;
}
