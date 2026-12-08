"""«Главное» в итоге дня: один вызов модели по кратким содержаниям эпизодов.

Модель недоступна, бюджет кончился, ответ не по схеме — «Главное» из кратких содержаний
самых важных эпизодов, итог всё равно уходит. В лог — только тип ошибки и счётчики.
"""

import logging
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, ValidationError

from diane.config import AnalysisSettings
from diane.llm.budget import BudgetedLLM
from diane.llm.types import BudgetExceeded, LLMError, LLMRequest, Priority
from diane.processing.schema import strict_schema
from diane.views import EpisodeBrief

log = logging.getLogger(__name__)

TASK = "daily_report"
PROMPT_FILE = "daily_highlights.md"
MAX_LINES = 5
FALLBACK_LINES = 3
MAX_TOKENS = 800


class Highlight(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode_id: int
    text: str


class Highlights(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[Highlight]


def render_input(episodes: list[EpisodeBrief]) -> str:
    """Вход модели: эпизод в строку. Переносы внутри текстов убираем."""

    def flat(s: str) -> str:
        return " ".join(s.split())

    return "\n".join(
        f"[{e.id}] {flat(e.chat_title)} | важность {e.importance} | {flat(e.summary)}"
        f" | {flat(e.importance_reason)}"
        for e in episodes
    )


def fallback(episodes: list[EpisodeBrief]) -> list[str]:
    return [f"{e.chat_title}: {e.summary}" for e in episodes[:FALLBACK_LINES]]


def build_request(episodes: list[EpisodeBrief], settings: AnalysisSettings) -> LLMRequest:
    """Запрос «Главного». Один для итога и evals."""
    return LLMRequest(
        task=TASK,
        model=settings.llm_model_report,
        system=(settings.prompts_dir / PROMPT_FILE).read_text(encoding="utf-8"),
        user=render_input(episodes),
        schema_name=TASK,
        schema=strict_schema(Highlights),
        max_tokens=MAX_TOKENS,
        reasoning=False,
    )


def parse(content: str, episodes: list[EpisodeBrief]) -> list[Highlight]:
    """Строки ответа с известными `episode_id`, не больше `MAX_LINES`. Бросает ValidationError."""
    known = {e.id for e in episodes}
    items = Highlights.model_validate_json(content).items
    return [h for h in items if h.episode_id in known and h.text.strip()][:MAX_LINES]


async def summarize(
    episodes: list[EpisodeBrief], llm: BudgetedLLM, settings: AnalysisSettings
) -> tuple[list[str], str | None, Decimal]:
    """Строки «Главного», модель (None — запасной вариант без модели) и стоимость."""
    if not episodes:
        return [], None, Decimal(0)
    try:
        res = await llm.complete(build_request(episodes, settings), Priority.USER)
    except BudgetExceeded as e:
        log.warning("итог: «Главное» без модели, бюджет %s", e.scope)
        return fallback(episodes), None, Decimal(0)
    except LLMError as e:
        log.warning("итог: «Главное» без модели, ошибка %s", e.kind)
        return fallback(episodes), None, e.cost_usd
    try:
        lines = [h.text.strip() for h in parse(res.content, episodes)]
    except ValidationError as e:
        log.warning("итог: ответ не по схеме (ошибок: %d), «Главное» без модели", e.error_count())
        return fallback(episodes), None, res.cost_usd
    if not lines:
        return fallback(episodes), None, res.cost_usd
    return lines, res.model, res.cost_usd
