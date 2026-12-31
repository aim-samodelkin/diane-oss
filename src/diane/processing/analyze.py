"""Разбор одного эпизода моделью: текст → ответ → разбор, важность, пункты.

В лог — только id эпизода и чата, счётчики, стоимость и тип ошибки. Тексты
сообщений, ответ модели и тексты ошибок pydantic (в них есть входные данные) — нет.
"""

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from diane.config import AnalysisSettings, Settings
from diane.llm.budget import BudgetedLLM
from diane.llm.types import LLMError, LLMRequest, ModelUnavailable, Priority, is_systemic
from diane.processing.context import render_episode
from diane.processing.rules import importance_floor, plan_items, skip_reason
from diane.processing.schema import EpisodeAnalysis, strict_schema
from diane.processing.types import AnalysisRecord, EpisodeContext, NewItem

log = logging.getLogger(__name__)

TASK = "episode_analysis"
PROMPT_FILE = "episode_analysis.md"
ATTEMPTS = 2  # первый ответ не по схеме — ещё один вызов


class AnalysisRepo(Protocol):
    """Часть `ProcessingRepo`, нужная разбору."""

    async def load_episode(self, episode_id: int) -> EpisodeContext: ...

    async def save_analysis(
        self,
        episode_id: int,
        rec: AnalysisRecord,
        new_items: list[NewItem],
        seen_ids: list[int],
        done_hint_ids: list[int],
        message_count: int,
        *,
        auto_close: bool = False,
    ) -> tuple[int, int] | None: ...

    async def mark_episode(
        self,
        episode_id: int,
        status: str,
        skip_reason: str | None = None,
        attempt: bool = False,
    ) -> None: ...


class Outcome(str):
    """Итог разбора: `analyzed`, `skipped`, `failed` или `changed`. Сравнивается как строка.

    `error_kind` — код ошибки модели (http_404…), из-за которой эпизод `failed`, иначе None.
    `changed` — склейка дописала эпизод во время разбора: ничего не сохранено, он в очереди.
    """

    error_kind: str | None

    def __new__(cls, value: str, error_kind: str | None = None) -> "Outcome":
        obj = super().__new__(cls, value)
        obj.error_kind = error_kind
        return obj


@dataclass
class AnalyzeDeps:
    repo: AnalysisRepo
    llm: BudgetedLLM
    settings: Settings
    clock: Callable[[], datetime]


def _version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def prompt_version(path: Path) -> str:
    """Версия промпта — первые 12 символов sha256 файла."""
    return _version(path.read_bytes())


@dataclass(frozen=True)
class PreparedRequest:
    req: LLMRequest
    labels: dict[str, int | None]  # метка → person_id
    extract: bool  # искать ли пункты
    prompt_version: str


def build_request(ctx: EpisodeContext, s: AnalysisSettings, now: datetime) -> PreparedRequest:
    """Запрос на разбор эпизода. Один для worker и evals — чтобы evals мерили то же самое."""
    # текст и версию берём из одного чтения файла
    prompt_bytes = (s.prompts_dir / PROMPT_FILE).read_bytes()
    extract = ctx.end_at >= now - timedelta(days=s.analysis_items_max_age_days)
    user, labels = render_episode(
        ctx,
        s.owner_name or "Владелец",
        s.owner_names,
        ZoneInfo(s.timezone),
        extract,
        max_age_days=s.analysis_items_max_age_days,
    )
    req = LLMRequest(
        task=TASK,
        model=s.llm_model_analysis,
        system=prompt_bytes.decode("utf-8"),
        user=user,
        schema_name=TASK,
        schema=strict_schema(EpisodeAnalysis),
        max_tokens=s.llm_max_output_tokens,
        episode_id=ctx.episode_id,
        reasoning=s.llm_reasoning,
    )
    return PreparedRequest(req, labels, extract, _version(prompt_bytes))


async def analyze_episode(episode_id: int, deps: AnalyzeDeps) -> Outcome:
    """Разбирает эпизод. Итог: `analyzed`, `skipped`, `failed` или `changed`.

    `BudgetExceeded` и `ModelUnavailable` не ловим: эпизод остаётся в очереди,
    вызывающий решает, что дальше.
    """
    s = deps.settings
    ctx = await deps.repo.load_episode(episode_id)
    reason = skip_reason(ctx, s.analysis_min_chars)
    if reason is not None:
        await deps.repo.mark_episode(episode_id, "skipped", skip_reason=reason)
        log.info("эпизод %s (чат %s): пропущен, %s", episode_id, ctx.chat_id, reason)
        return Outcome("skipped")

    prep = build_request(ctx, s, deps.clock())
    req, labels, extract = prep.req, prep.labels, prep.extract

    cost = Decimal(0)
    error_kind: str | None = None
    analysis: EpisodeAnalysis | None = None
    model = s.llm_model_analysis
    for attempt in range(1, ATTEMPTS + 1):
        try:
            res = await deps.llm.complete(req, Priority.BACKGROUND)
        except LLMError as e:
            if is_systemic(e.kind):
                # не вина эпизода: он остаётся в очереди, попытка не растёт
                raise ModelUnavailable(e.kind) from None
            cost += e.cost_usd
            error_kind = e.kind
            log.warning(
                "эпизод %s (чат %s): ошибка модели %s, попытка %d, $%s",
                episode_id,
                ctx.chat_id,
                e.kind,
                attempt,
                cost,
            )
            break
        cost += res.cost_usd
        model = res.model
        try:
            analysis = EpisodeAnalysis.model_validate_json(res.content)
        except ValidationError as e:
            log.warning(
                "эпизод %s (чат %s): ответ не по схеме (%s, ошибок: %d), попытка %d",
                episode_id,
                ctx.chat_id,
                type(e).__name__,
                e.error_count(),
                attempt,
            )
            continue
        break

    if analysis is None:
        await deps.repo.mark_episode(episode_id, "failed", attempt=True)
        log.warning("эпизод %s (чат %s): разбор не удался, $%s", episode_id, ctx.chat_id, cost)
        return Outcome("failed", error_kind)

    floor = importance_floor(ctx, s.owner_names, s.urgent_words)
    plan = plan_items(analysis, ctx, labels, extract)
    rec = AnalysisRecord(
        summary=analysis.summary,
        topics=analysis.topics,
        entities=[e.model_dump() for e in analysis.entities],
        importance=min(3, max(analysis.importance, floor)),
        importance_model=analysis.importance,
        importance_reason=analysis.importance_reason,
        model=model,
        prompt_version=prep.prompt_version,
        cost_usd=cost,
    )
    saved = await deps.repo.save_analysis(
        episode_id,
        rec,
        plan.new,
        plan.seen_ids,
        plan.done_hint_ids,
        ctx.message_count,
        auto_close=s.auto_close_confirmed,
    )
    if saved is None:
        log.info("эпизод %s: изменился во время разбора, разберём заново", episode_id)
        return Outcome("changed")
    new, repeats = saved
    log.info(
        "эпизод %s (чат %s): разобран, важность %d (модель %d), пунктов новых %d, "
        "повторов %d, узнано открытых %d, подсказок «сделано» %d, $%s",
        episode_id,
        ctx.chat_id,
        rec.importance,
        rec.importance_model,
        new,
        repeats,
        len(plan.seen_ids),
        len(plan.done_hint_ids),
        cost,
    )
    return Outcome("analyzed")
