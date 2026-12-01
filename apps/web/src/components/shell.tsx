"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { z } from "zod";
import { api, request } from "@/lib/api";
import { meSchema } from "@/lib/schemas";
import { ErrorState, useResource } from "./ui";

const UserContext = createContext<z.infer<typeof meSchema> | undefined>(undefined);
export const useUser = () => useContext(UserContext);
export function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const login = pathname === "/login";
  const load = useCallback((signal: AbortSignal) => login ? Promise.resolve(undefined) : api("/v1/me", meSchema, { signal }), [login]);
  const user = useResource(load);
  const [dark, setDark] = useState(false);
  const [offline, setOffline] = useState(false);
  const [logoutError, setLogoutError] = useState<unknown>();
  useEffect(() => {
    const saved = localStorage.getItem("consultant-theme");
    const next = saved ? saved === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    setDark(next); document.documentElement.classList.toggle("dark", next);
    const update = () => setOffline(!navigator.onLine);
    update(); window.addEventListener("online", update); window.addEventListener("offline", update);
    return () => { window.removeEventListener("online", update); window.removeEventListener("offline", update); };
  }, []);
  function theme() { const next = !dark; setDark(next); document.documentElement.classList.toggle("dark", next); localStorage.setItem("consultant-theme", next ? "dark" : "light"); }
  async function logout() { try { await request("/v1/auth/logout", { method: "POST" }); window.location.assign("/login"); } catch (e) { setLogoutError(e); } }
  const links = [["/wiki", "Библиотека"], ["/chat", "Чат"], ...(user.data?.roles.includes("admin") ? [["/admin/documents", "Документы"], ["/admin/audit", "Аудит"]] : [])];
  return <UserContext.Provider value={user.data}><a className="skip" href="#main">К содержимому</a><div className="app-shell"><aside className="sidebar"><Link href="/wiki" className="brand">Consultant<span>База знаний</span></Link><nav aria-label="Основная навигация">{links.map(([href, label]) => <Link key={href} href={href} aria-current={pathname.startsWith(href) ? "page" : undefined}>{label}</Link>)}</nav><div className="account"><p className="meta">{user.data?.display_name || user.data?.email || "Рабочее пространство"}</p><button className="secondary" onClick={theme} aria-pressed={dark}>Тёмная тема</button>{!login && <button className="text-button" onClick={logout}>Выйти</button>}</div></aside><main id="main" tabIndex={-1}>{offline && <div role="status" className="notice">Нет подключения к сети. Проверьте соединение и повторите запрос.</div>}<ErrorState error={user.error} retry={user.retry} /><ErrorState error={logoutError} />{children}</main></div></UserContext.Provider>;
}
