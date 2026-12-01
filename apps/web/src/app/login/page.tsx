"use client";
import { FormEvent, useState } from "react";
import { api, authorize, post, safeReturn } from "@/lib/api";
import { meSchema } from "@/lib/schemas";
import { ErrorState } from "@/components/ui";
export default function Login() {
  const [error, setError] = useState<unknown>(); const [busy, setBusy] = useState(false);
  function returnTo() { return safeReturn(new URLSearchParams(window.location.search).get("return_to")); }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const data = new FormData(event.currentTarget); setBusy(true); setError(undefined);
    try { await api("/v1/auth/login", meSchema, post({ username: data.get("username"), password: data.get("password") }), false); window.location.assign(returnTo()); } catch (e) { setError(e); setBusy(false); }
  }
  return <div className="login-panel"><h1>Вход в базу знаний</h1><p className="intro">Документы компании и ответы с проверяемыми источниками.</p>{process.env.NEXT_PUBLIC_OIDC_ENABLED === "true" && <button onClick={() => window.location.assign(authorize(returnTo()))}>Войти через корпоративную учётную запись</button>}<h2>Локальный вход</h2><form onSubmit={submit}><label>Имя пользователя<input name="username" autoComplete="username" required /></label><label>Пароль<input name="password" type="password" autoComplete="current-password" required /></label><button disabled={busy}>{busy ? "Входим…" : "Войти"}</button></form><ErrorState error={error} /></div>;
}
