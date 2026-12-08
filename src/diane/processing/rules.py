"""Правила разбора без модели: пропуск эпизода, нижняя граница важности, пункты."""

import re
from dataclasses import dataclass, field
from datetime import date

from diane.processing.schema import EpisodeAnalysis
from diane.processing.types import EpisodeContext, NewItem

# Типы, у которых в личном чате «человек» по умолчанию — собеседник.
_COUNTERPART_TYPES = {"promise_mine", "promise_theirs", "request_to_me", "question_to_me"}
_PUNCT = re.compile(r"[^\w\s]+")
_SPACES = re.compile(r"\s+")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
DEDUP_LEN = 120


def _norm(text: str) -> str:
    text = text.lower().replace("ё", "е")
    return _SPACES.sub(" ", _PUNCT.sub(" ", text)).strip()


def _word_re(words: list[str]) -> re.Pattern[str] | None:
    """Слово целиком или с окончанием до 2 букв: «Алекс», «Алексу», «срочно», но не «Samsung»."""
    parts = [re.escape(_norm(w)) for w in words if _norm(w)]
    if not parts:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")\w{0,2}(?!\w)")


def skip_reason(ctx: EpisodeContext, min_chars: int) -> str | None:
    if ctx.mode == "off":
        return "mode_off"
    if ctx.chat_kind == "private" and ctx.person_label == "ignore":
        return "ignored_person"
    visible = sum(len(m.text.strip()) for m in ctx.messages)
    has_media = any(m.media_type for m in ctx.messages)
    if visible < min_chars and not has_media:
        return "trivial"
    return None


def importance_floor(ctx: EpisodeContext, aliases: list[str], urgent_words: list[str]) -> int:
    if ctx.chat_kind == "private" and ctx.person_label == "important":
        return 2
    theirs = [m for m in ctx.messages if not m.is_outgoing]
    urgent = _word_re(urgent_words)
    if urgent is not None and any(urgent.search(_norm(m.text)) for m in theirs):
        return 2
    if ctx.chat_kind != "private":
        mine = {m.message_id for m in ctx.messages if m.is_outgoing}
        if any(m.reply_to in mine for m in theirs if m.reply_to is not None):
            return 1
        alias = _word_re(aliases)
        if alias is not None and any(alias.search(_norm(m.text)) for m in theirs):
            return 1
    return 0


def dedup_key(text: str, person_id: int | None) -> str:
    who = "" if person_id is None else str(person_id)
    return f"{_norm(text)[:DEDUP_LEN]}|{who}"


def parse_due(raw: str | None) -> date | None:
    """Срок от модели: только «ГГГГ-ММ-ДД», иначе None."""
    if raw is None or not _DATE.fullmatch(raw.strip()):
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


@dataclass
class ItemsPlan:
    new: list[NewItem] = field(default_factory=list)
    seen_ids: list[int] = field(default_factory=list)
    done_hint_ids: list[int] = field(default_factory=list)


def plan_items(
    a: EpisodeAnalysis,
    ctx: EpisodeContext,
    labels: dict[str, int | None],
    extract: bool,
) -> ItemsPlan:
    """Что сохранить: новые пункты, повторы открытых (`same_as`) и подсказки «сделано».

    Повтор — только `same_as` на открытый пункт того же типа.
    """
    plan = ItemsPlan()
    if not extract:
        return plan
    open_ids = {it.id for it in ctx.open_items}
    open_types = {it.id: it.type for it in ctx.open_items}
    msg_ids = {m.message_id for m in ctx.messages}
    keys: set[tuple[str, str]] = set()
    for it in a.items:
        # same_as на открытый пункт другого типа (просьба → обещание) — новый пункт
        if it.same_as is not None and open_types.get(it.same_as) == it.type:
            if it.same_as not in plan.seen_ids:
                plan.seen_ids.append(it.same_as)
            continue
        text = it.text.strip()
        if not text:
            continue
        person_id = labels.get(it.person) if it.person is not None else None
        if person_id is None and ctx.chat_kind == "private" and it.type in _COUNTERPART_TYPES:
            person_id = ctx.chat_id
        key = dedup_key(text, person_id)
        if (it.type, key) in keys:
            continue
        keys.add((it.type, key))
        plan.new.append(
            NewItem(
                type=it.type,
                text=text,
                person_id=person_id,
                source_message_id=it.source if it.source in msg_ids else None,
                due_date=parse_due(it.due),
                due_text=it.due_text,
                dedup_key=key,
            )
        )
    for item_id in a.done_items:
        if item_id in open_ids and item_id not in plan.done_hint_ids:
            plan.done_hint_ids.append(item_id)
    return plan
