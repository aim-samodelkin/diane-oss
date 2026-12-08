from datetime import UTC, datetime, timedelta

import pytest
from fakes import FakeAlerts, make_item, make_settings

from diane.notify import Delivery
from diane.signals.job import SignalJob, signals_step
from diane.views import Keyboard, SignalView

# 15.11.2026: 12:00 UTC = 15:00 МСК (день), 23:00 UTC 14.11 = 02:00 МСК (ночь)
DAY = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
NIGHT = datetime(2026, 11, 14, 23, 0, tzinfo=UTC)
MORNING = datetime(2026, 11, 15, 5, 0, tzinfo=UTC)  # 08:00 МСК
H = timedelta(hours=1)


class Notifier:
    """`fail` раз — временный сбой (сеть, 5xx, 429); текст с `reject` Telegram не примет."""

    def __init__(self, fail: int = 0, reject: str | None = None) -> None:
        self.sent: list[str] = []
        self.fail = fail
        self.reject = reject
        self.calls = 0

    async def send_checked(self, text: str, keyboard: Keyboard | None = None) -> Delivery:
        self.calls += 1
        if self.fail:
            self.fail -= 1
            return Delivery(False, None, False)
        if self.reject is not None and self.reject in text:
            return Delivery(False, None, True)
        self.sent.append(text)
        return Delivery(True, 500 + len(self.sent), False)


def render(v: SignalView, now: datetime) -> tuple[str, Keyboard]:
    return f"сигнал {v.summary} {[i.id for i in v.items]}", []


def job(store: FakeAlerts, notifier: Notifier, **kw: object) -> SignalJob:
    return SignalJob(store, notifier, make_settings(**kw), render)


async def test_daytime_fresh_signal_sent_immediately() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, DAY - 1.5 * H, [make_item(10, "request_to_me")])

    counts = await signals_step(job(store, n), DAY)

    assert counts["created"] == 1 and counts["sent"] == 1
    assert n.sent == ["сигнал сводка 1 [10]"]
    row = store.by_episode(1)
    assert (row.status, row.message_id, row.sent_at) == ("sent", 501, DAY)


async def test_old_episode_is_not_a_signal() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, DAY - 3 * H - timedelta(minutes=1), [make_item(10)])
    store.add_episode(2, DAY - 20 * 24 * H, [make_item(11)])  # загруженная история

    counts = await signals_step(job(store, n), DAY)

    assert counts["created"] == 0 and n.sent == [] and store.rows == {}


async def test_max_age_from_config() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, DAY - 5 * H, [make_item(10)])
    await signals_step(job(store, n, signal_max_age_hours=6), DAY)
    assert len(n.sent) == 1


async def test_quiet_hours_hold_then_morning_batch() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, NIGHT - 2 * H, [make_item(10)])
    store.add_episode(2, NIGHT - H, [make_item(11)])
    j = job(store, n)

    counts = await signals_step(j, NIGHT)
    assert counts["created"] == 2 and counts["held"] == 2 and n.sent == []
    assert {r.status for r in store.rows.values()} == {"pending"}

    store.add_episode(3, MORNING - 5 * H, [make_item(12)])  # 03:00 МСК, к утру не свежий
    counts = await signals_step(j, MORNING - timedelta(minutes=1))  # 07:59 МСК
    assert n.sent == [] and counts["held"] == 2

    counts = await signals_step(j, MORNING)
    assert counts["sent"] == 2
    assert n.sent == ["сигнал сводка 1 [10]", "сигнал сводка 2 [11]"]


async def test_daily_limit_over_limit_and_next_day() -> None:
    store, n = FakeAlerts(), Notifier()
    j = job(store, n)
    for e in range(1, 7):
        store.add_episode(e, DAY - 2 * H + e * timedelta(minutes=1), [make_item(e * 10)])

    counts = await signals_step(j, DAY)

    assert counts["sent"] == 5 and counts["over_limit"] == 1
    assert store.by_episode(6).status == "over_limit"

    later = DAY + 2 * H
    store.add_episode(7, later - 1.5 * H, [make_item(70)])
    assert (await signals_step(j, later))["over_limit"] == 1

    tomorrow = DAY + 24 * H
    store.add_episode(8, tomorrow - 1.5 * H, [make_item(80)])
    assert (await signals_step(j, tomorrow))["sent"] == 1


async def test_morning_batch_counts_against_new_day_limit() -> None:
    store, n = FakeAlerts(), Notifier()
    j = job(store, n, signal_daily_limit=2)
    for e in range(1, 4):
        store.add_episode(e, NIGHT - e * timedelta(minutes=10), [make_item(e * 10)])
    await signals_step(j, NIGHT)

    counts = await signals_step(j, MORNING)

    assert counts["sent"] == 2 and counts["over_limit"] == 1


async def test_limit_zero_sends_nothing() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, DAY - 1.5 * H, [make_item(10)])
    counts = await signals_step(job(store, n, signal_daily_limit=0), DAY)
    assert counts["over_limit"] == 1 and n.sent == []


async def test_episode_signaled_once() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, DAY - 1.5 * H, [make_item(10)])
    j = job(store, n)
    await signals_step(j, DAY)
    await signals_step(j, DAY + timedelta(minutes=1))
    assert len(n.sent) == 1 and len(store.rows) == 1


async def test_item_already_signaled_is_duplicate() -> None:
    store, n = FakeAlerts(), Notifier()
    j = job(store, n)
    item = make_item(10, "request_to_me")
    store.add_episode(1, DAY - 2.5 * H, [item])
    await signals_step(j, DAY)
    store.add_episode(2, DAY - 1.5 * H, [item])  # тот же пункт упомянут снова

    counts = await signals_step(j, DAY + timedelta(minutes=1))

    assert counts["duplicate"] == 1 and len(n.sent) == 1
    assert store.by_episode(2).status == "duplicate"


async def test_partial_items_keep_only_new_and_main_first() -> None:
    store, n = FakeAlerts(), Notifier()
    j = job(store, n)
    store.add_episode(1, DAY - 2.5 * H, [make_item(10)])
    await signals_step(j, DAY)
    store.add_episode(
        2,
        DAY - 1.5 * H,
        [make_item(10), make_item(20, "decision"), make_item(30, "question_to_me")],
    )

    await signals_step(j, DAY + timedelta(minutes=1))

    assert store.by_episode(2).item_ids == [30, 20]
    assert n.sent[-1] == "сигнал сводка 2 [30, 20]"


async def test_episode_without_items_signaled() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, DAY - 1.5 * H, [])
    assert (await signals_step(job(store, n), DAY))["sent"] == 1


async def test_pending_with_closed_items_dropped() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, NIGHT - H, [make_item(10), make_item(11)])
    j = job(store, n)
    await signals_step(j, NIGHT)
    store.close_item(10, "done")
    store.close_item(11, "snoozed")

    counts = await signals_step(j, MORNING)

    assert counts["dropped"] == 1 and n.sent == []
    assert store.by_episode(1).status == "dropped"


async def test_pending_too_old_expired() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, NIGHT - 2 * H, [make_item(10)])
    j = job(store, n, signal_pending_max_hours=6)
    await signals_step(j, NIGHT)

    counts = await signals_step(j, MORNING)  # эпизоду 8 ч

    assert counts["expired"] == 1 and n.sent == []
    assert store.by_episode(1).status == "expired"


async def test_send_failure_retries_without_burning_signal() -> None:
    store, n = FakeAlerts(), Notifier(fail=60)  # Telegram недоступен час
    store.add_episode(1, DAY - 1.6 * H, [make_item(10)])
    store.add_episode(2, DAY - 1.5 * H, [make_item(20)])
    j = job(store, n)

    for minute in range(60):
        counts = await signals_step(j, DAY + timedelta(minutes=minute))
        assert counts["sent"] == 0 and counts["failed"] == 0
    assert n.calls == 60  # после временного сбоя в тике остальные не шлём
    assert store.by_episode(1).attempts == 0
    assert {r.status for r in store.rows.values()} == {"pending"}

    counts = await signals_step(j, DAY + H)
    assert counts["sent"] == 2


async def test_rejected_message_fails_after_attempts_others_go() -> None:
    store, n = FakeAlerts(), Notifier(reject="сводка 1")
    store.add_episode(1, DAY - 1.6 * H, [make_item(10)])
    store.add_episode(2, DAY - 1.5 * H, [make_item(20)])
    j = job(store, n)

    counts = await signals_step(j, DAY)
    assert counts["sent"] == 1 and store.by_episode(2).status == "sent"
    await signals_step(j, DAY + timedelta(minutes=1))
    counts = await signals_step(j, DAY + timedelta(minutes=2))
    assert counts["failed"] == 1 and store.by_episode(1).status == "failed"


async def test_render_error_counts_attempt_and_queue_moves(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, DAY - 1.6 * H, [make_item(10)])
    store.add_episode(2, DAY - 1.5 * H, [make_item(20)])

    def broken(v: SignalView, now: datetime) -> tuple[str, Keyboard]:
        if v.items[0].id == 10:
            raise ValueError("пункт про Петю")
        return render(v, now)

    j = SignalJob(store, n, make_settings(), broken)
    counts = await signals_step(j, DAY)

    assert counts["sent"] == 1 and store.by_episode(1).attempts == 1
    assert "Петю" not in caplog.text


async def test_closed_main_item_removed_before_send() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, NIGHT - H, [make_item(10, "request_to_me"), make_item(11)])
    j = job(store, n)
    await signals_step(j, NIGHT)
    store.close_item(10, "done")

    await signals_step(j, MORNING)

    assert store.by_episode(1).item_ids == [11]
    assert n.sent == ["сигнал сводка 1 [11]"]


async def test_own_item_before_reseen_of_same_type() -> None:
    store, n = FakeAlerts(), Notifier()
    old = make_item(3, "request_to_me")
    store.items[old.id] = old
    store.add_episode(1, DAY - 1.5 * H, [make_item(10, "request_to_me")], reseen=[old])

    await signals_step(job(store, n), DAY)

    assert store.by_episode(1).item_ids == [10, 3]


async def test_closed_items_dropped_even_over_limit() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, NIGHT - H, [make_item(10)])
    j = job(store, n, signal_daily_limit=0)
    await signals_step(j, NIGHT)
    store.close_item(10)
    assert (await signals_step(j, MORNING))["dropped"] == 1


async def test_signals_disabled_does_nothing() -> None:
    store, n = FakeAlerts(), Notifier()
    store.add_episode(1, DAY - 1.5 * H, [make_item(10)])
    counts = await signals_step(job(store, n, signals_enabled=False), DAY)
    assert sum(counts.values()) == 0 and store.rows == {}
