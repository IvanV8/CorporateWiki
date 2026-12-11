"use client";
import Image from "next/image";
import Link from "next/link";
import { Icon, type IconName } from "./icon";
import { useCatalog } from "./shell";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api, post, query, wikiLink } from "@/lib/api";
import { contentSchema, documentSchema, page, refSchema, sessionSchema, spaceSchema, TocNode, Document, versionSchema } from "@/lib/schemas";
import { date, Empty, ErrorState, More, Skeleton, Status, useResource } from "./ui";
import { SafeMarkdown } from "./markdown";
import "./wiki.css";

type TileTone = "tint" | "surface" | "ice" | "mint" | "wheat" | "stripe";

const departmentStyles: { match: RegExp; icon: IconName; tone: TileTone }[] = [
  { match: /^(hr|people|personnel|персонал)$/i, icon: "users", tone: "tint" },
  { match: /^(eng|engineering|инженерия)$/i, icon: "braces", tone: "ice" },
  { match: /^(finance|финансы)$/i, icon: "landmark", tone: "mint" },
  { match: /^(ops|operations|операции)$/i, icon: "workflow", tone: "wheat" },
];

function WikiTile({ icon, tone = "tint", size = 20 }: { icon: IconName; tone?: TileTone; size?: number }) {
  return <span className="wiki-tile" data-tone={tone}><Icon name={icon} size={size} /></span>;
}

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
  const filtered = Boolean(q || space || cursor);
  const department = (doc: Document) => spaces.data?.items.find(s => s.id === doc.space_id)?.title || doc.space_id;

  function shortcuts(list: Document[], icon: IconName) {
    return <ul className="wiki-shortcuts">{list.map(doc => <li key={doc.id}>
      <Link href={wikiLink(doc)}>
        <Icon name={icon} size={16} />
        <span>{doc.title}<small>{department(doc)} · Версия {doc.current_version} · {date(doc.updated_at)}</small></span>
        <Icon name="chevron-right" size={16} />
      </Link>
    </li>)}</ul>;
  }

  const documentPanel = <section className="wiki-card wiki-recent">
    <div className="wiki-section-heading">
      <h2><WikiTile icon={filtered ? "files" : "history"} size={16} />{filtered ? "Документы" : "Недавно обновлены"}</h2>
      {!filtered && <a className="text-button wiki-inline-action" href="#catalog">Все документы<Icon name="arrow-right" size={16} /></a>}
    </div>
    <ErrorState error={docs.error} retry={docs.retry} />
    {docs.loading ? <Skeleton /> : docs.data && (items.length ? (
      filtered ? <ul className="wiki-search-results">{recent.map(doc => <li key={doc.id}>
        <Link href={wikiLink(doc)}>
          <WikiTile icon="file-text" />
          <span className="wiki-result-title">{doc.title}<small>{department(doc)}</small></span>
          <span className="wiki-result-meta">Версия {doc.current_version} · {date(doc.updated_at)}</span>
          <Icon name="chevron-right" size={16} />
        </Link>
      </li>)}</ul> : <div className="wiki-recent-table">
        <table aria-label="Недавно обновлённые документы">
          <thead><tr><th scope="col">Документ</th><th scope="col">Отдел</th><th scope="col">Обновлено</th></tr></thead>
          <tbody>{recent.map(doc => <tr key={doc.id}>
            <td><Link href={wikiLink(doc)}><Icon name="file-text" size={16} /><span>{doc.title}<small>Версия {doc.current_version}</small></span></Link></td>
            <td>{department(doc)}</td>
            <td>{date(doc.updated_at)}</td>
          </tr>)}</tbody>
        </table>
      </div>
    ) : <Empty>Документы не найдены. Измените запрос или выберите другое пространство.</Empty>)}
    <div className="wiki-pagination"><More cursor={docs.data?.next_cursor} onClick={setCursor} />{cursor && <button className="text-button" onClick={() => setCursor("")}>К началу списка</button>}</div>
  </section>;

  const discoveryPanel = <aside className="wiki-card wiki-discovery">
    <section>
      <h2><WikiTile icon="compass" tone="ice" size={16} />Руководства и процессы</h2>
      {docs.loading ? <Skeleton /> : guides.length ? shortcuts(guides, "compass") : <Empty>В текущем списке нет документов с тегом руководства или процесса.</Empty>}
    </section>
    <section>
      <h3>Часто открываемые</h3>
      <p className="meta">По вашим просмотрам в этом браузере</p>
      {frequent.length ? shortcuts(frequent, "star") : <Empty>Здесь появятся документы, которые вы открываете чаще.</Empty>}
    </section>
  </aside>;

  return <div className="wiki-home">
    <header className="wiki-home-heading">
      <WikiTile icon="book-open" tone="surface" size={24} />
      <div>
        <h1>Корпоративная вики</h1>
        <p className="intro">Документы, процессы и знания команд в одном месте.</p>
      </div>
    </header>

    <section className="wiki-hero" aria-labelledby="wiki-question-title">
      <div className="wiki-hero-content">
        <div className="wiki-hero-heading">
          <WikiTile icon="sparkles" size={16} />
          <div>
            <h2 id="wiki-question-title">Спросите по базе знаний</h2>
            <p>Ответ с цитатами из доступных вам документов</p>
          </div>
        </div>
        <form className="wiki-question" action="/chat">
          <label className="sr-only" htmlFor="wiki-question">Спросить ИИ-консультанта</label>
          <Icon name="sparkles" size={16} />
          <input id="wiki-question" name="q" required value={question} onChange={e => setQuestion(e.target.value)} maxLength={8000} placeholder="Например, за сколько дней подать заявку на командировку?" />
          <button type="submit" aria-label="Спросить ИИ"><Icon name="arrow-up" size={20} /></button>
        </form>
      </div>
      <Image className="wiki-library" src="/design/library-illustration.svg" width={394} height={166} alt="" />
    </section>

    <section>
      <div className="wiki-section-heading">
        <h2>Отделы</h2>
        <button className="text-button wiki-inline-action" onClick={() => { setSpace(""); setCursor(""); }}>Все отделы<Icon name="arrow-right" size={16} /></button>
      </div>
      <ErrorState error={spaces.error} retry={spaces.retry} />
      {spaces.loading ? <Skeleton /> : <div className="wiki-departments">{spaces.data?.items.map(s => {
        const style = departmentStyles.find(({ match }) => match.test(s.slug) || match.test(s.title));
        return <button className="wiki-department" aria-pressed={space === s.id} key={s.id} onClick={() => { setSpace(s.id); setCursor(""); }}>
          <WikiTile icon={style?.icon ?? "folder"} tone={style?.tone ?? "stripe"} />
          <span>{s.title}<small>{s.doc_count === undefined ? "Открыть документы" : s.doc_count + " документов"}</small></span>
          <Icon name="arrow-up-right" size={16} />
        </button>;
      })}</div>}
      {spaces.data?.items.length === 0 && <Empty>Доступных отделов пока нет.</Empty>}
    </section>

    {!filtered && <div className="wiki-overview">{documentPanel}{discoveryPanel}</div>}

    <form id="catalog" className="wiki-catalog" onSubmit={e => { e.preventDefault(); setCursor(""); setQ(search); }}>
      <div className="wiki-catalog-heading">
        <h2><label htmlFor="wiki-search">Поиск по вики</label></h2>
        <p>Поиск по доступным вам документам и руководствам.</p>
      </div>
      <div className="wiki-search-control">
        <Icon name="search" size={16} />
        <input id="wiki-search" type="search" value={search} maxLength={200} onChange={e => setSearch(e.target.value)} placeholder="Название или заголовок" />
      </div>
      <label><span className="sr-only">Отдел</span><select value={space} onChange={e => { setSpace(e.target.value); setCursor(""); }}><option value="">Все отделы</option>{spaces.data?.items.map(s => <option key={s.id} value={s.id}>{s.title}</option>)}</select></label>
      <button>Найти</button>
    </form>

    {filtered && <>{documentPanel}{discoveryPanel}</>}
  </div>;
}

function Toc({ nodes }: { nodes: TocNode[] }) {
  return <ul>{nodes.map(node => <li key={node.anchor}>
    <a href={node.anchor.startsWith("#") ? node.anchor : `#${node.anchor}`}>{node.title}</a>
    {node.children && <Toc nodes={node.children} />}
  </li>)}</ul>;
}
export function WikiDocument({ space, slug }: { space: string; slug: string }) {
  const [version, setVersion] = useState(""); const [versionCursor, setVersionCursor] = useState(""); const [actionError, setActionError] = useState<unknown>(); const [busy, setBusy] = useState(false);
  // Router params may arrive percent-encoded for Cyrillic slugs; compare against the stored slug.
  const slugCandidates = useMemo(() => { try { const decoded = decodeURIComponent(slug); return decoded === slug ? [slug] : [slug, decoded]; } catch { return [slug]; } }, [slug]);
  const doc = useResource(useCallback(async signal => {
    let cursor: string | null | undefined; const seen = new Set<string>();
    do {
      const result = await api(`/v1/documents${query({ space_id: space, cursor: cursor || undefined, limit: "100" })}`, page(documentSchema), { signal });
      const found = result.items.find(item => slugCandidates.includes(item.slug));
      if (found) return found;
      cursor = result.next_cursor;
      if (cursor && seen.has(cursor)) throw new Error("Сервер повторил курсор каталога.");
      if (cursor) seen.add(cursor);
    } while (cursor);
    throw new Error("Документ не найден или недоступен.");
  }, [space, slugCandidates]));
  const { setDocuments, spaces } = useCatalog();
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
  const title = doc.data?.title || "Документ";
  const department = doc.data?.department || spaces.find(item => item.id === space)?.title || space;
  return <div className="split wiki-document">
    <article className="wiki-card wiki-document-body">
      <header className="wiki-document-header">
        <WikiTile icon="file-text" size={24} />
        <h1>{title}</h1>
        <div className="wiki-document-details">
          <div>
            <p>{department}<span> / </span>{doc.data?.owner?.display_name ? `Владелец — ${doc.data.owner.display_name}` : "Владелец не указан"}</p>
            {doc.data && <p className="meta">Версия {content.data?.version_no || doc.data.current_version} · Обновлён {date(doc.data.updated_at)} · <Status value={doc.data.status} /></p>}
          </div>
          <div className="wiki-document-actions">
            <a className="text-button wiki-inline-action" href="#versions">История версий</a>
            <button disabled={!id || busy} onClick={ask}><Icon name="sparkles" size={16} />Спросить об этом документе</button>
          </div>
        </div>
      </header>
      <ErrorState error={doc.error} retry={doc.retry} />
      <ErrorState error={actionError} />
      <ErrorState error={content.error} retry={content.retry} />
      {(doc.loading || content.loading) && <Skeleton />}
      {content.data && <SafeMarkdown content={content.data}>{content.data.markdown}</SafeMarkdown>}
    </article>
    <aside className="wiki-card wiki-document-rail">
      <section>
        <h3>Содержание</h3>
        <nav className="wiki-toc" aria-label="Содержание документа">{content.data?.toc.length ? <Toc nodes={content.data.toc} /> : <p className="meta">Заголовков нет.</p>}</nav>
      </section>
      <section id="versions">
        <h3>История версий</h3>
        <ErrorState error={versions.error} retry={versions.retry} />
        <label>Показать версию<select value={version} onChange={e => setVersion(e.target.value)}><option value="">Текущая</option>{versions.data?.items.map(v => <option key={v.id} value={v.version_no}>v{v.version_no} — {v.status}</option>)}</select></label>
        <ul className="wiki-versions">{versions.data?.items.map(v => <li key={v.id}>
          <div><strong>Версия {v.version_no}</strong><time className="meta" dateTime={v.created_at}>{date(v.created_at)}</time></div>
          {v.change_summary && <p>{v.change_summary}</p>}
        </li>)}</ul>
        <More cursor={versions.data?.next_cursor} onClick={setVersionCursor} />
      </section>
      {([["Связанные документы", related], ["Обратные ссылки", backlinks]] as const).map(([title, resource]) => <section key={title}>
        <h3>{title}</h3>
        <ErrorState error={resource.error} retry={resource.retry} />
        {resource.loading ? <Skeleton /> : resource.data?.items.length ? <ul className="wiki-shortcuts">{resource.data.items.map(item => {
          const department = spaces.find(space => space.id === item.space_id)?.title;
          return <li key={item.document_id}>
            {item.accessible && item.slug && item.space_id ? <Link href={wikiLink(item)}>
              <Icon name="file-text" size={16} />
              <span>{item.title}{department && <small>{department}</small>}</span>
              <Icon name="chevron-right" size={16} />
            </Link> : <span className="meta">Недоступный документ</span>}
          </li>;
        })}</ul> : <p className="meta">Ссылок нет.</p>}
      </section>)}
    </aside>
  </div>;
}
