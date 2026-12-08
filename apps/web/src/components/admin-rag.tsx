"use client";
import Link from "next/link";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "./icon";
import { z } from "zod";
import { api, post, query } from "@/lib/api";
import { page, spaceSchema, searchResponseSchema, searchHitSchema, versionSchema, contentSchema } from "@/lib/schemas";
import { Empty, ErrorState, Skeleton, useResource } from "./ui";
import { SafeMarkdown } from "./markdown";
import "./admin.css";

type SearchHit = z.infer<typeof searchHitSchema>;

function Hit({ hit, featured }: { hit: SearchHit; featured: boolean }) {
  const [href, setHref] = useState("");
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function locate() {
    setBusy(true); setError(undefined);
    const abort = new AbortController(); controller.current = abort;
    try {
      // Resolve the indexed version through the authorized, paginated versions API.
      let cursor = "";
      const seen = new Set<string>();
      do {
        const versions = await api(`/v1/documents/${encodeURIComponent(hit.document_id)}/versions${query({ cursor, limit: "100" })}`, page(versionSchema), { signal: abort.signal });
        const version = versions.items.find(v => v.id === hit.version_id);
        if (version) {
          const content = await api(`/v1/documents/${encodeURIComponent(hit.document_id)}/content${query({ version: String(version.version_no) })}`, contentSchema, { signal: abort.signal });
          const chunk = content.chunks.find(item => item.chunk_id === hit.chunk_id);
          if (!chunk?.anchor) throw new Error("Фрагмент отсутствует в этой версии документа. Обновите поиск или переиндексируйте документ.");
          const anchor = chunk.anchor.replace(/^#/, "");
          setHref(`/admin/documents/${encodeURIComponent(hit.document_id)}?version=${version.version_no}#${encodeURIComponent(anchor)}`);
          return;
        }
        cursor = versions.next_cursor || "";
        if (seen.has(cursor)) break;
        seen.add(cursor);
      } while (cursor);
      throw new Error("Индексированная версия недоступна. Обновите поиск или переиндексируйте документ.");
    } catch (e) { if (!abort.signal.aborted) setError(e); }
    finally { if (!abort.signal.aborted) setBusy(false); }
  }
  return <article className={featured ? "rag-hit rag-hit-lead" : "rag-hit"}>
    <span className="rag-hit-rank"><span className="sr-only">Место в результатах </span>{String(hit.rank).padStart(2, "0")}</span>
    <div>
      <h3 className="rag-hit-title wrap">{hit.heading_path || "Без раздела"}</h3>
      {hit.page_from !== undefined && <p className="meta">Страница {hit.page_from}{hit.page_to !== undefined && hit.page_to !== hit.page_from ? `–${hit.page_to}` : ""}</p>}
      <dl className="rag-metadata rag-hit-metadata wrap">
        <div><dt>Документ</dt><dd><Link href={`/admin/documents/${encodeURIComponent(hit.document_id)}`}>{hit.document_id}</Link></dd></div>
        <div><dt>Версия</dt><dd>{hit.version_id}</dd></div>
        <div><dt>Пространство</dt><dd>{hit.space_id}</dd></div>
        <div><dt>Фрагмент</dt><dd>{hit.chunk_id}</dd></div>
      </dl>
      {!featured && (hit.text ? <SafeMarkdown>{hit.text}</SafeMarkdown> : <Empty>Поиск не вернул текст фрагмента.</Empty>)}
      <div className="score-values">
        <span>score_fused <strong>{hit.score_fused.toFixed(5)}</strong></span>
        <span>score_rerank <strong>{hit.score_rerank?.toFixed(5) ?? "—"}</strong></span>
      </div>
      {href ? <Link className="button secondary" href={href}><Icon name="arrow-up-right" size={16} />Перейти к фрагменту в документе</Link> : <button className="secondary" disabled={busy} onClick={locate}><Icon name="arrow-up-right" size={16} />{busy ? "Находим версию…" : "Открыть фрагмент"}</button>}
      <ErrorState error={error} retry={locate} />
    </div>
  </article>;
}

function RagPreview({ hit }: { hit: SearchHit }) {
  return <aside className="panel admin-rail">
    <h2>Предпросмотр</h2>
    <p className="meta wrap">Фрагмент {hit.chunk_id}</p>
    <div className="rag-preview-quote">
      {hit.heading_path && <h3>{hit.heading_path}</h3>}
      {hit.text ? <SafeMarkdown>{hit.text}</SafeMarkdown> : <Empty>Поиск не вернул текст фрагмента.</Empty>}
    </div>
  </aside>;
}

export function AdminRag() {
  const spaces = useResource(useCallback(signal => api("/v1/spaces", page(spaceSchema), { signal }), []));
  const [result, setResult] = useState<z.infer<typeof searchResponseSchema>>();
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const text = String(values.get("query") || "").trim();
    if (!text || busy) return;
    const abort = new AbortController(); controller.current = abort;
    setBusy(true); setError(undefined); setResult(undefined);
    try { setResult(await api("/v1/search", searchResponseSchema, { ...post({ query: text, space_ids: values.get("space") ? [values.get("space")] : [], top_k: Number(values.get("top_k")), mode: values.get("mode") }), signal: abort.signal })); }
    catch (e) { if (!abort.signal.aborted) setError(e); }
    finally { if (!abort.signal.aborted) setBusy(false); }
  }
  const leadHit = result?.results[0];
  return <>
    <header className="page-header"><div><h1>Инспектор RAG</h1><p className="intro">Проверьте, какие фрагменты находит поиск и как они ранжируются.</p></div></header>
    <form className="panel admin-filters rag-search-fields" onSubmit={search}>
      <label>Поисковый запрос<textarea name="query" rows={1} required maxLength={2000} placeholder="Введите вопрос к базе знаний" disabled={busy} /></label>
      <label>Пространство<select name="space" disabled={busy || spaces.loading}><option value="">Все доступные пространства</option>{spaces.data?.items.map(s => <option value={s.id} key={s.id}>{s.title}</option>)}</select></label>
      <label>Режим поиска<select name="mode" disabled={busy}><option value="hybrid">Гибридный · hybrid</option><option value="vector">Векторный · vector</option><option value="lexical">Лексический · lexical</option></select></label>
      <label>Число фрагментов<input name="top_k" type="number" min={1} max={50} defaultValue={6} required disabled={busy} /></label>
      <button disabled={busy}><Icon name="search" size={16} />{busy ? "Ищем…" : "Найти фрагменты"}</button>
    </form>
    <ErrorState error={spaces.error} retry={spaces.retry} /><ErrorState error={error} />
    {busy && <Skeleton />}
    {result ? <div className={leadHit ? "split admin-split" : undefined}>
      <section className="panel rag-results" aria-label="Результаты поиска">
        <h2>Найденные фрагменты</h2>
        <p className="meta" role="status">Найдено фрагментов: {result.results.length} · Кандидатов: {result.total_candidates} · {result.timings.total_ms.toLocaleString("ru-RU")} мс</p>
        {result.results.map(hit => <Hit key={hit.chunk_id} hit={hit} featured={hit === leadHit} />)}
        {!result.results.length && <Empty>Фрагменты не найдены. Измените запрос, пространство или режим поиска.</Empty>}
      </section>
      {leadHit && <RagPreview hit={leadHit} />}
    </div> : !busy && !error && <section className="panel"><Empty>Введите запрос, чтобы изучить фрагменты и оценки поиска.</Empty></section>}
  </>;
}
