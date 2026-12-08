"""Карточки людей и групп: старая карточка + новые разборы → новая версия.

Человек — по эпизодам его личного чата, группа — по эпизодам группы. Раз в день, только
у кого есть разобранные эпизоды новее `last_episode_id` карточки. Фоновый бюджет:
кончился — остальные карточки обновятся завтра. В лог — только id, счётчики и тип ошибки.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, ValidationError

from diane.config import AnalysisSettings, Settings
from diane.llm.budget import BudgetedLLM
from diane.llm.types import BudgetExceeded, LLMError, LLMRequest, Priority, is_systemic
from diane.processing.analyze import prompt_version
from diane.processing.schema import strict_schema

log = logging.getLogger(__name__)

TASK = "memory_card"
PROMPT_FILE = "memory_card.md"
MAX_TOKENS = 1200
ATTEMPTS = 2
LIST_MAX = 5
STR_MAX = 200

Kind = Literal["person", "chat"]


class Card(BaseModel):
    model_config = ConfigDict(extra="forbid")

    who: str
    topics: list[str]
    open: list[str]
    recent: list[str]
    style: str


@dataclass(frozen=True)
class MemoryEpisode:
    id: int
    at: datetime
    summary: str
    topics: list[str]
    importance: int


@dataclass(frozen=True)
class MemoryInput:
    kind: Kind
    target_id: int
    name: str
    old: Card | None
    old_version: int
    episodes: list[MemoryEpisode]  # от старых к новым
    open_items: list[str]


class MemoryRepo(Protocol):
    async def memory_targets(self, limit: int, max_episodes: int) -> list[MemoryInput]: ...

    async def save_card(
        self,
        *,
        kind: Kind,
        target_id: int,
        card: Card,
        text: str,
        prompt_version: str,
        model: str,
        last_episode_id: int,
        version: int,
        now: datetime,
    ) -> None: ...


def _short(s: str) -> str:
    s = " ".join(s.split())
    return s if len(s) <= STR_MAX else s[: STR_MAX - 1] + "…"


def clip(card: Card) -> Card:
    """Ответ модели в рамки: до 5 строк в списках, до 200 символов в строке."""
    return Card(
        who=_short(card.who),
        topics=[_short(t) for t in card.topics if t.strip()][:LIST_MAX],
        open=[_short(t) for t in card.open if t.strip()][:LIST_MAX],
        recent=[_short(t) for t in card.recent if t.strip()][:LIST_MAX],
        style=_short(card.style),
    )


def render_input(inp: MemoryInput, tz: ZoneInfo) -> str:
    def flat(s: str) -> str:
        return " ".join(s.split())

    kind = "человек (личный чат с владельцем)" if inp.kind == "person" else "группа"
    old = (
        f"Старая карточка (версия {inp.old_version}): "
        + json.dumps(inp.old.model_dump(), ensure_ascii=False)
        if inp.old is not None
        else "Старая карточка: нет"
    )
    lines = [f"Тип: {kind}", f"Имя: {flat(inp.name)}", old, "", "Новые эпизоды:"]
    for e in inp.episodes:
        topics = f" [темы: {', '.join(flat(t) for t in e.topics)}]" if e.topics else ""
        lines.append(
            f"- {e.at.astimezone(tz):%d.%m.%Y}, важность {e.importance}: {flat(e.summary)}{topics}"
        )
    lines += ["", "Открытые пункты:"]
    lines += [f"- {flat(t)}" for t in inp.open_items] or ["- нет"]
    return "\n".join(lines)


def build_request(inp: MemoryInput, s: AnalysisSettings) -> LLMRequest:
    """Запрос карточки. Один для worker и evals."""
    return LLMRequest(
        task=TASK,
        model=s.llm_model_memory,
        system=(s.prompts_dir / PROMPT_FILE).read_text(encoding="utf-8"),
        user=render_input(inp, ZoneInfo(s.timezone)),
        schema_name=TASK,
        schema=strict_schema(Card),
        max_tokens=MAX_TOKENS,
        reasoning=False,
    )


def render_card(card: Card) -> str:
    """Текст карточки для владельца. Пустые разделы не показываем."""
    parts: list[str] = []
    if card.who:
        parts.append(f"Кто: {card.who}")
    if card.topics:
        parts.append(f"О чём говорим: {', '.join(card.topics)}")
    if card.open:
        parts.append("Висит:\n" + "\n".join(f"• {t}" for t in card.open))
    if card.recent:
        parts.append("Последнее:\n" + "\n".join(f"• {t}" for t in card.recent))
    if card.style:
        parts.append(f"Стиль: {card.style}")
    return "\n".join(parts)


class _Stop(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def _one(inp: MemoryInput, llm: BudgetedLLM, s: Settings) -> tuple[Card, str] | None:
    """Новая карточка и модель или None (ответ не по схеме, ошибка запроса)."""
    req = build_request(inp, s)
    for attempt in range(1, ATTEMPTS + 1):
        try:
            res = await llm.complete(req, Priority.BACKGROUND)
        except BudgetExceeded:
            raise _Stop("budget") from None
        except LLMError as e:
            if is_systemic(e.kind):
                raise _Stop("unavailable") from None
            log.warning("карточка %s %s: ошибка модели %s", inp.kind, inp.target_id, e.kind)
            return None
        try:
            return clip(Card.model_validate_json(res.content)), res.model
        except ValidationError as e:
            log.warning(
                "карточка %s %s: ответ не по схеме (ошибок: %d), попытка %d",
                inp.kind,
                inp.target_id,
                e.error_count(),
                attempt,
            )
    return None


async def update_cards(
    repo: MemoryRepo, llm: BudgetedLLM, s: Settings, now: datetime
) -> dict[str, int]:
    """Обновляет карточки по очереди. Итог: updated, failed, budget (1 — остановил бюджет),
    unavailable (1 — модель недоступна)."""
    counts = {"updated": 0, "failed": 0, "budget": 0, "unavailable": 0}
    version = prompt_version(s.prompts_dir / PROMPT_FILE)
    for inp in await repo.memory_targets(s.memory_max_per_day, s.memory_max_episodes):
        if not inp.episodes:
            continue
        try:
            result = await _one(inp, llm, s)
        except _Stop as stop:
            counts[stop.reason] = 1
            break
        if result is None:
            counts["failed"] += 1
            continue
        card, model = result
        await repo.save_card(
            kind=inp.kind,
            target_id=inp.target_id,
            card=card,
            text=render_card(card),
            prompt_version=version,
            model=model,
            last_episode_id=max(e.id for e in inp.episodes),
            version=inp.old_version + 1,
            now=now,
        )
        counts["updated"] += 1
    log.info(
        "карточки: обновлено %d, не удалось %d, бюджет %d, модель недоступна %d",
        counts["updated"],
        counts["failed"],
        counts["budget"],
        counts["unavailable"],
    )
    return counts
