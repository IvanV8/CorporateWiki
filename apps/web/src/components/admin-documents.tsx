"use client";
import Link from "next/link";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { z } from "zod";
import { api, post, query, request, wikiLink } from "@/lib/api";
import { acceptedSchema, contentSchema, documentSchema, page, processingSchema, spaceSchema, versionSchema } from "@/lib/schemas";
import { uploadFile } from "@/lib/upload";
import { date, Empty, ErrorState, More, Skeleton, Status, useResource } from "./ui";
import { useUser } from "./shell";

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
  return <div className="notice" role="status"><h2>Индексация документа</h2>{status ? <><Status value={status.status} /><p className="meta mt-2">{status.stage || status.status}{status.progress !== undefined && ` · ${status.progress}%`}</p>{status.progress !== undefined && <progress max={100} value={status.progress} aria-label="Прогресс индексации" />}{status.error && <p className="negative">{status.error}</p>}</> : !error && <p>Получаем статус…</p>}<ErrorState error={error} retry={() => setRevision(n => n + 1)} /></div>;
}
function UploadForm({ versionId, done }: { versionId?: string; done: (id: string) => void }) {
  const [file, setFile] = useState<File>(); const [progress, setProgress] = useState<number>(); const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(); const [stage, setStage] = useState("");
  const controller = useRef<AbortController | null>(null); const user = useUser();
  const spaces = useResource(useCallback(signal => versionId ? Promise.resolve({ items: [] as z.infer<typeof spaceSchema>[] }) : api("/v1/spaces", page(spaceSchema), { signal }), [versionId]));
  useEffect(() => () => controller.current?.abort(), []);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!file || busy) return; const values = new FormData(event.currentTarget); const abort = new AbortController(); controller.current = abort; setBusy(true); setError(undefined); setProgress(0); setStage("Загрузка файла");
    try { const upload_id = await uploadFile(file, setProgress, abort.signal); setStage("Регистрация документа");
      const body = versionId ? { upload_id, change_summary: values.get("change_summary") || undefined } : { upload_id, title: values.get("title"), space_id: values.get("space_id"), doc_type: values.get("doc_type") };
      const result = await api(versionId ? `/v1/documents/${encodeURIComponent(versionId)}/versions` : "/v1/documents", acceptedSchema, { ...post(body), signal: abort.signal }); setStage("Принят в обработку"); done(result.document_id);
    } catch (e) { setError(e); setStage("Не удалось завершить загрузку"); } finally { setBusy(false); controller.current = null; }
  }
  if (!user?.roles.includes("admin")) return null;
  return <details className="panel"><summary>{versionId ? "Загрузить новую версию" : "Загрузить документ"}</summary><form onSubmit={submit}><div className="dropzone" onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); if (!busy) setFile(e.dataTransfer.files[0]); }}><label>Файл — выберите или перетащите<input type="file" disabled={busy} accept=".pdf,.docx,.pptx,.xlsx,.md,.txt,.html" onChange={e => setFile(e.target.files?.[0])} /></label><p className="meta mt-2">PDF, DOCX, PPTX, XLSX, Markdown, TXT, HTML. До 50 МБ.</p>{file && <p className="wrap">{file.name} · {(file.size / 1048576).toFixed(2)} МБ</p>}</div>{versionId ? <label>Что изменилось<input name="change_summary" maxLength={1000} disabled={busy} /></label> : <div className="detail-grid"><label>Название<input name="title" maxLength={200} required disabled={busy} /></label><label>Пространство<select name="space_id" required disabled={busy || spaces.loading}><option value="">Выберите пространство</option>{spaces.data?.items.map(s => <option value={s.id} key={s.id}>{s.title}</option>)}</select></label><label>Тип документа<select name="doc_type" disabled={busy}><option value="policy">Политика</option><option value="instruction">Инструкция</option><option value="regulation">Регламент</option><option value="report">Отчёт</option><option value="other">Другое</option></select></label></div>}<div className="composer-actions"><button disabled={!file || busy}>{busy ? "Загружаем…" : "Загрузить"}</button>{busy && <button className="secondary" type="button" onClick={() => controller.current?.abort()}>Отменить</button>}</div>{progress !== undefined && <div role="status"><p>{stage} · Передано {progress}%</p><progress value={progress} max={100} aria-label="Прогресс передачи файла" /></div>}<ErrorState error={spaces.error} retry={spaces.retry} /><ErrorState error={error} /></form></details>;
}
export function AdminDocuments() {
  const [cursor, setCursor] = useState(""); const [status, setStatus] = useState(""); const [uploaded, setUploaded] = useState("");
  const docs = useResource(useCallback(signal => api(`/v1/documents${query({ cursor, status })}`, page(documentSchema), { signal }), [cursor, status]));
  const { retry: retryDocs } = docs;
  const completed = useCallback((id: string) => { setUploaded(id); retryDocs(); }, [retryDocs]);
  return <><header className="page-header"><div><h1>Документы</h1><p className="intro">Загрузка и состояние обработки базы знаний.</p></div></header><UploadForm done={completed} />{uploaded && <><Processing key={uploaded} id={uploaded} onReady={docs.retry} /><Link href={`/admin/documents/${encodeURIComponent(uploaded)}`}>Открыть детали документа</Link></>}<div className="toolbar"><label>Статус<select value={status} onChange={e => { setStatus(e.target.value); setCursor(""); }}><option value="">Все</option>{["pending", "parsing", "chunking", "embedding", "ready", "failed", "archived", "deleted"].map(s => <option key={s}>{s}</option>)}</select></label><button className="secondary" onClick={docs.retry}>Обновить</button></div><ErrorState error={docs.error} retry={docs.retry} />{docs.loading && <Skeleton />}{docs.data && <div className="panel table-frame"><table><caption className="sr-only">Документы и их статусы</caption><thead><tr><th>Название</th><th>Пространство</th><th>Статус</th><th>Версия</th><th>Обновлён</th></tr></thead><tbody>{docs.data.items.map(d => <tr key={d.id}><td><Link href={`/admin/documents/${encodeURIComponent(d.id)}`}>{d.title}</Link></td><td>{d.space_id}</td><td><Status value={d.status} /></td><td>{d.current_version}</td><td>{date(d.updated_at)}</td></tr>)}</tbody></table>{!docs.data.items.length && <Empty>Документов с таким статусом нет.</Empty>}</div>}<More cursor={docs.data?.next_cursor} onClick={setCursor} />{cursor && <button className="text-button" onClick={() => setCursor("")}>К началу списка</button>}</>;
}
export function AdminDocument({ id }: { id: string }) {
  const doc = useResource(useCallback(signal => api(`/v1/documents/${encodeURIComponent(id)}`, documentSchema, { signal }), [id]));
  const [cursor, setCursor] = useState(""); const [error, setError] = useState<unknown>(); const [saved, setSaved] = useState(false); const [busy, setBusy] = useState(false); const [version, setVersion] = useState("");
  const [processingRevision, setProcessingRevision] = useState(0);
  const versions = useResource(useCallback(signal => api(`/v1/documents/${encodeURIComponent(id)}/versions${query({ cursor })}`, page(versionSchema), { signal }), [id, cursor]));
  const chunks = useResource(useCallback(signal => api(`/v1/documents/${encodeURIComponent(id)}/content${query({ version })}`, contentSchema, { signal }), [id, version]));
  const user = useUser();
  const { retry: retryDoc } = doc;
  const { retry: retryVersions } = versions;
  const { retry: retryChunks } = chunks;
  const uploaded = useCallback(() => { setProcessingRevision(n => n + 1); retryDoc(); retryVersions(); retryChunks(); }, [retryDoc, retryVersions, retryChunks]);
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const values = new FormData(event.currentTarget); setError(undefined); setSaved(false); setBusy(true);
    try {
      const response = await request(`/v1/documents/${encodeURIComponent(id)}`); const etag = response.headers.get("ETag"); if (!etag) throw new Error("Сервер не вернул ETag для безопасного изменения метаданных.");
      await api(`/v1/documents/${encodeURIComponent(id)}`, documentSchema, { method: "PATCH", headers: { "If-Match": etag }, body: JSON.stringify({ title: values.get("title") }) }); doc.retry(); setSaved(true);
    } catch (e) { setError(e); } finally { setBusy(false); }
  }
  async function remove() { if (!window.confirm("Удалить документ из библиотеки?")) return; setBusy(true); try { await request(`/v1/documents/${encodeURIComponent(id)}`, { method: "DELETE" }); doc.retry(); } catch (e) { setError(e); } finally { setBusy(false); } }
  return <><Link href="/admin/documents">← Документы</Link><header className="page-header mt-5"><div><h1>{doc.data?.title || "Детали документа"}</h1>{doc.data && <Link href={wikiLink(doc.data)}>Открыть в wiki</Link>}</div></header><ErrorState error={doc.error} retry={doc.retry} />{doc.loading && <Skeleton />}<Processing key={processingRevision} id={id} onReady={doc.retry} />{doc.data && user?.roles.includes("admin") && <form className="panel" key={doc.data.updated_at} onSubmit={save}><h2>Метаданные</h2><label>Название<input name="title" defaultValue={doc.data.title} maxLength={200} required disabled={busy} /></label><div className="composer-actions"><button disabled={busy}>Сохранить</button><button type="button" className="secondary" disabled={busy} onClick={remove}>Удалить документ</button></div>{saved && <p role="status">Сохранено.</p>}</form>}<ErrorState error={error} /><UploadForm versionId={id} done={uploaded} /><section className="panel"><h2>Версии</h2><ErrorState error={versions.error} retry={versions.retry} />{versions.loading ? <Skeleton /> : versions.data?.items.map(v => <div key={v.id} className="document-row"><div><button className="text-button" onClick={() => setVersion(String(v.version_no))}>Версия {v.version_no}{v.is_current ? " · текущая" : ""}</button><p className="meta">{date(v.created_at)} · {v.change_summary || "Без описания"}</p></div><Status value={v.status} /></div>)}<More cursor={versions.data?.next_cursor} onClick={setCursor} /></section><section className="panel"><h2>Фрагменты {chunks.data && `· версия ${chunks.data.version_no}`}</h2><ErrorState error={chunks.error} retry={chunks.retry} />{chunks.loading && <Skeleton />}<ul className="chunk-list">{chunks.data?.chunks.map(c => <li key={c.chunk_id}><p>{c.heading_path}</p><p className="meta wrap">{c.chunk_id} · {c.anchor}{c.page_from && ` · стр. ${c.page_from}${c.page_to ? `–${c.page_to}` : ""}`}{c.char_start !== undefined && ` · символы ${c.char_start}–${c.char_end ?? "…"}`}</p></li>)}</ul>{chunks.data?.chunks.length === 0 && <Empty>Фрагменты ещё не подготовлены.</Empty>}</section></>;
}
