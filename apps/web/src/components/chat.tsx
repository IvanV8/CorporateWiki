"use client";
import Link from "next/link";
import { MessagesSquare, Plus, Send, FileText } from "lucide-react";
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
function CitationAnswer({ message, refs }: { message: DisplayMessage; refs: DocumentRef[] }) {
  function citationHref(c: Citation) { const ref = refs.find(r => r.document_id === c.document_id); return ref?.accessible && ref.space_id && ref.slug ? wikiLink(ref) + "#" + encodeURIComponent(c.anchor.replace(/^#/, "")) : undefined; }
  const rendered = message.content.replace(/\[(\d+)\](?!\()/g, (original, index: string) => { const citation = message.citations?.find(c => c.index === Number(index)); const href = citation && citationHref(citation); return href ? `[${index}](${href})` : original; });
  const noAnswer = message.finish_reason === "no_answer" || message.noAnswer;
  return <article className={`message ${message.role}`}><p className="speaker">{message.role === "user" ? "Вы" : "ИИ-консультант"} · {date(message.created_at)}</p>{noAnswer ? <div role="status"><h2>В библиотеке нет подтверждённого ответа</h2><p>Попробуйте уточнить вопрос или обратиться к документам ниже.</p>{message.noAnswer?.reason && <p className="meta">Причина: {message.noAnswer.reason}</p>}{refs.filter(ref => message.noAnswer?.suggestions?.some(s => s.document_id === ref.document_id) || message.citations?.some(c => c.document_id === ref.document_id)).map(ref => ref.accessible && ref.slug && ref.space_id ? <Link className="citation" key={ref.document_id} href={wikiLink(ref)}>{ref.title}</Link> : <p key={ref.document_id}>Недоступный источник</p>)}</div> : <SafeMarkdown>{rendered}</SafeMarkdown>}{message.finish_reason === "error" && <p className="negative">Ответ завершился с ошибкой. Показана полученная часть.</p>}{message.finish_reason === "length" && <p className="meta">Достигнут предел длины ответа.</p>}{message.degraded && <p className="meta">Ответ получен в режиме ограниченной доступности поиска.</p>}</article>;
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
  useEffect(() => { setContent(new URLSearchParams(window.location.search).get("q") || ""); }, [id]);
  const ids = [...new Set(messages.flatMap(m => [...(m.citations?.map(c => c.document_id) || []), ...(m.noAnswer?.suggestions?.map(c => c.document_id) || [])]))].join(",");
  const refs = useResource(useCallback(signal => ids ? api("/v1/documents:batchResolve", page(refSchema), { ...post({ document_ids: ids.split(",") }), signal }) : Promise.resolve({ items: [] as DocumentRef[] }), [ids]));
  const sources = [...messages].reverse().find(m => m.role === "assistant");
  async function create() { setError(undefined); setBusy(true); try { const session = await api("/v1/sessions", sessionSchema, post({})); window.location.assign(`/chat/${encodeURIComponent(session.id)}${query({ q: content.trim() })}`); } catch (e) { setError(e); setBusy(false); } }
  async function remove() { if (!id || !window.confirm("Удалить этот диалог?")) return; try { await request(`/v1/sessions/${encodeURIComponent(id)}`, { method: "DELETE" }); window.location.assign("/chat"); } catch (e) { setError(e); } }
  async function submit(event: FormEvent) {
    event.preventDefault(); if (!content.trim() || busy) return; if (!id) { await create(); return; }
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
  return <><header className="page-header"><div><h1>ИИ-консультант</h1><p className="intro">Ответы по документам, доступным вам.</p></div><button onClick={create} disabled={busy}><Plus size={16} strokeWidth={1.75} />Новый диалог</button></header>
  <div className="chat-grid"><aside className="sessions" id="sessions"><h3>История диалогов</h3><ErrorState error={sessions.error} retry={sessions.retry} />{sessions.loading && <Skeleton />}<nav aria-label="Диалоги" className="session-list">{sessions.data?.items.map(s => <Link key={s.id} href={"/chat/" + encodeURIComponent(s.id)} aria-current={s.id === id ? "page" : undefined}>{s.title || "Без названия"}<span className="meta block">{s.message_count} сообщений · {date(s.updated_at)}</span></Link>)}</nav>{sessions.data?.items.length === 0 && <Empty>Диалогов пока нет.</Empty>}<More cursor={sessions.data?.next_cursor} onClick={setCursor} /></aside>
  <section className="conversation" aria-label="Текущий диалог">{id ? <><div className="mb-4"><button className="text-button" onClick={remove} disabled={busy}>Удалить диалог</button></div><ErrorState error={history.error} retry={history.retry} />{history.loading ? <Skeleton /> : <><div className="messages" aria-live="polite" aria-relevant="additions text" aria-busy={busy}>{messages.length ? messages.map(m => <CitationAnswer key={m.id} message={m} refs={refs.data?.items || []} />) : <Empty>Задайте первый вопрос по документам.</Empty>}<div ref={end} /></div><More disabled={busy} cursor={history.data?.next_cursor} onClick={setMessageCursor} /></>}</> : <div className="chat-welcome"><MessagesSquare size={20} strokeWidth={1.75} /><h2>Чем помочь?</h2><p className="intro">Задайте вопрос — ответ найдётся в документах вашей компании.</p></div>}
  <form className="composer" onSubmit={submit}><label>Ваш вопрос<textarea value={content} maxLength={8000} required disabled={busy || history.loading || !!history.error} onChange={e => setContent(e.target.value)} placeholder="Что вы хотите узнать?" /></label><div className="composer-actions"><button disabled={busy || !content.trim() || history.loading || !!history.error}><Send size={16} strokeWidth={1.75} />{id ? "Отправить" : "Начать диалог"}</button>{busy && <button className="secondary" type="button" onClick={() => controller.current?.abort()}>Остановить</button>}</div></form><p role="status" className="meta mt-3">{status}</p><ErrorState error={error} retry={() => { setError(undefined); if (!busy) history.retry(); }} /></section>
  <aside className="sources-rail"><h3>Источники</h3><ErrorState error={refs.error} retry={refs.retry} />{sources?.citations?.length ? sources.citations.map(c => { const ref = refs.data?.items.find(r => r.document_id === c.document_id); const href = ref?.accessible && ref.space_id && ref.slug ? wikiLink(ref) + "#" + encodeURIComponent(c.anchor.replace(/^#/, "")) : undefined; const body = <><span className="source-title"><FileText size={16} strokeWidth={1.75} />[{c.index}] {href ? ref?.title || c.title : refs.loading ? "Проверяем источник…" : "Источник недоступен"}</span>{href && <><span className="meta block">{c.heading_path || "Раздел не указан"}</span><span className="meta block">Версия не указана · {c.page_from ? "стр. " + c.page_from : "Страница не указана"}</span></>}</>; return href ? <Link className="source-card" key={c.index} href={href}>{body}</Link> : <div className="source-card" key={c.index}>{body}</div>; }) : <Empty>{sources?.finish_reason === "no_answer" ? "Нет подходящих источников в доступных документах." : busy ? "Подбираю источники…" : "Источники ответа появятся здесь."}</Empty>}</aside></div></>;
}
