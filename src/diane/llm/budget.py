"""Бюджет на вызовы модели и журнал llm_calls.

День и месяц считаются по часовому поясу из настроек (Europe/Moscow).
В журнал пишутся только числа и код ошибки — без текстов.
"""

from collections.abc import Callable
from datetime import datetime, time
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

from diane.config import Settings
from diane.llm.client import LLMClient
from diane.llm.types import BudgetExceeded, LLMError, LLMRequest, LLMResult, Priority
from diane.processing.types import LLMCallRecord


class SpendRepo(Protocol):
    async def record_llm_call(self, rec: LLMCallRecord) -> None: ...

    async def spent_since(self, t: datetime) -> Decimal: ...


class Budget:
    def __init__(
        self,
        repo: SpendRepo,
        daily: Decimal,
        monthly: Decimal,
        reserve: Decimal,
        tz: ZoneInfo,
        clock: Callable[[], datetime],
        run_cap: Decimal | None = None,
    ) -> None:
        self._repo = repo
        self._daily = daily
        self._monthly = monthly
        self._reserve = reserve
        self._tz = tz
        self._clock = clock
        self._run_cap = run_cap
        self._run_spent = Decimal(0)

    def add_run_spend(self, cost: Decimal) -> None:
        self._run_spent += cost

    async def check(self, priority: Priority) -> None:
        local = self._clock().astimezone(self._tz)
        month_start = datetime.combine(local.date().replace(day=1), time(), tzinfo=self._tz)
        if await self._repo.spent_since(month_start) >= self._monthly:
            raise BudgetExceeded("monthly")
        if self._run_cap is not None:
            if self._run_spent >= self._run_cap:
                raise BudgetExceeded("run")
            return
        day_start = datetime.combine(local.date(), time(), tzinfo=self._tz)
        limit = self._daily - self._reserve if priority is Priority.BACKGROUND else self._daily
        if await self._repo.spent_since(day_start) >= limit:
            raise BudgetExceeded("daily")


class BudgetedLLM:
    def __init__(self, client: LLMClient, budget: Budget, repo: SpendRepo) -> None:
        self._client = client
        self._budget = budget
        self._repo = repo

    async def complete(self, req: LLMRequest, priority: Priority) -> LLMResult:
        await self._budget.check(priority)
        try:
            res = await self._client.complete(req)
        except LLMError as e:
            await self._repo.record_llm_call(
                LLMCallRecord(
                    task=req.task,
                    model=req.model,
                    episode_id=req.episode_id,
                    prompt_tokens=e.prompt_tokens,
                    completion_tokens=e.completion_tokens,
                    cost_usd=e.cost_usd,
                    duration_ms=0,
                    ok=False,
                    error=e.kind,
                )
            )
            self._budget.add_run_spend(e.cost_usd)
            raise
        self._budget.add_run_spend(res.cost_usd)
        await self._repo.record_llm_call(
            LLMCallRecord(
                task=req.task,
                model=res.model,
                episode_id=req.episode_id,
                prompt_tokens=res.prompt_tokens,
                completion_tokens=res.completion_tokens,
                cost_usd=res.cost_usd,
                duration_ms=res.duration_ms,
                ok=True,
                error=None,
            )
        )
        return res


class _NoLLM:
    """Заглушка, когда ключа нет: разбор выключен, «Главное» в итоге — без модели."""

    async def complete(self, req: LLMRequest) -> LLMResult:
        raise LLMError("no_key")


def budgeted_llm(
    settings: Settings,
    repo: SpendRepo,
    client: LLMClient | None,
    clock: Callable[[], datetime],
    run_cap: Decimal | None = None,
) -> BudgetedLLM:
    """Модель с бюджетом и журналом по настройкам. Без клиента — заглушка `no_key`."""
    budget = Budget(
        repo,
        daily=settings.llm_daily_budget_usd,
        monthly=settings.llm_monthly_budget_usd,
        reserve=settings.llm_priority_reserve_usd,
        tz=ZoneInfo(settings.timezone),
        clock=clock,
        run_cap=run_cap,
    )
    return BudgetedLLM(client if client is not None else _NoLLM(), budget, repo)
