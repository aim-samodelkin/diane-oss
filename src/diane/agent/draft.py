"""Черновик ответа в стиле владельца. Только текст для владельца: Дайана ничего не отправляет.

Вход (`DraftInput`): чат и собеседник, карточка, образцы стиля (исходящие владельца в этом
чате), похожие прошлые разговоры, последние сообщения и цель — на что отвечаем. Один
вызов модели (`task="draft"`, приоритет `USER`), ответ `{draft, note}` по строгой схеме.
Не по схеме или пустой черновик — один повтор. Бюджет, нет ключа, сеть — `DraftUnavailable`.
В лог — только id, цена и тип ошибки: ни контекста, ни черновика.

Для пересылок: `draft_for_chat` — цель в известном чате (контекст до сообщения),
`draft_for_text` — только текст и имя отправителя, без истории.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, ValidationError

from diane.agent.loop import AgentLLM
from diane.agent.tools import ToolBox
from diane.agent.types import Draft, DraftContext, EpisodeLine, ItemTarget
from diane.config import AnalysisSettings
from diane.llm.types import BudgetExceeded, LLMError, LLMRequest, Priority, is_systemic
from diane.processing.schema import strict_schema

log = logging.getLogger(__name__)

TASK = "draft"
PROMPT_FILE = "reply_draft.md"
MAX_TOKENS = 800
TEMPERATURE = 0.4
ATTEMPTS = 2
SIMILAR_MAX = 3
DRAFT_MAX = 2000
NOTE_MAX = 500
# Куски входа в запросе — до стольких символов.
MESSAGE_CHARS = 500
SIMILAR_CHARS = 300
CARD_CHARS = 1500
TARGET_CHARS = 1000

Reason = Literal["budget", "unavailable", "error"]


class DraftReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft: str
    note: str


class DraftUnavailable(Exception):
    """Черновика не будет. `kind`: budget — дневной лимит; unavailable — нет ключа, сеть,
    деньги, 5xx; error — ответ не по схеме или ошибка запроса и после повтора."""

    def __init__(self, kind: Reason) -> None:
        super().__init__(kind)
        self.kind: Reason = kind


@dataclass(frozen=True)
class DraftInput:
    chat_title: str
    person_name: str
    is_private: bool
    messages: list[EpisodeLine]  # по порядку, старые первыми
    card_text: str | None
    similar: list[str]  # краткие содержания похожих эпизодов
    style: list[str]  # исходящие владельца в этом чате
    target: str | None  # на что отвечаем; None — на последнее сообщение собеседника


class DraftSource(Protocol):
    async def item_target(self, item_id: int) -> ItemTarget | None: ...

    async def draft_context(
        self, chat_id: int, before: datetime | None, messages: int, style: int
    ) -> DraftContext | None: ...


def _flat(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def render_input(inp: DraftInput, tz: ZoneInfo) -> str:
    kind = "личный чат" if inp.is_private else "группа"
    lines = [f"Чат: «{_flat(inp.chat_title, 100)}» ({kind})"]
    if inp.is_private and inp.person_name != inp.chat_title:
        lines.append(f"Собеседник: {_flat(inp.person_name, 100)}")
    lines.append(
        f"Карточка: {_flat(inp.card_text, CARD_CHARS)}" if inp.card_text else "Карточки нет"
    )
    lines += ["", "Образцы стиля владельца (его сообщения в этом чате, старые первыми):"]
    lines += [f"- {_flat(t, MESSAGE_CHARS)}" for t in inp.style] or ["Образцов нет."]
    if inp.similar:
        lines += ["", "Похожие прошлые разговоры:"]
        lines += [f"- {_flat(t, SIMILAR_CHARS)}" for t in inp.similar]
    if inp.messages:
        lines += ["", "Последние сообщения чата (старые первыми):"]
        for m in inp.messages:
            when = f"{m.at.astimezone(tz):%d.%m %H:%M}"
            lines.append(f"[{when}] {_flat(m.who, 60)}: {_flat(m.text, MESSAGE_CHARS)}")
    lines += ["", "На что отвечаем:"]
    lines.append(
        _flat(inp.target, TARGET_CHARS) if inp.target else "на последнее сообщение собеседника"
    )
    return "\n".join(lines)


def build_request(inp: DraftInput, s: AnalysisSettings) -> LLMRequest:
    """Запрос черновика. Один для бота и evals."""
    return LLMRequest(
        task=TASK,
        model=s.llm_model_draft,
        system=(s.prompts_dir / PROMPT_FILE).read_text(encoding="utf-8"),
        user=render_input(inp, ZoneInfo(s.timezone)),
        schema_name=TASK,
        schema=strict_schema(DraftReply),
        max_tokens=MAX_TOKENS,
        temperature=TEMPERATURE,
        reasoning=False,
    )


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


async def make_draft(inp: DraftInput, llm: AgentLLM, s: AnalysisSettings) -> Draft:
    """Черновик или `DraftUnavailable`. Цена — сумма обеих попыток."""
    req = build_request(inp, s)
    cost = Decimal(0)
    for attempt in range(1, ATTEMPTS + 1):
        try:
            res = await llm.complete(req, Priority.USER)
        except BudgetExceeded:
            raise DraftUnavailable("budget") from None
        except LLMError as e:
            cost += e.cost_usd
            if e.kind == "no_key" or is_systemic(e.kind):
                log.warning("черновик: модель недоступна: %s", e.kind)
                raise DraftUnavailable("unavailable") from None
            log.warning("черновик: ошибка модели %s, попытка %d", e.kind, attempt)
            continue
        cost += res.cost_usd
        try:
            reply = DraftReply.model_validate_json(res.content)
        except ValidationError as e:
            log.warning("черновик: не по схеме (ошибок: %d), попытка %d", e.error_count(), attempt)
            continue
        if not reply.draft.strip():
            log.warning("черновик: пустой, попытка %d", attempt)
            continue
        return Draft(_clip(reply.draft, DRAFT_MAX), _clip(reply.note, NOTE_MAX), cost)
    raise DraftUnavailable("error")


async def _similar(tools: ToolBox, query: str, chat_id: int, exclude: int | None) -> list[str]:
    """Краткие содержания до трёх похожих эпизодов этого чата, кроме `exclude`. Поиск
    не сработал — без них: черновик важнее."""
    try:
        hits = (await tools.search(query, chat_id=chat_id)).hits
    except Exception as e:
        log.warning("черновик: похожие не найдены: %s", type(e).__name__)
        return []
    found = [h.text for h in hits if h.episode_id is not None and h.episode_id != exclude]
    return found[:SIMILAR_MAX]


def _input(ctx: DraftContext, target: str | None, similar: list[str]) -> DraftInput:
    return DraftInput(
        chat_title=ctx.chat_title,
        person_name=ctx.person_name or ctx.chat_title,
        is_private=ctx.chat_kind == "private",
        messages=ctx.messages,
        card_text=ctx.card_text,
        similar=similar,
        style=ctx.style,
        target=target,
    )


async def draft_for_chat(
    chat_id: int,
    target: str,
    before: datetime | None,
    tools: ToolBox,
    repo: DraftSource,
    llm: AgentLLM,
    s: AnalysisSettings,
    exclude_episode: int | None = None,
) -> Draft:
    """Черновик ответа на `target` в чате: контекст до `before` включительно. Чата нет
    или он выключен — `LookupError`."""
    ctx = await repo.draft_context(chat_id, before, s.draft_context_messages, s.draft_style_samples)
    if ctx is None:
        raise LookupError("chat")
    similar = await _similar(tools, target, chat_id, exclude_episode)
    return await make_draft(_input(ctx, target, similar), llm, s)


async def draft_for_item(
    item_id: int,
    tools: ToolBox,
    repo: DraftSource,
    llm: AgentLLM,
    s: AnalysisSettings,
) -> Draft:
    """Черновик ответа на пункт: контекст до конца его эпизода, похожие эпизоды чата."""
    item = await repo.item_target(item_id)
    if item is None:
        raise LookupError("item")
    d = await draft_for_chat(
        item.chat_id, item.text, item.episode_end_at, tools, repo, llm, s, item.episode_id
    )
    log.info("черновик: пункт %s, $%.4f", item_id, d.cost)
    return d


async def draft_for_text(text: str, sender: str, llm: AgentLLM, s: AnalysisSettings) -> Draft:
    """Черновик на пересланный текст без истории: чат неизвестен, образцов стиля нет."""
    inp = DraftInput(
        chat_title=sender,
        person_name=sender,
        is_private=True,
        messages=[],
        card_text=None,
        similar=[],
        style=[],
        target=text,
    )
    return await make_draft(inp, llm, s)
