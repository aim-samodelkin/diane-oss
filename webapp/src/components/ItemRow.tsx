import { ItemExplanation } from "./ItemExplanation";
import { duePhrase, fmtAgo, todayIn } from "../format";
import { useMe } from "../me";
import { useNav } from "../nav";
import type { Item } from "../types";
import { TYPE_LABELS } from "../types";

const CLOSED: Record<string, string> = { done: "Сделано", cancelled: "Отменено", archived: "В архиве" };

/** Строка пункта в списке: текст, чат, срок, пометки. Нажатие — экран пункта.
`onDone` — круглая кнопка «Сделано» слева, в один тап. */
export function ItemRow({
  item,
  showType = false,
  onDone,
}: {
  item: Item;
  showType?: boolean;
  onDone?: (item: Item) => void;
}) {
  const { tz } = useMe();
  const { push } = useNav();
  const today = todayIn(tz);
  const overdue = item.status === "open" && item.due_date !== null && item.due_date < today;
  const closed = item.status === "done" && item.closed_by === "auto" ? "Закрыла Дайана" :
    item.status === "cancelled" && item.closed_by === "wrong" ? "Не то" : CLOSED[item.status];
  return (
    <li className={onDone ? "row-with-check" : undefined}>
      {onDone ? (
        <button className="check" aria-label={`Сделано: ${item.text}`} onClick={() => onDone(item)}>
          <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">
            <circle cx="12" cy="12" r="10" />
            <path d="M7.5 12.5l3 3 6-6.5" />
          </svg>
        </button>
      ) : null}
      <button className={item.explanation ? "row explained" : "row"} onClick={() => push({ name: "item", id: item.id })}>
        <span className="row-title">{item.text}</span>
        <ItemExplanation item={item} />
        <span className="row-meta">
          {showType ? <span className="row-type">{TYPE_LABELS[item.type]}</span> : null}
          <span>{item.chat_title}</span>
          {item.due_date && item.status !== "archived" ? (
            <span className={overdue ? "overdue" : undefined}>{duePhrase(item.due_date, today)}</span>
          ) : item.seen_at && !closed ? (
            // без срока — когда это было в переписке: «вчера», «3 дн. назад»
            <span>{fmtAgo(item.seen_at, tz)}</span>
          ) : null}
          {item.status === "snoozed" ? <span>отложено</span> : null}
          {item.suggested_done && item.status === "open" ? (
            <span className="row-flag">похоже, сделано</span>
          ) : null}
          {closed ? <span className="row-flag">{closed}</span> : null}
        </span>
      </button>
    </li>
  );
}
