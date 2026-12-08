"use client";

import Link from "next/link";
import { useCallback, useState } from "react";

import { Icon } from "./icon";
import { ErrorState, useResource } from "./ui";
import { api, post, query, request } from "@/lib/api";
import {
  datasetSchema,
  examplePage,
  importPreviewSchema,
  importResultSchema,
  exampleSchema,
  type Example,
  type ImportPreview,
} from "@/lib/schemas";

const FIELDS = [
  ["", "не импортировать"],
  ["question", "вопрос"],
  ["reference_answer", "эталонный ответ"],
  ["bad_answer", "ответ модели"],
  ["source_document", "документ"],
  ["source_version", "версия"],
  ["source_url", "ссылка"],
  ["category", "категория"],
  ["department", "департамент"],
] as const;

const STATUS_LABEL: Record<string, string> = {
  draft: "черновик",
  pending: "на проверке",
  approved: "одобрен",
  rejected: "отклонён",
};

export function DatasetDetail({ id }: { id: string }) {
  const [status, setStatus] = useState("");
  const [preview, setPreview] = useState<ImportPreview>();
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [file, setFile] = useState<{ name: string; format: string; base64: string }>();
  const [notice, setNotice] = useState("");
  const [error, setError] = useState<unknown>();
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");

  const dataset = useResource(
    useCallback((signal: AbortSignal) => api(`/v1/datasets/${id}`, datasetSchema, { signal }), [id]),
  );
  const examples = useResource(
    useCallback(
      (signal: AbortSignal) =>
        api(`/v1/datasets/${id}/examples${query({ status, limit: "100" })}`, examplePage, { signal }),
      [id, status],
    ),
  );

  async function chooseFile(event: React.ChangeEvent<HTMLInputElement>) {
    const chosen = event.target.files?.[0];
    if (!chosen) return;
    setError(undefined);
    setNotice("");
    const format = chosen.name.endsWith(".xlsx") ? "xlsx" : chosen.name.endsWith(".jsonl") ? "jsonl" : "csv";
    const buffer = await chosen.arrayBuffer();
    let binary = "";
    const bytes = new Uint8Array(buffer);
    for (let index = 0; index < bytes.length; index += 1) binary += String.fromCharCode(bytes[index]);
    const base64 = btoa(binary);
    setFile({ name: chosen.name, format, base64 });
    try {
      const result = await api(
        `/v1/datasets/${id}/import:preview`,
        importPreviewSchema,
        post({ format, content_base64: base64 }),
      );
      setPreview(result);
      setMapping(result.suggested_mapping);
    } catch (cause) {
      setError(cause);
    }
  }

  async function runImport() {
    if (!file) return;
    setError(undefined);
    try {
      const result = await api(
        `/v1/datasets/${id}/import`,
        importResultSchema,
        post({ format: file.format, content_base64: file.base64, mapping }),
      );
      setNotice(`Импорт: создано ${result.created}, пропущено ${result.skipped}, ошибок ${result.errors.length}.`);
      setPreview(undefined);
      setFile(undefined);
      dataset.retry();
      examples.retry();
    } catch (cause) {
      setError(cause);
    }
  }

  async function advance(example: Example, next: "pending" | "approved" | "rejected") {
    setError(undefined);
    try {
      if (next === "approved" && example.status === "draft") {
        await request(`/v1/examples/${example.id}`, { method: "PATCH", body: JSON.stringify({ status: "pending" }) });
      }
      await request(`/v1/examples/${example.id}`, { method: "PATCH", body: JSON.stringify({ status: next }) });
      dataset.retry();
      examples.retry();
    } catch (cause) {
      setError(cause);
    }
  }

  async function addExample(event: React.FormEvent) {
    event.preventDefault();
    setError(undefined);
    try {
      await api(
        `/v1/datasets/${id}/examples`,
        exampleSchema,
        post({ question, reference_answer: answer }),
      );
      setQuestion("");
      setAnswer("");
      dataset.retry();
      examples.retry();
    } catch (cause) {
      setError(cause);
    }
  }

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <p className="meta">
            <Link href="/admin/datasets">Студия датасетов</Link> / набор
          </p>
          <h1>{dataset.data?.name ?? "Набор"}</h1>
          <p className="intro">
            {dataset.data
              ? `${dataset.data.status} · примеров ${dataset.data.examples_total}, на проверке ${dataset.data.examples_pending}, одобрено ${dataset.data.examples_approved}`
              : "Загрузка…"}
          </p>
        </div>
        <div className="admin-inline-actions">
          <label className="button secondary">
            <Icon name="upload" size={16} /> Импорт
            <input type="file" accept=".csv,.xlsx,.jsonl" onChange={chooseFile} hidden />
          </label>
        </div>
      </div>

      <ErrorState error={error} />
      {notice ? <div role="status" className="notice">{notice}</div> : null}

      {preview && file ? (
        <section className="panel">
          <div className="admin-table-title">
            <h2>Импорт: {file.name}</h2>
            <span className="meta">{preview.total_rows} строк</span>
          </div>
          <div className="table-frame">
            <table>
              <thead>
                <tr>
                  <th>Колонка файла</th>
                  <th>Поле примера</th>
                  <th>Пример значения</th>
                </tr>
              </thead>
              <tbody>
                {preview.columns.map((column) => (
                  <tr key={column}>
                    <th scope="row">{column}</th>
                    <td>
                      <select
                        value={mapping[column] ?? ""}
                        onChange={(event) => setMapping({ ...mapping, [column]: event.target.value })}
                      >
                        {FIELDS.map(([value, label]) => (
                          <option key={value} value={value}>{label}</option>
                        ))}
                      </select>
                    </td>
                    <td className="meta">{String(preview.sample[0]?.[column] ?? "—").slice(0, 80)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="admin-inline-actions">
            <button type="button" onClick={runImport}>Импортировать черновики</button>
            <button type="button" className="secondary" onClick={() => { setPreview(undefined); setFile(undefined); }}>
              Отмена
            </button>
          </div>
        </section>
      ) : null}

      <section className="panel">
        <div className="admin-table-title">
          <h2>Примеры</h2>
          <div className="admin-filters">
            {["", "draft", "pending", "approved", "rejected"].map((value) => (
              <button
                key={value || "all"}
                type="button"
                className={status === value ? undefined : "secondary"}
                onClick={() => setStatus(value)}
              >
                {value ? STATUS_LABEL[value] : "все"}
              </button>
            ))}
          </div>
        </div>
        <ErrorState error={examples.error} retry={examples.retry} />
        <div className="table-frame">
          <table>
            <thead>
              <tr>
                <th>Вопрос</th>
                <th>Источник</th>
                <th>Статус</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {(examples.data?.items ?? []).map((example) => (
                <tr key={example.id}>
                  <th scope="row">
                    {example.question}
                    <p className="meta">{example.reference_answer.slice(0, 120)}</p>
                  </th>
                  <td className="meta">
                    {example.source_document ?? "—"}
                    {example.source_version ? ` · v${example.source_version}` : ""}
                  </td>
                  <td><span className="badge">{STATUS_LABEL[example.status]}</span></td>
                  <td>
                    <div className="admin-inline-actions">
                      {example.status === "draft" ? (
                        <button type="button" className="text-button" onClick={() => advance(example, "pending")}>
                          На проверку
                        </button>
                      ) : null}
                      {example.status === "pending" ? (
                        <>
                          <button type="button" className="text-button" onClick={() => advance(example, "approved")}>
                            Одобрить
                          </button>
                          <button type="button" className="text-button" onClick={() => advance(example, "rejected")}>
                            Отклонить
                          </button>
                        </>
                      ) : null}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!examples.data?.items.length && !examples.error ? (
          <p className="empty">Пока нет примеров. Импортируйте файл или добавьте пример вручную.</p>
        ) : null}
        <form onSubmit={addExample} className="form-grid">
          <label>
            Вопрос
            <input value={question} onChange={(event) => setQuestion(event.target.value)} required />
          </label>
          <label>
            Эталонный ответ
            <textarea value={answer} onChange={(event) => setAnswer(event.target.value)} required />
          </label>
          <button type="submit"><Icon name="plus" size={16} /> Добавить черновик</button>
        </form>
      </section>
    </div>
  );
}
