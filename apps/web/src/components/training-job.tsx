"use client";

import Link from "next/link";
import { useCallback, useEffect } from "react";

import { Icon } from "./icon";
import { ErrorState, useResource } from "./ui";
import { api, request } from "@/lib/api";
import { trainingJobSchema } from "@/lib/schemas";

const STATUS_LABEL: Record<string, string> = {
  queued: "в очереди",
  running: "выполняется",
  succeeded: "завершено",
  failed: "ошибка",
  cancelled: "отменено",
};

export function TrainingJobView({ id }: { id: string }) {
  const job = useResource(
    useCallback((signal: AbortSignal) => api(`/v1/training/jobs/${id}`, trainingJobSchema, { signal }), [id]),
  );

  const running = job.data?.status === "running" || job.data?.status === "queued";
  const refresh = job.retry;
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => refresh(), 1000);
    return () => clearInterval(timer);
  }, [running, refresh]);

  async function cancel() {
    try {
      await request(`/v1/training/jobs/${id}:cancel`, { method: "POST" });
      job.retry();
    } catch {
      job.retry();
    }
  }

  const data = job.data;
  const percent = data && data.progress.total_steps
    ? Math.min(100, Math.round((data.progress.step / data.progress.total_steps) * 100))
    : 0;

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <p className="meta"><Link href="/admin/training">Обучение моделей</Link> / задание</p>
          <h1>{data?.base_model.split("/").pop() ?? "Задание"}</h1>
          <p className="intro">
            {data ? `${data.method.toUpperCase()} · ${STATUS_LABEL[data.status]}${data.mock ? " · mock-тренер" : ""}` : "Загрузка…"}
          </p>
        </div>
        {running ? (
          <button type="button" className="secondary" onClick={cancel}>
            <Icon name="rotate-ccw" size={16} /> Отменить
          </button>
        ) : null}
      </div>

      <ErrorState error={job.error} retry={job.retry} />

      {data ? (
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
              <div><dt>Шаги</dt><dd>{data.progress.step} / {data.progress.total_steps}</dd></div>
              <div><dt>Эпоха</dt><dd>{data.progress.epoch.toFixed(2)}</dd></div>
              <div><dt>Loss</dt><dd>{data.progress.loss?.toFixed(4) ?? "—"}</dd></div>
              <div><dt>Val loss</dt><dd>{data.progress.val_loss?.toFixed(4) ?? "—"}</dd></div>
              <div><dt>Память GPU</dt><dd>{data.progress.gpu_mem_gb?.toFixed(1) ?? "—"} ГБ</dd></div>
              <div><dt>Примеров</dt><dd>{data.examples_used ?? "—"}</dd></div>
            </dl>
            {data.artifact_uri ? <p className="meta">Артефакт: {data.artifact_uri}</p> : null}
            {data.error ? <p className="negative">{data.error}</p> : null}
          </section>

          <section className="panel">
            <div className="admin-table-title"><h2>Журнал обучения</h2></div>
            <ol className="log-list">
              {(data.log ?? []).slice(-20).map((entry, index) => (
                <li key={`${entry.at}-${index}`}>
                  <span className="meta">{new Date(entry.at).toLocaleTimeString("ru-RU")}</span> {entry.message}
                </li>
              ))}
            </ol>
            {!data.log?.length ? <p className="empty">Журнал пока пуст.</p> : null}
          </section>
        </>
      ) : null}
    </div>
  );
}
