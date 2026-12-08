import { useEffect, useState } from "react";

import { api } from "../api";
import { ErrorGate, failureOf } from "../components/ErrorGate";
import type { Failure } from "../components/ErrorGate";
import { ChatThread, PAGE } from "../components/ChatThread";
import { fmtAgo } from "../format";
import { useMe } from "../me";
import { useNav } from "../nav";
import { tg } from "../telegram";
import type { Chat, Message } from "../types";

const MODES: { mode: Chat["mode"]; label: string }[] = [
  { mode: "full", label: "Всё" },
  { mode: "mentions", label: "Про меня" },
  { mode: "off", label: "Выключен" },
];

const MODE_HELP: Record<Chat["mode"], string> = {
  full: "Разбираю всю переписку этого чата.",
  mentions: "Разбираю только то, что касается тебя: упоминания, ответы, вопросы ко всем.",
  off: "Этот чат не читаю. Если включить снова, пропущенное не догружается.",
};

type Load =
  | { state: "loading" }
  | { state: "error"; failure: Failure }
  | { state: "ready"; chat: Chat; messages: Message[] };

/** Чат: режим чтения, пункты чата, переписка. С `anchor` — переписка вокруг сообщения. */
export function ChatScreen({ id, anchor }: { id: number; anchor?: number }) {
  const { push } = useNav();
  const { tz } = useMe();
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const [saving, setSaving] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let alive = true;
    const q =
      anchor === undefined
        ? `direction=before&limit=${PAGE}`
        : `anchor=${anchor}&direction=around&limit=${PAGE}`;
    Promise.all([api.get<Chat>(`/chats/${id}`), api.get<Message[]>(`/chats/${id}/messages?${q}`)])
      .then(([chat, messages]) => alive && setLoad({ state: "ready", chat, messages }))
      .catch((e: unknown) => alive && setLoad({ state: "error", failure: failureOf(e) }));
    return () => {
      alive = false;
    };
  }, [id, anchor, attempt]);

  if (load.state === "loading") {
    return (
      <main className="screen" aria-busy="true">
        <div className="item-head">
          <div className="skeleton tall" style={{ width: "50%" }} />
          <div className="skeleton" />
        </div>
      </main>
    );
  }
  if (load.state === "error") {
    return (
      <ErrorGate
        failure={load.failure}
        missingTitle="Чат не найден"
        missingText="Его могли удалить. Вернись к списку чатов."
        onRetry={() => {
          setLoad({ state: "loading" });
          setAttempt((a) => a + 1);
        }}
      />
    );
  }
  const { chat, messages } = load;

  async function setMode(mode: Chat["mode"]) {
    if (load.state !== "ready" || mode === chat.mode) return;
    setSaving(true);
    try {
      const next = await api.post<Chat>(`/chats/${id}/mode`, { mode });
      setLoad({ ...load, chat: { ...chat, mode: next.mode } });
      tg()?.HapticFeedback?.notificationOccurred("success");
    } catch {
      tg()?.HapticFeedback?.notificationOccurred("error");
    } finally {
      setSaving(false);
    }
  }

  const modes = chat.kind === "private" ? MODES.filter((m) => m.mode !== "mentions") : MODES;
  return (
    <main className="screen">
      <header className="item-head">
        <p className="item-kind hint">{chat.kind === "private" ? "Личный чат" : "Группа"}</p>
        <h1 className="item-text">{chat.title}</h1>
        {chat.is_client ? <p className="item-seen hint">Клиентский чат · из папки Telegram</p> : null}
        <div className="segmented mode" role="group" aria-label="Режим чтения">
          {modes.map((m) => (
            <button
              key={m.mode}
              aria-pressed={chat.mode === m.mode}
              disabled={saving}
              onClick={() => void setMode(m.mode)}
            >
              {m.label}
            </button>
          ))}
        </div>
        <p className="item-seen hint">{MODE_HELP[chat.mode]}</p>
        <div className="person-actions">
          <button
            className="btn"
            onClick={() => push({ name: "items", chatId: chat.id, filterTitle: chat.title })}
          >
            Пункты чата
          </button>
          <button
            className="btn"
            onClick={() => push({ name: "search", chatId: chat.id, chatTitle: chat.title })}
          >
            Искать в чате
          </button>
        </div>
      </header>
      {/* по каналам и выключенным чатам сводку не собираем: не обещаем её */}
      {chat.memory || (chat.kind !== "channel" && chat.mode !== "off") ? (
      <section className="section" aria-labelledby="chat-memory">
        <h2 className="section-head" id="chat-memory">
          {chat.kind === "private" ? "Кто это" : "Чем занят чат"}
        </h2>
        <div className="section-body">
          {chat.memory ? (
            <p className="memory-text">{chat.memory.text}</p>
          ) : (
            <p className="memory-text hint">Сводки пока нет: соберу её, когда разберу переписку.</p>
          )}
        </div>
        {chat.memory ? (
          <p className="section-foot">Обновлена {fmtAgo(chat.memory.updated_at, tz)}.</p>
        ) : null}
      </section>
      ) : null}
      <section className="section" aria-labelledby="chat-thread">
        <h2 className="section-head" id="chat-thread">
          {anchor === undefined ? "Последние сообщения" : "Переписка"}
        </h2>
        <div className="section-body thread-body">
          <ChatThread
            chatId={chat.id}
            label="Переписка"
            initial={messages}
            earlier={messages.length >= (anchor === undefined ? PAGE : 1)}
            later={anchor !== undefined}
            highlightId={anchor}
            highlightNote="Найдено"
          />
        </div>
      </section>
    </main>
  );
}
