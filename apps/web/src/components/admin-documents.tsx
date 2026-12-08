"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Icon } from "./icon";
import { SafeMarkdown } from "./markdown";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { z } from "zod";
import { api, post, query, request, wikiLink } from "@/lib/api";
import { acceptedSchema, contentSchema, documentSchema, folderSchema, page, processingSchema, spaceSchema, versionSchema } from "@/lib/schemas";
import { uploadFile } from "@/lib/upload";
import { date, Empty, ErrorState, More, Skeleton, Status, useResource } from "./ui";
import { FolderTree } from "./admin-folders";
import { useUser } from "./shell";
import "./admin.css";

function Processing({ id, onReady }: { id: string; onReady?: () => void }) {
  const [status, setStatus] = useState<z.infer<typeof processingSchema>>(); const [error, setError] = useState<unknown>(); const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController(); let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try { const result = await api(`/v1/documents/${encodeURIComponent(id)}/status`, processingSchema, { signal: controller.signal }); if (controller.signal.aborted) return; setStatus(result); setError(undefined);
        if (["ready", "failed", "deleted", "archived"].includes(result.status)) { if (result.status === "ready") onReady?.(); return; }
        timer = setTimeout(poll, 2000);
      } catch (e) { if (!controller.signal.aborted) setError(e); }
    }
    void poll(); return () => { controller.abort(); clearTimeout(timer); };
  }, [id, revision, onReady]);
  return <div className="panel admin-processing" role="status"><h2>Индексация документа</h2>{status ? <><Status value={status.status} /><p className="meta mt-2">{status.stage || status.status}{status.progress !== undefined && ` · ${status.progress}%`}</p>{status.progress !== undefined && <progress max={100} value={status.progress} aria-label="Прогресс индексации" />}{status.error && <p className="negative">{status.error}</p>}</> : !error && <p>Получаем статус…</p>}<ErrorState error={error} retry={() => setRevision(n => n + 1)} /></div>;
}
function UploadForm({ done }: { done: (id: string) => void }) {
  const [file, setFile] = useState<File>(); const [progress, setProgress] = useState<number>(); const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(); const [stage, setStage] = useState("");
  const controller = useRef<AbortController | null>(null); const user = useUser();
  const spaces = useResource(useCallback(signal => api("/v1/spaces", page(spaceSchema), { signal }), []));
  useEffect(() => () => controller.current?.abort(), []);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!file || busy) return;
    if (file.size > 50 * 1048576) { setError(new Error("Файл слишком большой. Максимальный размер — 50 МБ.")); return; }
    if (!/\.(pdf|docx|pptx|xlsx|md|txt|html)$/i.test(file.name)) { setError(new Error("Формат файла не поддерживается. Выберите PDF, DOCX, PPTX, XLSX, MD, TXT или HTML.")); return; }
    const values = new FormData(event.currentTarget); const abort = new AbortController(); controller.current = abort; setBusy(true); setError(undefined); setProgress(0); setStage("Загрузка файла");
    try { const upload_id = await uploadFile(file, setProgress, abort.signal); setStage("Регистрация документа");
      const body = { upload_id, title: values.get("title"), space_id: values.get("space_id"), doc_type: values.get("doc_type") };
      const result = await api("/v1/documents", acceptedSchema, { ...post(body), signal: abort.signal }); setStage("Принят в обработку"); done(result.document_id);
    } catch (e) { setError(e); setStage("Не удалось завершить загрузку"); } finally { setBusy(false); controller.current = null; }
  }
  if (!user?.roles.includes("admin")) return null;
  return <details className="panel admin-upload"><summary className="admin-upload-summary"><Icon name="upload" size={16} />Загрузить документ<Icon name="chevron-down" className="admin-upload-chevron" size={16} /></summary><form onSubmit={submit}>
    <div className="dropzone" onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); if (!busy) setFile(e.dataTransfer.files[0]); }}>
      <label>Файл — выберите или перетащите<input type="file" disabled={busy} accept=".pdf,.docx,.pptx,.xlsx,.md,.txt,.html" onChange={e => setFile(e.target.files?.[0])} /></label>
      <p className="meta mt-2">PDF, DOCX, PPTX, XLSX, Markdown, TXT, HTML. До 50 МБ.</p>{file && <p className="wrap">{file.name} · {(file.size / 1048576).toFixed(2)} МБ</p>}
    </div>
    <div className="detail-grid"><label>Название<input name="title" maxLength={200} required disabled={busy} /></label><label>Пространство<select name="space_id" required disabled={busy || spaces.loading}><option value="">Выберите пространство</option>{spaces.data?.items.map(s => <option value={s.id} key={s.id}>{s.title}</option>)}</select></label><label>Тип документа<select name="doc_type" disabled={busy}><option value="policy">Политика</option><option value="instruction">Инструкция</option><option value="regulation">Регламент</option><option value="report">Отчёт</option><option value="other">Другое</option></select></label></div>
    <div className="admin-inline-actions"><button disabled={!file || busy}>{busy ? "Загружаем…" : "Загрузить"}</button>{busy && <button className="secondary" type="button" onClick={() => controller.current?.abort()}>Отменить</button>}</div>
    {progress !== undefined && <div role="status"><p>{stage} · Передано {progress}%</p><progress value={progress} max={100} aria-label="Прогресс передачи файла" /></div>}
    <ErrorState error={spaces.error} retry={spaces.retry} /><ErrorState error={error} />
  </form></details>;
}
export function AdminDocuments() {
  const [cursor, setCursor] = useState("");
  const [status, setStatus] = useState("");
  const [space, setSpace] = useState("");
  const [search, setSearch] = useState("");
  const [folder, setFolder] = useState("");
  const [department, setDepartment] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => { const timer = setTimeout(() => { setQ(search.trim()); setCursor(""); }, 300); return () => clearTimeout(timer); }, [search]);
  const [uploaded, setUploaded] = useState("");
  const [removing, setRemoving] = useState("");
  const [error, setError] = useState<unknown>();
  const user = useUser();
  const spaces = useResource(useCallback(signal => api("/v1/spaces", page(spaceSchema), { signal }), []));
  const folders = useResource(useCallback(signal => space ? api(`/v1/folders${query({ space_id: space })}`, page(folderSchema), { signal }) : Promise.resolve({ items: [] }), [space]));
  const docs = useResource(useCallback(signal => api(`/v1/documents${query({ cursor, status, q, folder_id: folder, department, space_id: space, limit: "50" })}`, page(documentSchema), { signal }), [cursor, status, space, q, folder, department]));
  const { retry: retryDocs } = docs;
  const completed = useCallback((id: string) => { setUploaded(id); retryDocs(); }, [retryDocs]);
  async function remove(id: string, title: string) {
    if (!window.confirm(`Удалить «${title}» из библиотеки?`)) return;
    setRemoving(id); setError(undefined);
    try { await request(`/v1/documents/${encodeURIComponent(id)}`, { method: "DELETE" }); retryDocs(); }
    catch (e) { setError(e); } finally { setRemoving(""); }
  }
  const items = docs.data?.items;
  return <>
    <header className="page-header"><div><h1>Документы</h1><p className="intro">Управляйте источниками корпоративной базы знаний.</p></div></header>
    <UploadForm done={completed} />
    {uploaded && <><Processing key={uploaded} id={uploaded} onReady={docs.retry} /><Link href={`/admin/documents/${encodeURIComponent(uploaded)}`}>Открыть загруженный документ</Link></>}
    <div className="toolbar admin-toolbar">
      <label className="admin-filter-search">Поиск по названию<input type="search" maxLength={200} value={search} onChange={e => setSearch(e.target.value)} placeholder="Название документа" /></label>
      <label>Пространство<select value={space} onChange={e => { setSpace(e.target.value); setFolder(""); setCursor(""); }}><option value="">Все пространства</option>{spaces.data?.items.map(s => <option value={s.id} key={s.id}>{s.title}</option>)}</select></label>
      <label>Статус<select value={status} onChange={e => { setStatus(e.target.value); setCursor(""); }}><option value="">Все статусы</option>{["pending", "parsing", "chunking", "embedding", "ready", "failed", "archived", "deleted"].map(s => <option key={s} value={s}>{({ pending: "В очереди", parsing: "Разбор", chunking: "Фрагменты", embedding: "Векторизация", ready: "Готов", failed: "Ошибка", archived: "Архив", deleted: "Удалён" } as Record<string, string>)[s]}</option>)}</select></label>
      <label>Департамент<input value={department} maxLength={100} onChange={e => { setDepartment(e.target.value); setCursor(""); }} /></label>
      <button className="secondary" onClick={docs.retry}><Icon name="refresh-cw" size={16} aria-hidden="true" />Обновить</button>
    </div>

    <ErrorState error={error} /><ErrorState error={spaces.error} retry={spaces.retry} /><ErrorState error={docs.error} retry={docs.retry} />
    <div className="admin-document-layout">
      <aside className="panel folder-rail">
        <FolderTree key={space} space={space} items={folders.data?.items || []} selected={folder} select={id => { setFolder(id); setCursor(""); }} refresh={folders.retry} editable={!!user?.roles.includes("admin")} />
        {folders.loading && space && <Skeleton />}
        <ErrorState error={folders.error} retry={folders.retry} />
      </aside>
      <section className="panel admin-records" aria-labelledby="admin-documents-list">
        <header className="admin-table-title"><h2 id="admin-documents-list">Список документов</h2></header>
        {docs.loading && <Skeleton />}
        {items && <div className="table-frame">
          <table>
            <caption className="sr-only">Документы и их статусы</caption>
            <thead><tr><th>Название</th><th>Департамент</th><th>Владелец</th><th>Статус</th><th>Обновлён</th>{user?.roles.includes("admin") && <th>Действия</th>}</tr></thead>
            <tbody>{items.map(d => <tr key={d.id}>
              <th scope="row"><Link href={`/admin/documents/${encodeURIComponent(d.id)}`}>{d.title}</Link><span className="meta block">Версия {d.current_version}</span></th>
              <td>{d.department || "—"}</td>
              <td>{d.owner?.display_name || d.owner?.id || "—"}</td>
              <td><Status value={d.status} /></td>
              <td>{date(d.updated_at)}</td>
              {user?.roles.includes("admin") && <td><button className="text-button negative" aria-label={`Удалить ${d.title}`} disabled={!!removing || d.status === "deleted"} onClick={() => remove(d.id, d.title)}><Icon name="trash-2" size={16} />{removing === d.id ? "Удаляем…" : "Удалить"}</button></td>}
            </tr>)}</tbody>
          </table>
          {!items.length && <Empty>Документы не найдены. Измените фильтры или загрузите документ.</Empty>}
        </div>}
        {(docs.data?.next_cursor || cursor) && <div className="admin-pagination"><div>
          <More cursor={docs.data?.next_cursor} disabled={docs.loading} onClick={setCursor} />
          {cursor && <button className="text-button" onClick={() => setCursor("")}>К началу списка</button>}
        </div></div>}
      </section>
    </div>
  </>;
}
export function AdminDocument({ id, initialVersion = "" }: { id: string; initialVersion?: string }) {
  const router = useRouter();
  const etag = useRef<string | null>(null);
  const doc = useResource(useCallback(async signal => {
    const response = await request(`/v1/documents/${encodeURIComponent(id)}`, { signal });
    const result = documentSchema.parse(await response.json());
    if (!signal.aborted) etag.current = response.headers.get("ETag");
    return result;
  }, [id]));
  const folderSpace = doc.data?.space_id;
  const folders = useResource(useCallback(signal => folderSpace ? api(`/v1/folders${query({ space_id: folderSpace })}`, page(folderSchema), { signal }) : Promise.resolve({ items: [] }), [folderSpace]));
  const [cursor, setCursor] = useState(""); const [error, setError] = useState<unknown>(); const [saved, setSaved] = useState(false); const [busy, setBusy] = useState(false); const [version, setVersion] = useState(initialVersion);
  const [processingRevision, setProcessingRevision] = useState(0);
  const [reindexed, setReindexed] = useState("");
  const versions = useResource(useCallback(signal => api(`/v1/documents/${encodeURIComponent(id)}/versions${query({ cursor })}`, page(versionSchema), { signal }), [id, cursor]));
  const chunks = useResource(useCallback(signal => api(`/v1/documents/${encodeURIComponent(id)}/content${query({ version })}`, contentSchema, { signal }), [id, version]));
  const user = useUser();
  const { retry: refreshDoc } = doc;
  const { retry: refreshVersions } = versions;
  const { retry: refreshContent } = chunks;
  const refreshReady = useCallback(() => { refreshDoc(); refreshVersions(); refreshContent(); }, [refreshDoc, refreshVersions, refreshContent]);
  useEffect(() => {
    if (!chunks.data || !window.location.hash) return;
    const frame = requestAnimationFrame(() => { try { document.getElementById(decodeURIComponent(window.location.hash.slice(1)))?.scrollIntoView(); } catch { /* Invalid fragment has no target. */ } });
    return () => cancelAnimationFrame(frame);
  }, [chunks.data]);
  async function reindex() {
    setBusy(true); setError(undefined); setReindexed("");
    try {
      const result = await api("/v1/reindex", z.object({ batch_id: z.string(), documents_queued: z.number(), mode: z.string() }), post({ mode: "full", document_ids: [id] }));
      setReindexed(`Переиндексация принята: ${result.documents_queued} документов. Задание ${result.batch_id}.`);
      setProcessingRevision(n => n + 1);
    } catch (e) { setError(e); } finally { setBusy(false); }
  }
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const values = new FormData(event.currentTarget); setError(undefined); setSaved(false); setBusy(true);
    try {
      if (!etag.current) throw new Error("Сервер не вернул ETag для безопасного изменения метаданных.");
      await api(`/v1/documents/${encodeURIComponent(id)}`, documentSchema, { method: "PATCH", headers: { "If-Match": etag.current }, body: JSON.stringify({ title: values.get("title"), folder_id: values.get("folder_id") || null }) }); doc.retry(); setSaved(true);
    } catch (e) { setError(e); } finally { setBusy(false); }
  }
  async function remove() { if (!window.confirm("Удалить документ из библиотеки?")) return; setBusy(true); setError(undefined); try { await request(`/v1/documents/${encodeURIComponent(id)}`, { method: "DELETE" }); router.push("/admin/documents"); } catch (e) { setError(e); } finally { setBusy(false); } }
  return <>
    <Link href="/admin/documents">← Документы</Link>
    <header className="page-header mt-4">
      <div>
        <h1>{doc.data?.title || "Детали документа"}</h1>
        {doc.data && <Link href={wikiLink(doc.data)}>Открыть в wiki</Link>}
      </div>
    </header>
    <ErrorState error={doc.error} retry={doc.retry} />
    {doc.loading && <Skeleton />}
    <div className="split admin-split">
      <div>
        <section className="panel">
          <h2>Превью документа{chunks.data && ` · версия ${chunks.data.version_no}`}</h2>
          <ErrorState error={chunks.error} retry={chunks.retry} />
          {chunks.loading && <Skeleton />}
          {chunks.data && <SafeMarkdown content={chunks.data}>{chunks.data.markdown}</SafeMarkdown>}
          {chunks.data && !chunks.data.markdown && <Empty>Текст документа ещё не подготовлен.</Empty>}
        </section>
        <section className="panel">
          <h2>Фрагменты {chunks.data && `· версия ${chunks.data.version_no}`}</h2>
          <ul className="chunk-list">{chunks.data?.chunks.map(c => <li key={c.chunk_id}>
            <p><a href={c.anchor.startsWith("#") ? c.anchor : `#${c.anchor}`}>{c.heading_path || c.chunk_id}</a></p>
            <p className="meta wrap">{c.chunk_id} · {c.anchor}{c.page_from && ` · стр. ${c.page_from}${c.page_to ? `–${c.page_to}` : ""}`}{c.char_start !== undefined && ` · символы ${c.char_start}–${c.char_end ?? "…"}`}</p>
          </li>)}</ul>
          {chunks.data?.chunks.length === 0 && <Empty>Фрагменты ещё не подготовлены.</Empty>}
        </section>
      </div>
      <aside className="admin-rail">
        <Processing key={processingRevision} id={id} onReady={refreshReady} />
        {doc.data && <section className="panel">
          <h2>Сведения о документе</h2>
          <dl className="detail-grid wrap">
            <div><dt>Владелец</dt><dd>{doc.data.owner?.display_name || doc.data.owner?.id || "Не указан"}</dd></div>
            <div><dt>Департамент</dt><dd>{doc.data.department || "Не указан"}</dd></div>
            <div><dt>Папка</dt><dd>{doc.data.folder_id ? folders.data?.items.find(f => f.id === doc.data?.folder_id)?.name || doc.data.folder_id : "Без папки"}</dd></div>
            <div><dt>Тип</dt><dd>{doc.data.doc_type}</dd></div>
            <div><dt>Пространство</dt><dd>{doc.data.space_id}</dd></div>
            <div><dt>Создан</dt><dd>{date(doc.data.created_at)}</dd></div>
            <div><dt>Обновлён</dt><dd>{date(doc.data.updated_at)}</dd></div>
            <div><dt>Версия</dt><dd>{doc.data.current_version}</dd></div>
            <div><dt>Статус</dt><dd><Status value={doc.data.status} /></dd></div>
          </dl>
        </section>}
        {doc.data && user?.roles.includes("admin") && <form className="panel" key={doc.data.updated_at} onSubmit={save}>
          <h2>Метаданные</h2>
          <label>Название<input name="title" defaultValue={doc.data.title} maxLength={200} required disabled={busy} /></label>
          <label>Переместить в папку<select name="folder_id" defaultValue={doc.data.folder_id || ""} disabled={busy || folders.loading || !!folders.error}>
            <option value="">Без папки</option>
            {doc.data.folder_id && !folders.data?.items.some(f => f.id === doc.data?.folder_id) && <option value={doc.data.folder_id}>{doc.data.folder_id}</option>}
            {folders.data?.items.map(f => <option key={f.id} value={f.id}>{f.name}</option>)}
          </select></label>
          <ErrorState error={folders.error} retry={folders.retry} />
          <div className="admin-inline-actions">
            <button disabled={busy || folders.loading || !!folders.error || doc.loading || doc.data.status === "deleted"}>Сохранить</button>
            <button type="button" className="secondary" disabled={busy || doc.data.status === "deleted"} onClick={reindex}><Icon name="refresh-cw" size={16} />Переиндексировать</button>
            <button type="button" className="secondary negative" disabled={busy || doc.data.status === "deleted"} onClick={remove}><Icon name="trash-2" size={16} />Удалить</button>
          </div>
          {saved && <p role="status">Сохранено.</p>}
        </form>}
        <ErrorState error={error} />
        {reindexed && <p role="status">{reindexed}</p>}
        <section className="panel admin-document-versions">
          <div className="admin-table-title"><h2>Версии</h2><button className="text-button" aria-pressed={!version} onClick={() => setVersion("")}>Текущая версия</button></div>
          {versions.data?.items.length === 0 && <Empty>Версий пока нет.</Empty>}
          <ErrorState error={versions.error} retry={versions.retry} />
          {versions.loading ? <Skeleton /> : versions.data?.items.map(v => <div key={v.id} className="document-row">
            <div>
              <button className="text-button" aria-pressed={version === String(v.version_no)} onClick={() => setVersion(String(v.version_no))}>Версия {v.version_no}{v.is_current ? " · текущая" : ""}</button>
              <p className="meta">{date(v.created_at)} · {v.change_summary || "Без описания"}</p>
            </div>
            <Status value={v.status} />
          </div>)}
          <More cursor={versions.data?.next_cursor} onClick={setCursor} />
        </section>
      </aside>
    </div>
  </>;
}
