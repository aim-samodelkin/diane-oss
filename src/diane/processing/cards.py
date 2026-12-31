"""Короткие пояснения для владельца. Тексты и ответы модели в журнал не пишем."""

import json
import logging
import re
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from diane.config import AnalysisSettings, Settings
from diane.llm.budget import BudgetedLLM
from diane.llm.types import BudgetExceeded, LLMError, LLMRequest, Priority, is_systemic
from diane.processing.schema import strict_schema
from diane.views import Explanation

if TYPE_CHECKING:
    from diane.storage.cards import CardRepo

log = logging.getLogger(__name__)
TASK = "item_card"
_PRIVATE = re.compile(
    r"(?i)(?:https?://|tg://|www\.)\S+|\S+@\S+|@[\w_]+|[a-z0-9_-]{26,}|"
    r"(?:\+?\d[ ()-]*){7,}|(?:пароль|логин|токен|код доступа|password|api[_ -]?key)\s*[:=]?\s*\S+"
)


@dataclass(frozen=True, repr=False)
class CardInput:
    item_id: int
    episode_id: int
    task: str
    origin: int
    messages: list[tuple[int, str, str, int | None, str | None, str]]
    partial: bool
    due_date: str | None = None


class _Reply(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True, hide_input_in_errors=True
    )
    context: str = Field(min_length=1, max_length=200)
    evidence: list[int]
    follow_up: str = Field(max_length=250)
    reason: str = Field(min_length=1, max_length=150)


def build_request(src: CardInput, s: AnalysisSettings, now: datetime) -> LLMRequest:
    def clean(t: str) -> str:
        return _PRIVATE.sub("[…]", t)

    origin_index = [m[0] for m in src.messages].index(src.origin)
    body = dict(
        today=now.astimezone(ZoneInfo(s.timezone)).date().isoformat(),
        due_date=src.due_date,
        task=clean(src.task),
        origin=src.origin,
        partial=src.partial,
        direct_replies=[i for i, _, _, reply, _, _ in src.messages if reply == src.origin],
        messages=[
            dict(
                id=i,
                date=dt,
                author=clean(author),
                reply_to=reply,
                media=media,
                text=clean(text),
                stage="origin" if n == origin_index else "before" if n < origin_index else "after",
            )
            for n, (i, dt, author, reply, media, text) in enumerate(src.messages)
        ],
    )
    return LLMRequest(
        TASK,
        s.llm_model_analysis,
        (s.prompts_dir / "item_card.md").read_text(),
        json.dumps(body, ensure_ascii=False),
        "item_card",
        strict_schema(_Reply),
        s.llm_max_output_tokens,
        0.0,
        src.episode_id,
    )


def parse_card(content: str, src: CardInput) -> Explanation | None:
    try:
        row = _Reply.model_validate_json(content)
    except ValidationError:
        return None
    ids = [m[0] for m in src.messages]
    if src.origin not in ids:
        return None
    later = ids[ids.index(src.origin) + 1 :]
    if (
        bool(row.follow_up) != bool(row.evidence)
        or len(row.evidence) > 3
        or any(k not in later for k in row.evidence)
    ):
        return None
    if any(
        _PRIVATE.search(t) or "\n" in t or "\x00" in t
        for t in (row.context, row.follow_up, row.reason)
    ):
        return None
    if re.search(r"(?i)\b(?:дело|пункт|задача) (?:уже )?закрыт[ао]?\b", row.reason):
        return None
    return Explanation(row.context, row.follow_up, row.reason)


async def refresh_cards(repo: "CardRepo", llm: BudgetedLLM, s: Settings, now: datetime) -> int:
    """Обновить небольшую партию. Сбой карточки не задерживает другие задачи."""
    if not s.analysis_enabled or not s.item_card_batch or not s.item_card_max_per_day:
        return 0
    tz = ZoneInfo(s.timezone)
    start = datetime.combine(now.astimezone(tz).date(), time(), tzinfo=tz)
    retry = now + timedelta(minutes=s.item_card_refresh_minutes)
    keys = await repo.pending(now, start, s.item_card_batch, s.item_card_max_per_day)
    count = 0
    for key in keys:
        src = await repo.load(key, s)
        if src is None:
            continue
        try:
            result = await llm.complete(build_request(src, s, now), Priority.BACKGROUND)
        except BudgetExceeded:
            break
        except LLMError as error:
            await repo.save(key, None, now, retry)
            if is_systemic(error.kind):
                break
            continue
        card = parse_card(result.content, src)
        saved = await repo.save(key, asdict(card) if card else None, now, retry)
        if saved and card:
            count += 1
        elif card is None:
            log.warning("Пояснение не прошло проверку, пункт %s", key)
    return count
