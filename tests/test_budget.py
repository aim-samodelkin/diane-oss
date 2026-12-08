from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeLLM, FakeSpendRepo

from diane.llm.budget import Budget, BudgetedLLM
from diane.llm.types import BudgetExceeded, LLMError, LLMRequest, Priority

MSK = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 11, 14, 0, 10, tzinfo=MSK)


def make(
    now: datetime = NOW, run_cap: Decimal | None = None, monthly: str = "10"
) -> tuple[Budget, FakeSpendRepo]:
    repo = FakeSpendRepo(lambda: now)
    b = Budget(
        repo,
        daily=Decimal("0.30"),
        monthly=Decimal(monthly),
        reserve=Decimal("0.05"),
        tz=MSK,
        clock=lambda: now,
        run_cap=run_cap,
    )
    return b, repo


def req() -> LLMRequest:
    return LLMRequest("analyze", "m", "s", "u", "out", {}, 10, episode_id=7)


async def test_background_blocked_at_daily_minus_reserve() -> None:
    b, repo = make()
    repo.add_spent(NOW, "0.25")
    with pytest.raises(BudgetExceeded) as e:
        await b.check(Priority.BACKGROUND)
    assert e.value.scope == "daily"
    await b.check(Priority.USER)


async def test_user_blocked_at_daily() -> None:
    b, repo = make()
    repo.add_spent(NOW, "0.30")
    with pytest.raises(BudgetExceeded):
        await b.check(Priority.USER)


async def test_monthly_limit_blocks_everything() -> None:
    b, repo = make(monthly="1")
    repo.add_spent(NOW - timedelta(days=5), "1.00")
    for p in Priority:
        with pytest.raises(BudgetExceeded) as e:
            await b.check(p)
        assert e.value.scope == "monthly"


async def test_month_starts_on_first_moscow_midnight() -> None:
    b, repo = make(monthly="1")
    repo.add_spent(datetime(2026, 10, 31, 23, 50, tzinfo=MSK), "5")
    await b.check(Priority.USER)


async def test_daily_budget_resets_at_moscow_midnight() -> None:
    b, repo = make()  # 00:10 МСК
    repo.add_spent(datetime(2026, 11, 13, 23, 50, tzinfo=MSK), "0.29")
    await b.check(Priority.BACKGROUND)


async def test_day_boundary_uses_timezone_not_utc() -> None:
    # 22:00 UTC 13 ноября = 01:00 МСК 14 ноября: трата в 21:30 UTC уже «вчера»
    now = datetime(2026, 11, 13, 22, 0, tzinfo=ZoneInfo("UTC"))
    b, repo = make(now)
    repo.add_spent(datetime(2026, 11, 13, 20, 30, tzinfo=ZoneInfo("UTC")), "0.29")
    await b.check(Priority.BACKGROUND)


async def test_run_cap_replaces_daily() -> None:
    b, repo = make(run_cap=Decimal("1.00"))
    repo.add_spent(NOW, "0.40")  # сверх дневного — но run_cap заменяет его
    await b.check(Priority.BACKGROUND)
    b.add_run_spend(Decimal("1.00"))
    with pytest.raises(BudgetExceeded) as e:
        await b.check(Priority.BACKGROUND)
    assert e.value.scope == "run"


async def test_run_cap_still_checks_monthly() -> None:
    b, repo = make(run_cap=Decimal("1.00"), monthly="0.5")
    repo.add_spent(NOW, "0.5")
    with pytest.raises(BudgetExceeded) as e:
        await b.check(Priority.BACKGROUND)
    assert e.value.scope == "monthly"


async def test_budgeted_llm_records_call_without_text() -> None:
    b, repo = make()
    fake = FakeLLM(["SECRET_ANSWER"], cost=Decimal("0.002"))
    res = await BudgetedLLM(fake, b, repo).complete(req(), Priority.BACKGROUND)
    assert res.content == "SECRET_ANSWER"
    [(_, rec)] = repo.calls
    assert rec.ok and rec.error is None
    assert rec.cost_usd == Decimal("0.002")
    assert (rec.task, rec.model, rec.episode_id) == ("analyze", "m", 7)
    assert (rec.prompt_tokens, rec.completion_tokens) == (100, 50)
    assert "SECRET_ANSWER" not in repr(rec)


async def test_budgeted_llm_records_failed_call() -> None:
    b, repo = make()
    fake = FakeLLM([LLMError("http_502")])
    with pytest.raises(LLMError):
        await BudgetedLLM(fake, b, repo).complete(req(), Priority.BACKGROUND)
    [(_, rec)] = repo.calls
    assert not rec.ok and rec.error == "http_502" and rec.cost_usd == 0


async def test_budgeted_llm_blocked_makes_no_call() -> None:
    b, repo = make()
    repo.add_spent(NOW, "0.26")
    fake = FakeLLM(["x"])
    with pytest.raises(BudgetExceeded):
        await BudgetedLLM(fake, b, repo).complete(req(), Priority.BACKGROUND)
    assert fake.calls == 0
    assert len(repo.calls) == 1  # только подложенная трата


async def test_budgeted_llm_tracks_run_spend() -> None:
    b, repo = make(run_cap=Decimal("0.003"))
    llm = BudgetedLLM(FakeLLM(["a", "b"], cost=Decimal("0.002")), b, repo)
    await llm.complete(req(), Priority.BACKGROUND)
    await llm.complete(req(), Priority.BACKGROUND)  # 0.002 < 0.003: ещё можно
    with pytest.raises(BudgetExceeded) as e:
        await llm.complete(req(), Priority.BACKGROUND)
    assert e.value.scope == "run"


async def test_failed_paid_call_recorded_with_cost_and_run_spend() -> None:
    b, repo = make(run_cap=Decimal("0.0003"))
    err = LLMError(
        "bad_response", cost_usd=Decimal("0.0003"), prompt_tokens=10, completion_tokens=5
    )
    llm = BudgetedLLM(FakeLLM([err]), b, repo)
    with pytest.raises(LLMError):
        await llm.complete(req(), Priority.BACKGROUND)
    [(_, rec)] = repo.calls
    assert not rec.ok and rec.error == "bad_response"
    assert rec.cost_usd == Decimal("0.0003")
    assert (rec.prompt_tokens, rec.completion_tokens) == (10, 5)
    with pytest.raises(BudgetExceeded) as e:
        await b.check(Priority.BACKGROUND)
    assert e.value.scope == "run"
