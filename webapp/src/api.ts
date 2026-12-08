import { tg } from "./telegram";
import type { AskAnswer } from "./types";

const BASE = "/api/v1/app";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number) {
    super(`api ${status}`);
    this.status = status;
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Authorization: `tma ${tg()?.initData ?? ""}` };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const r = await fetch(BASE + path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw new ApiError(r.status);
  return (await r.json()) as T;
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T>(path: string, body: unknown) => request<T>("POST", path, body),
};

/** Длиннее бэкенд не примет (`QUESTION_MAX` в `api/ask.py`). */
export const ASK_MAX = 1000;

/** Вопрос Дайане своими словами. Вопрос — в теле, не в адресе; ответ идёт 5–20 с. */
export function ask(question: string): Promise<AskAnswer> {
  return api.post<AskAnswer>("/ask", { question: question.trim() });
}

/** Адрес следующей страницы списка: `key` — адрес первой страницы (`offset=0`). */
export function withOffset(key: string, offset: number): string {
  return key.replace(/([?&])offset=0(&|$)/, `$1offset=${offset}$2`);
}

/** id пункта из адреса `…/app/?item=12` (кнопка «Контекст» в боте). */
export function startItemId(search: string): number | null {
  const raw = new URLSearchParams(search).get("item");
  if (raw === null || !/^\d+$/.test(raw)) return null;
  return Number(raw);
}
