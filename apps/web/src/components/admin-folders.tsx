"use client";
import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import { api, post, request } from "@/lib/api";
import { Folder, folderSchema } from "@/lib/schemas";
import { Empty, ErrorState } from "./ui";
import { Icon } from "./icon";

export function Modal({ title, children, close, busy = false }: { title: string; children: ReactNode; close: () => void; busy?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { const dialog = ref.current; dialog?.showModal(); return () => dialog?.close(); }, []);
  return <dialog ref={ref} className="admin-dialog" aria-label={title} onCancel={e => { e.preventDefault(); if (!busy) close(); }}><h2>{title}</h2>{children}<button type="button" className="secondary mt-4" disabled={busy} onClick={close}>Отмена</button></dialog>;
}

export function FolderTree({ space, items, selected, select, refresh, editable }: { space: string; items: Folder[]; selected: string; select: (id: string) => void; refresh: () => void; editable: boolean }) {
  const [dialog, setDialog] = useState<{ kind: "create" | "rename" | "delete"; folder?: Folder }>();
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  function open(kind: "create" | "rename" | "delete", folder?: Folder) { setError(undefined); setDialog({ kind, folder }); }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!dialog || busy) return;
    const values = new FormData(event.currentTarget); const name = String(values.get("name") || "").trim();
    if (dialog.kind !== "delete" && !name) { setError(new Error("Введите название папки.")); return; }
    setBusy(true); setError(undefined);
    try {
      if (dialog.kind === "create") await api("/v1/folders", folderSchema, post({ space_id: space, name, ...(values.get("parent_id") ? { parent_id: values.get("parent_id") } : {}) }));
      else if (dialog.kind === "rename") await api(`/v1/folders/${encodeURIComponent(dialog.folder!.id)}`, folderSchema, { method: "PATCH", body: JSON.stringify({ name }) });
      else { await request(`/v1/folders/${encodeURIComponent(dialog.folder!.id)}`, { method: "DELETE" }); if (selected === dialog.folder!.id) select(""); }
      refresh(); setDialog(undefined);
    } catch (e) { setError(e); } finally { setBusy(false); }
  }
  function branch(parent: string | null, ancestors: string[] = []): ReactNode {
    return <ul className="folder-list">
      {items.filter(f => (f.parent_id || null) === parent && !ancestors.includes(f.id)).map(f => <li key={f.id}>
        <div className="folder-row">
          <button className="text-button" aria-pressed={selected === f.id} onClick={() => select(f.id)}>
            <Icon name={selected === f.id ? "folder-open" : "folder"} size={16} />
            <span className="wrap">{f.name}</span>
            {f.document_count !== undefined && <span className="meta">{f.document_count}</span>}
          </button>
          {editable && <details>
            <summary aria-label={`Действия с папкой ${f.name}`}>Действия</summary>
            <button className="text-button" onClick={() => open("rename", f)}>Переименовать</button>
            <button className="text-button negative" onClick={() => open("delete", f)}>Удалить</button>
          </details>}
        </div>
        {branch(f.id, [...ancestors, f.id])}
      </li>)}
    </ul>;
  }
  return <><h2>Папки</h2>{!space ? <Empty>Выберите пространство, чтобы открыть его папки.</Empty> : <><button className="text-button" aria-pressed={!selected} onClick={() => select("")}>Все документы пространства</button>{branch(null)}{!items.length && <Empty>Папок пока нет.</Empty>}{editable && <button className="secondary" onClick={() => open("create")}>Создать папку</button>}</>}{dialog && <Modal title={dialog.kind === "create" ? "Создать папку" : dialog.kind === "rename" ? "Переименовать папку" : "Удалить папку"} close={() => setDialog(undefined)} busy={busy}><form onSubmit={submit}>{dialog.kind === "delete" ? <p className="wrap">Удалить папку «{dialog.folder?.name}»?</p> : <><label>Название<input name="name" defaultValue={dialog.folder?.name} required maxLength={100} autoFocus disabled={busy} /></label>{dialog.kind === "create" && <label>Родительская папка<select name="parent_id" defaultValue={selected} disabled={busy}><option value="">Корень пространства</option>{items.map(f => <option key={f.id} value={f.id}>{f.name}</option>)}</select></label>}</>}<ErrorState error={error} /><button disabled={busy}>{busy ? "Сохраняем…" : dialog.kind === "delete" ? "Удалить" : "Сохранить"}</button></form></Modal>}</>;
}
