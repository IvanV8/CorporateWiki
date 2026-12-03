"use client";
import Link from "next/link";
import { BookOpen, Search, Sparkles, Folder, FileText, ArrowRight } from "lucide-react";
import { useCatalog } from "./shell";
import { useCallback, useEffect, useState } from "react";
import { api, post, query, wikiLink } from "@/lib/api";
import { contentSchema, documentSchema, page, refSchema, sessionSchema, spaceSchema, TocNode, Document, versionSchema } from "@/lib/schemas";
import { date, Empty, ErrorState, More, Skeleton, Status, useResource } from "./ui";
import { SafeMarkdown } from "./markdown";

export function WikiList() {
  const [search, setSearch] = useState(""); const [q, setQ] = useState(""); const [space, setSpace] = useState(""); const [cursor, setCursor] = useState("");
  const spaces = useResource(useCallback(signal => api("/v1/spaces", page(spaceSchema), { signal }), []));
  const docs = useResource(useCallback(signal => api(`/v1/documents${query({ q, space_id: space, cursor, limit: "20" })}`, page(documentSchema), { signal }), [q, space, cursor]));
  const { setDocuments, setSpaces } = useCatalog();
  const [question, setQuestion] = useState("");
  const [visits, setVisits] = useState<Record<string, number>>({});
  useEffect(() => { if (docs.data) setDocuments(docs.data.items); }, [docs.data, setDocuments]);
  useEffect(() => { if (spaces.data) setSpaces(spaces.data.items); }, [spaces.data, setSpaces]);
  useEffect(() => { try { const saved: unknown = JSON.parse(localStorage.getItem("wiki-visits") || "{}"); if (saved && typeof saved === "object" && !Array.isArray(saved)) setVisits(Object.fromEntries(Object.entries(saved).filter(([, value]) => typeof value === "number" && Number.isFinite(value)))); } catch { /* Storage is optional. */ } }, []);
  const items = docs.data?.items || [];
  const recent = [...items].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at));
  const guides = items.filter(doc => doc.tags?.some(tag => /руководств|процесс|guide|process/i.test(tag)));
  const frequent = items.filter(doc => visits[doc.id]).sort((a, b) => visits[b.id] - visits[a.id]).slice(0, 4);
  function rows(list: Document[]) { return list.map(doc => <article key={doc.id} className="document-row"><FileText size={16} strokeWidth={1.75} /><div><Link href={wikiLink(doc)}>{doc.title}</Link><p className="meta">{spaces.data?.items.find(s => s.id === doc.space_id)?.title || doc.space_id} · Версия {doc.current_version} · {date(doc.updated_at)}</p></div><ArrowRight size={16} strokeWidth={1.75} /></article>); }
  return <>
    <header className="wiki-heading"><span className="page-icon"><BookOpen size={20} strokeWidth={1.75} /></span><h1>Корпоративная вики</h1><p className="intro">Документы, процессы и знания команд в одном месте.</p></header>
    <form className="question-bar" action="/chat"><label htmlFor="wiki-question"><Sparkles size={16} strokeWidth={1.75} />Спросить ИИ-консультанта</label><div><input id="wiki-question" name="q" required value={question} onChange={e => setQuestion(e.target.value)} maxLength={8000} placeholder="Как оформить командировку или найти нужный регламент?" /><button>Спросить ИИ<ArrowRight size={16} strokeWidth={1.75} /></button></div></form>
    <section className="departments"><div className="section-heading"><h2>Отделы</h2><button className="text-button" onClick={() => { setSpace(""); setCursor(""); }}>Все отделы<ArrowRight size={16} /></button></div><ErrorState error={spaces.error} retry={spaces.retry} />{spaces.loading ? <Skeleton /> : <div className="department-grid">{spaces.data?.items.map(s => <button className="department" aria-pressed={space === s.id} key={s.id} onClick={() => { setSpace(s.id); setCursor(""); }}><Folder size={20} strokeWidth={1.75} /><span>{s.title}<small>{s.doc_count === undefined ? "Открыть документы" : s.doc_count + " документов"}</small></span><ArrowRight size={16} /></button>)}</div>}{spaces.data?.items.length === 0 && <Empty>Доступных отделов пока нет.</Empty>}</section>
    <form id="catalog" className="toolbar" onSubmit={e => { e.preventDefault(); setCursor(""); setQ(search); }}><label>Поиск по вики<input type="search" value={search} maxLength={200} onChange={e => setSearch(e.target.value)} placeholder="Название или заголовок" /></label><label>Отдел<select value={space} onChange={e => { setSpace(e.target.value); setCursor(""); }}><option value="">Все доступные</option>{spaces.data?.items.map(s => <option key={s.id} value={s.id}>{s.title}</option>)}</select></label><button><Search size={16} strokeWidth={1.75} />Найти</button></form>
    <ErrorState error={docs.error} retry={docs.retry} /><div className="wiki-columns"><section><h2>{q || space || cursor ? "Документы" : "Недавно обновлены"}</h2>{docs.loading ? <Skeleton /> : docs.data && (items.length ? rows(recent) : <Empty>Документы не найдены. Измените запрос или выберите другое пространство.</Empty>)}<More cursor={docs.data?.next_cursor} onClick={setCursor} />{cursor && <button className="text-button" onClick={() => setCursor("")}>К началу списка</button>}</section><aside><section><h2>Руководства и процессы</h2>{docs.loading ? <Skeleton /> : guides.length ? rows(guides) : <Empty>В текущем списке нет документов с тегом руководства или процесса.</Empty>}</section><section className="related"><h2>Часто открываемые</h2><p className="meta">По вашим просмотрам в этом браузере</p>{frequent.length ? rows(frequent) : <Empty>Здесь появятся документы, которые вы открываете чаще.</Empty>}</section></aside></div>
  </>;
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
  const { setDocuments } = useCatalog();
  useEffect(() => { if (doc.data) { const item = doc.data; setDocuments(previous => [...previous.filter(doc => doc.id !== item.id), item]); try { const saved: unknown = JSON.parse(localStorage.getItem("wiki-visits") || "{}"); const visits: Record<string, unknown> = saved && typeof saved === "object" && !Array.isArray(saved) ? saved as Record<string, unknown> : {}; const count = visits[doc.data.id]; visits[doc.data.id] = (typeof count === "number" && Number.isFinite(count) ? count : 0) + 1; localStorage.setItem("wiki-visits", JSON.stringify(visits)); } catch { /* Storage is optional. */ } } }, [doc.data, setDocuments]);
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
  return <><nav className="document-breadcrumbs" aria-label="Путь документа"><Link href="/wiki">Корпоративная вики</Link><span>/</span><span>{space}</span><span>/</span><span>{doc.data?.title || "Документ"}</span></nav>
    <header className="page-header mt-5"><div><h1>{doc.data?.title || "Документ"}</h1>{doc.data && <p className="meta">{doc.data.space_id} · Версия {content.data?.version_no || doc.data.current_version} · Обновлён {date(doc.data.updated_at)} · <Status value={doc.data.status} /></p>}<p className="meta">Владелец не указан</p></div><a className="text-button" href="#versions">История версий</a></header>
    <ErrorState error={doc.error} retry={doc.retry} /><ErrorState error={actionError} /><ErrorState error={content.error} retry={content.retry} />{(doc.loading || content.loading) && <Skeleton />}
    <div className="split document-layout"><article>{content.data && <SafeMarkdown content={content.data}>{content.data.markdown}</SafeMarkdown>}<section id="versions" className="related"><h2>История версий</h2><ErrorState error={versions.error} retry={versions.retry} /><label>Показать версию<select value={version} onChange={e => setVersion(e.target.value)}><option value="">Текущая</option>{versions.data?.items.map(v => <option key={v.id} value={v.version_no}>v{v.version_no} — {v.status}</option>)}</select></label>{versions.data?.items.map(v => <div className="version-row" key={v.id}><strong>Версия {v.version_no}</strong><p className="meta">{date(v.created_at)}</p>{v.change_summary && <p>{v.change_summary}</p>}</div>)}<More cursor={versions.data?.next_cursor} onClick={setVersionCursor} /></section></article>
    <aside className="document-rail"><section><h3>Содержание</h3><nav aria-label="Содержание документа">{content.data?.toc.length ? <Toc nodes={content.data.toc} /> : <p className="meta">Заголовков нет.</p>}</nav></section><button disabled={!id || busy} onClick={ask}><Sparkles size={16} strokeWidth={1.75} />Спросить об этом документе</button>{[["Связанные документы", related], ["Обратные ссылки", backlinks]].map(([title, resource]) => {
      const r = resource as typeof related;
      return <section className="related" key={String(title)}><h3>{String(title)}</h3><ErrorState error={r.error} retry={r.retry} />{r.loading ? <Skeleton /> : <div className="stack">{r.data?.items.length ? r.data.items.map(item => item.accessible && item.slug && item.space_id ? <Link key={item.document_id} href={wikiLink(item)}>{item.title}</Link> : <span key={item.document_id}>Недоступный документ</span>) : <p className="meta">Ссылок нет.</p>}</div>}</section>;
    })}</aside></div></>;
}
