import { ApiError } from "../api";

export type Failure = "missing" | "expired" | "error";

/** 404 — «не найден», 401 — вход устарел, остальное — сбой, который стоит повторить. */
export function failureOf(e: unknown): Failure {
  if (e instanceof ApiError && e.status === 404) return "missing";
  if (e instanceof ApiError && e.status === 401) return "expired";
  return "error";
}

/** Экран вместо содержимого: «не найден» или «не получилось» с «Повторить». */
export function ErrorGate({
  failure,
  missingTitle,
  missingText,
  onRetry,
}: {
  failure: Failure;
  missingTitle: string;
  missingText: string;
  onRetry: () => void;
}) {
  const missing = failure === "missing";
  if (failure === "expired") {
    return (
      <main className="gate">
        <h1>Сессия устарела</h1>
        <p>Закрой это окно и открой Дайану заново из бота.</p>
      </main>
    );
  }
  return (
    <main className="gate">
      <h1>{missing ? missingTitle : "Не получилось загрузить"}</h1>
      <p>{missing ? missingText : "Сервер не ответил. Проверь связь и повтори."}</p>
      {missing ? null : (
        <button className="btn" onClick={onRetry}>
          Повторить
        </button>
      )}
    </main>
  );
}
