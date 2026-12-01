"use client";
import Link from "next/link";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { z } from "zod";
import { api, post, query, request, wikiLink } from "@/lib/api";
import { Citation, citationSchema, DocumentRef, Message, messageSchema, page, refSchema, sessionSchema } from "@/lib/schemas";
import { readSSE } from "@/lib/sse";
import { date, Empty, ErrorState, More, Skeleton, useResource } from "./ui";
import { SafeMarkdown } from "./markdown";

const noAnswerSchema = z.object({ reason: z.string(), suggestions: z.array(z.object({ document_id: z.string(), title: z.string().optional(), slug: z.string().optional() })).optional() });
type NoAnswer = z.infer<typeof noAnswerSchema>;
type DisplayMessage = Message & { noAnswer?: NoAnswer };
function CitationAnswer({ message }: { message: DisplayMessage }) {
  const ids = [...new Set([...(message.citations?.map(c => c.document_id) || []), ...(message.noAnswer?.suggestions?.map(c => c.document_id) || [])])].join(",");
  const refs = useResource(useCallback(signal => ids ? api("/v1/documents:batchResolve", page(refSchema), { ...post({ document_ids: ids.split(",") }), signal }) : Promise.resolve({ items: [] as DocumentRef[] }), [ids]));
  function citationHref(c: Citation) { const ref = refs.data?.items.find(r => r.document_id === c.document_id); return ref?.accessible && ref.space_id && ref.slug ? wikiLink(ref) + "#" + encodeURIComponent(c.anchor.replace(/^#/, "")) : undefined; }
  const rendered = message.content.replace(/\[(\d+)\](?!\()/g, (original, index: string) => { const citation = message.citations?.find(c => c.index === Number(index)); const href = citation && citationHref(citation); return href ? `[${index}](${href})` : original; });
  const noAnswer = message.finish_reason === "no_answer" || message.noAnswer;
  return <article className={`message ${message.role}`}><p className="speaker">{message.role === "user" ? "Вы" : "Consultant"} · {date(message.created_at)}</p>{noAnswer ? <div role="status"><h2>В библиотеке нет подтверждённого ответа</h2><p>Попробуйте уточнить вопрос или обратиться к документам ниже.</p>{message.noAnswer?.reason && <p className="meta">Причина: {message.noAnswer.reason}</p>}{refs.data?.items.map(ref => ref.accessible && ref.slug && ref.space_id ? <Link className="citation" key={ref.document_id} href={wikiLink(ref)}>{ref.title}</Link> : <p key={ref.document_id}>Недоступный источник</p>)}</div> : <SafeMarkdown>{rendered}</SafeMarkdown>}{message.finish_reason === "error" && <p className="negative">Ответ завершился с ошибкой. Показана полученная часть.</p>}{message.finish_reason === "length" && <p className="meta">Достигнут предел длины ответа.</p>}{message.degraded && <p className="meta">Ответ получен в режиме ограниченной доступности поиска.</p>}{!!message.citations?.length && <div className="citations" aria-label="Источники">{message.citations.map(c => { const href = citationHref(c); const ref = refs.data?.items.find(r => r.document_id === c.document_id); return href ? <Link className="citation" key={c.index} href={href}>[{c.index}] {ref?.title || c.title}{c.heading_path && <span className="meta block">{c.heading_path}{c.page_from && ` · стр. ${c.page_from}`}</span>}</Link> : <span className="citation meta" key={c.index}>[{c.index}] {refs.loading ? "Проверяем источник…" : "Источник недоступен"}</span>; })}</div>}<ErrorState error={refs.error} retry={refs.retry} /></article>;
}
export function Chat({ id }: { id?: string }) {
  const [cursor, setCursor] = useState(""); const [messageCursor, setMessageCursor] = useState("");
  const sessions = useResource(useCallback(signal => api(`/v1/sessions${query({ cursor })}`, page(sessionSchema), { signal }), [cursor]));
  const history = useResource(useCallback(signal => id ? api(`/v1/sessions/${encodeURIComponent(id)}/messages${query({ cursor: messageCursor })}`, page(messageSchema), { signal }) : Promise.resolve({ items: [] as Message[], next_cursor: undefined }), [id, messageCursor]));
  const [messages, setMessages] = useState<DisplayMessage[]>([]); const [content, setContent] = useState(""); const [error, setError] = useState<unknown>(); const [busy, setBusy] = useState(false); const [status, setStatus] = useState("");
  const controller = useRef<AbortController | null>(null); const end = useRef<HTMLDivElement>(null);
  useEffect(() => { setMessages(history.data?.items || []); }, [history.data]);
  useEffect(() => () => controller.current?.abort(), [id]);
  useEffect(() => { if (busy) end.current?.scrollIntoView({ block: "nearest" }); }, [messages, busy]);
  async function create() { setError(undefined); setBusy(true); try { const session = await api("/v1/sessions", sessionSchema, post({})); window.location.assign(`/chat/${encodeURIComponent(session.id)}`); } catch (e) { setError(e); setBusy(false); } }
  async function remove() { if (!id || !window.confirm("Удалить этот диалог?")) return; try { await request(`/v1/sessions/${encodeURIComponent(id)}`, { method: "DELETE" }); window.location.assign("/chat"); } catch (e) { setError(e); } }
  async function submit(event: FormEvent) {
    event.preventDefault(); if (!id || !content.trim() || busy) return;
    const text = content.trim(); const localId = crypto.randomUUID(); const created = new Date().toISOString();
    setContent(""); setError(undefined); setBusy(true); setStatus("Ищем подтверждение в документах…");
    setMessages(old => [...old, { id: crypto.randomUUID(), session_id: id, role: "user", content: text, created_at: created }, { id: localId, session_id: id, role: "assistant", content: "", citations: [], created_at: created }]);
    const abort = new AbortController(); controller.current = abort;
    const timeout = setTimeout(() => abort.abort(new Error("Время ожидания ответа истекло.")), 125000);
    function update(change: (message: DisplayMessage) => DisplayMessage) { setMessages(old => old.map(m => m.id === localId ? change(m) : m)); }
    try {
      const init = post({ content: text, stream: true });
      const headers = new Headers(init.headers);
      headers.set("Accept", "text/event-stream");
      const response = await request(`/v1/sessions/${encodeURIComponent(id)}/messages`, { ...init, signal: abort.signal, headers });
      if (!response.headers.get("content-type")?.includes("text/event-stream") || !response.body) throw new Error("Сервер не открыл поток ответа.");
      await readSSE(response.body, event => {
        const data: unknown = JSON.parse(event.data);
        switch (event.event) {
          case "meta": z.object({ message_id: z.string(), session_id: z.string(), request_id: z.string() }).parse(data); break;
          case "retrieval": { const result = z.object({ degraded: z.boolean().optional(), hits: z.number() }).parse(data); update(m => ({ ...m, degraded: result.degraded })); setStatus(`Найдено фрагментов: ${result.hits}. Формируем ответ…`); break; }
          case "delta": { const delta = z.object({ text: z.string() }).parse(data); update(m => ({ ...m, content: m.content + delta.text })); setStatus("Получаем ответ…"); break; }
          case "citation": { const citation = citationSchema.parse(data); update(m => ({ ...m, citations: [...(m.citations || []).filter(c => c.index !== citation.index), citation] })); break; }
          case "usage": z.object({ prompt_tokens: z.number(), completion_tokens: z.number() }).parse(data); break;
          case "done": { const done = z.object({ message_id: z.string(), finish_reason: z.enum(["stop", "length", "no_answer", "error"]), citations_count: z.number() }).parse(data); update(m => ({ ...m, finish_reason: done.finish_reason })); setStatus("Ответ завершён."); break; }
          case "no_answer": { const noAnswer = noAnswerSchema.parse(data); update(m => ({ ...m, content: "", finish_reason: "no_answer", noAnswer })); setStatus("Подтверждённый ответ не найден."); break; }
          case "error": { const problem = z.object({ code: z.string(), detail: z.string(), retryable: z.boolean().optional() }).parse(data); throw new Error(`${problem.detail} (${problem.code})`); }
        }
      }, abort.signal);
    } catch (e) { setError(e); update(m => ({ ...m, finish_reason: "error" })); setStatus("Поток остановлен. Повторно отправьте вопрос при необходимости."); }
    finally { clearTimeout(timeout); setBusy(false); controller.current = null; }
  }
  return <><header className="page-header"><div><h1>Чат с базой знаний</h1><p className="intro">Ответы по документам, доступным вам.</p></div><button onClick={create} disabled={busy}>Новый диалог</button></header><div className="chat-grid"><aside><h2>Диалоги</h2><ErrorState error={sessions.error} retry={sessions.retry} />{sessions.loading && <Skeleton />}<nav aria-label="Диалоги" className="session-list">{sessions.data?.items.map(s => <Link key={s.id} href={`/chat/${encodeURIComponent(s.id)}`} aria-current={s.id === id ? "page" : undefined}>{s.title || "Без названия"}<span className="meta block">{s.message_count} сообщений · {date(s.updated_at)}</span></Link>)}</nav>{sessions.data?.items.length === 0 && <Empty>Диалогов пока нет.</Empty>}<More cursor={sessions.data?.next_cursor} onClick={setCursor} /></aside><section aria-label="Текущий диалог">{id ? <><div className="mb-4"><button className="text-button" onClick={remove} disabled={busy}>Удалить диалог</button></div><ErrorState error={history.error} retry={history.retry} />{history.loading ? <Skeleton /> : <><div className="messages" aria-live="polite" aria-relevant="additions text" aria-busy={busy}>{messages.length ? messages.map(m => <CitationAnswer key={m.id} message={m} />) : <Empty>Задайте первый вопрос по документам.</Empty>}<div ref={end} /></div><More disabled={busy} cursor={history.data?.next_cursor} onClick={setMessageCursor} /></>}<form className="composer" onSubmit={submit}><label>Ваш вопрос<textarea value={content} maxLength={8000} required disabled={busy || history.loading || !!history.error} onChange={e => setContent(e.target.value)} placeholder="Что вы хотите узнать?" /></label><div className="composer-actions"><button disabled={busy || !content.trim() || history.loading || !!history.error}>Отправить</button>{busy && <button className="secondary" type="button" onClick={() => controller.current?.abort()}>Остановить</button>}</div></form><p role="status" className="meta mt-3">{status}</p></> : <Empty>Создайте диалог или откройте один из списка.</Empty>}<ErrorState error={error} retry={() => { setError(undefined); if (!busy) history.retry(); }} /></section></div></>;
}
