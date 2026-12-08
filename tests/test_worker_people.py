"""Шаги worker этапа 5: пересчёт статистики, недельная сводка, карточки."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fakes import FakeOps, FakePeople, make_settings

from diane.people.jobs import STATS_JOB, stats_step
from diane.people.stats import Msg
from diane.worker.__main__ import TickState, WorkerDeps, people_steps

MSK = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=MSK)


def _rows() -> dict[int, list[Msg]]:
    many = [Msg(NOW - timedelta(days=i % 200, hours=i % 7), i % 2 == 0) for i in range(120)]
    return {500: many, 501: [Msg(NOW - timedelta(days=3), False)]}


async def test_stats_step_computes_and_ranks() -> None:
    people = FakePeople(_rows())
    result = await stats_step(people, make_settings(people_top_n=1), NOW)
    assert result == (2, 1)
    saved = people.saved[0]
    assert saved[500][1:] == (1, True) and saved[501][1:] == (2, False)
    assert saved[500][0].msgs_365d == 120
    assert people.runs[STATS_JOB] == datetime(2026, 11, 14, 4, 0, tzinfo=MSK)


async def test_stats_step_runs_once_per_day() -> None:
    people = FakePeople(_rows())
    s = make_settings()
    assert await stats_step(people, s, NOW) is not None
    assert await stats_step(people, s, NOW + timedelta(hours=1)) is None
    assert await stats_step(people, s, NOW + timedelta(days=1)) is not None
    assert len(people.saved) == 2


def _deps(people: FakePeople, ops: FakeOps, now: list[datetime]) -> WorkerDeps:
    return WorkerDeps(
        repo=None,  # type: ignore[arg-type]
        llm=None,  # type: ignore[arg-type]
        settings=make_settings(),
        clock=lambda: now[0],
        ops=ops,  # type: ignore[arg-type]
        people=people,  # type: ignore[arg-type]
    )


async def test_stats_step_failure_opens_incident_and_backs_off() -> None:
    people, ops = FakePeople(_rows()), FakeOps({})
    people.fail = 1
    now = [NOW]
    deps, state = _deps(people, ops, now), TickState()
    await people_steps(deps, state)
    assert [i.key for i in ops.incidents] == ["people_stats_failed"]
    await people_steps(deps, state)  # сразу не повторяем
    assert people.saved == []
    now[0] = NOW + timedelta(minutes=11)
    await people_steps(deps, state)
    assert len(people.saved) == 1
    assert ops.incidents[0].resolved_at is not None


async def test_people_stats_command_prints_numbers(capsys: object) -> None:
    from contextlib import asynccontextmanager

    from diane.worker.__main__ import Stores, run

    people = FakePeople(_rows())

    @asynccontextmanager
    async def stores(_s: object):  # type: ignore[no-untyped-def]
        yield Stores(
            processing=None,
            items=None,
            reports=None,
            ops=None,
            people=people,
            search=None,
            agent=None,
        )  # type: ignore[arg-type]

    code = await run(["people-stats"], make_settings(), stores_factory=stores, clock=lambda: NOW)
    assert code == 0
    assert capsys.readouterr().out.strip() == "people=2 important=1"  # type: ignore[attr-defined]


# --- недельная сводка ---

from pathlib import Path  # noqa: E402

from fakes import FakeReports  # noqa: E402
from test_weekly import person  # noqa: E402
from test_worker_report import FakeNotifier, _job  # noqa: E402

from diane.people.jobs import WEEKLY_JOB, WeeklyJob, send_weekly, weekly_step  # noqa: E402
from diane.people.weekly import load_weekly_template  # noqa: E402
from diane.reports.daily import resend_step  # noqa: E402

SUNDAY = datetime(2026, 11, 15, 20, 0, tzinfo=MSK)


def _weekly(people: FakePeople, reports: FakeReports, n: FakeNotifier) -> WeeklyJob:
    return WeeklyJob(
        store=people,  # type: ignore[arg-type]
        reports=reports,
        notifier=n,
        settings=make_settings(),
        template=load_weekly_template(Path("prompts/weekly_report.yaml")),
    )


def _people_for_weekly() -> FakePeople:
    people = FakePeople(_rows())
    people.person_list = [
        person(1, median_gap_days=2.0, last_contact_at=SUNDAY - timedelta(days=20))
    ]
    people.counts = (5, 2)
    people.runs[WEEKLY_JOB] = SUNDAY - timedelta(days=7)
    return people


async def test_weekly_sent_once_per_slot() -> None:
    people, reports, n = _people_for_weekly(), FakeReports(), FakeNotifier()
    job = _weekly(people, reports, n)
    assert await weekly_step(job, SUNDAY - timedelta(minutes=1)) is None
    assert await weekly_step(job, SUNDAY + timedelta(minutes=1)) == "sent"
    assert await weekly_step(job, SUNDAY + timedelta(minutes=2)) is None
    assert len(n.sent) == 1 and n.sent[0][1] is None
    assert "Человек 1 — 20 дн." in n.sent[0][0]
    assert "открыто 5, просрочено 2" in n.sent[0][0]
    assert reports.saved[0]["kind"] == "weekly"
    assert people.runs[WEEKLY_JOB] == SUNDAY
    assert len(people.saved) == 1  # статистику пересчитали перед сводкой


async def test_weekly_after_downtime_once() -> None:
    people, reports, n = _people_for_weekly(), FakeReports(), FakeNotifier()
    job = _weekly(people, reports, n)
    monday = SUNDAY + timedelta(hours=8)
    assert await weekly_step(job, monday) == "sent"
    assert await weekly_step(job, monday + timedelta(minutes=1)) is None


async def test_weekly_unsent_is_resent() -> None:
    people, reports, n = _people_for_weekly(), FakeReports(), FakeNotifier(fail=1)
    job = _weekly(people, reports, n)
    t0 = SUNDAY + timedelta(minutes=1)
    assert await weekly_step(job, t0) == "built_unsent"
    assert await weekly_step(job, t0 + timedelta(minutes=1)) is None  # слот уже собран
    daily = _job(reports, n)
    result = await resend_step(daily, t0 + timedelta(minutes=10))
    assert result.sent == 1 and len(n.sent) == 1


async def test_send_weekly_manual_keeps_slot() -> None:
    people, reports, n = _people_for_weekly(), FakeReports(), FakeNotifier()
    job = _weekly(people, reports, n)
    saturday = SUNDAY - timedelta(days=1)
    result = await send_weekly(job, saturday)
    assert result.sent and result.stale == 1
    assert people.runs[WEEKLY_JOB] == SUNDAY - timedelta(days=7)
    assert await weekly_step(job, SUNDAY + timedelta(minutes=1)) == "sent"


async def test_weekly_command(capsys: object) -> None:
    from contextlib import asynccontextmanager

    from diane.worker.__main__ import Stores, run

    people, reports, n = _people_for_weekly(), FakeReports(), FakeNotifier()

    @asynccontextmanager
    async def stores(_s: object):  # type: ignore[no-untyped-def]
        yield Stores(
            processing=None,
            items=None,
            reports=reports,
            ops=None,
            people=people,
            search=None,
            agent=None,
        )  # type: ignore[arg-type]

    code = await run(
        ["weekly"],
        make_settings(),
        stores_factory=stores,
        clock=lambda: SUNDAY - timedelta(days=1),
        notifier_factory=lambda _s: n,  # type: ignore[arg-type,return-value]
    )
    assert code == 0
    assert capsys.readouterr().out.strip() == "sent=1 stale=1 dropped=0 unanswered=0"  # type: ignore[attr-defined]
    assert people.runs[WEEKLY_JOB] == SUNDAY - timedelta(days=7)


# --- карточки ---

from decimal import Decimal  # noqa: E402

from fakes import FakeLLM, FakeSpendRepo  # noqa: E402
from test_memory import answer, target  # noqa: E402

from diane.llm.budget import Budget, BudgetedLLM  # noqa: E402
from diane.people.jobs import MEMORY_JOB, memory_step  # noqa: E402


def _llm(fake: FakeLLM) -> BudgetedLLM:
    spend = FakeSpendRepo(lambda: NOW)
    budget = Budget(spend, Decimal("0.3"), Decimal("10"), Decimal("0.05"), MSK, lambda: NOW)
    return BudgetedLLM(fake, budget, spend)


async def test_memory_step_once_per_day() -> None:
    people = FakePeople()
    people.targets = [target(500)]
    fake = FakeLLM(responder=lambda _req: answer())
    s = make_settings(analysis_enabled=True)
    assert await memory_step(people, _llm(fake), s, NOW) == {
        "updated": 1, "failed": 0, "budget": 0, "unavailable": 0,
    }  # fmt: skip
    assert people.runs[MEMORY_JOB] == datetime(2026, 11, 14, 5, 0, tzinfo=MSK)
    assert await memory_step(people, _llm(fake), s, NOW + timedelta(hours=1)) is None
    assert fake.calls == 1


async def test_memory_step_needs_analysis_enabled() -> None:
    people = FakePeople()
    people.targets = [target(500)]
    fake = FakeLLM([])
    deps = WorkerDeps(
        repo=None,  # type: ignore[arg-type]
        llm=_llm(fake),
        settings=make_settings(analysis_enabled=False),
        clock=lambda: NOW,
        people=people,  # type: ignore[arg-type]
    )
    await people_steps(deps, TickState())
    assert fake.calls == 0 and MEMORY_JOB not in people.runs
    deps.settings = make_settings(analysis_enabled=True)
    fake.responder = lambda _req: answer()
    await people_steps(deps, TickState())
    assert fake.calls == 1 and len(people.cards) == 1
