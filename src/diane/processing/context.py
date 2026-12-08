"""Текст эпизода для модели.

Люди в тексте — метки: `p1` — всегда владелец, остальные `p2…` по первому появлению.
Карта меток → `person_id` нужна, чтобы перевести ответ модели обратно в id.
"""

from datetime import date
from zoneinfo import ZoneInfo

from diane.processing.types import CtxMessage, EpisodeContext

OWNER = "p1"
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")


class _Labels:
    def __init__(self) -> None:
        self.ids: dict[str, int | None] = {OWNER: None}
        self.names: dict[str, str] = {}
        self._by_key: dict[tuple[str, int | str], str] = {}

    def get(self, key: tuple[str, int | str], name: str) -> str:
        label = self._by_key.get(key)
        if label is None:
            label = f"p{len(self.ids) + 1}"
            self._by_key[key] = label
            self.ids[label] = key[1] if key[0] == "id" and isinstance(key[1], int) else None
            self.names[label] = name
        return label

    def person(self, person_id: int, name: str) -> str:
        return self.get(("id", person_id), name)

    def sender(self, m: CtxMessage) -> str:
        if m.is_outgoing:
            return OWNER
        if m.sender_id is None:
            # отправитель неизвестен (анонимный админ, канал) — различаем по имени
            return self.get(("name", m.sender_name), m.sender_name)
        return self.person(m.sender_id, m.sender_name)


def _one_line(text: str) -> str:
    """Переносы строк внутри сообщения — с отступом, чтобы текст не выглядел новым сообщением."""
    return "\n    ".join(text.splitlines())


def render_episode(
    ctx: EpisodeContext,
    owner_name: str,
    owner_aliases: list[str],
    tz: ZoneInfo,
    extract_items: bool,
    max_age_days: int = 30,
) -> tuple[str, dict[str, int | None]]:
    labels = _Labels()
    is_private = ctx.chat_kind == "private"
    if is_private:
        labels.person(ctx.chat_id, ctx.chat_title)

    body: list[str] = []
    day: date | None = None
    for m in ctx.messages:
        local = m.date.astimezone(tz)
        if local.date() != day:
            day = local.date()
            body.append(f"--- {day.isoformat()}, {WEEKDAYS[day.weekday()]} ---")
        head = f"#{m.message_id} {local:%H:%M} {labels.sender(m)}"
        if m.reply_to is not None:
            head += f" ↩#{m.reply_to}"
        parts = [f"[{head}]"]
        if m.media_type:
            parts.append(f"[{m.media_type}]")
        if m.text.strip():
            parts.append(_one_line(m.text))
        body.append(" ".join(parts))

    # люди, которые есть только в открытых пунктах, в эпизоде не пишут
    speakers = set(labels.ids)
    open_lines: list[str] = []
    for it in ctx.open_items:
        who = "—" if it.person_id is None else labels.person(it.person_id, "")
        line = f"#{it.id} {it.type} {who} «{_one_line(it.text)}»"
        if it.due_date is not None:
            line += f" до {it.due_date.isoformat()}"
        open_lines.append(line)

    if is_private:
        chat = f"Чат: личный «{ctx.chat_title}»"
    else:
        size = "?" if ctx.participants is None else str(ctx.participants)
        chat = f"Чат: группа «{ctx.chat_title}», участников: {size}"
    people = [f"{OWNER} — {owner_name} (я)"]
    for label in labels.ids:
        if label == OWNER:
            continue
        if label in speakers:
            people.append(f"{label} — {labels.names[label] or 'без имени'}")
        else:
            people.append(f"{label} — не пишет в этом эпизоде")
    items_flag = (
        "Пункты: искать"
        if extract_items
        else f"Пункты: не искать (эпизод старше {max_age_days} дней)"
    )
    head_lines = [chat]
    if not is_private:
        head_lines.append(f"Клиентский чат: {'да' if ctx.is_client else 'нет'}")
    head_lines.extend(
        [
            f"Режим: {ctx.mode}",
            f"{owner_name} — это {OWNER}. Его могут звать: "
            f"{', '.join(owner_aliases) or 'не указано'}.",
            f"Участники: {'; '.join(people)}",
            items_flag,
        ]
    )
    if open_lines:
        head_lines.append("Открытые пункты в этом чате:")
        head_lines.extend(f"- {line}" for line in open_lines)
    else:
        head_lines.append("Открытые пункты в этом чате: нет")
    if ctx.parent_summary:
        head_lines.append(f"Предыдущая часть разговора: {_one_line(ctx.parent_summary)}")
    return "\n".join(head_lines + body), labels.ids
