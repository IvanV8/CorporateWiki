"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState, type Dispatch, type SetStateAction } from "react";
import { BookOpen, Search, MessagesSquare, History, Files, ScanSearch, Database, GraduationCap, ListChecks, Boxes, ShieldCheck, Users, Settings, LogOut, ChevronRight, PanelLeft } from "lucide-react";
import { z } from "zod";
import { api, request, wikiLink } from "@/lib/api";
import { Document, meSchema, spaceSchema } from "@/lib/schemas";
import { ErrorState, useResource } from "./ui";

const UserContext = createContext<z.infer<typeof meSchema> | undefined>(undefined);
export const useUser = () => useContext(UserContext);
type Space = z.infer<typeof spaceSchema>;
const CatalogContext = createContext<{ documents: Document[]; setDocuments: Dispatch<SetStateAction<Document[]>>; spaces: Space[]; setSpaces: Dispatch<SetStateAction<Space[]>> }>({ documents: [], setDocuments: () => {}, spaces: [], setSpaces: () => {} });
export const useCatalog = () => useContext(CatalogContext);
const future = [[ScanSearch, "Инспектор RAG"], [Database, "Студия датасетов"], [GraduationCap, "Обучение моделей"], [ListChecks, "Оценка"], [Boxes, "Реестр моделей"], [Users, "Пользователи и доступ"], [Settings, "Настройки"]] as const;
export function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const login = pathname === "/login";
  const user = useResource(useCallback((signal: AbortSignal) => login ? Promise.resolve(undefined) : api("/v1/me", meSchema, { signal }), [login]));
  const [documents, setDocuments] = useState<Document[]>([]);
  const [spaces, setSpaces] = useState<Space[]>([]);
  const [menu, setMenu] = useState(false);
  const [offline, setOffline] = useState(false);
  const [logoutError, setLogoutError] = useState<unknown>();
  useEffect(() => {
    const update = () => setOffline(!navigator.onLine);
    update(); window.addEventListener("online", update); window.addEventListener("offline", update);
    return () => { window.removeEventListener("online", update); window.removeEventListener("offline", update); };
  }, []);
  async function logout() { try { await request("/v1/auth/logout", { method: "POST" }); window.location.assign("/login"); } catch (e) { setLogoutError(e); } }
  const title = login ? "Вход" : pathname.startsWith("/admin/audit") ? "Аудит" : pathname.startsWith("/admin/documents") ? "Документы" : pathname.startsWith("/chat") ? "ИИ-консультант" : "Корпоративная вики";
  const name = user.data?.display_name || user.data?.email || "Рабочее пространство";
  const currentDoc = documents.find(doc => wikiLink(doc) === pathname);
  function navLink(href: string, label: string, Icon: typeof BookOpen, active: boolean) { return <Link href={href} aria-current={active ? "page" : undefined} onClick={() => setMenu(false)}><Icon aria-hidden="true" size={16} strokeWidth={1.75} /><span>{label}</span></Link>; }
  return <UserContext.Provider value={user.data}><CatalogContext.Provider value={{ documents, setDocuments, spaces, setSpaces }}><a className="skip" href="#main">К содержимому</a><div className={`app-shell ${login ? "login-shell" : ""}`}><aside className="sidebar"><div className="brand-row"><Link href="/wiki" className="brand"><BookOpen size={20} strokeWidth={1.75} /><span>Север<small>Рабочее пространство</small></span></Link><button className="text-button menu-toggle" aria-label="Меню навигации" aria-expanded={menu} aria-controls="workspace-navigation" onClick={() => setMenu(!menu)}><PanelLeft size={20} /></button></div><div id="workspace-navigation" className={`sidebar-body ${menu ? "is-open" : ""}`}><Link className="sidebar-search" href="/wiki#catalog"><Search size={16} strokeWidth={1.75} />Поиск</Link><nav aria-label="Основная навигация">{navLink("/wiki", "Корпоративная вики", BookOpen, pathname.startsWith("/wiki"))}{navLink("/chat", "ИИ-консультант", MessagesSquare, pathname.startsWith("/chat"))}{navLink("/chat#sessions", "История диалогов", History, false)}</nav><section className="document-tree"><h2>Документы</h2>{documents.length ? <nav aria-label="Дерево документов">{Array.from(new Set(documents.map(doc => doc.space_id))).map(space => <details key={space} open><summary>{spaces.find(item => item.id === space)?.title || space}</summary>{documents.filter(doc => doc.space_id === space).map(doc => <Link key={doc.id} href={wikiLink(doc)} onClick={() => setMenu(false)}><Files size={16} strokeWidth={1.75} /><span>{doc.title}</span></Link>)}</details>)}</nav> : <p className="meta">Откройте вики, чтобы увидеть доступные документы.</p>}</section>{user.data?.roles.includes("admin") && <section className="admin-nav"><h2>Администрирование</h2><nav aria-label="Администрирование">{navLink("/admin/documents", "Документы", Files, pathname.startsWith("/admin/documents"))}{future.slice(0, 5).map(([Icon, label]) => <span className="nav-planned" key={label} title="Следующая фаза"><Icon size={16} strokeWidth={1.75} />{label}<span className="sr-only"> — следующая фаза</span></span>)}{navLink("/admin/audit", "Аудит", ShieldCheck, pathname.startsWith("/admin/audit"))}{future.slice(5).map(([Icon, label]) => <span className="nav-planned" key={label} title="Следующая фаза"><Icon size={16} strokeWidth={1.75} />{label}<span className="sr-only"> — следующая фаза</span></span>)}</nav></section>}</div><div className="account"><span className="avatar" aria-hidden="true">{name.slice(0, 2).toUpperCase()}</span><div><p>{name}</p><small className="meta">{user.data?.roles.includes("admin") ? "Администратор" : "Сотрудник"}</small></div>{!login && <button className="text-button" onClick={logout} aria-label="Выйти"><LogOut size={16} strokeWidth={1.75} /></button>}</div></aside><div className="workspace"><header className="topbar"><nav aria-label="Хлебные крошки"><Link href="/wiki">Рабочее пространство</Link><ChevronRight size={16} /><span>{title}</span>{currentDoc && <><ChevronRight size={16} /><span>{currentDoc.title}</span></>}</nav><Link className="text-button" href={pathname.startsWith("/chat") ? "/wiki" : "/chat"}>{pathname.startsWith("/chat") ? "Открыть вики" : "Спросить ИИ"}</Link></header><main id="main" tabIndex={-1}>{offline && <div role="status" className="notice">Нет подключения к сети. Проверьте соединение и повторите запрос.</div>}<ErrorState error={user.error} retry={user.retry} /><ErrorState error={logoutError} />{children}</main></div></div></CatalogContext.Provider></UserContext.Provider>;
}
