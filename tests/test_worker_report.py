import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeLLM, FakeReports, FakeSpendRepo, make_item, make_settings
from test_worker import cfg, make

from diane.llm.budget import Budget, BudgetedLLM
from diane.reports.build import ReportDeps
from diane.reports.daily import (
    RESEND_ATTEMPTS,
    DailyJob,
    ResendResult,
    report_step,
    resend_step,
    send_now,
)
from diane.reports.template import load_template
from diane.views import Keyboard
from diane.worker.__main__ import Stores, run, tick

MSK = ZoneInfo("Europe/Moscow")
SLOT = datetime(2026, 11, 14, 21, 0, tzinfo=MSK)
YESTERDAY = SLOT - timedelta(days=1)


class FakeNotifier:
    def __init__(self, fail: int = 0) -> None:
        self.sent: list[tuple[str, Keyboard | None]] = []
        self.fail = fail

    async def send_rich(self, text: str, keyboard: Keyboard | None = None) -> int | None:
        if self.fail:
            self.fail -= 1
            return None
        self.sent.append((text, keyboard))
        return 100 + len(self.sent)

    async def aclose(self) -> None:
        return None


def _job(reports: FakeReports, notifier: FakeNotifier, **kw: object) -> DailyJob:
    s = make_settings(**kw)
    spend = FakeSpendRepo(lambda: SLOT)
    budget = Budget(spend, Decimal("0.3"), Decimal("10"), Decimal("0.05"), MSK, lambda: SLOT)
    deps = ReportDeps(
        reports,
        BudgetedLLM(FakeLLM([]), budget, spend),
        s,
        load_template(Path("prompts/daily_report.yaml")),
    )
    return DailyJob(store=reports, build=deps, notifier=notifier, settings=s)


async def test_not_due_before_time() -> None:
    reports = FakeReports(new_items=[make_item(1)], last=YESTERDAY)
    n = FakeNotifier()
    assert await report_step(_job(reports, n), SLOT - timedelta(minutes=1)) is None
    assert n.sent == [] and reports.saved == []


async def test_report_sent_once_per_slot() -> None:
    reports = FakeReports(new_items=[make_item(1)], last=YESTERDAY)
    n = FakeNotifier()
    job = _job(reports, n)
    assert await report_step(job, SLOT + timedelta(minutes=1)) == "sent"
    assert await report_step(job, SLOT + timedelta(minutes=2)) is None
    assert len(n.sent) == 1
    assert reports.sent == {1: 101}
    text, keyboard = n.sent[0]
    assert "пункт 1" in text and keyboard is not None


async def test_window_from_last_report() -> None:
    last = YESTERDAY - timedelta(days=2)  # worker стоял два дня
    reports = FakeReports(new_items=[make_item(1)], last=last)
    await report_step(_job(reports, FakeNotifier()), SLOT + timedelta(hours=5))
    saved = reports.saved[0]
    assert (saved["kind"], saved["start"], saved["end"]) == ("daily", last, SLOT)


async def test_empty_day_not_sent_when_disabled() -> None:
    reports = FakeReports(last=YESTERDAY)
    n = FakeNotifier()
    job = _job(reports, n, report_send_empty=False)
    assert await report_step(job, SLOT + timedelta(minutes=1)) == "skipped_empty"
    assert n.sent == [] and len(reports.saved) == 1  # окно сдвинуто
    assert reports.sent == {1: None}
    assert await report_step(job, SLOT + timedelta(minutes=2)) is None


async def test_empty_day_sent_by_default() -> None:
    reports = FakeReports(last=YESTERDAY)
    n = FakeNotifier()
    assert await report_step(_job(reports, n), SLOT + timedelta(minutes=1)) == "sent"
    assert "ничего важного" in n.sent[0][0]


async def test_send_failure_retried_with_backoff() -> None:
    reports = FakeReports(new_items=[make_item(1)], last=YESTERDAY)
    n = FakeNotifier(fail=1)
    job = _job(reports, n)
    t0 = SLOT + timedelta(minutes=1)
    assert await report_step(job, t0) == "built_unsent"
    assert reports.attempts == {1: 1}
    assert await resend_step(job, t0 + timedelta(minutes=2)) == ResendResult()  # рано
    assert await resend_step(job, t0 + timedelta(minutes=10)) == ResendResult(sent=1)
    assert reports.sent == {1: 101}
    assert await resend_step(job, t0 + timedelta(minutes=30)) == ResendResult()


async def test_resend_gives_up_after_all_delays() -> None:
    reports = FakeReports(new_items=[make_item(1)], last=YESTERDAY)
    n = FakeNotifier(fail=100)
    job = _job(reports, n)
    t = SLOT + timedelta(minutes=1)
    await report_step(job, t)
    results = []
    for _ in range(40):
        t += timedelta(minutes=30)
        results.append(await resend_step(job, t))
    assert reports.attempts == {1: RESEND_ATTEMPTS}
    assert sum(r.gave_up for r in results) == 1
    assert t - (SLOT + timedelta(minutes=1)) < timedelta(hours=24)


async def test_mark_sent_failure_is_not_build_failure(caplog: pytest.LogCaptureFixture) -> None:
    class Flaky(FakeReports):
        async def mark_sent(self, report_id: int, message_id: int | None) -> None:
            raise RuntimeError("db down")

    reports = Flaky(new_items=[make_item(1)], last=YESTERDAY)
    n = FakeNotifier()
    assert await report_step(_job(reports, n), SLOT + timedelta(minutes=1)) == "built_unsent"
    assert len(n.sent) == 1
    assert "сбой при отметке отправки, RuntimeError" in caplog.text


async def test_send_now_moves_window(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    reports = FakeReports(new_items=[make_item(1)], last=YESTERDAY)
    n = FakeNotifier()
    now = SLOT - timedelta(hours=3)
    built = await send_now(_job(reports, n), now)
    assert built.rendered.item_ids == [1]
    assert (reports.saved[0]["start"], reports.saved[0]["end"]) == (YESTERDAY, now)
    assert len(n.sent) == 1
    assert "пункт 1" not in caplog.text


async def test_utc_clock() -> None:
    reports = FakeReports(new_items=[make_item(1)], last=YESTERDAY)
    now = datetime(2026, 11, 14, 18, 1, tzinfo=UTC)
    assert await report_step(_job(reports, FakeNotifier()), now) == "sent"


# --- тик worker и команда report ---


class FakeWaker:
    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    async def wake_snoozed(self, now: datetime) -> int:
        self.calls += 1
        if self.fail:
            raise RuntimeError("секрет в тексте ошибки")
        return 2


class BrokenReports(FakeReports):
    async def episodes(self, *a: Any, **kw: Any) -> Any:
        raise RuntimeError("пункт про Петю")


async def test_tick_runs_daily_steps() -> None:
    deps, repo, _ = make(FakeLLM())
    reports = FakeReports(new_items=[make_item(1)], last=YESTERDAY)
    n = FakeNotifier()
    waker = FakeWaker()
    deps.items = waker
    deps.daily = _job(reports, n)
    deps.clock = lambda: SLOT + timedelta(minutes=1)
    await tick(deps, cfg(), deps.settings)
    assert waker.calls == 1 and len(n.sent) == 1
    assert repo.build_calls == 1


async def test_report_failure_does_not_break_tick(caplog: pytest.LogCaptureFixture) -> None:
    deps, repo, _ = make(FakeLLM())
    deps.items = FakeWaker(fail=True)
    deps.daily = _job(BrokenReports(last=YESTERDAY), FakeNotifier())
    deps.clock = lambda: SLOT + timedelta(minutes=1)
    await tick(deps, cfg(), deps.settings)  # не бросает
    assert repo.build_calls == 1
    assert "итог дня не собран: RuntimeError" in caplog.text
    assert "Петю" not in caplog.text and "секрет" not in caplog.text


async def test_cli_report_prints_counts(capsys: pytest.CaptureFixture[str]) -> None:
    reports = FakeReports(new_items=[make_item(1), make_item(2)], last=YESTERDAY)
    n = FakeNotifier()

    @asynccontextmanager
    async def stores(settings: Any) -> Any:
        yield Stores(
            processing=None,
            items=None,
            reports=reports,
            ops=None,
            people=None,
            search=None,
            agent=None,
        )  # type: ignore[arg-type]

    code = await run(
        ["report"],
        make_settings(),
        stores_factory=stores,
        clock=lambda: SLOT - timedelta(hours=1),
        client_factory=lambda s: None,
        notifier_factory=lambda s: n,  # type: ignore[arg-type,return-value]
    )
    assert code == 0
    assert "items=2" in capsys.readouterr().out
    assert len(n.sent) == 1


async def test_cli_report_needs_owner(capsys: pytest.CaptureFixture[str]) -> None:
    @asynccontextmanager
    async def stores(settings: Any) -> Any:
        yield Stores(
            processing=None,
            items=None,
            reports=FakeReports(),
            ops=None,
            people=None,
            search=None,
            agent=None,
        )  # type: ignore[arg-type]

    code = await run(["report"], make_settings(), stores_factory=stores)
    assert code == 1
    assert "OWNER_TELEGRAM_ID" in capsys.readouterr().err


async def test_tick_beats_and_watches() -> None:
    from fakes import FakeOps

    from diane.ops.health import watches_for

    deps, _, _ = make(FakeLLM())
    ops = FakeOps({"reader": SLOT - timedelta(minutes=30)})
    n = FakeNotifier()
    deps.ops = ops  # type: ignore[assignment]
    deps.alerts = n
    deps.watches = watches_for("worker", deps.settings)
    deps.clock = lambda: SLOT - timedelta(minutes=1)
    await tick(deps, cfg(), deps.settings)
    assert ops.beats["worker"] == SLOT - timedelta(minutes=1)
    assert [i.key for i in ops.incidents] == ["reader_down"]
    assert n.sent[0][0].startswith("⚠️ reader не на связи")


async def test_report_failure_opens_incident_and_waits() -> None:
    from fakes import FakeOps

    from diane.worker.__main__ import TickState

    deps, _, _ = make(FakeLLM())
    ops = FakeOps()
    reports = BrokenReports(last=YESTERDAY)
    calls = 0
    orig = reports.episodes

    async def counting(*a: Any, **kw: Any) -> Any:
        nonlocal calls
        calls += 1
        return await orig(*a, **kw)

    reports.episodes = counting  # type: ignore[method-assign]
    deps.ops = ops  # type: ignore[assignment]
    deps.alerts = FakeNotifier()
    deps.daily = _job(reports, FakeNotifier())
    state = TickState()
    for minute in (1, 2, 5, 12):
        deps.clock = lambda m=minute: SLOT + timedelta(minutes=m)  # type: ignore[misc]
        await tick(deps, cfg(), deps.settings, state)
    assert calls == 2  # 21:01 и 21:12: между попытками 10 минут
    assert [i.key for i in ops.incidents] == ["daily_report_failed"]
    assert ops.incidents[0].detail == "RuntimeError"
    sent = deps.alerts.sent  # type: ignore[union-attr]
    assert sent[0][0] == "⚠️ итог дня не собран: RuntimeError. Пробую ещё раз."


async def test_tick_failures_open_incident() -> None:
    from fakes import FakeOps

    from diane.worker.__main__ import TickState

    deps, repo, _ = make(FakeLLM())
    ops = FakeOps()

    async def broken(*a: Any, **kw: Any) -> Any:
        raise RuntimeError("x")

    repo.chats_with_unassigned = broken  # type: ignore[method-assign]
    deps.ops = ops  # type: ignore[assignment]
    state = TickState()
    for _ in range(3):
        await tick(deps, cfg(), deps.settings, state)
    assert [i.key for i in ops.incidents] == ["worker_tick_failed"]


async def test_unsent_report_gives_up_and_alerts() -> None:
    from fakes import FakeOps

    from diane.worker.__main__ import TickState

    deps, _, _ = make(FakeLLM())
    ops = FakeOps()
    reports = FakeReports(new_items=[make_item(1)], last=YESTERDAY)
    deps.ops = ops  # type: ignore[assignment]
    deps.daily = _job(reports, FakeNotifier(fail=100))
    state = TickState()
    t = SLOT + timedelta(minutes=1)
    for _ in range(40):
        deps.clock = lambda t=t: t  # type: ignore[misc]
        await tick(deps, cfg(), deps.settings, state)
        t += timedelta(minutes=30)
    assert "daily_report_unsent" in [i.key for i in ops.incidents]
    assert "daily_report_failed" not in [i.key for i in ops.incidents]
