import { useEffect, useState } from "react";

import { api, withOffset } from "../api";
import { LoadError } from "../components/LoadError";
import { plural } from "../format";
import { MoreButton } from "../components/MoreButton";
import { useNav } from "../nav";
import type { Chat, ChatsPage } from "../types";

export const MODE_LABELS: Record<Chat["mode"], string> = {
  full: "читаю всё",
  mentions: "только про меня",
  off: "выключен",
};

export function messagesCount(n: number): string {
  return `${n} ${plural(n, "сообщение", "сообщения", "сообщений")}`;
}

const PAGE = 30;

function path(q: string, offset = 0): string {
  const query = q.trim() ? `query=${encodeURIComponent(q.trim())}&` : "";
  return `/chats?${query}offset=${offset}&limit=${PAGE}`;
}

export function ChatsScreen() {
  const { push } = useNav();
  const [q, setQ] = useState("");
  const [key, setKey] = useState(path(""));
  const [data, setData] = useState<{ key: string; page: ChatsPage } | null>(null);
  const [attempt, setAttempt] = useState(0);
  // состояние «Показать ещё» — для своего запроса; сменился запрос — снова idle
  const [moreAt, setMoreAt] = useState<{ key: string; state: "busy" | "failed" } | null>(null);
  const more = moreAt?.key === key ? moreAt.state : "idle";

  async function loadMore() {
    if (!data) return;
    // ответ мог прийти, когда владелец уже искал другое: тогда его выбрасываем
    const k = data.key;
    setMoreAt({ key: k, state: "busy" });
    try {
      const next = await api.get<ChatsPage>(withOffset(k, data.page.chats.length));
      setData((cur) =>
        cur?.key === k
          ? { key: k, page: { chats: [...cur.page.chats, ...next.chats], total: next.total } }
          : cur,
      );
      setMoreAt(null);
    } catch {
      setMoreAt({ key: k, state: "failed" });
    }
  }

  // Ищем, когда владелец перестал печатать на 300 мс.
  useEffect(() => {
    const t = window.setTimeout(() => setKey(path(q)), 300);
    return () => window.clearTimeout(t);
  }, [q]);

  useEffect(() => {
    let alive = true;
    api
      .get<ChatsPage>(key)
      .then((page) => alive && setData({ key, page }))
      .catch(() => alive && setData({ key, page: { chats: [], total: -1 } }));
    return () => {
      alive = false;
    };
  }, [key, attempt]);

  const ready = data?.key === key ? data.page : null;
  const searching = q.trim() !== "";
  return (
    <main className="screen with-tabbar">
      <div className="search-field">
        <input
          type="search"
          aria-label="Поиск чата"
          placeholder="Название чата"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
      </div>
      <section className="section">
        {ready && ready.total >= 0 ? (
          <p className="section-head">
            {searching ? "Найдено" : "За 7 дней"} · {ready.total}
          </p>
        ) : null}
        <div className="section-body list">
          {!ready ? (
            <div aria-busy="true">
              <div className="skeleton" />
              <div className="skeleton" style={{ width: "60%" }} />
            </div>
          ) : ready.total < 0 ? (
            <LoadError
              onRetry={() => {
                setData(null);
                setAttempt((a) => a + 1);
              }}
            />
          ) : ready.chats.length === 0 ? (
            <p className="hint empty">
              {searching ? "Таких чатов нет." : "За неделю переписки не было."}
            </p>
          ) : (
            <ul className="rows">
              {ready.chats.map((c) => (
                <li key={c.id}>
                  <button className="row" onClick={() => push({ name: "chat", id: c.id })}>
                    <span className="row-title">{c.title}</span>
                    <span className="row-meta">
                      <span className={c.mode === "off" ? "overdue" : undefined}>
                        {MODE_LABELS[c.mode]}
                      </span>
                      {c.is_client ? <span>клиентский</span> : null}
                      {c.messages_7d ? <span>{messagesCount(c.messages_7d)} за неделю</span> : null}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
        {ready && ready.total > ready.chats.length ? (
          <MoreButton
            state={more}
            left={ready.total - ready.chats.length}
            page={PAGE}
            onClick={() => void loadMore()}
          />
        ) : null}
      </section>
    </main>
  );
}
