import { useCallback, useRef, useState } from "react";
import type { FormEvent } from "react";

import { api, ask, ASK_MAX } from "../api";
import { AskCard } from "../components/AskCard";
import type { AskState } from "../components/AskCard";
import { failureOf } from "../components/ErrorGate";
import { FilterSheet } from "../components/FilterSheet";
import type { ItemsFilter } from "../components/FilterSheet";
import { Icon } from "../components/Icon";
import { Snippet } from "../components/Snippet";
import { fmtDate, fmtTime } from "../format";
import { useMe } from "../me";
import { useNav } from "../nav";
import type { SearchHit, SearchResult } from "../types";

const PAGE = 30;

interface Query {
  q: string;
  since: string;
  until: string;
  /** Где искать: чат или человек. Входит в запрос: «Показать ещё» ищет там же. */
  scope: ItemsFilter | null;
}

function body(q: Query, offset: number) {
  const s = q.scope;
  return {
    q: q.q.trim(),
    ...(s?.kind === "chat" ? { chat_id: s.id } : {}),
    ...(s?.kind === "person" ? { person_id: s.id } : {}),
    ...(q.since ? { since: q.since } : {}),
    ...(q.until ? { until: q.until } : {}),
    offset,
    limit: PAGE,
  };
}

interface Props {
  chatId?: number;
  chatTitle?: string;
}

export function SearchScreen({ chatId: startChat, chatTitle }: Props) {
  const { tz } = useMe();
  const { push } = useNav();
  const start: ItemsFilter | null =
    startChat === undefined ? null : { kind: "chat", id: startChat, title: chatTitle ?? "чат" };
  const [form, setForm] = useState<Query>({ q: "", since: "", until: "", scope: start });
  const [asked, setAsked] = useState<Query | null>(null);
  const [result, setResult] = useState<SearchResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [picking, setPicking] = useState(false);
  const closeSheet = useCallback(() => setPicking(false), []);
  /** Номер последнего запроса: ответ на старый (сменили фильтр, пока искали) выбрасываем. */
  const seq = useRef(0);
  const [asking, setAsking] = useState<AskState>({ kind: "idle" });
  /** Вопрос уже ушёл: второе нажатие, пока React не перерисовал кнопку, не шлёт второй. */
  const askBusy = useRef(false);

  async function run(q: Query, offset: number) {
    const n = ++seq.current;
    setBusy(true);
    setFailed(false);
    try {
      const r = await api.post<SearchResult>("/search", body(q, offset));
      if (n !== seq.current) return;
      setResult((cur) =>
        offset > 0 && cur ? { hits: [...cur.hits, ...r.hits], total: r.total } : r,
      );
      setAsked(q);
    } catch {
      if (n === seq.current) setFailed(true);
    } finally {
      if (n === seq.current) setBusy(false);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!form.q.trim()) return;
    void run(form, 0);
  }

  /** «Спросить Дайану»: вопрос — текст из поля, фильтры и даты сюда не идут. */
  async function askDiane(question: string) {
    const q = question.trim();
    if (!q || q.length > ASK_MAX || askBusy.current) return;
    askBusy.current = true;
    setAsking({ kind: "busy", question: q });
    try {
      setAsking({ kind: "done", question: q, answer: await ask(q) });
    } catch (e) {
      setAsking({ kind: "failed", question: q, failure: failureOf(e) });
    } finally {
      askBusy.current = false;
    }
  }

  const question = form.q.trim();
  const tooLong = question.length > ASK_MAX;
  /** Ответ показываем, пока в поле тот же вопрос: над результатами нового запроса
  старому ответу не место. Вернул текст — ответ снова виден. */
  const shown: AskState =
    asking.kind === "idle" || asking.question === question ? asking : { kind: "idle" };

  /** Сменили «где искать»: уже найденное ищем заново там же, где теперь фильтр. */
  function setScope(scope: ItemsFilter | null) {
    setPicking(false);
    setForm({ ...form, scope });
    if (asked) void run({ ...asked, scope }, 0);
  }

  const open = (h: SearchHit) => push({ name: "chat", id: h.chat_id, anchor: h.message_id });
  const left = result ? result.total - result.hits.length : 0;

  return (
    <main className="screen with-tabbar">
      <form className="search-form" role="search" onSubmit={submit}>
        <div className="search-field">
          <input
            type="search"
            enterKeyHint="search"
            aria-label="Что найти"
            placeholder="Слова или вопрос"
            value={form.q}
            onChange={(e) => setForm({ ...form, q: e.target.value })}
          />
          <button className="btn primary" type="submit" disabled={busy || !form.q.trim()}>
            Найти
          </button>
        </div>
        <div className="filters">
          {form.scope ? (
            <button
              type="button"
              className="chip"
              aria-label={`Искать везде, без фильтра «${form.scope.title}»`}
              onClick={() => setScope(null)}
            >
              <span className="chip-text">
                {form.scope.kind === "chat" ? "Чат" : "Человек"}: {form.scope.title}
              </span>{" "}
              <Icon name="close" size={16} />
            </button>
          ) : (
            <button type="button" className="chip quiet" onClick={() => setPicking(true)}>
              <Icon name="filter" size={16} /> Человек или чат
            </button>
          )}
        </div>
        <div className="dates">
          <label>
            <span>С</span>
            <input
              type="date"
              value={form.since}
              onChange={(e) => setForm({ ...form, since: e.target.value })}
            />
          </label>
          <label>
            <span>По</span>
            <input
              type="date"
              value={form.until}
              onChange={(e) => setForm({ ...form, until: e.target.value })}
            />
          </label>
        </div>
        <button
          type="button"
          className="btn ask-btn"
          disabled={asking.kind === "busy" || !question || tooLong}
          aria-describedby={tooLong ? "ask-long" : undefined}
          onClick={() => void askDiane(form.q)}
        >
          {asking.kind === "busy" ? "Думаю…" : "Спросить Дайану"}
        </button>
        {tooLong ? (
          <p className="ask-long" id="ask-long">
            Вопрос длиннее {ASK_MAX} символов — сократи его.
          </p>
        ) : null}
      </form>
      <AskCard
        state={shown}
        tz={tz}
        onRetry={() => {
          if (asking.kind === "failed") void askDiane(asking.question);
        }}
      />
      {failed ? <p className="hint empty">Не получилось. Попробуй ещё раз.</p> : null}
      {!result && !busy && !failed && shown.kind === "idle" ? (
        <p className="hint empty">
          «Найти» ищет по словам во всей загруженной переписке: «договор» найдёт и «договору».
          «Спросить Дайану» — вопрос своими словами, ответ со ссылками на сообщения.
        </p>
      ) : null}
      {result && asked ? (
        <section className="section">
          <p className="section-head">Найдено · {result.total}</p>
          <div className="section-body list">
            {result.hits.length === 0 ? (
              <p className="hint empty">Ничего не нашла по «{asked.q.trim()}».</p>
            ) : (
              <ul className="rows">
                {result.hits.map((h) => (
                  <li key={`${h.chat_id}:${h.message_id}`}>
                    <button className="row hit" onClick={() => open(h)}>
                      <span className="row-meta">
                        <span className="row-type">{h.chat_title}</span>
                        <span>
                          {fmtDate(h.date, tz)} {fmtTime(h.date, tz)}
                        </span>
                      </span>
                      <span className="hit-text">
                        <span className="hit-from">{h.outgoing ? "Я" : (h.sender_name ?? "—")}: </span>
                        <Snippet text={h.snippet} />
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          {left > 0 ? (
            <button className="more" disabled={busy} onClick={() => void run(asked, result.hits.length)}>
              {busy ? "Загружаю…" : `Показать ещё ${Math.min(left, PAGE)}`}
            </button>
          ) : null}
        </section>
      ) : null}
      {picking ? (
        <FilterSheet title="Где искать" onPick={setScope} onClose={closeSheet} />
      ) : null}
    </main>
  );
}
