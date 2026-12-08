import { useEffect, useState } from "react";

import { api } from "../api";
import { Icon } from "./Icon";
import { LoadError } from "./LoadError";
import { useBackButton } from "../nav";
import type { ChatsPage, PeoplePage } from "../types";

export interface ItemsFilter {
  kind: "person" | "chat";
  id: number;
  title: string;
}

const LIMIT = 5;

function path(base: string, q: string): string {
  const query = q.trim() ? `query=${encodeURIComponent(q.trim())}&` : "";
  return `/${base}?${query}offset=0&limit=${LIMIT}`;
}

/** Выбор человека или чата для списка пунктов. Без запроса — самые активные. */
export function FilterSheet({
  title = "Чьи пункты показать",
  onPick,
  onClose,
}: {
  title?: string;
  onPick: (f: ItemsFilter) => void;
  onClose: () => void;
}) {
  const [q, setQ] = useState("");
  const [key, setKey] = useState("");
  const [data, setData] = useState<{ key: string; people: PeoplePage; chats: ChatsPage } | null>(
    null,
  );
  const [failed, setFailed] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  useBackButton(onClose);

  useEffect(() => {
    const t = window.setTimeout(() => setKey(q.trim()), 300);
    return () => window.clearTimeout(t);
  }, [q]);

  useEffect(() => {
    let alive = true;
    Promise.all([
      api.get<PeoplePage>(path("people", key)),
      api.get<ChatsPage>(path("chats", key)),
    ])
      .then(([people, chats]) => alive && setData({ key, people, chats }))
      .catch(() => alive && setFailed(`${key}#${attempt}`));
    return () => {
      alive = false;
    };
  }, [key, attempt]);

  const ready = data?.key === key ? data : null;
  // в «Чатах» и личные чаты тоже: человек уже есть выше
  const groups = ready?.chats.chats.filter((c) => c.kind !== "private") ?? [];
  return (
    <div className="sheet" role="dialog" aria-modal="true" aria-label={title}>
      <div className="sheet-inner">
      <div className="sheet-head">
        <h2>{title}</h2>
        <button className="icon-btn" aria-label="Закрыть" onClick={onClose}>
          <Icon name="close" />
        </button>
      </div>
      <div className="search-field">
        <input
          type="search"
          aria-label="Человек или чат"
          autoFocus
          placeholder="Имя или название чата"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
      </div>
      {failed === `${key}#${attempt}` && !ready ? (
        <div className="section">
          <div className="section-body list">
            <LoadError onRetry={() => setAttempt((a) => a + 1)} />
          </div>
        </div>
      ) : !ready ? (
        <div className="section">
          <div className="section-body" aria-busy="true">
            <div className="skeleton" />
            <div className="skeleton" style={{ width: "60%" }} />
          </div>
        </div>
      ) : (
        <>
          <Group
            title="Люди"
            rows={ready.people.people.map((p) => ({ id: p.id, title: p.name, kind: "person" as const }))}
            onPick={onPick}
          />
          <Group
            title="Чаты"
            rows={groups.map((c) => ({ id: c.id, title: c.title, kind: "chat" as const }))}
            onPick={onPick}
          />
          {ready.people.people.length === 0 && groups.length === 0 ? (
            <p className="hint empty">Никого не нашла.</p>
          ) : null}
        </>
      )}
      </div>
    </div>
  );
}

function Group({
  title,
  rows,
  onPick,
}: {
  title: string;
  rows: ItemsFilter[];
  onPick: (f: ItemsFilter) => void;
}) {
  if (rows.length === 0) return null;
  return (
    <section className="section">
      <h3 className="section-head">{title}</h3>
      <div className="section-body list">
        <ul className="rows">
          {rows.map((r) => (
            <li key={`${r.kind}${r.id}`}>
              <button className="row" onClick={() => onPick(r)}>
                <span className="row-title">{r.title}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
