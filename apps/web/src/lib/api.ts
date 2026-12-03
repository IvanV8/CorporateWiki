import { z } from "zod";
// Development default; production sets NEXT_PUBLIC_API_BASE during build.
export const API_BASE = (process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8080").replace(/\/$/, "");
const problemSchema = z.object({ type: z.string(), title: z.string(), status: z.number(), code: z.string(), detail: z.string().optional(), trace_id: z.string().optional() });
export class ApiError extends Error {
  constructor(public status: number, public code: string, detail: string, public traceId?: string) { super(detail); }
}
export function safeReturn(path: string | null) {
  if (!path?.startsWith("/") || path.startsWith("//") || path.includes("\\") || [...path].some(char => char.charCodeAt(0) <= 32 || char.charCodeAt(0) === 127)) return "/wiki";
  return path;
}
export function authorize(returnTo: string) { return `${API_BASE}/v1/auth/oidc/authorize?${new URLSearchParams({ return_to: safeReturn(returnTo) })}`; }
export async function responseError(response: Response, redirect = true): Promise<never> {
  if (response.status === 401 && redirect && typeof window !== "undefined") {
    const target = window.location.pathname + window.location.search + window.location.hash;
    window.location.assign(`/login?return_to=${encodeURIComponent(target)}`);
  }
  const parsed = problemSchema.safeParse(await response.json().catch(() => null));
  if (parsed.success) {
    const p = parsed.data;
    const friendly = p.code === "FOLDER_NOT_EMPTY" ? "Папка не пуста. Сначала переместите документы и вложенные папки." : p.code === "SELF_DEMOTION" ? "Нельзя снять с себя роль администратора. Попросите другого администратора изменить ваши права." : p.status === 413 ? "Файл слишком большой. Максимальный размер — 50 МБ." : p.status === 409 ? "Конфликт: документ уже существует или был изменён. Обновите данные." : p.detail || p.title;
    throw new ApiError(p.status, p.code, friendly, p.trace_id);
  }
  throw new ApiError(response.status, "HTTP_ERROR", `Не удалось выполнить запрос (${response.status}).`);
}
export async function request(path: string, init: RequestInit = {}, redirect = true) {
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  const response = await fetch(`${API_BASE}${path}`, { ...init, headers, credentials: "include", cache: "no-store", signal: init.signal || AbortSignal.timeout(15000) });
  if (!response.ok) return responseError(response, redirect);
  return response;
}
export async function api<T>(path: string, schema: z.ZodType<T>, init?: RequestInit, redirect = true): Promise<T> {
  const response = await request(path, init, redirect);
  const result = schema.safeParse(await response.json());
  if (!result.success) throw new ApiError(502, "INVALID_RESPONSE", "Сервер вернул данные неожиданного формата.");
  return result.data;
}
export function post(body: unknown, key = crypto.randomUUID()): RequestInit { return { method: "POST", headers: { "Idempotency-Key": key }, body: JSON.stringify(body) }; }
export function query(values: Record<string, string | undefined>) {
  const params = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => { if (value) params.set(key, value); });
  return params.toString() ? `?${params}` : "";
}
export function wikiLink(doc: { space_id?: string; slug?: string }) { return `/wiki/${encodeURIComponent(doc.space_id || "")}/${encodeURIComponent(doc.slug || "")}`; }
