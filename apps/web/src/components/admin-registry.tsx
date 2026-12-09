"use client";

import { useCallback, useState } from "react";

import { Icon } from "./icon";
import { ErrorState, useResource } from "./ui";
import { api, post, request } from "@/lib/api";
import {
  activeDeploymentSchema,
  activeListSchema,
  deploymentPage,
  registryMetaSchema,
  registryModelPage,
  registryModelSchema,
  type RegistryModel,
} from "@/lib/schemas";

const STATUS_LABEL: Record<string, string> = {
  registered: "зарегистрирована",
  evaluated: "оценена",
  deployed: "активна",
  retired: "списана",
};

export function AdminRegistry() {
  const [alias, setAlias] = useState("consultant");
  const [kind, setKind] = useState<"base" | "adapter">("adapter");
  const [baseModel, setBaseModel] = useState("Qwen/Qwen2.5-7B-Instruct");
  const [version, setVersion] = useState(1);
  const [artifact, setArtifact] = useState("");
  const [evaluationId, setEvaluationId] = useState("");
  const [error, setError] = useState<unknown>();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const meta = useResource(useCallback((signal: AbortSignal) => api("/v1/registry/meta", registryMetaSchema, { signal }), []));
  const models = useResource(useCallback((signal: AbortSignal) => api("/v1/registry/models", registryModelPage, { signal }), []));
  const active = useResource(useCallback((signal: AbortSignal) => api("/v1/registry/active", activeListSchema, { signal }), []));
  const history = useResource(useCallback((signal: AbortSignal) => api("/v1/registry/deployments", deploymentPage, { signal }), []));

  function reload() {
    models.retry();
    active.retry();
    history.retry();
  }

  async function register(event: React.FormEvent) {
    event.preventDefault();
    setError(undefined);
    setNotice("");
    setBusy(true);
    try {
      const body: Record<string, unknown> = { alias, kind, base_model: baseModel, version };
      if (artifact) body.artifact_uri = artifact;
      if (kind === "adapter" && evaluationId) body.evaluation_id = evaluationId;
      await api("/v1/registry/models", registryModelSchema, post(body));
      setNotice("Версия зарегистрирована.");
      setVersion(version + 1);
      setArtifact("");
      setEvaluationId("");
      reload();
    } catch (cause) {
      setError(cause);
    } finally {
      setBusy(false);
    }
  }

  async function deploy(model: RegistryModel) {
    setError(undefined);
    setNotice("");
    try {
      await request(`/v1/registry/models/${model.id}:deploy`, { method: "POST", body: JSON.stringify({}) });
      setNotice(`Версия v${model.version} развёрнута.`);
      reload();
    } catch (cause) {
      setError(cause);
    }
  }

  async function retire(model: RegistryModel) {
    setError(undefined);
    setNotice("");
    try {
      await request(`/v1/registry/models/${model.id}:retire`, { method: "POST" });
      setNotice(`Версия v${model.version} списана.`);
      reload();
    } catch (cause) {
      setError(cause);
    }
  }

  async function rollback(target: string) {
    setError(undefined);
    setNotice("");
    try {
      await api("/v1/registry/deployments", activeDeploymentSchema, post({ alias: target }));
      setNotice(`Откат для «${target}» выполнен.`);
      reload();
    } catch (cause) {
      setError(cause);
    }
  }

  const items: RegistryModel[] = models.data?.items ?? [];
  const actives = active.data?.items ?? [];

  return (
    <div className="admin-split">
      <section className="panel stack">
        <div>
          <h1>Реестр моделей</h1>
          <p className="intro">Базовые модели, адаптеры и версии локального консультанта.</p>
        </div>

        <div className="metric-grid">
          {actives.map((item) => (
            <div key={item.alias}>
              <dt>{item.alias}</dt>
              <dd>v{item.version}</dd>
              <p className="meta">{item.base_model}{item.evaluation_id ? " · с оценкой" : ""}</p>
            </div>
          ))}
          {!actives.length ? <p className="empty">Активных развёртываний нет.</p> : null}
        </div>

        <form onSubmit={register} className="form-grid">
          <div className="form-grid-3">
            <label>Алиас<input value={alias} onChange={(event) => setAlias(event.target.value)} required maxLength={100} /></label>
            <label>Тип
              <select value={kind} onChange={(event) => setKind(event.target.value as "base" | "adapter")}>
                <option value="adapter">адаптер (LoRA)</option>
                <option value="base">базовая модель</option>
              </select>
            </label>
            <label>Версия<input type="number" min={1} value={version} onChange={(event) => setVersion(Number(event.target.value))} /></label>
          </div>
          <label>
            Базовая модель
            <select value={baseModel} onChange={(event) => setBaseModel(event.target.value)}>
              {(meta.data?.base_models ?? []).map((model) => <option key={model} value={model}>{model}</option>)}
            </select>
          </label>
          <label>Артефакт (S3 URI)<input value={artifact} onChange={(event) => setArtifact(event.target.value)} placeholder="s3://training/.../adapter" maxLength={500} /></label>
          {kind === "adapter" ? (
            <label>Оценка (ID прогона)<input value={evaluationId} onChange={(event) => setEvaluationId(event.target.value)} placeholder="ID завершённой оценки" /></label>
          ) : null}
          <button type="submit" disabled={busy}>
            <Icon name="save" size={16} /> {busy ? "Регистрируем…" : "Зарегистрировать версию"}
          </button>
          <ErrorState error={error} />
          <ErrorState error={meta.error} />
          {notice ? <div role="status" className="notice">{notice}</div> : null}
        </form>

        <div className="admin-table-title"><h2>История развёртываний</h2></div>
        <div className="table-frame">
          <table>
            <thead><tr><th>Когда</th><th>Алиас</th><th>Действие</th><th>Версия</th><th>Кто</th></tr></thead>
            <tbody>
              {(history.data?.items ?? []).slice(0, 10).map((item) => (
                <tr key={item.id}>
                  <td className="meta">{new Date(item.created_at).toLocaleString("ru-RU")}</td>
                  <td>{item.alias}</td>
                  <td>{item.action === "deploy" ? "деплой" : "откат"}</td>
                  <td>{item.model_version_id.slice(0, 8)}…</td>
                  <td className="meta">{item.actor}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="panel">
        <div className="admin-table-title">
          <h2>Версии</h2>
          <div className="admin-inline-actions">
            {(meta.data?.aliases ?? ["consultant"]).map((item) => (
              <button key={item} type="button" className="text-button" onClick={() => rollback(item)}>
                Откатить «{item}»
              </button>
            ))}
          </div>
        </div>
        <ErrorState error={models.error} retry={models.retry} />
        <div className="table-frame">
          <table>
            <thead>
              <tr><th>Версия</th><th>База</th><th>Статус</th><th>Точность</th><th /></tr>
            </thead>
            <tbody>
              {items.map((model) => (
                <tr key={model.id}>
                  <th scope="row">
                    {model.alias} v{model.version}
                    <p className="meta">{model.kind === "adapter" ? "адаптер" : "базовая"}{model.evaluation_id ? " · есть оценка" : ""}</p>
                  </th>
                  <td className="meta">{model.base_model}</td>
                  <td><span className="badge">{STATUS_LABEL[model.status]}</span></td>
                  <td>{model.metrics?.accuracy != null ? `${(model.metrics.accuracy * 100).toFixed(1)}%` : "—"}</td>
                  <td>
                    <div className="admin-inline-actions">
                      {model.status !== "deployed" && model.status !== "retired" ? (
                        <button type="button" className="text-button" onClick={() => deploy(model)}>Развернуть</button>
                      ) : null}
                      {model.status !== "deployed" && model.status !== "retired" ? (
                        <button type="button" className="text-button" onClick={() => retire(model)}>Списать</button>
                      ) : null}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!items.length && !models.error ? <p className="empty">Реестр пуст. Зарегистрируйте базовую модель или адаптер.</p> : null}
      </section>
    </div>
  );
}
