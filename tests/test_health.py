from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fakes import FakeOps, make_settings

from diane.ops.health import (
    TaskAlarm,
    Transition,
    Watch,
    decide,
    incident_text,
    monitor_step,
    watches_for,
)
from diane.storage.ops import Incident

MSK = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 11, 14, 11, 14, tzinfo=UTC)  # 14:14 MSK
READER = Watch("reader_down", "reader", timedelta(minutes=10))


def _inc(key: str, opened: datetime, resolved: datetime | None = None, **kw: object) -> Incident:
    base = dict(
        id=1,
        key=key,
        opened_at=opened,
        resolved_at=resolved,
        detail=None,
        notified=False,
        resolved_notified=False,
    )
    base.update(kw)
    return Incident(**base)  # type: ignore[arg-type]


class Notifier:
    def __init__(self, fail: int = 0) -> None:
        self.sent: list[str] = []
        self.fail = fail

    async def send_rich(self, text: str, keyboard: object = None) -> int | None:
        if self.fail:
            self.fail -= 1
            return None
        self.sent.append(text)
        return 1


def test_stale_heartbeat_opens_incident() -> None:
    beats = {"reader": NOW - timedelta(minutes=11)}
    assert decide(NOW, beats, set(), [READER]) == [Transition("reader_down", "open")]


def test_fresh_heartbeat_resolves() -> None:
    beats = {"reader": NOW - timedelta(minutes=1)}
    assert decide(NOW, beats, {"reader_down"}, [READER]) == [Transition("reader_down", "resolve")]
    assert decide(NOW, beats, set(), [READER]) == []


def test_no_heartbeat_ever_no_alert() -> None:
    assert decide(NOW, {}, set(), [READER]) == []


def test_open_incident_not_reopened() -> None:
    beats = {"reader": NOW - timedelta(minutes=30)}
    assert decide(NOW, beats, {"reader_down"}, [READER]) == []


def test_watches() -> None:
    s = make_settings(s3_bucket="backups")
    w = {x.key: x for x in watches_for("worker", s)}
    assert set(w) == {"reader_down", "bot_down", "backup_stale"}
    assert w["backup_stale"].stale == timedelta(hours=26)
    assert w["reader_down"].stale == timedelta(minutes=10)
    assert [x.key for x in watches_for("bot", s)] == ["worker_down"]


def test_worker_without_backup_skips_backup_alert() -> None:
    assert "backup_stale" not in {watch.key for watch in watches_for("worker", make_settings())}


def test_incident_texts() -> None:
    opened = NOW - timedelta(minutes=12)  # 14:02 MSK
    t = incident_text(_inc("reader_down", opened), NOW, MSK)
    assert t == "⚠️ reader не на связи с 14:02 (12 мин)"
    done = _inc("reader_down", opened, resolved=opened + timedelta(minutes=25))
    assert incident_text(done, NOW, MSK) == "✅ reader снова на связи, простой 25 мин"
    long = _inc("bot_down", opened, resolved=opened + timedelta(hours=2, minutes=5))
    assert "2 ч 5 мин" in incident_text(long, NOW, MSK)
    yesterday = _inc("worker_down", NOW - timedelta(days=1))
    assert "с 13.11 14:14" in incident_text(yesterday, NOW, MSK)
    rep = _inc("daily_report_failed", NOW, detail="RuntimeError")
    assert incident_text(rep, NOW, MSK) == "⚠️ итог дня не собран: RuntimeError. Пробую ещё раз."


async def test_monitor_sends_once_per_incident() -> None:
    ops = FakeOps({"reader": NOW - timedelta(minutes=12)})
    n = Notifier()
    for k in range(3):
        await monitor_step(ops, n, [READER], NOW + timedelta(minutes=k), MSK)  # type: ignore[arg-type]
    assert n.sent == ["⚠️ reader не на связи с 14:02 (12 мин)"]
    ops.beats["reader"] = NOW + timedelta(minutes=20)
    await monitor_step(ops, n, [READER], NOW + timedelta(minutes=21), MSK)  # type: ignore[arg-type]
    assert n.sent[-1] == "✅ reader снова на связи, простой 32 мин"
    await monitor_step(ops, n, [READER], NOW + timedelta(minutes=22), MSK)  # type: ignore[arg-type]
    assert len(n.sent) == 2


async def test_monitor_retries_unsent() -> None:
    ops = FakeOps({"reader": NOW - timedelta(minutes=12)})
    n = Notifier(fail=1)
    await monitor_step(ops, n, [READER], NOW, MSK)  # type: ignore[arg-type]
    assert n.sent == []
    await monitor_step(ops, n, [READER], NOW + timedelta(minutes=1), MSK)  # type: ignore[arg-type]
    assert len(n.sent) == 1


async def test_short_outage_sends_only_recovery() -> None:
    ops = FakeOps()
    ops.incidents.append(
        _inc("reader_down", NOW - timedelta(minutes=15), resolved=NOW - timedelta(minutes=1))
    )
    n = Notifier()
    await monitor_step(ops, n, [READER], NOW, MSK)  # type: ignore[arg-type]
    assert n.sent == ["✅ reader снова на связи, простой 14 мин"]


async def test_tick_failures_alert_after_three() -> None:
    ops = FakeOps()
    n = Notifier()
    alarm = TaskAlarm("worker_tick_failed", threshold=3)
    for k in range(2):
        await alarm.failed(ops, NOW + timedelta(minutes=k), "RuntimeError")  # type: ignore[arg-type]
    assert ops.incidents == []
    await alarm.failed(ops, NOW + timedelta(minutes=2), "RuntimeError")  # type: ignore[arg-type]
    assert [i.key for i in ops.incidents] == ["worker_tick_failed"]
    await monitor_step(ops, n, [], NOW, MSK, task_keys={"worker_tick_failed"})  # type: ignore[arg-type]
    assert n.sent == ["⚠️ worker: тики подряд с ошибкой (RuntimeError)"]
    await alarm.ok(ops, NOW + timedelta(minutes=5))  # type: ignore[arg-type]
    await monitor_step(ops, n, [], NOW, MSK, task_keys={"worker_tick_failed"})  # type: ignore[arg-type]
    assert n.sent[-1] == "✅ worker снова работает"


async def test_alarm_ok_resets_counter() -> None:
    ops = FakeOps()
    alarm = TaskAlarm("worker_tick_failed", threshold=2)
    await alarm.failed(ops, NOW, "E")  # type: ignore[arg-type]
    await alarm.ok(ops, NOW)  # type: ignore[arg-type]
    await alarm.failed(ops, NOW, "E")  # type: ignore[arg-type]
    assert ops.incidents == []


def test_backup_never_ran_alerts_after_stale() -> None:
    backup = Watch("backup_stale", "backup", timedelta(hours=26), missing_is_stale=True)
    started = NOW - timedelta(hours=27)
    assert decide(NOW, {}, set(), [backup], started) == [Transition("backup_stale", "open")]
    assert decide(NOW, {}, set(), [backup], NOW - timedelta(hours=1)) == []
    assert decide(NOW, {}, set(), [READER], started) == []  # процесс мог не запускаться


async def test_old_pending_sent_once_per_key() -> None:
    ops = FakeOps()
    for n in range(5):
        ops.incidents.append(
            _inc(
                "reader_down",
                NOW - timedelta(days=5 - n),
                resolved=NOW - timedelta(days=5 - n) + timedelta(minutes=15),
                id=n + 1,
            )
        )
    n = Notifier()
    await monitor_step(ops, n, [READER], NOW, MSK)  # type: ignore[arg-type]
    assert len(n.sent) == 1
    assert await ops.pending({"reader_down"}) == []


def test_people_job_incident_texts() -> None:
    from diane.ops.health import WORKER_TASK_KEYS

    assert {"people_stats_failed", "weekly_failed", "memory_failed"} <= WORKER_TASK_KEYS
    inc = _inc("people_stats_failed", NOW, detail="OperationalError")
    assert incident_text(inc, NOW, MSK) == (
        "⚠️ пересчёт статистики людей: сбой (OperationalError). Пробую ещё раз."
    )
    done = _inc("weekly_failed", NOW, resolved=NOW)
    assert incident_text(done, NOW, MSK) == "✅ недельная сводка снова работает"
