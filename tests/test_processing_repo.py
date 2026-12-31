from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from diane.processing.episodes import EpisodeConfig, build_episodes
from diane.processing.types import (
    AnalysisRecord,
    LLMCallRecord,
    MsgRef,
    NewItem,
    Segment,
)
from diane.reader.types import ChatInfo, ChatKind, ChatMode, MessageInfo, PersonInfo
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo

pytestmark = pytest.mark.db

NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
GAP = timedelta(minutes=60)


async def _chat(
    repo: Repo,
    chat_id: int = -1001,
    mode: ChatMode = ChatMode.FULL,
    kind: ChatKind = ChatKind.GROUP,
) -> None:
    await repo.upsert_chat(
        ChatInfo(id=chat_id, kind=kind, title="Тест", participants=4, is_bot=False, is_self=False),
        mode,
    )


async def _msg(
    repo: Repo,
    message_id: int,
    date_: datetime,
    text_: str = "привет",
    chat_id: int = -1001,
    sender_id: int | None = 10,
    reply_to: int | None = None,
) -> None:
    await repo.save_message(
        MessageInfo(
            chat_id=chat_id,
            message_id=message_id,
            sender_id=sender_id,
            date=date_,
            text=text_,
            reply_to=reply_to,
            is_outgoing=False,
            media_type=None,
            media_meta={},
        )
    )


async def _sql(repo: Repo, query: str, **params: object) -> list[tuple[object, ...]]:
    async with repo._sf() as s:  # noqa: SLF001
        result = await s.execute(text(query), params)
        rows = [tuple(r) for r in result.all()] if result.returns_rows else []
        await s.commit()
    return rows


def _seg(
    refs: list[MsgRef], episode_id: int | None = None, parent_id: int | None = None
) -> Segment:
    return Segment(episode_id=episode_id, parent_id=parent_id, messages=refs)


async def _make_episode(
    repo: Repo, prepo: ProcessingRepo, base_id: int, end_at: datetime, chat_id: int = -1001
) -> int:
    await _msg(repo, base_id, end_at, chat_id=chat_id)
    refs = await prepo.unassigned_messages(chat_id)
    await prepo.apply_segments(chat_id, [_seg(refs[-1:])], NOW, GAP)
    rows = await _sql(
        repo,
        "SELECT episode_id FROM messages WHERE chat_id = :c AND message_id = :m",
        c=chat_id,
        m=base_id,
    )
    return int(rows[0][0])  # type: ignore[call-overload]


async def test_unassigned_skips_deleted_and_off_chats(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo, -1001, ChatMode.FULL)
    await _chat(repo, -1002, ChatMode.OFF)
    await _chat(repo, -1003, ChatMode.FULL)
    await _msg(repo, 1, NOW, chat_id=-1001)
    await _msg(repo, 2, NOW, chat_id=-1002)
    await _msg(repo, 3, NOW, chat_id=-1003)
    await repo.mark_deleted([3], -1003, NOW)
    assert await prepo.chats_with_unassigned() == [-1001]
    assert [m.message_id for m in await prepo.unassigned_messages(-1001)] == [1]
    assert await prepo.unassigned_messages(-1003) == []


async def test_apply_segments_sets_episode_id_and_counts(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    t = NOW - timedelta(hours=5)
    await _msg(repo, 1, t, "abc")
    await _msg(repo, 2, t + timedelta(minutes=1), "defgh")
    await _msg(repo, 3, t + timedelta(minutes=2), "ij")
    refs = await prepo.unassigned_messages(-1001)
    assert [r.chars for r in refs] == [3, 5, 2]
    assert await prepo.apply_segments(-1001, [_seg(refs)], NOW, GAP) == (1, 0)
    rows = await _sql(
        repo,
        "SELECT status, message_count, char_count, first_message_id, last_message_id, start_at,"
        " end_at FROM episodes",
    )
    assert rows == [("closed", 3, 10, 1, 3, t, t + timedelta(minutes=2))]
    assert await _sql(repo, "SELECT count(*) FROM messages WHERE episode_id IS NULL") == [(0,)]
    assert await prepo.chats_with_unassigned() == []
    tail = await prepo.episode_tail(-1001)
    assert tail is not None
    assert tail.message_ids == frozenset({1, 2, 3})
    assert tail.char_count == 10


async def test_last_segment_closed_when_older_than_gap(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    await _msg(repo, 1, NOW - timedelta(hours=5))
    await _msg(repo, 2, NOW - timedelta(minutes=10))
    refs = await prepo.unassigned_messages(-1001)
    assert await prepo.apply_segments(-1001, [_seg(refs[:1]), _seg(refs[1:])], NOW, GAP) == (2, 0)
    rows = await _sql(repo, "SELECT status FROM episodes ORDER BY end_at")
    assert rows == [("closed",), ("open",)]
    # дописываем в открытый эпизод
    tail = await prepo.episode_tail(-1001)
    assert tail is not None and tail.status == "open"
    await _msg(repo, 3, NOW - timedelta(minutes=5), "xx")
    refs = await prepo.unassigned_messages(-1001)
    assert await prepo.apply_segments(
        -1001, [_seg(refs, episode_id=tail.episode_id)], NOW, GAP
    ) == (
        0,
        1,
    )
    rows = await _sql(repo, "SELECT message_count, last_message_id FROM episodes ORDER BY end_at")
    assert rows == [(1, 1), (2, 3)]
    # а старый последний сегмент сразу закрыт
    await _msg(repo, 4, NOW - timedelta(hours=3))
    refs = await prepo.unassigned_messages(-1001)
    await prepo.apply_segments(-1001, [_seg(refs)], NOW, GAP)
    assert await _sql(repo, "SELECT status FROM episodes WHERE last_message_id = 4") == [
        ("closed",)
    ]


async def test_close_stale(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    await _msg(repo, 1, NOW - timedelta(minutes=10))
    await _msg(repo, 2, NOW - timedelta(minutes=5), chat_id=-1001)
    refs = await prepo.unassigned_messages(-1001)
    await prepo.apply_segments(-1001, [_seg(refs)], NOW, GAP)
    assert await _sql(repo, "SELECT status FROM episodes") == [("open",)]
    assert await prepo.close_stale(NOW - timedelta(minutes=7)) == 0
    assert await prepo.close_stale(NOW) == 1
    assert await _sql(repo, "SELECT status FROM episodes") == [("closed",)]


SINCE = NOW - timedelta(days=30)


async def test_queue_oldest_per_chat_ascending(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo, -1001)
    await _chat(repo, -1002)
    e: dict[tuple[int, int], int] = {}
    for n, days in enumerate([5, 3, 1], start=1):
        e[(-1001, days)] = await _make_episode(
            repo, prepo, n, NOW - timedelta(days=days), chat_id=-1001
        )
    for n, days in enumerate([6, 4, 2], start=1):
        e[(-1002, days)] = await _make_episode(
            repo, prepo, n, NOW - timedelta(days=days), chat_id=-1002
        )
    # по одному самому старому эпизоду на чат, по возрастанию end_at
    assert await prepo.analysis_queue(10, 3, SINCE) == [e[(-1002, 6)], e[(-1001, 5)]]
    assert await prepo.analysis_queue(1, 3, SINCE) == [e[(-1002, 6)]]
    await prepo.mark_episode(e[(-1002, 6)], "analyzed")
    assert await prepo.analysis_queue(10, 3, SINCE) == [e[(-1001, 5)], e[(-1002, 4)]]
    # оценка считает всю очередь, а не одну пачку
    assert await prepo.queue_totals(3) == (5, 5 * len("привет"))


async def test_queue_child_waits_for_parent(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo, -1001)
    await _chat(repo, -1002)
    parent = await _make_episode(repo, prepo, 1, NOW - timedelta(days=40), chat_id=-1001)
    child = await _make_episode(repo, prepo, 2, NOW - timedelta(days=2), chat_id=-1001)
    other = await _make_episode(repo, prepo, 1, NOW - timedelta(days=3), chat_id=-1002)
    await _sql(repo, "UPDATE episodes SET parent_id = :p WHERE id = :c", p=parent, c=child)
    # родитель старше 30 дней поднят в первый ярус: идёт раньше своего продолжения
    assert await prepo.analysis_queue(10, 3, SINCE) == [parent, other]
    await prepo.mark_episode(parent, "failed", attempt=True)
    assert await prepo.analysis_queue(10, 3, SINCE) == [parent, other]
    await prepo.mark_episode(parent, "analyzed")
    assert await prepo.analysis_queue(10, 3, SINCE) == [other, child]
    await prepo.mark_episode(parent, "skipped", skip_reason="trivial")
    assert await prepo.analysis_queue(10, 3, SINCE) == [other, child]
    # родитель исчерпал попытки — ждать нечего, продолжение не блокируем
    await _sql(repo, "UPDATE episodes SET status = 'failed', attempts = 3 WHERE id = :p", p=parent)
    assert await prepo.analysis_queue(10, 3, SINCE) == [other, child]


async def test_queue_old_history_only_when_recent_empty(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo, -1001)
    await _chat(repo, -1002)
    a50 = await _make_episode(repo, prepo, 1, NOW - timedelta(days=50), chat_id=-1001)
    a40 = await _make_episode(repo, prepo, 2, NOW - timedelta(days=40), chat_id=-1001)
    b45 = await _make_episode(repo, prepo, 1, NOW - timedelta(days=45), chat_id=-1002)
    b2 = await _make_episode(repo, prepo, 2, NOW - timedelta(days=2), chat_id=-1002)
    assert await prepo.analysis_queue(10, 3, SINCE) == [b2]
    await prepo.mark_episode(b2, "analyzed")
    # старая история: по одному на чат, от новых к старым
    assert await prepo.analysis_queue(10, 3, SINCE) == [a40, b45]
    assert await prepo.analysis_queue(1, 3, SINCE) == [a40]
    await prepo.mark_episode(a40, "analyzed")
    assert await prepo.analysis_queue(10, 3, SINCE) == [b45, a50]


async def test_queue_skips_failed_after_max_attempts(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    a = await _make_episode(repo, prepo, 1, NOW - timedelta(days=1))
    b = await _make_episode(repo, prepo, 2, NOW - timedelta(days=2))
    c = await _make_episode(repo, prepo, 3, NOW - timedelta(days=3))
    await prepo.mark_episode(a, "failed", attempt=True)
    for _ in range(3):
        await prepo.mark_episode(b, "failed", attempt=True)
    await prepo.mark_episode(c, "skipped", skip_reason="off")
    assert await prepo.analysis_queue(10, 3, SINCE) == [a]
    assert await _sql(repo, "SELECT attempts FROM episodes WHERE id = :i", i=b) == [(3,)]
    assert await _sql(repo, "SELECT skip_reason FROM episodes WHERE id = :i", i=c) == [("off",)]
    assert await prepo.queue_totals(3) == (1, len("привет"))


async def test_load_episode_context(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo, 77, ChatMode.MENTIONS, ChatKind.PRIVATE)
    await repo.upsert_person(
        PersonInfo(id=77, first_name="Аня", last_name="Тестова", username=None, is_bot=False)
    )
    await repo.upsert_person(
        PersonInfo(id=11, first_name=None, last_name=None, username="vasya", is_bot=False)
    )
    await _sql(repo, "UPDATE people SET label = 'important' WHERE id = 77")
    # родитель
    await _msg(repo, 1, NOW - timedelta(days=2), "старое", chat_id=77, sender_id=77)
    parent = await _make_episode(repo, prepo, 1, NOW - timedelta(days=2), chat_id=77)
    await _sql(repo, "UPDATE episodes SET summary = 'итог родителя' WHERE id = :i", i=parent)
    # текущий
    t = NOW - timedelta(hours=3)
    await _msg(repo, 10, t, "первое", chat_id=77, sender_id=77)
    await _msg(repo, 11, t + timedelta(minutes=1), "удалённое", chat_id=77, sender_id=11)
    await _msg(repo, 12, t + timedelta(minutes=2), "ответ", chat_id=77, sender_id=11, reply_to=10)
    await _msg(repo, 13, t + timedelta(minutes=3), "без автора", chat_id=77, sender_id=None)
    await _msg(repo, 14, t + timedelta(minutes=4), "чужой", chat_id=77, sender_id=999)
    refs = await prepo.unassigned_messages(77)
    await prepo.apply_segments(77, [_seg(refs, parent_id=parent)], NOW, GAP)
    await repo.mark_deleted([11], 77, NOW)
    ep = (await _sql(repo, "SELECT id FROM episodes WHERE parent_id = :p", p=parent))[0][0]
    await _sql(
        repo,
        "INSERT INTO items (type, text, chat_id, episode_id, dedup_key, status)"
        " VALUES ('promise_mine', 'открытый', 77, :e, 'k1', 'open'),"
        " ('promise_mine', 'закрытый', 77, :e, 'k2', 'done')",
        e=ep,
    )
    ctx = await prepo.load_episode(int(ep))  # type: ignore[call-overload]
    assert ctx.chat_id == 77
    assert ctx.chat_kind == "private"
    assert ctx.mode == "mentions"
    assert ctx.person_label == "important"
    assert ctx.is_client is False
    assert ctx.parent_summary == "итог родителя"
    assert [m.message_id for m in ctx.messages] == [10, 12, 13, 14]
    assert [m.sender_name for m in ctx.messages] == ["Аня Тестова", "@vasya", "?", "999"]
    assert ctx.messages[2].reply_to is None and ctx.messages[1].reply_to == 10
    assert [i.text for i in ctx.open_items] == ["открытый"]


async def test_load_episode_context_includes_client_flag(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    await repo.sync_client_chats({-1001})
    ep = await _make_episode(repo, prepo, 1, NOW - timedelta(hours=2))
    ctx = await prepo.load_episode(ep)
    assert ctx.is_client is True


async def test_duplicate_open_item_not_created(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    e1 = await _make_episode(repo, prepo, 1, NOW - timedelta(days=2))
    e2 = await _make_episode(repo, prepo, 2, NOW - timedelta(days=1))
    rec = _rec()
    item = _item()
    assert await prepo.save_analysis(e1, rec, [item], [], [], 1) == (1, 0)
    assert await prepo.save_analysis(e2, rec, [item], [], [], 1) == (0, 1)
    rows = await _sql(repo, "SELECT count(*), max(last_seen_episode_id) FROM items")
    assert rows == [(1, e2)]
    assert await _sql(repo, "SELECT status, summary FROM episodes ORDER BY id") == [
        ("analyzed", "итог"),
        ("analyzed", "итог"),
    ]


async def test_done_item_does_not_block_new_one(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    e1 = await _make_episode(repo, prepo, 1, NOW - timedelta(days=2))
    e2 = await _make_episode(repo, prepo, 2, NOW - timedelta(days=1))
    assert await prepo.save_analysis(e1, _rec(), [_item()], [], [], 1) == (1, 0)
    await _sql(repo, "UPDATE items SET status = 'done', closed_at = now(), closed_by = 'owner'")
    assert await prepo.save_analysis(e2, _rec(), [_item()], [], [], 1) == (1, 0)
    assert await _sql(repo, "SELECT count(*) FROM items") == [(2,)]
    assert await _sql(repo, "SELECT count(*) FROM items WHERE status = 'open'") == [(1,)]


async def test_seen_and_done_hints(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    e1 = await _make_episode(repo, prepo, 1, NOW - timedelta(days=2))
    e2 = await _make_episode(repo, prepo, 2, NOW - timedelta(days=1))
    await prepo.save_analysis(e1, _rec(), [_item("a"), _item("b")], [], [], 1)
    ids = [r[0] for r in await _sql(repo, "SELECT id FROM items ORDER BY dedup_key")]
    await prepo.save_analysis(e2, _rec(), [], [ids[0]], [ids[1]], 1)  # type: ignore[list-item]
    rows = await _sql(
        repo,
        "SELECT dedup_key, last_seen_episode_id, suggested_done_episode_id, status "
        "FROM items ORDER BY dedup_key",
    )
    assert rows == [("a", e2, None, "open"), ("b", None, e2, "open")]


async def test_spent_since_sums_cost(repo: Repo, prepo: ProcessingRepo) -> None:
    assert await prepo.spent_since(NOW - timedelta(days=1)) == Decimal(0)
    await prepo.record_llm_call(_call("0.012500"))
    await prepo.record_llm_call(_call("0.000100"))
    old = _call("5")
    await prepo.record_llm_call(old)
    await _sql(
        repo, "UPDATE llm_calls SET created_at = now() - interval '3 days' WHERE cost_usd = 5"
    )
    got = await prepo.spent_since(datetime.now(UTC) - timedelta(days=1))
    assert got == Decimal("0.012600")
    assert isinstance(got, Decimal)


async def test_stats(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    e1 = await _make_episode(repo, prepo, 1, NOW - timedelta(days=2))
    await _make_episode(repo, prepo, 2, NOW - timedelta(days=1))
    await prepo.save_analysis(e1, _rec(), [_item()], [], [], 1)
    st = await prepo.stats()
    assert st["episodes"] == {"analyzed": 1, "closed": 1}
    assert st["items_by_type"] == {"promise_mine": 1}
    assert st["items_by_status"] == {"open": 1}
    assert st["alerts"] == {}


def _rec() -> AnalysisRecord:
    return AnalysisRecord(
        summary="итог",
        topics=["т"],
        entities=[{"name": "Аня", "kind": "person"}],
        importance=2,
        importance_model=2,
        importance_reason="потому",
        model="m",
        prompt_version="abc123abc123",
        cost_usd=Decimal("0.001"),
    )


def _item(key: str = "k") -> NewItem:
    return NewItem(
        type="promise_mine",
        text="пришлю",
        person_id=None,
        source_message_id=None,
        due_date=date(2026, 11, 20),
        due_text="завтра",
        dedup_key=key,
    )


def _call(cost: str) -> LLMCallRecord:
    return LLMCallRecord(
        task="analysis",
        model="m",
        episode_id=None,
        prompt_tokens=10,
        completion_tokens=5,
        cost_usd=Decimal(cost),
        duration_ms=100,
        ok=True,
        error=None,
    )


async def test_apply_segments_skips_segment_with_all_messages_deleted(
    repo: Repo, prepo: ProcessingRepo
) -> None:
    await _chat(repo)
    t = NOW - timedelta(hours=5)
    await _msg(repo, 1, t)
    await _msg(repo, 2, t + timedelta(minutes=1))
    await _msg(repo, 3, t + timedelta(hours=3))
    refs = await prepo.unassigned_messages(-1001)
    await repo.mark_deleted([1, 2], -1001, NOW)
    segs = [_seg(refs[:2]), _seg(refs[2:])]
    assert await prepo.apply_segments(-1001, segs, NOW, GAP) == (1, 0)
    assert await _sql(repo, "SELECT count(*), min(message_count) FROM episodes") == [(1, 1)]


async def test_apply_segments_keeps_analyzed_status(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    t = NOW - timedelta(hours=5)
    ep = await _make_episode(repo, prepo, 1, t)
    await _sql(repo, "UPDATE episodes SET status = 'analyzed' WHERE id = :i", i=ep)
    await _msg(repo, 2, t + timedelta(minutes=5), "xyz")
    refs = await prepo.unassigned_messages(-1001)
    assert await prepo.apply_segments(-1001, [_seg(refs, episode_id=ep)], NOW, GAP) == (0, 1)
    rows = await _sql(repo, "SELECT status, message_count FROM episodes WHERE id = :i", i=ep)
    assert rows == [("analyzed", 2)]


async def test_apply_segments_links_parent_to_previous_new_segment(
    repo: Repo, prepo: ProcessingRepo
) -> None:
    await _chat(repo)
    t = NOW - timedelta(hours=5)
    for i in range(1, 4):
        await _msg(repo, i, t + timedelta(minutes=i))
    refs = await prepo.unassigned_messages(-1001)
    segs = [
        _seg(refs[:1]),
        Segment(None, None, refs[1:2], parent_is_previous=True),
        Segment(None, None, refs[2:], parent_is_previous=True),
    ]
    assert await prepo.apply_segments(-1001, segs, NOW, GAP) == (3, 0)
    rows = await _sql(repo, "SELECT id, parent_id FROM episodes ORDER BY id")
    ids = [int(r[0]) for r in rows]  # type: ignore[call-overload]
    assert [r[1] for r in rows] == [None, ids[0], ids[1]]


async def test_build_episodes_end_to_end(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo, -1001)
    await _chat(repo, -1002)
    t = NOW - timedelta(hours=10)
    # чат 1: две группы с паузой 3 часа
    await _msg(repo, 1, t, chat_id=-1001)
    await _msg(repo, 2, t + timedelta(minutes=10), chat_id=-1001)
    await _msg(repo, 3, t + timedelta(hours=3), chat_id=-1001)
    # чат 2: 250 сообщений подряд, делятся 200 + 50 при max_messages=200
    for i in range(1, 251):
        await _msg(repo, i, t + timedelta(seconds=i), chat_id=-1002)
    cfg = EpisodeConfig(GAP, timedelta(hours=12), 200, 20000)
    stats = await build_episodes(prepo, cfg, NOW)
    assert stats.created == 4
    assert stats.extended == 0
    assert await _sql(repo, "SELECT count(*) FROM messages WHERE episode_id IS NULL") == [(0,)]
    parts = await _sql(
        repo, "SELECT id, parent_id, message_count FROM episodes WHERE chat_id = -1002 ORDER BY id"
    )
    assert [p[2] for p in parts] == [200, 50]
    assert parts[0][1] is None
    assert parts[1][1] == parts[0][0]
    assert await _sql(repo, "SELECT DISTINCT status FROM episodes") == [("closed",)]
    again = await build_episodes(prepo, cfg, NOW)
    assert (again.created, again.extended) == (0, 0)


async def test_build_episodes_extends_open_tail_and_closes_stale(
    repo: Repo, prepo: ProcessingRepo
) -> None:
    await _chat(repo)
    cfg = EpisodeConfig(GAP, timedelta(hours=12), 200, 20000)
    await _msg(repo, 1, NOW - timedelta(minutes=30))
    first = await build_episodes(prepo, cfg, NOW)
    assert (first.created, first.extended, first.closed) == (1, 0, 0)
    assert await _sql(repo, "SELECT status FROM episodes") == [("open",)]
    await _msg(repo, 2, NOW - timedelta(minutes=10))
    second = await build_episodes(prepo, cfg, NOW)
    assert (second.created, second.extended) == (0, 1)
    later = await build_episodes(prepo, cfg, NOW + timedelta(hours=2))
    assert later.closed == 1
    assert await _sql(repo, "SELECT status, message_count FROM episodes") == [("closed", 2)]


async def test_open_items_newest_first_only_open(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    e1 = await _make_episode(repo, prepo, 1, NOW - timedelta(days=2))
    await prepo.save_analysis(e1, _rec(), [_item("a"), _item("b"), _item("c")], [], [], 1)
    await _sql(repo, "UPDATE items SET status = 'done' WHERE dedup_key = 'b'")
    items = await prepo.open_items(10)
    assert [i.type for i in items] == ["promise_mine", "promise_mine"]
    ids = [i.id for i in items]
    assert ids == sorted(ids, reverse=True) and len(ids) == 2
    assert len(await prepo.open_items(1)) == 1


async def test_load_episode_hides_items_from_later_episodes(
    repo: Repo, prepo: ProcessingRepo
) -> None:
    await _chat(repo)
    e1 = await _make_episode(repo, prepo, 1, NOW - timedelta(days=3))
    e2 = await _make_episode(repo, prepo, 2, NOW - timedelta(days=2))
    e3 = await _make_episode(repo, prepo, 3, NOW - timedelta(days=1))
    await _sql(
        repo,
        "INSERT INTO items (type, text, chat_id, episode_id, dedup_key, status) VALUES"
        " ('promise_mine', 'раньше', -1001, :e1, 'k1', 'open'),"
        " ('promise_mine', 'своё', -1001, :e2, 'k2', 'open'),"
        " ('promise_mine', 'позже', -1001, :e3, 'k3', 'open')",
        e1=e1,
        e2=e2,
        e3=e3,
    )
    ctx = await prepo.load_episode(e2)
    assert [i.text for i in ctx.open_items] == ["раньше", "своё"]
    assert ctx.message_count == 1


async def test_save_analysis_skips_episode_changed_during_analysis(
    repo: Repo, prepo: ProcessingRepo
) -> None:
    await _chat(repo)
    t = NOW - timedelta(hours=5)
    ep = await _make_episode(repo, prepo, 1, t)
    ctx = await prepo.load_episode(ep)
    assert ctx.message_count == 1
    # пока модель думала, склейка дописала сообщение в этот эпизод
    await _msg(repo, 2, t + timedelta(minutes=5))
    refs = await prepo.unassigned_messages(-1001)
    await prepo.apply_segments(-1001, [_seg(refs, episode_id=ep)], NOW, GAP)
    assert await prepo.save_analysis(ep, _rec(), [_item()], [], [], ctx.message_count) is None
    rows = await _sql(
        repo, "SELECT status, summary, message_count FROM episodes WHERE id = :i", i=ep
    )
    assert rows == [("closed", None, 2)]
    assert await _sql(repo, "SELECT count(*) FROM items") == [(0,)]
    # следующий проход видит новое число и сохраняет
    ctx = await prepo.load_episode(ep)
    assert await prepo.save_analysis(ep, _rec(), [_item()], [], [], ctx.message_count) == (1, 0)
    assert await _sql(repo, "SELECT status FROM episodes WHERE id = :i", i=ep) == [("analyzed",)]


async def test_save_analysis_skips_episode_no_longer_queued(
    repo: Repo, prepo: ProcessingRepo
) -> None:
    await _chat(repo)
    ep = await _make_episode(repo, prepo, 1, NOW - timedelta(hours=5))
    await prepo.mark_episode(ep, "skipped", skip_reason="mode_off")
    assert await prepo.save_analysis(ep, _rec(), [_item()], [], [], 1) is None
    assert await _sql(repo, "SELECT status FROM episodes WHERE id = :i", i=ep) == [("skipped",)]
    await prepo.mark_episode(ep, "failed", attempt=True)
    assert await prepo.save_analysis(ep, _rec(), [], [], [], 1) == (0, 0)


async def test_queue_promotes_old_ancestor_before_later_episodes(
    repo: Repo, prepo: ProcessingRepo
) -> None:
    await _chat(repo)
    p = await _make_episode(repo, prepo, 1, NOW - timedelta(days=40))
    e1 = await _make_episode(repo, prepo, 2, NOW - timedelta(days=10))
    e2 = await _make_episode(repo, prepo, 3, NOW - timedelta(days=5))
    await _sql(repo, "UPDATE episodes SET parent_id = :p WHERE id = :c", p=p, c=e1)
    # E2 не обгоняет продолжение E1: сначала родитель из истории, потом E1, потом E2
    assert await prepo.analysis_queue(10, 3, SINCE) == [p]
    await prepo.mark_episode(p, "analyzed")
    assert await prepo.analysis_queue(10, 3, SINCE) == [e1]
    await prepo.mark_episode(e1, "analyzed")
    assert await prepo.analysis_queue(10, 3, SINCE) == [e2]


async def test_queue_promotes_ancestors_recursively(repo: Repo, prepo: ProcessingRepo) -> None:
    await _chat(repo)
    g = await _make_episode(repo, prepo, 1, NOW - timedelta(days=50))
    p = await _make_episode(repo, prepo, 2, NOW - timedelta(days=40))
    e1 = await _make_episode(repo, prepo, 3, NOW - timedelta(days=10))
    await _sql(repo, "UPDATE episodes SET parent_id = :p WHERE id = :c", p=g, c=p)
    await _sql(repo, "UPDATE episodes SET parent_id = :p WHERE id = :c", p=p, c=e1)
    assert await prepo.analysis_queue(10, 3, SINCE) == [g]
    await prepo.mark_episode(g, "analyzed")
    assert await prepo.analysis_queue(10, 3, SINCE) == [p]


async def test_queue_skips_chat_when_oldest_candidate_blocked(
    repo: Repo, prepo: ProcessingRepo
) -> None:
    await _chat(repo, -1001)
    await _chat(repo, -1002)
    p = await _make_episode(repo, prepo, 1, NOW - timedelta(days=40), chat_id=-1001)
    e1 = await _make_episode(repo, prepo, 2, NOW - timedelta(days=10), chat_id=-1001)
    await _make_episode(repo, prepo, 3, NOW - timedelta(days=5), chat_id=-1001)
    x = await _make_episode(repo, prepo, 1, NOW - timedelta(days=3), chat_id=-1002)
    await _sql(repo, "UPDATE episodes SET parent_id = :p WHERE id = :c", p=p, c=e1)
    # родитель не кандидат (open), но ещё ждёт: чат пропускаем, E2 не берём
    await _sql(repo, "UPDATE episodes SET status = 'open' WHERE id = :p", p=p)
    assert await prepo.analysis_queue(10, 3, SINCE) == [x]


async def test_archive_repeat_restores_once(repo, prepo, irepo, mrepo, rrepo):
    from dataclasses import replace

    from diane.items import ItemAction

    await _chat(repo)
    e1, e2, e3 = [
        await _make_episode(repo, prepo, n, NOW - timedelta(days=10 - n)) for n in (1, 2, 3)
    ]
    it = replace(_item(), type="request_to_me", source_message_id=1)
    await prepo.save_analysis(
        e1,
        _rec(),
        [it, replace(it, type="decision", due_date=None), replace(it, type="promise_theirs")],
        [],
        [],
        1,
    )
    active = await prepo.open_items(10)
    assert [i.type for i in active] == ["request_to_me"]
    key = active[0].id
    assert (await irepo.apply(key, ItemAction.ARCHIVE, NOW - timedelta(days=8, hours=1))).changed
    assert await rrepo.open_count() == 0
    assert not await mrepo.open_counts(None, None, NOW.date())
    assert (await mrepo.items(None, False, None, 0, 10, archived=True))[1] == 3
    assert (await mrepo.items(None, True, None, 0, 10))[1] == 0
    assert (await irepo.page(["request_to_me"], 0, 10))[1] == 0
    assert key in {i.id for i in (await prepo.load_episode(e2)).open_items}
    await _sql(repo, "UPDATE items SET suggested_done_episode_id=:e WHERE id=:key", e=e1, key=key)
    await prepo.save_analysis(e2, _rec(), [], [key], [], 1)
    assert await _sql(
        repo, "SELECT status, suggested_done_episode_id FROM items WHERE id=:key", key=key
    ) == [("open", None)]
    assert (await irepo.apply(key, ItemAction.ARCHIVE, NOW - timedelta(days=7, hours=1))).changed
    assert await prepo.save_analysis(e3, _rec(), [replace(it, source_message_id=3)], [], [], 1) == (
        0,
        1,
    )
    assert [i.id for i in await prepo.open_items(10)] == [key]
    assert (await irepo.apply(key, ItemAction.ARCHIVE, NOW)).changed
    assert (await irepo.apply(key, ItemAction.UNDO, NOW)).changed
    assert (
        await mrepo.priorities(
            "focus", NOW + timedelta(days=90), timedelta(days=3), 7, None, None, 0, 10
        )
    )[1] == 1


async def test_history_does_not_restore_archive(repo, prepo, irepo):
    from diane.items import ItemAction

    await _chat(repo)
    e1 = await _make_episode(repo, prepo, 1, NOW - timedelta(days=12))
    e2 = await _make_episode(repo, prepo, 2, NOW - timedelta(days=10))
    await prepo.save_analysis(e1, _rec(), [_item()], [], [], 1)
    key = (await prepo.open_items(1))[0].id
    assert (await irepo.apply(key, ItemAction.ARCHIVE, NOW)).changed
    await prepo.save_analysis(e2, _rec(), [_item()], [], [], 1)
    assert not await prepo.open_items(1)
