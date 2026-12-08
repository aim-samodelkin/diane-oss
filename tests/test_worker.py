import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeLLM, FakeProcessingRepo, FakeSpendRepo
from test_analyze import NOW, answer, episode
from test_analyze import settings as base_settings

from diane.config import Settings
from diane.llm.budget import Budget, BudgetedLLM
from diane.llm.types import LLMError, LLMRequest, LLMResult
from diane.processing.episodes import EpisodeConfig
from diane.processing.schema import EpisodeAnalysis, strict_schema
from diane.worker.__main__ import (
    TickState,
    WorkerDeps,
    analyze_queue,
    analyze_until,
    estimate,
    run,
    tick,
)


class YieldingLLM(FakeLLM):
    """Отдаёт управление до ответа: вызовы идут по-настоящему параллельно."""

    async def complete(self, req: LLMRequest) -> LLMResult:
        await asyncio.sleep(0)
        return await super().complete(req)


def make(
    llm: FakeLLM, settings: Settings | None = None, run_cap: Decimal | None = None
) -> tuple[WorkerDeps, FakeProcessingRepo, FakeSpendRepo]:
    repo = FakeProcessingRepo()
    spend = FakeSpendRepo(lambda: NOW)
    budget = Budget(
        spend,
        daily=Decimal("0.30"),
        monthly=Decimal("10"),
        reserve=Decimal("0.05"),
        tz=ZoneInfo("Europe/Moscow"),
        clock=lambda: NOW,
        run_cap=run_cap,
    )
    deps = WorkerDeps(
        repo=repo,  # type: ignore[arg-type]
        llm=BudgetedLLM(llm, budget, spend),
        settings=settings or base_settings(),
        clock=lambda: NOW,
    )
    return deps, repo, spend


def cfg() -> EpisodeConfig:
    return EpisodeConfig.from_settings(base_settings())


async def test_tick_builds_but_does_not_analyze_when_disabled() -> None:
    llm = FakeLLM()
    deps, repo, _ = make(llm)
    repo.add(episode(1))
    s = base_settings().model_copy(update={"analysis_enabled": False})
    await tick(deps, cfg(), s)
    assert repo.build_calls == 1
    assert llm.calls == 0
    assert repo.status[1] == "closed"


async def test_tick_analyzes_when_enabled() -> None:
    llm = FakeLLM([answer()])
    deps, repo, _ = make(llm)
    repo.add(episode(1))
    s = base_settings().model_copy(update={"analysis_enabled": True})
    await tick(deps, cfg(), s)
    assert repo.status[1] == "analyzed"


async def test_tick_logs_only_error_type(caplog: pytest.LogCaptureFixture) -> None:
    class Boom(Exception): ...

    deps, repo, _ = make(FakeLLM())

    async def boom() -> list[int]:
        raise Boom("секретный текст сообщения")

    repo.chats_with_unassigned = boom  # type: ignore[method-assign]
    with caplog.at_level(logging.DEBUG):
        await tick(deps, cfg(), base_settings())  # не бросает
    assert "Boom" in caplog.text
    assert "секретный" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


async def test_run_stops_when_budget_exceeded() -> None:
    # лимит фона 0.25, вызов стоит 0.1: после 3 вызовов бюджет кончился
    llm = YieldingLLM(responder=lambda req: answer(), cost=Decimal("0.1"))
    deps, repo, spend = make(llm)
    for i in range(1, 11):
        repo.add(episode(i, at=NOW - timedelta(hours=i + 2), chat_id=i))
    counts = await analyze_queue(deps, limit=10, concurrency=2)
    assert llm.calls <= 4
    assert counts["budget"] == 1
    assert counts["analyzed"] == llm.calls
    assert counts["failed"] == 0
    # начатые доделаны, остальные ждут в очереди
    assert sum(1 for st in repo.status.values() if st == "analyzed") == llm.calls
    assert sum(1 for st in repo.status.values() if st == "closed") == 10 - llm.calls
    # перерасход не больше стоимости уже начатых вызовов (2 параллельных)
    assert await spend.spent_since(NOW - timedelta(days=1)) <= Decimal("0.25") + 2 * Decimal("0.1")


async def test_run_cap_stops_analysis() -> None:
    llm = FakeLLM(responder=lambda req: answer(), cost=Decimal("0.1"))
    deps, repo, _ = make(llm, run_cap=Decimal("0.2"))
    for i in range(1, 6):
        repo.add(episode(i, at=NOW - timedelta(hours=i + 2), chat_id=i))
    counts = await analyze_queue(deps, limit=5, concurrency=1)
    assert llm.calls == 2
    assert counts["budget"] == 1


async def test_queue_order_recent_oldest_first_then_history() -> None:
    llm = FakeLLM(responder=lambda req: answer())
    deps, repo, _ = make(llm)
    repo.add(episode(1, at=NOW - timedelta(days=40), chat_id=1))
    repo.add(episode(2, at=NOW - timedelta(hours=5), chat_id=2))
    repo.add(episode(3, at=NOW - timedelta(days=2), chat_id=3))
    repo.add(episode(4, at=NOW - timedelta(days=1), chat_id=3))
    # молодые: по одному на чат, от старых к новым; история старше 30 дней — потом
    await analyze_queue(deps, limit=10, concurrency=1)
    assert [r.episode_id for r in llm.requests] == [3, 2]
    await analyze_queue(deps, limit=10, concurrency=1)
    assert [r.episode_id for r in llm.requests] == [3, 2, 4]
    await analyze_queue(deps, limit=10, concurrency=1)
    assert [r.episode_id for r in llm.requests] == [3, 2, 4, 1]


async def test_analyze_queue_counts_failed_and_skipped() -> None:
    llm = FakeLLM(responder=lambda req: "не json")
    deps, repo, _ = make(llm)
    repo.add(episode(1))
    repo.add(episode(2, texts=("ок",), at=NOW - timedelta(hours=9), chat_id=2))
    counts = await analyze_queue(deps, limit=10, concurrency=2)
    assert counts == {
        "analyzed": 0,
        "skipped": 1,
        "failed": 1,
        "changed": 0,
        "budget": 0,
        "unavailable": 0,
    }
    assert repo.attempts[1] == 1


async def test_analyze_queue_unexpected_error_counts_failed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    deps, repo, _ = make(FakeLLM(responder=lambda req: answer()))
    repo.add(episode(1))
    repo.add(episode(2, at=NOW - timedelta(hours=9), chat_id=2))
    real = repo.load_episode

    async def load(episode_id: int) -> Any:
        if episode_id == 1:
            raise KeyError("секретный текст")
        return await real(episode_id)

    repo.load_episode = load  # type: ignore[method-assign]
    with caplog.at_level(logging.DEBUG):
        counts = await analyze_queue(deps, limit=10, concurrency=2)
    assert counts["failed"] == 1 and counts["analyzed"] == 1
    assert "KeyError" in caplog.text and "секретный" not in caplog.text


async def test_budget_exceeded_logged_once_per_day(caplog: pytest.LogCaptureFixture) -> None:
    llm = FakeLLM(responder=lambda req: answer(), cost=Decimal("0.3"))
    deps, repo, _ = make(llm)
    for i in range(1, 4):
        repo.add(episode(i, at=NOW - timedelta(hours=i + 2), chat_id=i))
    s = base_settings().model_copy(update={"analysis_enabled": True})
    state = TickState()
    with caplog.at_level(logging.WARNING):
        await tick(deps, cfg(), s, state)
        await tick(deps, cfg(), s, state)
        await tick(deps, cfg(), s, state)
    budget_logs = [r for r in caplog.records if "бюджет" in r.getMessage()]
    assert len(budget_logs) == 1
    assert repo.build_calls == 3  # склейка идёт всегда


def _fake_repo_factory(repo: Any) -> Any:
    @asynccontextmanager
    async def factory(settings: Settings) -> Any:
        yield repo

    return factory


async def test_analyze_requires_budget_flag(capsys: pytest.CaptureFixture[str]) -> None:
    llm = FakeLLM()
    _, repo, _ = make(llm)
    code = await run(["analyze"], base_settings(), repo_factory=_fake_repo_factory(repo))
    assert code == 2
    assert llm.calls == 0


@pytest.mark.parametrize("bad", ["0", "-1", "abc"])
async def test_analyze_rejects_bad_budget(bad: str) -> None:
    _, repo, _ = make(FakeLLM())
    code = await run(
        ["analyze", "--budget", bad], base_settings(), repo_factory=_fake_repo_factory(repo)
    )
    assert code == 2


async def test_estimate_formula() -> None:
    _, repo, _ = make(FakeLLM())
    repo.add(episode(1, texts=("а" * 250, "б" * 250)))  # 500 символов
    repo.add(episode(2, texts=("в" * 250, "г" * 250), at=NOW - timedelta(hours=9)))
    s = base_settings()
    est = await estimate(repo, s)  # type: ignore[arg-type]
    # постоянная часть запроса: системный промпт и строгая схема, ~2.5 символа на токен
    prompt = (s.prompts_dir / "episode_analysis.md").read_text(encoding="utf-8")
    schema = json.dumps(strict_schema(EpisodeAnalysis), ensure_ascii=False)
    fixed = int((len(prompt) + len(schema)) / 2.5)
    assert fixed > 3000  # промпт и схема — больше прежних 1500 токенов
    assert est.episodes == 2 and est.chars == 1000
    assert est.tokens_in == 400 + 2 * fixed
    assert est.tokens_out == 800
    expected = (
        Decimal(est.tokens_in) * Decimal("0.0434") / 1_000_000
        + Decimal(800) * Decimal("0.30") / 1_000_000
    )
    assert est.cost_usd == expected


async def test_estimate_prints_numbers_only(capsys: pytest.CaptureFixture[str]) -> None:
    _, repo, _ = make(FakeLLM())
    repo.add(episode(1, texts=("Секретный текст переписки", "Ещё один секретный текст")))
    code = await run(["estimate"], base_settings(), repo_factory=_fake_repo_factory(repo))
    out = capsys.readouterr().out
    assert code == 0
    assert "екретн" not in out and "Олег" not in out
    assert "1" in out


async def test_stats_prints_counts(capsys: pytest.CaptureFixture[str]) -> None:
    _, repo, spend = make(FakeLLM())
    spend.add_spent(NOW, "0.12")

    async def stats() -> dict[str, dict[str, int]]:
        return {
            "episodes": {"closed": 3, "analyzed": 5},
            "items_by_type": {"promise_mine": 2},
            "items_by_status": {"open": 2},
        }

    repo.stats = stats  # type: ignore[attr-defined]
    repo.spent_since = spend.spent_since  # type: ignore[attr-defined]
    code = await run(
        ["stats"], base_settings(), repo_factory=_fake_repo_factory(repo), clock=lambda: NOW
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "analyzed" in out and "5" in out and "promise_mine" in out
    assert "0.12" in out


async def test_items_prints_texts_for_owner(capsys: pytest.CaptureFixture[str]) -> None:
    from datetime import date

    from diane.processing.types import OpenItem

    _, repo, _ = make(FakeLLM())
    asked: list[int] = []

    async def open_items(limit: int) -> list[OpenItem]:
        asked.append(limit)
        return [OpenItem(7, "promise_mine", "Прислать договор", 555, date(2026, 11, 15))]

    repo.open_items = open_items  # type: ignore[attr-defined]
    code = await run(
        ["items", "--limit", "5"], base_settings(), repo_factory=_fake_repo_factory(repo)
    )
    out = capsys.readouterr().out
    assert code == 0 and asked == [5]
    assert "Прислать договор" in out and "promise_mine" in out and "2026-11-15" in out


async def test_build_prints_stats(capsys: pytest.CaptureFixture[str]) -> None:
    _, repo, _ = make(FakeLLM())
    code = await run(
        ["build"], base_settings(), repo_factory=_fake_repo_factory(repo), clock=lambda: NOW
    )
    assert code == 0
    assert "created=0" in capsys.readouterr().out


def _boom_502(req: LLMRequest) -> str | Exception:
    return LLMError("http_502")


async def test_model_outage_does_not_burn_queue() -> None:
    llm = YieldingLLM(responder=_boom_502)
    deps, repo, _ = make(llm)
    for i in range(1, 11):
        repo.add(episode(i, at=NOW - timedelta(hours=i + 2), chat_id=i))
    counts = await analyze_queue(deps, limit=10, concurrency=2)
    assert llm.calls <= 2
    assert counts["unavailable"] == 1
    assert counts["failed"] == 0 and counts["analyzed"] == 0
    assert all(st == "closed" for st in repo.status.values())
    assert all(a == 0 for a in repo.attempts.values())


async def test_unavailable_logged_rarely(caplog: pytest.LogCaptureFixture) -> None:
    llm = FakeLLM(responder=_boom_502)
    deps, repo, _ = make(llm)
    repo.add(episode(1))
    s = base_settings().model_copy(update={"analysis_enabled": True})
    state = TickState()
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            await tick(deps, cfg(), s, state)
    logs = [r for r in caplog.records if "модель недоступна: http_502" in r.getMessage()]
    assert len(logs) == 1
    assert repo.build_calls == 3


async def test_analyze_refuses_when_analysis_enabled() -> None:
    llm = FakeLLM()
    _, repo, _ = make(llm)
    s = base_settings().model_copy(update={"analysis_enabled": True})
    code = await run(["analyze", "--budget", "1"], s, repo_factory=_fake_repo_factory(repo))
    assert code == 2
    assert llm.calls == 0


async def test_child_episode_waits_for_parent() -> None:
    llm = FakeLLM(responder=lambda req: answer())
    deps, repo, _ = make(llm)
    repo.add(episode(1, at=NOW - timedelta(days=40)))
    repo.add(episode(2, at=NOW - timedelta(days=10)), parent_id=1)
    repo.add(episode(3, at=NOW - timedelta(days=5)))
    for _ in range(3):
        await analyze_queue(deps, limit=10, concurrency=1)
    # родитель старше 30 дней поднят перед продолжением; E3 не обгоняет E2
    assert [r.episode_id for r in llm.requests] == [1, 2, 3]
    # поднятый родитель всё равно старый: пункты из него не ищем
    assert "Пункты: не искать" in llm.requests[0].user
    assert "Пункты: искать" in llm.requests[1].user


def _boom_404(req: LLMRequest) -> str | Exception:
    return LLMError("http_404")


async def test_broken_model_config_stops_after_three_same_4xx(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # опечатка в LLM_MODEL_ANALYSIS: 404 на каждый эпизод — не выжигаем всю очередь
    llm = FakeLLM(responder=_boom_404)
    deps, repo, _ = make(llm)
    for i in range(1, 7):
        repo.add(episode(i, at=NOW - timedelta(hours=i + 2), chat_id=i))
    state = TickState()
    counts = await analyze_queue(deps, limit=10, concurrency=1, state=state)
    assert llm.calls == 3
    assert counts["unavailable"] == 1 and counts["failed"] == 3
    assert state.unavailable_kind == "http_404"
    assert sum(1 for st in repo.status.values() if st == "closed") == 3


async def test_different_4xx_do_not_stop_queue() -> None:
    kinds = {1: "http_400", 2: "http_404", 3: "http_400", 4: "http_404"}
    llm = FakeLLM(responder=lambda req: LLMError(kinds[req.episode_id or 0]))
    deps, repo, _ = make(llm)
    for i in range(1, 5):
        repo.add(episode(i, at=NOW - timedelta(hours=10 - i), chat_id=i))
    counts = await analyze_queue(deps, limit=10, concurrency=1)
    assert llm.calls == 4
    assert counts["unavailable"] == 0 and counts["failed"] == 4


async def test_broken_model_config_logged_as_unavailable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = FakeLLM(responder=_boom_404)
    deps, repo, _ = make(llm)
    for i in range(1, 5):
        repo.add(episode(i, at=NOW - timedelta(hours=i + 2), chat_id=i))
    s = base_settings().model_copy(update={"analysis_enabled": True})
    with caplog.at_level(logging.WARNING):
        await tick(deps, cfg(), s, TickState())
    assert any("модель недоступна: http_404" in r.getMessage() for r in caplog.records)


async def test_skipped_does_not_reset_4xx_streak() -> None:
    llm = FakeLLM(responder=_boom_404)
    deps, repo, _ = make(llm)
    for i in range(1, 6):
        texts = ("ок",) if i == 2 else ("Пришлёшь договор завтра?", "Да, пришлю до обеда")
        repo.add(episode(i, texts=texts, at=NOW - timedelta(hours=10 - i), chat_id=i))
    counts = await analyze_queue(deps, limit=10, concurrency=1)
    # 404, пропуск без вызова модели, 404, 404 — стоп; пятый эпизод не тронут
    assert llm.calls == 3
    assert counts["skipped"] == 1 and counts["failed"] == 3 and counts["unavailable"] == 1
    assert repo.status[5] == "closed"


def _two_chats_three_each(repo: FakeProcessingRepo) -> None:
    for i in range(1, 7):
        repo.add(episode(i, at=NOW - timedelta(days=7 - i), chat_id=1 + i % 2))


async def test_one_off_analyze_repeats_batches_until_queue_empty() -> None:
    llm = FakeLLM(responder=lambda req: answer(), cost=Decimal("0.001"))
    deps, repo, _ = make(llm, run_cap=Decimal("1.5"))
    _two_chats_three_each(repo)
    counts = await analyze_until(deps, limit=100, concurrency=2)
    assert counts["analyzed"] == 6
    assert all(st == "analyzed" for st in repo.status.values())


async def test_one_off_analyze_stops_at_limit() -> None:
    llm = FakeLLM(responder=lambda req: answer(), cost=Decimal("0.001"))
    deps, repo, _ = make(llm, run_cap=Decimal("1.5"))
    _two_chats_three_each(repo)
    counts = await analyze_until(deps, limit=4, concurrency=2)
    assert counts["analyzed"] == 4 and llm.calls == 4


async def test_one_off_analyze_stops_on_budget() -> None:
    llm = FakeLLM(responder=lambda req: answer(), cost=Decimal("0.1"))
    deps, repo, _ = make(llm, run_cap=Decimal("0.2"))
    _two_chats_three_each(repo)
    counts = await analyze_until(deps, limit=100, concurrency=1)
    assert llm.calls == 2 and counts["budget"] == 1 and counts["analyzed"] == 2


async def test_one_off_analyze_stops_when_unavailable() -> None:
    llm = FakeLLM(responder=_boom_502)
    deps, repo, _ = make(llm, run_cap=Decimal("1.5"))
    _two_chats_three_each(repo)
    counts = await analyze_until(deps, limit=100, concurrency=1)
    assert llm.calls == 1 and counts["unavailable"] == 1
