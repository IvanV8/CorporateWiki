"use client";
import { useCallback, useEffect, useState } from "react";
import { ApiError } from "@/lib/api";

export function useResource<T>(load: (signal: AbortSignal) => Promise<T>) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<unknown>();
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const retry = useCallback(() => setRevision(n => n + 1), []);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError(undefined); setData(undefined);
    load(controller.signal).then(result => { if (!controller.signal.aborted) setData(result); }).catch(e => { if (!controller.signal.aborted) setError(e); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [load, revision]);
  return { data, error, loading, retry };
}
export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  if (!error) return null;
  return <div role="alert" className="notice"><p>{error instanceof Error ? error.message : "Не удалось загрузить данные."}</p>{error instanceof ApiError && <p className="meta">{error.code}{error.traceId && ` · trace_id: ${error.traceId}`}</p>}{retry && <button className="secondary" onClick={retry}>Повторить</button>}</div>;
}
export function Skeleton() { return <div role="status" aria-label="Загрузка" className="skeletons">{[1, 2, 3].map(n => <div key={n} className="skeleton" />)}<span className="sr-only">Загрузка…</span></div>; }
export function Empty({ children }: { children: React.ReactNode }) { return <p className="empty">{children}</p>; }
const labels: Record<string, string> = { pending: "В очереди", parsing: "Разбор", chunking: "Фрагменты", embedding: "Векторизация", ready: "Готов", failed: "Ошибка", archived: "Архив", deleted: "Удалён" };
export function Status({ value }: { value: string }) { return <span className={`status ${value === "failed" ? "negative" : ""}`}>{labels[value] || value}</span>; }
export function date(value: string) { return new Date(value).toLocaleString("ru-RU"); }
export function More({ cursor, onClick, disabled }: { cursor?: string | null; onClick: (cursor: string) => void; disabled?: boolean }) { return cursor ? <button className="secondary more" disabled={disabled} onClick={() => onClick(cursor)}>Следующая страница</button> : null; }
