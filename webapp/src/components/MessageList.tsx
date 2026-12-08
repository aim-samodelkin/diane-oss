import { fmtDate, fmtTime } from "../format";
import { useMe } from "../me";
import type { Message } from "../types";

const MEDIA: Record<string, string> = {
  photo: "Фото",
  video: "Видео",
  voice: "Голосовое",
  audio: "Аудио",
  video_note: "Кружок",
  sticker: "Стикер",
  gif: "GIF",
  document: "Файл",
  webpage: "Ссылка",
  geo: "Место",
  contact: "Контакт",
  poll: "Опрос",
  other: "Вложение",
};

interface Props {
  label: string;
  messages: Message[];
  highlightId?: number | null;
  /** Подпись у подсвеченного сообщения. */
  highlightNote?: string;
  onEarlier?: () => void;
  onLater?: () => void;
  loading?: "earlier" | "later" | null;
  /** Подгрузка не удалась: на кнопке — «Не получилось. Повторить». */
  failed?: "earlier" | "later" | null;
}

function Bubble({ m, current, note }: { m: Message; current: boolean; note?: string }) {
  const { tz } = useMe();
  const media = m.media_type ? (MEDIA[m.media_type] ?? MEDIA.other) : null;
  return (
    <li
      className={`msg ${m.outgoing ? "out" : "in"}${current ? " current" : ""}`}
      aria-current={current ? "true" : undefined}
    >
      <div className="bubble">
        {current && note ? <div className="msg-note">{note}</div> : null}
        {!m.outgoing && m.sender_name ? <div className="msg-from">{m.sender_name}</div> : null}
        {media ? <div className="msg-media">{media}</div> : null}
        {m.deleted ? (
          <div className="msg-text deleted">{m.text || "Сообщение удалено"}</div>
        ) : m.text ? (
          <div className="msg-text">{m.text}</div>
        ) : null}
        <div className="msg-meta">
          {m.deleted ? "удалено · " : m.edited ? "изм. · " : ""}
          <time dateTime={m.date}>{fmtTime(m.date, tz)}</time>
        </div>
      </div>
    </li>
  );
}

/** Переписка пузырями, как в Telegram. Между днями — разделитель с датой. */
export function MessageList({
  label,
  messages,
  highlightId,
  highlightNote,
  onEarlier,
  onLater,
  loading,
  failed,
}: Props) {
  const { tz } = useMe();
  const rows: React.ReactNode[] = [];
  let day = "";
  for (const m of messages) {
    const d = fmtDate(m.date, tz);
    if (d !== day) {
      day = d;
      rows.push(
        <li key={`d-${m.message_id}`} role="separator" className="msg-day">
          <span>{d}</span>
        </li>,
      );
    }
    rows.push(
      <Bubble
        key={m.message_id}
        m={m}
        current={highlightId != null && m.message_id === highlightId}
        note={highlightNote}
      />,
    );
  }
  return (
    <div className="thread">
      {onEarlier ? (
        <button className="more" onClick={onEarlier} disabled={loading === "earlier"}>
          {loading === "earlier"
            ? "Загружаю…"
            : failed === "earlier"
              ? "Не получилось. Повторить"
              : "Показать раньше"}
        </button>
      ) : null}
      <ul aria-label={label}>{rows}</ul>
      {messages.length === 0 ? <p className="hint empty">Сообщений нет.</p> : null}
      {onLater ? (
        <button className="more" onClick={onLater} disabled={loading === "later"}>
          {loading === "later"
            ? "Загружаю…"
            : failed === "later"
              ? "Не получилось. Повторить"
              : "Показать позже"}
        </button>
      ) : null}
    </div>
  );
}
