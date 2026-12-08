import { useEffect, useState } from "react";

import { api, withOffset } from "../api";
import { LoadError } from "../components/LoadError";
import { fmtAgo } from "../format";
import { useMe } from "../me";
import { MoreButton } from "../components/MoreButton";
import { useNav } from "../nav";
import type { PeoplePage } from "../types";
import { messagesCount } from "./ChatsScreen";

const PAGE = 50;

function path(q: string, offset = 0): string {
  const query = q.trim() ? `query=${encodeURIComponent(q.trim())}&` : "";
  return `/people?${query}offset=${offset}&limit=${PAGE}`;
}

export function PeopleScreen() {
  const { tz } = useMe();
  const { push } = useNav();
  const [q, setQ] = useState("");
  const [key, setKey] = useState(path(""));
  const [data, setData] = useState<{ key: string; page: PeoplePage | null } | null>(null);
  const [attempt, setAttempt] = useState(0);
  // состояние «Показать ещё» — для своего запроса; сменился запрос — снова idle
  const [moreAt, setMoreAt] = useState<{ key: string; state: "busy" | "failed" } | null>(null);
  const more = moreAt?.key === key ? moreAt.state : "idle";

  async function loadMore() {
    const page = data?.page;
    if (!data || !page) return;
    // ответ мог прийти, когда владелец уже искал другое: тогда его выбрасываем
    const k = data.key;
    setMoreAt({ key: k, state: "busy" });
    try {
      const next = await api.get<PeoplePage>(withOffset(k, page.people.length));
      setData((cur) =>
        cur?.key === k && cur.page
          ? { key: k, page: { people: [...cur.page.people, ...next.people], total: next.total } }
          : cur,
      );
      setMoreAt(null);
    } catch {
      setMoreAt({ key: k, state: "failed" });
    }
  }

  useEffect(() => {
    const t = window.setTimeout(() => setKey(path(q)), 300);
    return () => window.clearTimeout(t);
  }, [q]);

  useEffect(() => {
    let alive = true;
    api
      .get<PeoplePage>(key)
      .then((page) => alive && setData({ key, page }))
      .catch(() => alive && setData({ key, page: null }));
    return () => {
      alive = false;
    };
  }, [key, attempt]);

  const ready = data?.key === key ? data : null;
  return (
    <main className="screen with-tabbar">
      <div className="search-field">
        <input
          type="search"
          aria-label="Поиск человека"
          placeholder="Имя или @username"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
      </div>
      <section className="section">
        {ready?.page ? <p className="section-head">Люди · {ready.page.total}</p> : null}
        <div className="section-body list">
          {!ready ? (
            <div aria-busy="true">
              <div className="skeleton" />
              <div className="skeleton" style={{ width: "60%" }} />
            </div>
          ) : !ready.page ? (
            <LoadError
              onRetry={() => {
                setData(null);
                setAttempt((a) => a + 1);
              }}
            />
          ) : ready.page.people.length === 0 ? (
            <p className="hint empty">Никого не нашла.</p>
          ) : (
            <ul className="rows">
              {ready.page.people.map((p) => (
                <li key={p.id}>
                  <button className="row" onClick={() => push({ name: "person", id: p.id })}>
                    <span className="row-title">
                      {p.name}
                      {p.important ? <span className="row-flag"> · важный</span> : null}
                    </span>
                    <span className="row-meta">
                      <span>{p.messages_30d ? `${messagesCount(p.messages_30d)} за 30 дней` : "давно не общались"}</span>
                      {p.last_contact ? <span>последний раз {fmtAgo(p.last_contact, tz)}</span> : null}
                      {p.open_items ? <span className="row-type">пунктов: {p.open_items}</span> : null}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
        {ready?.page && ready.page.total > ready.page.people.length ? (
          <MoreButton
            state={more}
            left={ready.page.total - ready.page.people.length}
            page={PAGE}
            onClick={() => void loadMore()}
          />
        ) : null}
      </section>
    </main>
  );
}
