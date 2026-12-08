"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState, type Dispatch, type SetStateAction } from "react";
import { Icon, type IconName } from "./icon";
import { z } from "zod";
import { api, request, wikiLink } from "@/lib/api";
import { Document, meSchema, spaceSchema } from "@/lib/schemas";
import { ErrorState, useResource } from "./ui";

const UserContext = createContext<z.infer<typeof meSchema> | undefined>(undefined);
export const useUser = () => useContext(UserContext);
type Space = z.infer<typeof spaceSchema>;
const CatalogContext = createContext<{ documents: Document[]; setDocuments: Dispatch<SetStateAction<Document[]>>; spaces: Space[]; setSpaces: Dispatch<SetStateAction<Space[]>> }>({ documents: [], setDocuments: () => {}, spaces: [], setSpaces: () => {} });
export const useCatalog = () => useContext(CatalogContext);
const adminLinks: readonly [IconName, string, string][] = [["files", "Документы", "documents"], ["scan-search", "Инспектор RAG", "rag"], ["database", "Студия датасетов", "datasets"], ["graduation-cap", "Обучение моделей", "training"], ["list-checks", "Оценка", "evaluation"], ["boxes", "Реестр моделей", "registry"], ["shield-check", "Аудит", "audit"], ["users", "Пользователи и доступ", "users"], ["settings", "Настройки", "settings"]];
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
  const title = login ? "Вход" : adminLinks.find(([, , route]) => pathname.startsWith(`/admin/${route}`))?.[1] || (pathname.startsWith("/chat") ? "ИИ-консультант" : "Корпоративная вики");
  const name = user.data?.display_name || user.data?.email || "Рабочее пространство";
  const currentDoc = documents.find(doc => wikiLink(doc) === pathname);
  function navLink(href: string, label: string, icon: IconName, active: boolean, key = href) {
    return <Link key={key} href={href} aria-current={active ? "page" : undefined} onClick={() => setMenu(false)}>
      <Icon name={icon} size={16} />
      <span>{label}</span>
    </Link>;
  }
  return (
    <UserContext.Provider value={user.data}>
      <CatalogContext.Provider value={{ documents, setDocuments, spaces, setSpaces }}>
        <a className="skip" href="#main">К содержимому</a>
        <div className={`app-shell ${login ? "login-shell" : ""}`}>
          <aside className="sidebar">
            <div className="brand-row">
              <Link href="/wiki" className="brand">
                <span className="brand-logo" aria-hidden="true" />
                <span>Viipuri Arch<small>Рабочее пространство</small></span>
              </Link>
              <button className="text-button menu-toggle" aria-label="Меню навигации" aria-expanded={menu} aria-controls="workspace-navigation" onClick={() => setMenu(!menu)}>
                <Icon name="panel-left" size={20} />
              </button>
            </div>
            <div id="workspace-navigation" className={`sidebar-body ${menu ? "is-open" : ""}`}>
              <Link className="sidebar-search" href="/wiki#catalog"><Icon name="search" size={16} />Поиск</Link>
              <section className="sidebar-section">
                <h2>Рабочие разделы</h2>
                <nav aria-label="Основная навигация">
                  {navLink("/wiki", "Корпоративная вики", "book-open", pathname.startsWith("/wiki"))}
                  {navLink("/chat", "ИИ-консультант", "messages-square", pathname.startsWith("/chat"))}
                  {navLink("/chat#sessions", "История диалогов", "history", false)}
                </nav>
              </section>
              <section className="sidebar-section document-tree">
                <h2>Библиотека</h2>
                {documents.length ? (
                  <nav aria-label="Дерево документов">
                    {Array.from(new Set(documents.map(doc => doc.space_id))).map(space => (
                      <details key={space} open>
                        <summary>{spaces.find(item => item.id === space)?.title || space}</summary>
                        {documents.filter(doc => doc.space_id === space).map(doc => navLink(wikiLink(doc), doc.title, "files", currentDoc?.id === doc.id, doc.id))}
                      </details>
                    ))}
                  </nav>
                ) : <p className="meta">Откройте вики, чтобы увидеть доступные документы.</p>}
              </section>
              {user.data?.roles.some(role => role === "admin" || role === "editor") && (
                <section className="sidebar-section admin-nav">
                  <h2>Администрирование</h2>
                  <nav aria-label="Администрирование">
                    {adminLinks.map(([icon, label, route]) => navLink(`/admin/${route}`, label, icon, pathname.startsWith(`/admin/${route}`)))}
                  </nav>
                </section>
              )}
            </div>
            <div className="account">
              <span className="avatar" aria-hidden="true">{name.slice(0, 2).toUpperCase()}</span>
              <div><p>{name}</p><small className="meta">{user.data?.roles.includes("admin") ? "Администратор" : "Сотрудник"}</small></div>
              {!login && <button className="text-button" onClick={logout} aria-label="Выйти"><Icon name="log-out" size={16} /></button>}
            </div>
          </aside>
          <div className="workspace">
            <header className="topbar">
              <nav aria-label="Хлебные крошки">
                <Link href="/wiki">Рабочее пространство</Link>
                <Icon name="chevron-right" size={16} />
                <span>{title}</span>
                {currentDoc && <><Icon name="chevron-right" size={16} /><span>{currentDoc.title}</span></>}
              </nav>
              <div className="topbar-actions">
                <Link className="text-button topbar-search" href="/wiki#catalog" aria-label="Поиск по пространству">
                  <Icon name="search" />
                  <span className="topbar-action-label">Поиск по пространству</span>
                </Link>
                <Link className="text-button" href={pathname.startsWith("/chat") ? "/wiki" : "/chat"} aria-label={pathname.startsWith("/chat") ? "Открыть вики" : "Спросить ИИ"}>
                  <Icon name={pathname.startsWith("/chat") ? "book-open" : "sparkles"} />
                  <span className="topbar-action-label">{pathname.startsWith("/chat") ? "Открыть вики" : "Спросить ИИ"}</span>
                </Link>
              </div>
            </header>
            <main id="main" className={pathname.startsWith("/admin/") ? "admin-content" : undefined} tabIndex={-1}>
              {offline && <div role="status" className="notice">Нет подключения к сети. Проверьте соединение и повторите запрос.</div>}
              <ErrorState error={user.error} retry={user.retry} />
              <ErrorState error={logoutError} />
              {children}
            </main>
          </div>
        </div>
      </CatalogContext.Provider>
    </UserContext.Provider>
  );
}
