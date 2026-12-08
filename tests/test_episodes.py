from datetime import UTC, datetime, timedelta

from diane.processing.episodes import EpisodeConfig, segment
from diane.processing.types import EpisodeTail, MsgRef

T0 = datetime(2026, 11, 14, 8, 0, tzinfo=UTC)
CFG = EpisodeConfig(
    gap=timedelta(minutes=60),
    reply_window=timedelta(hours=12),
    max_messages=200,
    max_chars=20000,
)


def _m(i: int, minutes: float, reply_to: int | None = None, chars: int = 10) -> MsgRef:
    return MsgRef(i, T0 + timedelta(minutes=minutes), reply_to, chars)


def _tail(
    status: str, start: float = 0, end: float = 0, ids: tuple[int, ...] = (1,)
) -> EpisodeTail:
    return EpisodeTail(
        episode_id=7,
        status=status,
        start_at=T0 + timedelta(minutes=start),
        end_at=T0 + timedelta(minutes=end),
        message_count=len(ids),
        char_count=10 * len(ids),
        message_ids=frozenset(ids),
    )


def _ids(seg_list: list) -> list[list[int]]:
    return [[m.message_id for m in s.messages] for s in seg_list]


def test_pause_over_gap_starts_new_episode() -> None:
    segs = segment(None, [_m(1, 0), _m(2, 30), _m(3, 100)], CFG)
    assert _ids(segs) == [[1, 2], [3]]
    assert all(s.episode_id is None and s.parent_id is None for s in segs)


def test_pause_exactly_gap_keeps_episode() -> None:
    assert _ids(segment(None, [_m(1, 0), _m(2, 60)], CFG)) == [[1, 2]]


def test_reply_holds_episode_across_gap() -> None:
    segs = segment(None, [_m(1, 0), _m(2, 30), _m(3, 300, reply_to=1)], CFG)
    assert _ids(segs) == [[1, 2, 3]]


def test_reply_outside_window_starts_new() -> None:
    segs = segment(None, [_m(1, 0), _m(2, 13 * 60, reply_to=1)], CFG)
    assert _ids(segs) == [[1], [2]]


def test_continues_unanalyzed_tail() -> None:
    segs = segment(_tail("closed"), [_m(5, 20)], CFG)
    assert len(segs) == 1
    assert segs[0].episode_id == 7
    assert _ids(segs) == [[5]]


def test_continues_open_tail() -> None:
    segs = segment(_tail("open"), [_m(5, 20)], CFG)
    assert segs[0].episode_id == 7


def test_new_message_after_gap_does_not_join_tail() -> None:
    segs = segment(_tail("closed"), [_m(5, 200)], CFG)
    assert segs[0].episode_id is None
    assert segs[0].parent_id is None


def test_reply_to_analyzed_episode_starts_child() -> None:
    segs = segment(_tail("analyzed"), [_m(5, 180, reply_to=1)], CFG)
    assert len(segs) == 1
    assert segs[0].episode_id is None
    assert segs[0].parent_id == 7


def test_message_to_analyzed_tail_without_reply_is_standalone() -> None:
    segs = segment(_tail("analyzed"), [_m(5, 20)], CFG)
    assert segs[0].episode_id is None
    assert segs[0].parent_id is None


def test_reply_to_analyzed_episode_after_window_is_standalone() -> None:
    segs = segment(_tail("failed"), [_m(5, 13 * 60, reply_to=1)], CFG)
    assert segs[0].parent_id is None


def test_tail_overflow_by_size_creates_child_of_tail() -> None:
    cfg = EpisodeConfig(CFG.gap, CFG.reply_window, max_messages=3, max_chars=20000)
    tail = _tail("open", end=0, ids=(1, 2, 3))
    segs = segment(tail, [_m(5, 1)], cfg)
    assert segs[0].episode_id is None
    assert segs[0].parent_id == 7
    assert not segs[0].parent_is_previous


def test_long_episode_split_by_messages() -> None:
    msgs = [_m(i, i * 0.1) for i in range(1, 451)]
    segs = segment(None, msgs, CFG)
    assert [len(s.messages) for s in segs] == [200, 200, 50]
    assert not segs[0].parent_is_previous
    assert segs[0].parent_id is None
    assert segs[1].parent_is_previous and segs[2].parent_is_previous
    assert segs[1].parent_id is None


def test_long_episode_split_by_chars() -> None:
    cfg = EpisodeConfig(CFG.gap, CFG.reply_window, CFG.max_messages, max_chars=1000)
    msgs = [_m(i, i, chars=400) for i in range(1, 6)]
    segs = segment(None, msgs, cfg)
    assert _ids(segs) == [[1, 2], [3, 4], [5]]
    assert segs[1].parent_is_previous and segs[2].parent_is_previous


def test_single_oversized_message_still_gets_segment() -> None:
    cfg = EpisodeConfig(CFG.gap, CFG.reply_window, CFG.max_messages, max_chars=1000)
    segs = segment(None, [_m(1, 0, chars=5000), _m(2, 1, chars=5000)], cfg)
    assert _ids(segs) == [[1], [2]]


def test_late_message_inside_open_tail_joins_it() -> None:
    tail = _tail("open", start=100, end=130, ids=(1, 2))
    segs = segment(tail, [_m(5, 80)], CFG)
    assert len(segs) == 1
    assert segs[0].episode_id == 7


def test_late_message_older_than_tail_gets_own_episode() -> None:
    tail = _tail("closed", start=500, end=530, ids=(10, 11))
    segs = segment(tail, [_m(1, 0), _m(2, 5), _m(12, 540)], CFG)
    assert _ids(segs) == [[1, 2], [12]]
    assert segs[0].episode_id is None
    assert segs[1].episode_id == 7


def test_late_message_before_analyzed_tail_is_standalone() -> None:
    tail = _tail("analyzed", start=500, end=530, ids=(10, 11))
    segs = segment(tail, [_m(1, 0, reply_to=10)], CFG)
    assert segs[0].episode_id is None
    assert segs[0].parent_id is None


def test_unsorted_input_is_sorted() -> None:
    segs = segment(None, [_m(2, 5), _m(1, 0)], CFG)
    assert _ids(segs) == [[1, 2]]


def test_empty_input_returns_nothing() -> None:
    assert segment(None, [], CFG) == []
    assert segment(_tail("open"), [], CFG) == []
