"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { useRouter } from "next/navigation";

import { Icon } from "./icon";
import { ErrorState, useResource } from "./ui";
import { api, post } from "@/lib/api";
import {
  datasetPage,
  evalMetaSchema,
  evalRunPage,
  evalRunSchema,
  type EvalRun,
} from "@/lib/schemas";

const STATUS_LABEL: Record<string, string> = {
  queued: "в очереди",
  running: "выполняется",
  succeeded: "завершена",
  failed: "ошибка",
  cancelled: "отменена",
};

export function AdminEvaluation() {
  const router = useRouter();
  const [datasetId, setDatasetId] = useState("");
  const [baseline, setBaseline] = useState("Qwen/Qwen2.5-7B-Instruct");
  const [candidate, setCandidate] = useState("qwen2.5-7b-qlora-v1");
  const [sample, setSample] = useState(200);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();

  const meta = useResource(useCallback((signal: AbortSignal) => api("/v1/evaluations/meta", evalMetaSchema, { signal }), []));
  const datasets = useResource(useCallback((signal: AbortSignal) => api("/v1/datasets", datasetPage, { signal }), []));
  const runs = useResource(useCallback((signal: AbortSignal) => api("/v1/evaluations", evalRunPage, { signal }), []));

  async function create(event: React.FormEvent) {
    event.preventDefault();
    setError(undefined);
    setBusy(true);
    try {
      const run = await api(
        "/v1/evaluations",
        evalRunSchema,
        post({ dataset_id: datasetId, baseline_model: baseline, candidate_model: candidate, sample_size: sample }),
      );
      router.push(`/admin/evaluation/${run.id}`);
    } catch (cause) {
      setError(cause);
    } finally {
      setBusy(false);
    }
  }

  const items: EvalRun[] = runs.data?.items ?? [];

  return (
    <div className="admin-split">
      <section className="panel stack">
        <div>
          <h1>Оценка моделей</h1>
          <p className="intro">Сравнение ответов базовой и дообученной модели на контрольном наборе.</p>
        </div>
        <form onSubmit={create} className="form-grid">
          <label>
            Контрольный набор
            <select value={datasetId} onChange={(event) => setDatasetId(event.target.value)} required>
              <option value="">Выберите набор</option>
              {(datasets.data?.items ?? []).map((dataset) => (
                <option key={dataset.id} value={dataset.id}>
                  {dataset.name} · одобрено {dataset.examples_approved}
                </option>
              ))}
            </select>
          </label>
          <label>
            Базовая модель
            <select value={baseline} onChange={(event) => setBaseline(event.target.value)}>
              {(meta.data?.models ?? []).filter((model) => model.kind === "base").map((model) => (
                <option key={model.id} value={model.id}>{model.label}</option>
              ))}
            </select>
          </label>
          <label>
            Дообученная модель
            <select value={candidate} onChange={(event) => setCandidate(event.target.value)}>
              {(meta.data?.models ?? []).filter((model) => model.kind === "adapter").map((model) => (
                <option key={model.id} value={model.id}>{model.label}</option>
              ))}
            </select>
          </label>
          <label>
            Вопросов в прогоне
            <input type="number" min={1} max={1000} value={sample} onChange={(event) => setSample(Number(event.target.value))} />
          </label>
          <button type="submit" disabled={busy || !datasetId}>
            <Icon name="play" size={16} /> {busy ? "Создаём…" : "Запустить оценку"}
          </button>
          <ErrorState error={error} />
          <ErrorState error={meta.error} />
          <ErrorState error={datasets.error} />
          {!datasets.data?.items.length ? <p className="notice">Нет наборов. Сначала подготовьте данные в студии датасетов.</p> : null}
        </form>
      </section>

      <section className="panel">
        <div className="admin-table-title">
          <h2>Прогоны</h2>
          <span className="meta">{items.length} в списке</span>
        </div>
        <ErrorState error={runs.error} retry={runs.retry} />
        <div className="table-frame">
          <table>
            <thead>
              <tr>
                <th>Прогон</th>
                <th>Статус</th>
                <th>Вопросы</th>
                <th>Точность</th>
                <th>Baseline</th>
              </tr>
            </thead>
            <tbody>
              {items.map((run) => (
                <tr key={run.id}>
                  <th scope="row">
                    <Link href={`/admin/evaluation/${run.id}`}>{run.candidate_model}</Link>
                    <p className="meta">{new Date(run.created_at).toLocaleString("ru-RU")}{run.mock ? " · mock" : ""}</p>
                  </th>
                  <td><span className="badge">{STATUS_LABEL[run.status]}</span></td>
                  <td>{run.progress.completed} / {run.progress.total}</td>
                  <td>{run.metrics.accuracy != null ? `${(run.metrics.accuracy * 100).toFixed(1)}%` : "—"}</td>
                  <td className="meta">{run.metrics.baseline_accuracy != null ? `${(run.metrics.baseline_accuracy * 100).toFixed(1)}%` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!items.length && !runs.error ? <p className="empty">Пока нет прогонов оценки.</p> : null}
      </section>
    </div>
  );
}
