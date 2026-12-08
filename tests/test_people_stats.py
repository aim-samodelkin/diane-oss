from datetime import UTC, datetime, timedelta

from diane.people.stats import Msg, Stats, compute, rank_important

NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
GAP = timedelta(hours=6)


def ago(days: float = 0, hours: float = 0, out: bool = False) -> Msg:
    return Msg(at=NOW - timedelta(days=days, hours=hours), outgoing=out)


def test_windows_counts() -> None:
    s = compute([ago(3), ago(20), ago(100), ago(200)], NOW, GAP)
    assert (s.msgs_7d, s.msgs_30d, s.msgs_prev90, s.msgs_365d) == (1, 2, 1, 4)


def test_out_count_and_last_dates() -> None:
    s = compute([ago(5, out=True), ago(3), ago(1, out=True)], NOW, GAP)
    assert s.out_365d == 2
    assert s.last_contact_at == NOW - timedelta(days=1)
    assert s.last_incoming_at == NOW - timedelta(days=3)
    assert s.last_outgoing_at == NOW - timedelta(days=1)


def test_dialogs_split_by_gap() -> None:
    msgs = [ago(1, hours=10), ago(1, hours=9.5), ago(1, hours=9), ago(1, hours=2)]
    assert compute(msgs, NOW, GAP).dialogs_365d == 2


def test_median_needs_three_dialogs() -> None:
    assert compute([ago(10), ago(5)], NOW, GAP).median_gap_days is None
    s = compute([ago(30), ago(28), ago(24), ago(14)], NOW, GAP)  # разрывы 2, 4, 10 дн
    assert s.median_gap_days == 4.0


def test_started_by_me_share() -> None:
    msgs = [ago(40, out=True), ago(40 - 0.01), ago(30), ago(20), ago(10)]
    s = compute(msgs, NOW, GAP)
    assert s.dialogs_365d == 4
    assert s.started_by_me == 0.25


def test_last_from_them() -> None:
    assert compute([ago(3, out=True), ago(2)], NOW, GAP).last_from_them is True
    assert compute([ago(3), ago(2, out=True)], NOW, GAP).last_from_them is False


def test_empty() -> None:
    s = compute([], NOW, GAP)
    assert s.msgs_365d == 0 and s.last_contact_at is None and s.last_from_them is False


def test_unsorted_input() -> None:
    a = compute([ago(1), ago(30), ago(10)], NOW, GAP)
    b = compute([ago(30), ago(10), ago(1)], NOW, GAP)
    assert a == b


def _stats(n: int) -> Stats:
    return compute([ago(i % 300) for i in range(n)], NOW, GAP)


def test_rank_important_top_n_and_min() -> None:
    ranked = rank_important({1: _stats(300), 2: _stats(120), 3: _stats(40)}, 2, 50)
    assert ranked == {1: (1, True), 2: (2, True), 3: (3, False)}
    ranked = rank_important({1: _stats(300), 2: _stats(120), 3: _stats(100)}, 2, 50)
    assert ranked[3] == (3, False)
