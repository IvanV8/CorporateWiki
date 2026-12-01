"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, post, query, wikiLink } from "@/lib/api";
import { contentSchema, documentSchema, page, refSchema, sessionSchema, spaceSchema, TocNode, versionSchema } from "@/lib/schemas";
import { date, Empty, ErrorState, More, Skeleton, Status, useResource } from "./ui";
import { SafeMarkdown } from "./markdown";

export function WikiList() {
  const [search, setSearch] = useState(""); const [q, setQ] = useState(""); const [space, setSpace] = useState(""); const [cursor, setCursor] = useState("");
  const spaces = useResource(useCallback(signal => api("/v1/spaces", page(spaceSchema), { signal }), []));
  const docs = useResource(useCallback(signal => api(`/v1/documents${query({ q, space_id: space, cursor, limit: "20" })}`, page(documentSchema), { signal }), [q, space, cursor]));
  return <><header className="page-header"><div><h1>Библиотека</h1><p className="intro">Найдите документ или задайте вопрос по базе знаний.</p></div><Link className="button" href="/chat">Задать вопрос</Link></header><form className="toolbar" onSubmit={e => { e.preventDefault(); setCursor(""); setQ(search); }}><label>Поиск<input type="search" value={search} maxLength={200} onChange={e => setSearch(e.target.value)} placeholder="Название или заголовок" /></label><label>Пространство<select value={space} onChange={e => { setSpace(e.target.value); setCursor(""); }}><option value="">Все доступные</option>{spaces.data?.items.map(s => <option key={s.id} value={s.id}>{s.title}</option>)}</select></label><button>Найти</button></form><ErrorState error={spaces.error} retry={spaces.retry} /><ErrorState error={docs.error} retry={docs.retry} />{docs.loading && <Skeleton />}{docs.data && <div className="panel">{docs.data.items.length ? docs.data.items.map(doc => <article key={doc.id} className="document-row"><div><Link href={wikiLink(doc)}>{doc.title}</Link><p className="meta">{doc.space_id} · Версия {doc.current_version} · {date(doc.updated_at)}</p></div><Status value={doc.status} /></article>) : <Empty>Документы не найдены. Измените запрос или выберите другое пространство.</Empty>}</div>}<More cursor={docs.data?.next_cursor} onClick={setCursor} />{cursor && <button className="text-button" onClick={() => setCursor("")}>К началу списка</button>}</>;
}
function Toc({ nodes }: { nodes: TocNode[] }) { return <ul>{nodes.map(node => <li key={node.anchor}><a href={node.anchor.startsWith("#") ? node.anchor : `#${node.anchor}`}>{node.title}</a>{node.children && <Toc nodes={node.children} />}</li>)}</ul>; }
export function WikiDocument({ space, slug }: { space: string; slug: string }) {
  const [version, setVersion] = useState(""); const [versionCursor, setVersionCursor] = useState(""); const [actionError, setActionError] = useState<unknown>(); const [busy, setBusy] = useState(false);
  const doc = useResource(useCallback(async signal => {
    let cursor: string | null | undefined; const seen = new Set<string>();
    do {
      const result = await api(`/v1/documents${query({ space_id: space, cursor: cursor || undefined, limit: "100" })}`, page(documentSchema), { signal });
      const found = result.items.find(item => item.slug === slug);
      if (found) return found;
      cursor = result.next_cursor;
      if (cursor && seen.has(cursor)) throw new Error("Сервер повторил курсор каталога.");
      if (cursor) seen.add(cursor);
    } while (cursor);
    throw new Error("Документ не найден или недоступен.");
  }, [space, slug]));
  const id = doc.data?.id;
  const content = useResource(useCallback(signal => id ? api(`/v1/documents/${encodeURIComponent(id)}/content${query({ version })}`, contentSchema, { signal }) : Promise.resolve(undefined), [id, version]));
  const versions = useResource(useCallback(signal => id ? api(`/v1/documents/${encodeURIComponent(id)}/versions${query({ cursor: versionCursor })}`, page(versionSchema), { signal }) : Promise.resolve(undefined), [id, versionCursor]));
  const related = useResource(useCallback(signal => id ? api(`/v1/documents/${encodeURIComponent(id)}/related`, page(refSchema), { signal }) : Promise.resolve(undefined), [id]));
  const backlinks = useResource(useCallback(signal => id ? api(`/v1/documents/${encodeURIComponent(id)}/backlinks`, page(refSchema), { signal }) : Promise.resolve(undefined), [id]));
  useEffect(() => {
    if (!content.data || !window.location.hash) return;
    const frame = requestAnimationFrame(() => { try { document.getElementById(decodeURIComponent(window.location.hash.slice(1)))?.scrollIntoView(); } catch { /* Invalid fragment has no target. */ } });
    return () => cancelAnimationFrame(frame);
  }, [content.data]);
  async function ask() { setBusy(true); setActionError(undefined); try { const session = await api("/v1/sessions", sessionSchema, post({ attached_document_id: id, title: doc.data?.title })); window.location.assign(`/chat/${encodeURIComponent(session.id)}`); } catch (e) { setActionError(e); setBusy(false); } }
  return <><Link href="/wiki">← Библиотека</Link><header className="page-header mt-5"><div><h1>{doc.data?.title || "Документ"}</h1>{doc.data && <p className="meta">{doc.data.space_id} · Обновлён {date(doc.data.updated_at)} · <Status value={doc.data.status} /></p>}</div><button disabled={!id || busy} onClick={ask}>Спросить об этом документе</button></header><ErrorState error={doc.error} retry={doc.retry} /><ErrorState error={actionError} /><ErrorState error={content.error} retry={content.retry} />{(doc.loading || content.loading) && <Skeleton />}{content.data && <><div className="toolbar"><label>Версия<select value={version} onChange={e => setVersion(e.target.value)}><option value="">Текущая</option>{versions.data?.items.map(v => <option key={v.id} value={v.version_no}>v{v.version_no} — {v.status}</option>)}</select></label><span className="meta">Показана версия {content.data.version_no}</span><More cursor={versions.data?.next_cursor} onClick={setVersionCursor} /></div><ErrorState error={versions.error} retry={versions.retry} /><div className="split"><article className="panel"><SafeMarkdown content={content.data}>{content.data.markdown}</SafeMarkdown></article><aside className="toc"><h2>Содержание</h2><nav aria-label="Содержание документа">{content.data.toc.length ? <Toc nodes={content.data.toc} /> : <p className="meta">Заголовков нет.</p>}</nav></aside></div></>}{[["Похожие документы", related], ["Обратные ссылки", backlinks]].map(([title, resource]) => {
    const r = resource as typeof related;
    return <section className="related" key={String(title)}><h2>{String(title)}</h2><ErrorState error={r.error} retry={r.retry} />{r.loading ? <Skeleton /> : <div className="stack">{r.data?.items.length ? r.data.items.map(item => item.accessible && item.slug && item.space_id ? <Link key={item.document_id} href={wikiLink(item)}>{item.title}</Link> : <span key={item.document_id}>Недоступный документ</span>) : <p className="meta">Ссылок нет.</p>}</div>}</section>;
  })}</>;
}
