"use client";
import Link from "next/link";
import { useCallback } from "react";
import { api } from "@/lib/api";
import { page, spaceSchema } from "@/lib/schemas";
import { Empty, ErrorState, Skeleton, useResource } from "./ui";

export function AdminSpaces() {
  const spaces = useResource(useCallback(signal => api("/v1/spaces", page(spaceSchema), { signal }), []));
  return <>
    <header className="page-header"><div><h1>Пользователи и доступ</h1><p className="intro">Доступные пространства корпоративной базы знаний.</p></div></header>
    <ErrorState error={spaces.error} retry={spaces.retry} />{spaces.loading && <Skeleton />}
    {spaces.data && <section><h2>Пространства</h2><div className="panel table-frame"><table><caption className="sr-only">Доступные пространства</caption><thead><tr><th>Название</th><th>Идентификатор</th><th>Документов</th></tr></thead><tbody>{spaces.data.items.map(s => <tr key={s.id}><td>{s.title}</td><td>{s.id}</td><td>{s.doc_count ?? "Не указано"}</td></tr>)}</tbody></table>{!spaces.data.items.length && <Empty>Доступных пространств пока нет.</Empty>}</div></section>}
    <section className="panel"><h2>Участники и роли</h2><Empty>Требует расширения API</Empty><p>Список участников, группы и назначения ролей пока недоступны. Управление доступом появится после расширения API.</p><Link href="/admin/documents">Перейти к документам</Link></section>
  </>;
}
