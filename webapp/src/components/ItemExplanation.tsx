import type { Item } from "../types";

/** Пояснение к одному делу. Статус и кнопки всегда берём из самого пункта. */
export function ItemExplanation({ item }: { item: Item }) {
  const card = item.explanation;
  if (!card || (item.status !== "open" && item.status !== "snoozed")) return null;

  return (
    <span className="item-explanation">
      <span>
        <span>{card.context}</span>
        {card.follow_up ? <> <span>{card.follow_up}</span></> : null}
      </span>
      {card.reason ? <span className="item-next">{card.reason}</span> : null}
    </span>
  );
}
