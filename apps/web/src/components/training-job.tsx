"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

import { Icon } from "./icon";
import { ErrorState, useResource } from "./ui";
import { API_BASE, api, request } from "@/lib/api";
import { trainingJobSchema, type TrainingJob } from "@/lib/schemas";

const STATUS_LABEL: Record<string, string> = {
  queued: "в очереди",
  running: "выполняется",
  succeeded: "завершено",
  failed: "ошибка",
  cancelled: "отменено",
};

type LogEntry = NonNullable<TrainingJob["log"]>[number];
type Live = {
  status?: TrainingJob["status"];
  progress?: TrainingJob["progress"];
  log?: LogEntry[];
  transport: "sse" | "poll";
};

export function TrainingJobView({ id }: { id: string }) {
  const job = useResource(
    useCallback((signal: AbortSignal) => api(`/v1/training/jobs/${id}`, trainingJobSchema, { signal }), [id]),
  );
  const [live, setLive] = useState<Live>({ transport: "sse" });

  const refresh = job.retry;
  const status = live.status ?? job.data?.status;
  const running = status === "running" || status === "queued";

  useEffect(() => {
    if (!running) return;
    let source: EventSource | undefined;
    let timer: ReturnType<typeof setInterval> | undefined;

    const fallback = () => {
      setLive((prev) => ({ ...prev, transport: "poll" }));
      timer = setInterval(() => refresh(), 1000);
    };

    try {
      source = new EventSource(`${API_BASE}/v1/training/jobs/${id}/events`, { withCredentials: true });
      source.addEventListener("progress", (event) => {
        const payload = JSON.parse((event as MessageEvent).data) as Record<string, number | null>;
        setLive((prev) => ({
          ...prev,
          transport: "sse",
          progress: {
            step: Number(payload.step ?? 0),
            total_steps: Number(payload.total_steps ?? 0),
            epoch: Number(payload.epoch ?? 0),
            loss: payload.loss ?? null,
            val_loss: payload.val_loss ?? null,
            gpu_mem_gb: payload.gpu_mem_gb ?? null,
          },
        }));
      });
      source.addEventListener("log", (event) => {
        const entry = JSON.parse((event as MessageEvent).data) as LogEntry;
        setLive((prev) => ({ ...prev, log: [...(prev.log ?? []), entry] }));
      });
      source.addEventListener("done", (event) => {
        const payload = JSON.parse((event as MessageEvent).data) as { status?: TrainingJob["status"] };
        setLive((prev) => ({ ...prev, status: payload.status ?? prev.status }));
        source?.close();
        refresh();
      });
      source.onerror = () => {
        source?.close();
        fallback();
      };
    } catch {
      fallback();
    }

    return () => {
      source?.close();
      if (timer) clearInterval(timer);
    };
  }, [id, running, refresh]);

  async function cancel() {
    try {
      await request(`/v1/training/jobs/${id}:cancel`, { method: "POST" });
      refresh();
    } catch {
      refresh();
    }
  }

  const data = job.data;
  const progress = live.progress ?? data?.progress;
  const log = useMemo(() => live.log ?? data?.log ?? [], [live.log, data?.log]);
  const finalStatus = live.status ?? data?.status;
  const percent = progress && progress.total_steps
    ? Math.min(100, Math.round((progress.step / progress.total_steps) * 100))
    : 0;

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <p className="meta"><Link href="/admin/training">Обучение моделей</Link> / задание</p>
          <h1>{data?.base_model.split("/").pop() ?? "Задание"}</h1>
          <p className="intro">
            {data && finalStatus
              ? `${data.method.toUpperCase()} · ${STATUS_LABEL[finalStatus]}${data.mock ? " · mock-тренер" : ""}`
              : "Загрузка…"}
            {running ? ` · поток: ${live.transport === "sse" ? "SSE" : "опрос"}` : ""}
          </p>
        </div>
        {running ? (
          <button type="button" className="secondary" onClick={cancel}>
            <Icon name="rotate-ccw" size={16} /> Отменить
          </button>
        ) : null}
      </div>

      <ErrorState error={job.error} retry={job.retry} />

      {data && progress ? (
        <>
          <section className="panel">
            <div className="admin-table-title">
              <h2>Прогресс</h2>
              <span className="meta">{percent}%</span>
            </div>
            <div className="progress" role="progressbar" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
              <span style={{ width: `${percent}%` }} />
            </div>
            <dl className="metric-grid">
              <div><dt>Шаги</dt><dd>{progress.step} / {progress.total_steps}</dd></div>
              <div><dt>Эпоха</dt><dd>{progress.epoch.toFixed(2)}</dd></div>
              <div><dt>Loss</dt><dd>{progress.loss?.toFixed(4) ?? "—"}</dd></div>
              <div><dt>Val loss</dt><dd>{progress.val_loss?.toFixed(4) ?? "—"}</dd></div>
              <div><dt>Память GPU</dt><dd>{progress.gpu_mem_gb?.toFixed(1) ?? "—"} ГБ</dd></div>
              <div><dt>Примеров</dt><dd>{data.examples_used ?? "—"}</dd></div>
            </dl>
            {data.artifact_uri ? <p className="meta">Артефакт: {data.artifact_uri}</p> : null}
            {data.error ? <p className="negative">{data.error}</p> : null}
          </section>

          <section className="panel">
            <div className="admin-table-title"><h2>Журнал обучения</h2></div>
            <ol className="log-list">
              {log.slice(-20).map((entry, index) => (
                <li key={`${entry.at}-${index}`}>
                  <span className="meta">{new Date(entry.at).toLocaleTimeString("ru-RU")}</span> {entry.message}
                </li>
              ))}
            </ol>
            {!log.length ? <p className="empty">Журнал пока пуст.</p> : null}
          </section>
        </>
      ) : null}
    </div>
  );
}
