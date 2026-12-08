"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { z } from "zod";
import { api, query } from "@/lib/api";
import { page, spaceSchema, userSchema } from "@/lib/schemas";
import { Modal } from "./admin-folders";
import { Empty, ErrorState, More, Skeleton, useResource } from "./ui";
import { useUser } from "./shell";
import { Icon } from "./icon";
import "./admin.css";

const roles = { admin: "Администратор", editor: "Редактор", viewer: "Читатель" } as const;
type User = z.infer<typeof userSchema>;
function EditUser({ user, spaces, close, done }: { user: User; spaces: z.infer<typeof spaceSchema>[]; close: () => void; done: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (busy) return;
    const values = new FormData(event.currentTarget); setBusy(true); setError(undefined);
    try { await api(`/v1/users/${encodeURIComponent(user.id)}`, userSchema, { method: "PATCH", body: JSON.stringify({ roles: values.getAll("roles"), spaces: values.getAll("spaces") }) }); done(); close(); }
    catch (e) { setError(e); } finally { setBusy(false); }
  }
  return <Modal title="Роли и пространства" close={close} busy={busy}>
    <p className="admin-user-summary wrap"><strong>{user.display_name}</strong><span className="meta">{user.email}</span></p>
    <form onSubmit={save}>
      <fieldset disabled={busy}>
        <legend>Роли</legend>
        {Object.entries(roles).map(([id, title]) => <label className="check-option" key={id}><input type="checkbox" name="roles" value={id} defaultChecked={user.roles.includes(id as keyof typeof roles)} />{title}</label>)}
      </fieldset>
      <fieldset disabled={busy}>
        <legend>Пространства</legend>
        {spaces.map(s => <label className="check-option" key={s.id}><input type="checkbox" name="spaces" value={s.id} defaultChecked={user.spaces.includes(s.id)} />{s.title}</label>)}
        {user.spaces.filter(id => !spaces.some(s => s.id === id)).map(id => <label className="check-option" key={id}><input type="checkbox" name="spaces" value={id} defaultChecked />{id}</label>)}
        {!spaces.length && !user.spaces.length && <Empty>Доступных пространств нет.</Empty>}
      </fieldset>
      <ErrorState error={error} />
      <button disabled={busy}>{busy ? "Сохраняем…" : "Сохранить доступ"}</button>
    </form>
  </Modal>;
}
function UsersTable() {
  const [search, setSearch] = useState(""); const [q, setQ] = useState(""); const [role, setRole] = useState(""); const [space, setSpace] = useState(""); const [cursor, setCursor] = useState("");
  const [editing, setEditing] = useState<User>(); const [opening, setOpening] = useState(""); const [error, setError] = useState<unknown>(); const [saved, setSaved] = useState(false);
  useEffect(() => { const timer = setTimeout(() => { setQ(search.trim()); setCursor(""); }, 300); return () => clearTimeout(timer); }, [search]);
  const spaces = useResource(useCallback(signal => api("/v1/spaces", page(spaceSchema), { signal }), []));
  const users = useResource(useCallback(signal => api(`/v1/users${query({ q, role, space_id: space, cursor, limit: "50" })}`, page(userSchema), { signal }), [q, role, space, cursor]));
  async function edit(id: string) {
    setOpening(id); setError(undefined); setSaved(false);
    try { setEditing(await api(`/v1/users/${encodeURIComponent(id)}`, userSchema)); } catch (e) { setError(e); } finally { setOpening(""); }
  }
  return <>
    <div className="toolbar admin-toolbar">
      <label className="admin-filter-search">Поиск<input type="search" value={search} maxLength={200} placeholder="Имя или почта" onChange={e => setSearch(e.target.value)} /></label>
      <label>Роль<select value={role} onChange={e => { setRole(e.target.value); setCursor(""); }}><option value="">Все роли</option>{Object.entries(roles).map(([id, title]) => <option key={id} value={id}>{title}</option>)}</select></label>
      <label>Пространство<select value={space} onChange={e => { setSpace(e.target.value); setCursor(""); }}><option value="">Все пространства</option>{spaces.data?.items.map(s => <option key={s.id} value={s.id}>{s.title}</option>)}</select></label>
      <button className="secondary" onClick={users.retry}><Icon name="refresh-cw" size={16} />Обновить</button>
    </div>
    <ErrorState error={spaces.error} retry={spaces.retry} />
    <ErrorState error={users.error} retry={users.retry} />
    <ErrorState error={error} />
    {saved && <p role="status">Права пользователя сохранены.</p>}
    <section className="panel admin-records" aria-labelledby="access-users">
      <header className="admin-table-title"><h2 id="access-users">Пользователи</h2></header>
      {users.loading && <Skeleton />}
      {users.data && <div className="table-frame">
        <table>
          <caption className="sr-only">Пользователи и доступ</caption>
          <thead><tr><th>Имя</th><th>Почта</th><th>Роли</th><th>Пространства</th><th>Действия</th></tr></thead>
          <tbody>{users.data.items.map(u => <tr key={u.id}>
            <th scope="row">{u.display_name}</th>
            <td>{u.email}</td>
            <td>{u.roles.length ? <div className="admin-user-roles">{u.roles.map((role, index) => <span className="status" data-role={role} key={`${role}-${index}`}>{roles[role]}</span>)}</div> : "Нет ролей"}</td>
            <td>{u.spaces.map(id => spaces.data?.items.find(s => s.id === id)?.title || id).join(", ") || "Нет пространств"}</td>
            <td><button className="text-button" disabled={!!opening || spaces.loading || !!spaces.error} onClick={() => edit(u.id)} aria-label={`Изменить доступ: ${u.display_name}`}>{opening === u.id ? "Открываем…" : "Изменить доступ"}</button></td>
          </tr>)}</tbody>
        </table>
        {!users.data.items.length && <Empty>Пользователи не найдены. Измените фильтры.</Empty>}
      </div>}
      {(users.data?.next_cursor || cursor) && <div className="admin-pagination">
        <div>
          <More cursor={users.data?.next_cursor} disabled={users.loading} onClick={setCursor} />
          {cursor && <button className="text-button" onClick={() => setCursor("")}>К началу списка</button>}
        </div>
      </div>}
    </section>
    {editing && <EditUser user={editing} spaces={spaces.data?.items || []} close={() => setEditing(undefined)} done={() => { users.retry(); setSaved(true); }} />}
  </>;
}
export function AdminUsers() {
  const user = useUser();
  return <><header className="page-header"><div><h1>Пользователи и доступ</h1><p className="intro">Управляйте ролями и доступом к пространствам.</p></div></header>{!user ? <Skeleton /> : user.roles.includes("admin") ? <UsersTable /> : <Empty>Управление пользователями доступно администратору.</Empty>}</>;
}
