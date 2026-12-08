import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from fakes import FakeLLM, FakeReports, FakeSpendRepo, make_item, make_settings

from diane.llm.budget import Budget, BudgetedLLM
from diane.reports.build import ReportDeps, build_report
from diane.reports.template import load_template
from diane.views import EpisodeBrief

END = datetime(2026, 11, 14, 18, 0, tzinfo=UTC)  # 21:00 MSK
START = END - timedelta(hours=24)


def _deps(reports: FakeReports, fake: FakeLLM) -> ReportDeps:
    spend = FakeSpendRepo(lambda: END)
    tz = ZoneInfo("Europe/Moscow")
    budget = Budget(spend, Decimal("0.3"), Decimal("10"), Decimal("0.05"), tz, lambda: END)
    template = load_template(Path("prompts/daily_report.yaml"))
    return ReportDeps(reports, BudgetedLLM(fake, budget, spend), make_settings(), template)


async def test_build_passes_window_and_settings() -> None:
    reports = FakeReports(
        episodes=[EpisodeBrief(7, "Петя", 3, "поставка", "срок")],
        new_items=[make_item(1)],
        open_count=5,
    )
    fake = FakeLLM([json.dumps({"items": [{"episode_id": 7, "text": "Петя — поставка"}]})])
    built = await build_report("daily", START, END, _deps(reports, fake))
    assert reports.calls["episodes"] == (START, END, START - timedelta(hours=48), 1, 40)
    assert reports.calls["stale_items"] == (date(2026, 11, 14), START, END, 10)
    assert "Петя — поставка" in built.rendered.text
    assert built.rendered.item_ids == [1]
    assert built.model is not None and built.cost == Decimal("0.001") and built.episodes == 1
    assert not built.empty


async def test_empty_window() -> None:
    built = await build_report("daily", START, END, _deps(FakeReports(), FakeLLM([])))
    assert built.empty and built.model is None and built.cost == 0
