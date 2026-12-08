from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from dbhelpers import NOW, chat, episode, msg, rec, sql

from diane.processing.types import LLMCallRecord
from diane.storage.alerts import AlertsRepo, Candidate
from diane.storage.ops import OpsRepo
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo
from diane.storage.reports import ReportsRepo

pytestmark = pytest.mark.db
MSK = ZoneInfo("Europe/Moscow")


async def test_beat_upsert(orepo: OpsRepo) -> None:
    await orepo.beat("reader", NOW - timedelta(minutes=5), {"connected": True})
    await orepo.beat("reader", NOW)
    await orepo.beat("worker", NOW - timedelta(minutes=1))
    assert await orepo.heartbeats() == {"reader": NOW, "worker": NOW - timedelta(minutes=1)}


async def test_repo_beat_same_table(repo: Repo, orepo: OpsRepo) -> None:
    await repo.beat("reader", NOW)
    assert await orepo.heartbeats() == {"reader": NOW}


async def test_incident_unique_open(orepo: OpsRepo) -> None:
    assert await orepo.open_incident("reader_down", NOW, "x")
    assert not await orepo.open_incident("reader_down", NOW + timedelta(minutes=1))
    opened = await orepo.open_incidents()
    assert list(opened) == ["reader_down"] and opened["reader_down"].detail == "x"
    assert await orepo.resolve("reader_down", NOW + timedelta(minutes=20))
    assert not await orepo.resolve("reader_down", NOW + timedelta(minutes=21))
    assert await orepo.open_incidents() == {}
    assert await orepo.open_incident("reader_down", NOW + timedelta(hours=1))  # новый


async def test_pending_and_mark(orepo: OpsRepo) -> None:
    await orepo.open_incident("reader_down", NOW)
    await orepo.open_incident("worker_down", NOW)
    pending = await orepo.pending({"reader_down"})
    assert [p.key for p in pending] == ["reader_down"]
    await orepo.mark_notified(pending[0].id, resolved=False)
    assert await orepo.pending({"reader_down"}) == []
    await orepo.resolve("reader_down", NOW + timedelta(minutes=30))
    pending = await orepo.pending({"reader_down"})
    assert pending[0].resolved_at == NOW + timedelta(minutes=30) and pending[0].notified
    await orepo.mark_notified(pending[0].id, resolved=True)
    assert await orepo.pending({"reader_down"}) == []


async def test_status_numbers(
    repo: Repo, prepo: ProcessingRepo, rrepo: ReportsRepo, orepo: OpsRepo
) -> None:
    await chat(repo, title="Петя")
    ep = await episode(repo, prepo, 4, NOW - timedelta(hours=4))
    await prepo.save_analysis(ep, rec(), [], [], [], 1)
    await sql(repo, "UPDATE episodes SET analyzed_at = :t WHERE id = :e", t=NOW, e=ep)
    await episode(repo, prepo, 5, NOW - timedelta(hours=2))  # закрыт, в очереди
    await msg(repo, 1, NOW - timedelta(minutes=10))
    await msg(repo, 2, NOW - timedelta(minutes=5))
    await msg(repo, 3, NOW - timedelta(hours=3))
    await sql(
        repo,
        "INSERT INTO backfill_state (chat_id, done, messages) VALUES (-1001, true, 3)",
    )
    await prepo.record_llm_call(LLMCallRecord("t", "m", None, 1, 1, Decimal("0.02"), 1, True, None))
    r = await rrepo.save("daily", NOW - timedelta(days=1), NOW, "т", [], None, Decimal(0))
    await rrepo.mark_sent(r, 1)
    await orepo.beat("reader", NOW)
    await orepo.open_incident("bot_down", NOW)
    st = await orepo.status(NOW, MSK)
    assert st.beats == {"reader": NOW}
    assert st.messages_hour == 2
    assert st.last_message_at == NOW - timedelta(minutes=5)
    assert (st.backfill_done, st.backfill_total) == (1, 1)
    assert st.queue == 1 and st.analyzed_today == 1
    assert st.spent_today == Decimal("0.02") and st.spent_month == Decimal("0.02")
    assert st.last_report_at is not None
    assert st.incidents == ["bot_down"]


async def test_status_signal_counts(
    repo: Repo, prepo: ProcessingRepo, orepo: OpsRepo, arepo: AlertsRepo
) -> None:
    await chat(repo)
    eps = [await episode(repo, prepo, n, NOW - timedelta(hours=n + 1)) for n in range(1, 6)]
    statuses = ["pending", "pending", "over_limit", "pending", "failed"]
    ids = [
        await arepo.create(Candidate(e, -1001, NOW, []), [], st)
        for e, st in zip(eps, statuses, strict=True)
    ]
    assert None not in ids
    await arepo.mark_sent(ids[0], 1, NOW)  # отправлен сегодня
    await arepo.mark_sent(ids[1], 2, NOW - timedelta(days=1))  # вчера — не в счёт
    await sql(repo, "UPDATE alerts SET created_at = :t", t=NOW)
    st = await orepo.status(NOW, MSK)
    assert st.signals == {"sent": 1, "pending": 1, "over_limit": 1, "failed": 1}
