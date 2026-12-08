from datetime import timedelta
from typing import Any

import pytest
from fakes import FakeAlerts, FakeLLM, FakeOps, make_item
from test_signals_job import Notifier, render
from test_worker import NOW, cfg, make

from diane.signals.job import SignalJob
from diane.worker.__main__ import TickState, tick

# NOW в test_worker — 12:00 UTC, 15:00 МСК: не тихие часы


async def test_tick_runs_signals_after_analysis() -> None:
    deps, repo, _ = make(FakeLLM())
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, NOW - timedelta(hours=1, minutes=30), [make_item(10, "request_to_me")])
    deps.signals = SignalJob(store, n, deps.settings, render)

    await tick(deps, cfg(), deps.settings)

    assert repo.build_calls == 1
    assert n.sent == ["сигнал сводка 1 [10]"]


async def test_tick_signals_failure_does_not_break_tick(caplog: pytest.LogCaptureFixture) -> None:
    deps, repo, _ = make(FakeLLM())
    store = FakeAlerts()

    async def broken(*a: Any, **kw: Any) -> Any:
        raise RuntimeError("пункт про Петю")

    store.fresh_candidates = broken  # type: ignore[method-assign]
    ops = FakeOps()
    deps.ops = ops  # type: ignore[assignment]
    deps.signals = SignalJob(store, Notifier(), deps.settings, render)
    state = TickState()

    for _ in range(3):
        await tick(deps, cfg(), deps.settings, state)  # не бросает

    assert repo.build_calls == 3
    assert "сигналы: RuntimeError" in caplog.text
    assert "Петю" not in caplog.text
    assert [i.key for i in ops.incidents] == ["signals_failed"]
