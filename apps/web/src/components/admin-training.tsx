"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { useRouter } from "next/navigation";

import { Icon } from "./icon";
import { ErrorState, useResource } from "./ui";
import { api, post } from "@/lib/api";
import {
  datasetPage,
  trainingJobPage,
  trainingJobSchema,
  trainingMetaSchema,
  type TrainingJob,
} from "@/lib/schemas";

const STATUS_LABEL: Record<string, string> = {
  queued: "в очереди",
  running: "выполняется",
  succeeded: "завершено",
  failed: "ошибка",
  cancelled: "отменено",
};

export function AdminTraining() {
  const router = useRouter();
  const [datasetId, setDatasetId] = useState("");
  const [model, setModel] = useState("Qwen/Qwen2.5-7B-Instruct");
  const [method, setMethod] = useState("qlora");
  const [epochs, setEpochs] = useState(3);
  const [batch, setBatch] = useState(1);
  const [loraR, setLoraR] = useState(16);
  const [seq, setSeq] = useState(512);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();

  const meta = useResource(useCallback((signal: AbortSignal) => api("/v1/training/meta", trainingMetaSchema, { signal }), []));
  const datasets = useResource(useCallback((signal: AbortSignal) => api("/v1/datasets", datasetPage, { signal }), []));
  const jobs = useResource(useCallback((signal: AbortSignal) => api("/v1/training/jobs", trainingJobPage, { signal }), []));

  async function create(event: React.FormEvent) {
    event.preventDefault();
    setError(undefined);
    setBusy(true);
    try {
      const job = await api(
        "/v1/training/jobs",
        trainingJobSchema,
        post({
          dataset_id: datasetId,
          base_model: model,
          method,
          hyperparams: {
            epochs,
            batch_size: batch,
            lora_r: loraR,
            max_seq_length: seq,
          },
        }),
      );
      router.push(`/admin/training/${job.id}`);
    } catch (cause) {
      setError(cause);
    } finally {
      setBusy(false);
    }
  }

  const items: TrainingJob[] = jobs.data?.items ?? [];

  return (
    <div className="admin-split">
      <section className="panel stack">
        <div>
          <h1>Обучение моделей</h1>
          <p className="intro">Настройте дообучение локальной модели на проверенных примерах.</p>
        </div>
        <form onSubmit={create} className="form-grid">
          <label>
            Набор данных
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
            <select value={model} onChange={(event) => setModel(event.target.value)}>
              {(meta.data?.base_models ?? []).map((item) => (
                <option key={item.id} value={item.id}>{item.label}</option>
              ))}
            </select>
          </label>
          <label>
            Метод дообучения
            <select value={method} onChange={(event) => setMethod(event.target.value)}>
              {(meta.data?.methods ?? []).map((item) => (
                <option key={item.id} value={item.id}>{item.label}</option>
              ))}
            </select>
          </label>
          <div className="form-grid form-grid-3">
            <label>Эпохи<input type="number" min={1} max={20} value={epochs} onChange={(event) => setEpochs(Number(event.target.value))} /></label>
            <label>Батч<input type="number" min={1} max={16} value={batch} onChange={(event) => setBatch(Number(event.target.value))} /></label>
            <label>Ранг LoRA<input type="number" min={4} max={128} value={loraR} onChange={(event) => setLoraR(Number(event.target.value))} /></label>
            <label>Длина последовательности<input type="number" min={128} max={4096} step={128} value={seq} onChange={(event) => setSeq(Number(event.target.value))} /></label>
          </div>
          <p className="meta">
            {meta.data?.gpu ? `${meta.data.gpu.name} · ${meta.data.gpu.memory_gb} ГБ` : "GPU: нет данных"}
            {method === "qlora" ? " · 4-bit, рекомендуется для 7B" : ""}
          </p>
          <button type="submit" disabled={busy || !datasetId}>
            <Icon name="play" size={16} /> {busy ? "Создаём…" : "Запустить обучение"}
          </button>
          <ErrorState error={error} />
          <ErrorState error={meta.error} />
          {!datasets.data?.items.length ? (
            <p className="notice">Нет наборов с данными. Сначала создайте набор в студии датасетов.</p>
          ) : null}
        </form>
      </section>

      <section className="panel">
        <div className="admin-table-title">
          <h2>Задания</h2>
          <span className="meta">{items.length} в списке</span>
        </div>
        <ErrorState error={jobs.error} retry={jobs.retry} />
        <div className="table-frame">
          <table>
            <thead>
              <tr>
                <th>Задание</th>
                <th>Метод</th>
                <th>Статус</th>
                <th>Шаги</th>
                <th>Loss</th>
              </tr>
            </thead>
            <tbody>
              {items.map((job) => (
                <tr key={job.id}>
                  <th scope="row">
                    <Link href={`/admin/training/${job.id}`}>{job.base_model.split("/").pop()}</Link>
                    <p className="meta">{new Date(job.created_at).toLocaleString("ru-RU")}{job.mock ? " · mock" : ""}</p>
                  </th>
                  <td>{job.method}</td>
                  <td><span className="badge">{STATUS_LABEL[job.status]}</span></td>
                  <td>{job.progress.step} / {job.progress.total_steps}</td>
                  <td>{job.progress.loss?.toFixed(3) ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!items.length && !jobs.error ? <p className="empty">Пока нет заданий обучения.</p> : null}
      </section>
    </div>
  );
}
