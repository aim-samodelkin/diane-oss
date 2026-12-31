import { useEffect, useState } from "react";

import { ApiError, api } from "../api";
import { ChatThread } from "../components/ChatThread";
import { ItemExplanation } from "../components/ItemExplanation";
import { ItemActions } from "../components/ItemActions";
import { MessageList } from "../components/MessageList";
import { duePhrase, fmtAgo, fmtDate, fmtTime, todayIn } from "../format";
import { useMe } from "../me";
import { useNav } from "../nav";
import { openLink, openPrivateChat } from "../telegram";
import type { Episode, Item, ItemDetail } from "../types";
import { PERSON_LABELS, TYPE_LABELS } from "../types";

type Load =
  | { state: "loading" }
  | { state: "missing" }
  | { state: "error" }
  | { state: "ready"; detail: ItemDetail };

function statusLine(item: Item, tz: string): string | null {
  if (item.status === "archived") return "В архиве";
  if (item.status === "done") return item.closed_by === "auto" ? "Закрыла Дайана" : "Сделано";
  if (item.status === "cancelled") return item.closed_by === "wrong" ? "Не то" : "Отменено";
  if (item.status === "snoozed" && item.snoozed_until)
    return `Отложено до ${fmtDate(item.snoozed_until, tz)}`;
  return null;
}

function episodeSpan(e: Episode, tz: string): string {
  const day = fmtDate(e.start_at, tz);
  const endDay = fmtDate(e.end_at, tz);
  const end = endDay === day ? fmtTime(e.end_at, tz) : `${endDay} ${fmtTime(e.end_at, tz)}`;
  return `${day}, ${fmtTime(e.start_at, tz)}–${end}`;
}

function messagesWord(n: number): string {
  const d = n % 10;
  const dd = n % 100;
  if (d === 1 && dd !== 11) return "сообщение";
  if (d >= 2 && d <= 4 && (dd < 12 || dd > 14)) return "сообщения";
  return "сообщений";
}

function Header({
  detail,
  item,
  onDoneHint,
}: {
  detail: ItemDetail;
  item: Item;
  onDoneHint: () => void;
}) {
  const { tz } = useMe();
  const today = todayIn(tz);
  const status = statusLine(item, tz);
  const overdue = item.status === "open" && item.due_date !== null && item.due_date < today;
  return (
    <header className="item-head">
      <h1 className="item-text">{item.text}</h1>
      <p className="item-kind">
        <span className="item-type">{TYPE_LABELS[item.type]}</span>
        <span className="hint"> · </span>
        <span className="hint">{item.chat_title}</span>
      </p>
      <ItemExplanation item={item} />
      <dl className="item-facts">
        {item.due_date ? (
          <div>
            <dt>Срок</dt>
            <dd className={overdue ? "overdue" : undefined}>{item.status === "archived" ? item.due_date : duePhrase(item.due_date, today)}</dd>
          </div>
        ) : null}
        {detail.person_name ? (
          <div>
            <dt>{PERSON_LABELS[item.type]}</dt>
            <dd>{detail.person_name}</dd>
          </div>
        ) : null}
      </dl>
      <p className="item-seen hint">Из переписки {fmtAgo(item.seen_at ?? item.created_at, tz)}</p>
      {detail.done_episode && item.status === "open" ? (
        <button className="link-btn item-hint" onClick={onDoneHint}>
          Похоже, уже сделано {fmtDate(detail.done_episode.end_at, tz)} — показать
        </button>
      ) : null}
      {status ? <p className={`item-status ${item.status}`}>{status}</p> : null}
    </header>
  );
}

function Origin({ e }: { e: Episode }) {
  const { tz } = useMe();
  return (
    <section className="section" aria-labelledby="origin-head">
      <h2 className="section-head" id="origin-head">
        Откуда
      </h2>
      <div className="section-body origin">
        <p className="hint origin-span">
          {episodeSpan(e, tz)} · {e.message_count} {messagesWord(e.message_count)}
        </p>
        {e.summary ? <p className="origin-summary">{e.summary}</p> : null}
        {e.importance !== null && e.importance_reason ? (
          <p className="origin-why">
            <span className="importance" aria-label={`Важность ${e.importance} из 3`}>
              {[1, 2, 3].map((k) => (
                <i key={k} className={k <= (e.importance ?? 0) ? "on" : undefined} />
              ))}
            </span>
            {e.importance_reason}
          </p>
        ) : null}
      </div>
    </section>
  );
}

function DoneHint({ e, open, setOpen }: { e: Episode; open: boolean; setOpen: (v: boolean) => void }) {
  return (
    <section className="section" aria-labelledby="done-head">
      <h2 className="section-head" id="done-head">
        Похоже, уже сделано
      </h2>
      <div className="section-body">
        {e.summary ? <p className="origin-summary">{e.summary}</p> : null}
        {open ? (
          <MessageList label="Переписка подсказки" messages={e.messages} />
        ) : (
          <button className="link-btn" onClick={() => setOpen(true)}>
            Показать переписку
          </button>
        )}
      </div>
    </section>
  );
}

function Thread({ detail }: { detail: ItemDetail }) {
  const { link, chat_kind: chatKind } = detail;
  const isPrivate = chatKind === "private";
  const openTelegram = isPrivate ? openPrivateChat : openLink;
  return (
    <section className="section" aria-labelledby="thread-head">
      <h2 className="section-head" id="thread-head">
        Переписка
      </h2>
      <div className="section-body thread-body">
        <ChatThread
          chatId={detail.episode.chat_id}
          label="Переписка"
          initial={detail.episode.messages}
          earlier
          later
          highlightId={detail.source_message_id}
          highlightNote="Отсюда пункт"
        />
      </div>
      {link ? (
        <button className="btn wide" onClick={() => openTelegram(link)}>
          {isPrivate ? "Открыть чат в Telegram" : "Открыть в Telegram"}
        </button>
      ) : null}
    </section>
  );
}

export function ItemScreen({ id }: { id: number }) {
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const [item, setItem] = useState<Item | null>(null);
  const nav = useNav();

  const [attempt, setAttempt] = useState(0);
  const [hintOpen, setHintOpen] = useState(false);

  // Без href="#…": в hash Telegram хранит параметры запуска, а лишняя запись в истории
  // ломает аппаратную «Назад» на Android.
  const showDoneHint = () => {
    setHintOpen(true);
    requestAnimationFrame(() =>
      document.getElementById("done-head")?.scrollIntoView({ behavior: "smooth" }),
    );
  };

  useEffect(() => {
    let alive = true;
    api
      .get<ItemDetail>(`/items/${id}`)
      .then((detail) => {
        if (!alive) return;
        setItem(detail.item);
        setLoad({ state: "ready", detail });
      })
      .catch((e: unknown) => {
        if (!alive) return;
        setLoad({ state: e instanceof ApiError && e.status === 404 ? "missing" : "error" });
      });
    return () => {
      alive = false;
    };
  }, [id, attempt]);

  const retry = () => {
    setLoad({ state: "loading" });
    setAttempt((n) => n + 1);
  };

  if (load.state === "loading") {
    return (
      <main className="screen" aria-busy="true">
        <div className="item-head">
          <div className="skeleton" style={{ width: "40%" }} />
          <div className="skeleton tall" />
          <div className="skeleton tall" style={{ width: "70%" }} />
        </div>
      </main>
    );
  }
  if (load.state === "missing" || load.state === "error") {
    const missing = load.state === "missing";
    return (
      <main className="gate">
        <h1>{missing ? "Пункт не найден" : "Не получилось загрузить"}</h1>
        <p>{missing ? "Его могли удалить, или ссылка устарела." : "Сервер не ответил."}</p>
        {missing ? (
          <button className="btn" onClick={() => nav.reset({ name: "items" })}>
            К пунктам
          </button>
        ) : (
          <button className="btn" onClick={retry}>
            Повторить
          </button>
        )}
      </main>
    );
  }
  const { detail } = load;
  const current = item ?? detail.item;
  return (
    <main className="screen with-actions">
      <Header detail={detail} item={current} onDoneHint={showDoneHint} />
      <Origin e={detail.episode} />
      <Thread detail={detail} />
      {detail.done_episode ? (
        <DoneHint e={detail.done_episode} open={hintOpen} setOpen={setHintOpen} />
      ) : null}
      <ItemActions item={current} onChange={setItem} />
    </main>
  );
}
