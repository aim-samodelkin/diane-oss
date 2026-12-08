"""Склейка сообщений в эпизоды. Тексты сообщений здесь не читаем, в логах — chat_id и счётчики."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from diane.config import Settings
from diane.processing.types import EpisodeTail, MsgRef, Segment
from diane.storage.processing import ProcessingRepo

log = logging.getLogger(__name__)

_JOINABLE = ("open", "closed")


@dataclass(frozen=True)
class EpisodeConfig:
    gap: timedelta
    reply_window: timedelta
    max_messages: int
    max_chars: int

    @classmethod
    def from_settings(cls, s: Settings) -> "EpisodeConfig":
        return cls(
            gap=timedelta(minutes=s.episode_gap_minutes),
            reply_window=timedelta(hours=s.episode_reply_window_hours),
            max_messages=s.episode_max_messages,
            max_chars=s.episode_max_chars,
        )


@dataclass(frozen=True)
class BuildStats:
    created: int
    extended: int
    closed: int


class _Cur:
    """Текущий эпизод в процессе склейки."""

    def __init__(self, seg: Segment, end: datetime, count: int, chars: int, ids: set[int]) -> None:
        self.seg = seg
        self.end = end
        self.count = count
        self.chars = chars
        self.ids = ids

    def add(self, m: MsgRef) -> None:
        self.seg.messages.append(m)
        self.end = max(self.end, m.date)
        self.count += 1
        self.chars += m.chars
        self.ids.add(m.message_id)


def _glue(tail: EpisodeTail | None, msgs: list[MsgRef], cfg: EpisodeConfig) -> list[Segment]:
    cur: _Cur | None = None
    analyzed: EpisodeTail | None = None
    curs: list[_Cur] = []
    if tail is not None and tail.status in _JOINABLE:
        cur = _Cur(
            Segment(tail.episode_id, None, []),
            tail.end_at,
            tail.message_count,
            tail.char_count,
            set(tail.message_ids),
        )
        curs.append(cur)
    elif tail is not None:
        analyzed = tail

    for m in msgs:
        size_ok = time_ok = False
        if cur is not None:
            delta = m.date - cur.end
            time_ok = delta <= cfg.gap or (m.reply_to in cur.ids and delta <= cfg.reply_window)
            size_ok = cur.count + 1 <= cfg.max_messages and cur.chars + m.chars <= cfg.max_chars
            if time_ok and size_ok:
                cur.add(m)
                continue
        parent_id: int | None = None
        parent_is_previous = False
        if cur is not None and time_ok:
            # не влезло по размеру: продолжение ссылается на текущий эпизод
            if cur.seg.episode_id is not None:
                parent_id = cur.seg.episode_id
            else:
                parent_is_previous = True
        elif (
            analyzed is not None
            and m.reply_to in analyzed.message_ids
            and m.date - analyzed.end_at <= cfg.reply_window
        ):
            parent_id = analyzed.episode_id
        cur = _Cur(Segment(None, parent_id, [], parent_is_previous), m.date, 0, 0, set())
        curs.append(cur)
        cur.add(m)
    return [c.seg for c in curs if c.seg.messages]


def segment(tail: EpisodeTail | None, msgs: Sequence[MsgRef], cfg: EpisodeConfig) -> list[Segment]:
    """Раскладывает сообщения по эпизодам. Не трогает базу."""
    ordered = sorted(msgs, key=lambda m: (m.date, m.message_id))
    if tail is None:
        return _glue(None, ordered, cfg)
    # сообщения, пришедшие с опозданием и не влезающие в хвост, идут отдельно, без хвоста
    cutoff = tail.start_at - cfg.gap if tail.status in _JOINABLE else tail.end_at
    early = [m for m in ordered if m.date < cutoff]
    rest = [m for m in ordered if m.date >= cutoff]
    return _glue(None, early, cfg) + _glue(tail, rest, cfg)


async def build_episodes(repo: ProcessingRepo, cfg: EpisodeConfig, now: datetime) -> BuildStats:
    created = extended = 0
    for chat_id in await repo.chats_with_unassigned():
        tail = await repo.episode_tail(chat_id)
        msgs = await repo.unassigned_messages(chat_id)
        segs = segment(tail, msgs, cfg)
        c, e = await repo.apply_segments(chat_id, segs, now, cfg.gap)
        created += c
        extended += e
        log.info("episodes chat_id=%s segments=%d created=%d extended=%d", chat_id, len(segs), c, e)
    closed = await repo.close_stale(now - cfg.gap)
    return BuildStats(created, extended, closed)
