"use client";

import Link from "next/link";
import { useCallback, useState } from "react";

import { Icon } from "./icon";
import { ErrorState, useResource } from "./ui";
import { api, post } from "@/lib/api";
import { datasetPage, datasetSchema, type Dataset } from "@/lib/schemas";

export function AdminDatasets() {
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<unknown>();
  const list = useResource(useCallback((signal: AbortSignal) => api("/v1/datasets", datasetPage, { signal }), []));

  async function create(event: React.FormEvent) {
    event.preventDefault();
    setError(undefined);
    setCreating(true);
    try {
      await api("/v1/datasets", datasetSchema, post({ name, description }));
      setName("");
      setDescription("");
      list.retry();
    } catch (cause) {
      setError(cause);
    } finally {
      setCreating(false);
    }
  }

  const items: Dataset[] = list.data?.items ?? [];

  return (
    <div className="admin-split">
      <section className="panel stack">
        <div className="page-header">
          <div>
            <h1>Студия датасетов</h1>
            <p className="intro">Вопросы, эталонные ответы и проверка примеров перед обучением.</p>
          </div>
        </div>
        <form onSubmit={create} className="form-grid">
          <label>
            Название набора
            <input value={name} onChange={(event) => setName(event.target.value)} required maxLength={200} />
          </label>
          <label>
            Описание
            <textarea value={description} onChange={(event) => setDescription(event.target.value)} maxLength={2000} />
          </label>
          <button type="submit" disabled={creating}>
            <Icon name="plus" size={16} /> {creating ? "Создаём…" : "Создать набор"}
          </button>
          <ErrorState error={error} />
        </form>
      </section>

      <section className="panel">
        <div className="admin-table-title">
          <h2>Наборы</h2>
          <span className="meta">{items.length} в списке</span>
        </div>
        <ErrorState error={list.error} retry={list.retry} />
        <div className="table-frame">
          <table>
            <thead>
              <tr>
                <th>Название</th>
                <th>Статус</th>
                <th>Примеры</th>
                <th>Одобрено</th>
                <th>Обновлён</th>
              </tr>
            </thead>
            <tbody>
              {items.map((dataset) => (
                <tr key={dataset.id}>
                  <th scope="row">
                    <Link href={`/admin/datasets/${dataset.id}`}>{dataset.name}</Link>
                    {dataset.description ? <p className="meta">{dataset.description}</p> : null}
                  </th>
                  <td><span className="badge">{dataset.status}</span></td>
                  <td>{dataset.examples_total}</td>
                  <td>{dataset.examples_approved}</td>
                  <td className="meta">{new Date(dataset.updated_at).toLocaleString("ru-RU")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!items.length && !list.error ? (
          <p className="empty">Пока нет наборов. Создайте первый — импорт CSV, Excel или JSONL появится в карточке набора.</p>
        ) : null}
      </section>
    </div>
  );
}
