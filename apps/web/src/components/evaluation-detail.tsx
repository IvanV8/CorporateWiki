"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ErrorState, useResource } from "./ui";
import { API_BASE, api } from "@/lib/api";
import { evalCasePage, evalRunSchema, type EvalCase, type EvalRun } from "@/lib/schemas";

const STATUS_LABEL: Record<string, string> = {
  queued: "в очереди",
  running: "выполняется",
  succeeded: "завершена",
  failed: "ошибка",
  cancelled: "отменена",
};

const VERDICT_LABEL: Record<string, string> = { ok: "верно", wrong: "ошибка", missing_source: "нет источника" };

export function EvaluationDetail({ id }: { id: string }) {
  const run = useResource(
    useCallback((signal: AbortSignal) => api(`/v1/evaluations/${id}`, evalRunSchema, { signal }), [id]),
  );
  const cases = useResource(
    useCallback((signal: AbortSignal) => api(`/v1/evaluations/${id}/results?limit=100`, evalCasePage, { signal }), [id]),
  );
  const [live, setLive] = useState<{ completed?: number; total?: number; accuracy?: number | null; status?: EvalRun["status"]; streamed: EvalCase[] }>({ streamed: [] });

  const refresh = run.retry;
  const retryCases = cases.retry;
  const status = live.status ?? run.data?.status;
  const running = status === "running" || status === "queued";

  useEffect(() => {
    if (!running) return;
    let source: EventSource | undefined;
    try {
      source = new EventSource(`${API_BASE}/v1/evaluations/${id}/events`, { withCredentials: true });
      source.addEventListener("progress", (event) => {
        const payload = JSON.parse((event as MessageEvent).data) as { completed?: number; total?: number; accuracy?: number | null };
        setLive((prev) => ({ ...prev, ...payload }));
      });
      source.addEventListener("case", (event) => {
        const payload = JSON.parse((event as MessageEvent).data) as EvalCase;
        setLive((prev) => ({ ...prev, streamed: [...prev.streamed, payload] }));
      });
      source.addEventListener("done", (event) => {
        const payload = JSON.parse((event as MessageEvent).data) as { status?: EvalRun["status"] };
        setLive((prev) => ({ ...prev, status: payload.status }));
        source?.close();
        refresh();
        retryCases();
      });
      source.onerror = () => source?.close();
    } catch {
      /* поток недоступен — данные обновятся после завершения */
    }
    return () => source?.close();
  }, [id, running, refresh, retryCases]);

  const data = run.data;
  const progress = { completed: live.completed ?? data?.progress.completed ?? 0, total: live.total ?? data?.progress.total ?? 0 };
  const percent = progress.total ? Math.min(100, Math.round((progress.completed / progress.total) * 100)) : 0;
  const rows = data && data.status !== "running" && data.status !== "queued"
    ? (cases.data?.items ?? [])
    : [...(cases.data?.items ?? []), ...live.streamed];

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <p className="meta"><Link href="/admin/evaluation">Оценка моделей</Link> / прогон</p>
          <h1>{data?.candidate_model ?? "Оценка"}</h1>
          <p className="intro">
            {data ? `база: ${data.baseline_model} · ${STATUS_LABEL[data.status]}${data.mock ? " · mock" : ""}` : "Загрузка…"}
            {running ? ` · ${percent}%` : ""}
          </p>
        </div>
      </div>

      <ErrorState error={run.error} retry={run.retry} />

      {data ? (
        <section className="panel">
          <div className="admin-table-title"><h2>Метрики</h2></div>
          <dl className="metric-grid">
            <div><dt>Точность</dt><dd>{data.metrics.accuracy != null ? `${(data.metrics.accuracy * 100).toFixed(1)}%` : "—"}</dd></div>
            <div><dt>Опора на источники</dt><dd>{data.metrics.groundedness != null ? `${(data.metrics.groundedness * 100).toFixed(1)}%` : "—"}</dd></div>
            <div><dt>Качество ссылок</dt><dd>{data.metrics.citation_quality != null ? `${(data.metrics.citation_quality * 100).toFixed(1)}%` : "—"}</dd></div>
            <div><dt>Базовая точность</dt><dd>{data.metrics.baseline_accuracy != null ? `${(data.metrics.baseline_accuracy * 100).toFixed(1)}%` : "—"}</dd></div>
          </dl>
          <div className="progress" role="progressbar" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
            <span style={{ width: `${percent}%` }} />
          </div>
          <p className="meta">{progress.completed} из {progress.total} вопросов</p>
        </section>
      ) : null}

      <section className="panel">
        <div className="admin-table-title"><h2>Вопросы</h2></div>
        <ErrorState error={cases.error} retry={cases.retry} />
        <div className="table-frame">
          <table>
            <thead>
              <tr>
                <th>Вопрос</th>
                <th>Эталон</th>
                <th>Ответ кандидата</th>
                <th>Вердикт</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((item) => (
                <tr key={item.id}>
                  <th scope="row">{item.question}</th>
                  <td className="meta">{item.expected}</td>
                  <td className="meta">{item.candidate_answer}</td>
                  <td><span className="badge">{VERDICT_LABEL[item.verdict] ?? item.verdict}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!rows.length ? <p className="empty">Результаты появятся по мере прогона.</p> : null}
      </section>
    </div>
  );
}
