"""Фейки для тестов: Repo в памяти с теми же методами, что у настоящего."""

import hashlib
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal

from diane.agent.types import (
    DraftContext,
    EpisodeDetail,
    ForwardItem,
    ForwardMatch,
    ItemRef,
    ItemTarget,
    PersonBrief,
    PersonRef,
)
from diane.config import Settings
from diane.llm.types import LLMRequest, LLMResult
from diane.people.memory import MemoryInput
from diane.people.stats import Msg, Stats
from diane.people.weekly import PersonRow
from diane.processing.types import AnalysisRecord, EpisodeContext, LLMCallRecord, NewItem
from diane.reader.types import ChatInfo, ChatKind, ChatMode, MessageInfo, PersonInfo
from diane.search.embed import EMBED_DIM
from diane.search.hybrid import Hit, SearchResult
from diane.storage.alerts import Candidate, PendingAlert
from diane.storage.ops import Incident
from diane.storage.repo import BackfillState
from diane.storage.reports import StoredReport
from diane.views import EpisodeBrief, ItemView, SignalView, StaleItem


class FakeRepo:
    def __init__(self) -> None:
        self.chats: dict[int, tuple[ChatInfo, ChatMode]] = {}
        self.manual_modes: set[int] = set()  # чаты с ручным режимом: upsert_chat его не меняет
        self.people: dict[int, PersonInfo] = {}
        self.messages: dict[tuple[int, int], MessageInfo] = {}
        self.edits: list[tuple[int, int, str, datetime]] = []  # chat_id, message_id, old, at
        self.edited: set[tuple[int, int]] = set()
        self.deleted: dict[tuple[int, int], datetime] = {}
        self.backfill: dict[int, BackfillState] = {}
        self.meta: dict[tuple[int, int], tuple[int, int, datetime, bool]] = {}
        self.meta_state: dict[int, BackfillState] = {}
        self.beats: list[tuple[str, datetime]] = []
        self.client_ids: set[int] = set()

    async def upsert_chat(self, chat: ChatInfo, mode: ChatMode) -> ChatMode:
        if chat.id in self.manual_modes and chat.id in self.chats:
            mode = self.chats[chat.id][1]
        self.chats[chat.id] = (chat, mode)
        return mode

    async def sync_client_chats(self, chat_ids: set[int]) -> tuple[int, int]:
        groups = {
            chat_id
            for chat_id, (chat, _) in self.chats.items()
            if chat.kind in (ChatKind.GROUP, ChatKind.SUPERGROUP)
        }
        wanted = chat_ids & groups
        added = len(wanted - self.client_ids)
        removed = len(self.client_ids - wanted)
        self.client_ids = wanted
        return added, removed

    async def beat(self, name: str, now: datetime) -> None:
        self.beats.append((name, now))

    async def modes_changed_since(self, t: datetime) -> dict[int, ChatMode]:
        return {c: self.chats[c][1] for c in self.manual_modes if c in self.chats}

    async def get_chat_mode(self, chat_id: int) -> ChatMode | None:
        row = self.chats.get(chat_id)
        return None if row is None else row[1]

    async def known_chat_sizes(self) -> dict[int, int | None]:
        return {chat_id: chat.participants for chat_id, (chat, _) in self.chats.items()}

    async def max_message_ids(self) -> dict[int, int]:
        out: dict[int, int] = {}
        for chat_id, message_id in self.messages:
            out[chat_id] = max(out.get(chat_id, message_id), message_id)
        return out

    async def upsert_person(self, p: PersonInfo) -> None:
        self.people[p.id] = p

    async def save_message(self, m: MessageInfo) -> bool:
        key = (m.chat_id, m.message_id)
        if key in self.messages:
            return False
        self.messages[key] = m
        return True

    async def apply_edit(self, m: MessageInfo, edited_at: datetime) -> None:
        key = (m.chat_id, m.message_id)
        old = self.messages.get(key)
        if old is not None and old.text == m.text:
            return
        if old is not None:
            self.edits.append((m.chat_id, m.message_id, old.text, edited_at))
        self.messages[key] = replace(m) if old is None else replace(old, text=m.text)
        self.edited.add(key)

    async def mark_deleted(self, message_ids: list[int], chat_id: int | None, at: datetime) -> int:
        count = 0
        for key in self.messages:
            if key[1] not in message_ids or key in self.deleted:
                continue
            if chat_id is not None:
                if key[0] != chat_id:
                    continue
            elif self.chats.get(key[0], (None, None))[0] is None or (
                self.chats[key[0]][0].kind.value not in ("private", "group")
            ):
                continue
            self.deleted[key] = at
            count += 1
        return count

    async def get_backfill_state(self, chat_id: int) -> BackfillState | None:
        return self.backfill.get(chat_id)

    async def save_backfill_state(
        self, chat_id: int, oldest_message_id: int | None, done: bool, added: int
    ) -> None:
        prev = self.backfill.get(chat_id)
        total = added + (prev.messages if prev else 0)
        self.backfill[chat_id] = BackfillState(chat_id, oldest_message_id, done, total)

    async def save_meta(self, rows: list[tuple[int, int, datetime, bool]]) -> int:
        added = 0
        for row in rows:
            if (row[0], row[1]) not in self.meta:
                self.meta[(row[0], row[1])] = row
                added += 1
        return added

    async def get_meta_state(self, chat_id: int) -> BackfillState | None:
        return self.meta_state.get(chat_id)

    async def save_meta_state(
        self, chat_id: int, oldest_message_id: int | None, done: bool, added: int
    ) -> None:
        prev = self.meta_state.get(chat_id)
        total = added + (prev.messages if prev else 0)
        self.meta_state[chat_id] = BackfillState(chat_id, oldest_message_id, done, total)


class FakeSpendRepo:
    """Журнал llm_calls в памяти: записи с временем из `clock`."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self.calls: list[tuple[datetime, LLMCallRecord]] = []

    async def record_llm_call(self, rec: LLMCallRecord) -> None:
        self.calls.append((self._clock(), rec))

    async def spent_since(self, t: datetime) -> Decimal:
        return sum((r.cost_usd for at, r in self.calls if at >= t), Decimal(0))

    def add_spent(self, at: datetime, cost: str) -> None:
        """Подложить трату в прошлом (для тестов границ дня и месяца)."""
        rec = LLMCallRecord("t", "m", None, 0, 0, Decimal(cost), 0, True, None)
        self.calls.append((at, rec))


class FakeLLM:
    """Отдаёт заранее заданные ответы по очереди; запоминает запросы.

    Элемент очереди: строка `content` или исключение (оно будет брошено).
    `responder` (если задан) отвечает вместо очереди — по запросу, например по
    `req.episode_id`; удобно, когда вызовы идут параллельно.
    """

    def __init__(
        self,
        replies: list[str | Exception] | None = None,
        cost: Decimal = Decimal("0.001"),
        responder: Callable[[LLMRequest], str | Exception] | None = None,
    ) -> None:
        self.replies: list[str | Exception] = list(replies or [])
        self.cost = cost
        self.responder = responder
        self.requests: list[LLMRequest] = []

    @property
    def calls(self) -> int:
        return len(self.requests)

    async def complete(self, req: LLMRequest) -> LLMResult:
        self.requests.append(req)
        if self.responder is not None:
            reply = self.responder(req)
        elif not self.replies:
            raise AssertionError("FakeLLM: очередь ответов пуста")
        else:
            reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return LLMResult(
            content=reply,
            model=req.model,
            prompt_tokens=100,
            completion_tokens=50,
            cost_usd=self.cost,
            duration_ms=10,
        )


class FakeProcessingRepo:
    """ProcessingRepo в памяти — только то, что нужно `analyze_episode` и worker.

    Очередь устроена как у настоящего: молодые эпизоды и их предки в очереди — по одному
    самому старому на чат, по возрастанию `end_at`; если он ждёт родителя, чат пропускаем.
    Старше `items_since` — только когда молодых нет, по одному самому новому на чат,
    от новых к старым.
    """

    def __init__(self) -> None:
        self.episodes: dict[int, EpisodeContext] = {}
        self.status: dict[int, str] = {}
        self.skip_reasons: dict[int, str | None] = {}
        self.attempts: dict[int, int] = {}
        self.attempt_at: dict[int, datetime] = {}
        self.parents: dict[int, int] = {}  # episode_id -> parent_id
        self.message_counts: dict[int, int] = {}  # текущее episodes.message_count
        self.build_calls = 0
        # episode_id -> (запись, новые пункты, повторы, подсказки «сделано»)
        self.saved: dict[int, tuple[AnalysisRecord, list[NewItem], list[int], list[int]]] = {}

    def add(self, ctx: EpisodeContext, parent_id: int | None = None) -> None:
        self.episodes[ctx.episode_id] = ctx
        self.status[ctx.episode_id] = "closed"
        self.attempts[ctx.episode_id] = 0
        self.message_counts[ctx.episode_id] = ctx.message_count
        if parent_id is not None:
            self.parents[ctx.episode_id] = parent_id

    # Склейка эпизодов (build_episodes): сообщений без эпизода нет, считаем только вызовы.
    async def chats_with_unassigned(self) -> list[int]:
        self.build_calls += 1
        return []

    async def close_stale(self, before: datetime) -> int:
        return 0

    def _eligible(self, max_attempts: int) -> list[int]:
        return [
            i
            for i, st in self.status.items()
            if st == "closed" or (st == "failed" and self.attempts.get(i, 0) < max_attempts)
        ]

    def _pending(self, episode_id: int, max_attempts: int) -> bool:
        st = self.status.get(episode_id)
        if st == "failed":
            return self.attempts.get(episode_id, 0) < max_attempts
        return st in ("open", "closed")

    async def analysis_queue(
        self, limit: int, max_attempts: int, items_since: datetime
    ) -> list[int]:
        eligible = self._eligible(max_attempts)
        end = {i: (self.episodes[i].end_at, i) for i in eligible}
        # молодые и все их предки, которые ещё в очереди
        cands = {i for i in eligible if self.episodes[i].end_at >= items_since}
        frontier = list(cands)
        while frontier:
            par = self.parents.get(frontier.pop())
            if par in end and par not in cands:
                cands.add(par)
                frontier.append(par)
        per_chat: dict[int, int] = {}
        for i in sorted(cands, key=end.__getitem__):
            per_chat.setdefault(self.episodes[i].chat_id, i)
        recent = [
            i
            for i in per_chat.values()
            if not (i in self.parents and self._pending(self.parents[i], max_attempts))
        ]
        if recent:
            return sorted(recent, key=end.__getitem__)[:limit]
        old = [i for i in eligible if self.episodes[i].end_at < items_since]
        per_chat = {}
        for i in sorted(old, key=end.__getitem__, reverse=True):
            per_chat.setdefault(self.episodes[i].chat_id, i)
        return sorted(per_chat.values(), key=end.__getitem__, reverse=True)[:limit]

    async def queue_totals(self, max_attempts: int) -> tuple[int, int]:
        ids = self._eligible(max_attempts)
        chars = sum(len(m.text or "") for i in ids for m in self.episodes[i].messages)
        return len(ids), chars

    async def load_episode(self, episode_id: int) -> EpisodeContext:
        ctx = self.episodes[episode_id]
        return replace(ctx, message_count=self.message_counts[episode_id])

    async def save_analysis(
        self,
        episode_id: int,
        rec: AnalysisRecord,
        new_items: list[NewItem],
        seen_ids: list[int],
        done_hint_ids: list[int],
        message_count: int,
        *,
        auto_close: bool = False,
    ) -> tuple[int, int] | None:
        if self.status[episode_id] not in ("closed", "failed") or (
            self.message_counts[episode_id] != message_count
        ):
            return None
        self.saved[episode_id] = (rec, list(new_items), list(seen_ids), list(done_hint_ids))
        self.status[episode_id] = "analyzed"
        return len(new_items), 0

    async def mark_episode(
        self,
        episode_id: int,
        status: str,
        skip_reason: str | None = None,
        attempt: bool = False,
    ) -> None:
        self.status[episode_id] = status
        self.skip_reasons[episode_id] = skip_reason
        if attempt:
            self.attempts[episode_id] = self.attempts.get(episode_id, 0) + 1


def make_item(i: int, type_: str = "promise_mine", status: str = "open") -> ItemView:
    return ItemView(
        id=i,
        type=type_,
        text=f"пункт {i}",
        status=status,
        chat_id=-1,
        chat_title="Петя",
        created_at=datetime(2026, 11, 14, 12, 0, tzinfo=UTC),
        due_date=None,
        due_text=None,
        snoozed_until=None,
        suggested_done=False,
    )


class FakeReports:
    """ReportsRepo в памяти: отдаёт заданные данные, запоминает аргументы и итоги."""

    def __init__(
        self,
        episodes: list[EpisodeBrief] | None = None,
        new_items: list[ItemView] | None = None,
        stale: list[StaleItem] | None = None,
        open_count: int = 0,
        last: datetime | None = None,
    ) -> None:
        self._episodes = episodes or []
        self._new = new_items or []
        self._stale = stale or []
        self._open = open_count
        self.calls: dict[str, tuple[object, ...]] = {}
        self.saved: list[dict[str, object]] = []
        self.sent: dict[int, int | None] = {}
        self.attempts: dict[int, int] = {}
        self.attempt_at: dict[int, datetime] = {}
        self._last = last

    async def episodes(
        self,
        start: datetime,
        end: datetime,
        lookback_since: datetime,
        min_importance: int,
        limit: int,
    ) -> list[EpisodeBrief]:
        self.calls["episodes"] = (start, end, lookback_since, min_importance, limit)
        return self._episodes

    async def new_items(
        self, start: datetime, end: datetime, lookback_since: datetime
    ) -> list[ItemView]:
        self.calls["new_items"] = (start, end, lookback_since)
        return self._new

    async def stale_items(
        self, today: date, start: datetime, end: datetime, limit: int
    ) -> list[StaleItem]:
        self.calls["stale_items"] = (today, start, end, limit)
        return self._stale

    async def open_count(self) -> int:
        return self._open

    async def last_end(self, kind: str = "daily") -> datetime | None:
        ends = [r["end"] for r in self.saved if r["kind"] == kind]
        if self._last is not None and kind == "daily":
            ends.append(self._last)
        return max(ends) if ends else None  # type: ignore[type-var,return-value]

    async def save(
        self,
        kind: str,
        start: datetime,
        end: datetime,
        text: str,
        item_ids: list[int],
        model: str | None,
        cost: Decimal,
    ) -> int:
        self.saved.append(
            {"kind": kind, "start": start, "end": end, "text": text, "item_ids": item_ids}
        )
        return len(self.saved)

    async def mark_sent(self, report_id: int, message_id: int | None) -> None:
        self.sent[report_id] = message_id

    async def bump_attempt(self, report_id: int, now: datetime) -> None:
        self.attempts[report_id] = self.attempts.get(report_id, 0) + 1
        self.attempt_at[report_id] = now

    async def unsent(self, since: datetime, max_attempts: int) -> list[StoredReport]:
        return [
            StoredReport(
                n,
                str(r["kind"]),
                str(r["text"]),
                list(r["item_ids"]),  # type: ignore[call-overload]
                r["end"],  # type: ignore[arg-type]
                self.attempts.get(n, 0),
                self.attempt_at.get(n),
            )
            for n, r in enumerate(self.saved, start=1)
            if r["kind"] in ("daily", "weekly")
            and n not in self.sent
            and self.attempts.get(n, 0) < max_attempts
        ]


def make_settings(**kw: object) -> Settings:
    """Настройки для тестов: без .env, база — заглушка."""
    url = "postgresql+asyncpg://u:p@h/d"
    return Settings(_env_file=None, database_url=url, **kw)  # type: ignore[call-arg,arg-type]


def make_incident(
    key: str, opened: datetime, resolved: datetime | None = None, **kw: object
) -> Incident:
    base: dict[str, object] = {
        "id": 1,
        "key": key,
        "opened_at": opened,
        "resolved_at": resolved,
        "detail": None,
        "notified": False,
        "resolved_notified": False,
    }
    base.update(kw)
    return Incident(**base)  # type: ignore[arg-type]


class FakeOps:
    def __init__(self, beats: dict[str, datetime] | None = None) -> None:
        self.beats = beats or {}
        self.incidents: list[Incident] = []

    async def beat(self, name: str, now: datetime, detail: object = None) -> None:
        self.beats[name] = now

    async def heartbeats(self) -> dict[str, datetime]:
        return self.beats

    async def open_incidents(self) -> dict[str, Incident]:
        return {i.key: i for i in self.incidents if i.resolved_at is None}

    async def open_incident(self, key: str, at: datetime, detail: str | None = None) -> bool:
        if any(i.key == key and i.resolved_at is None for i in self.incidents):
            return False
        self.incidents.append(make_incident(key, at, id=len(self.incidents) + 1, detail=detail))
        return True

    async def resolve(self, key: str, now: datetime) -> bool:
        for n, i in enumerate(self.incidents):
            if i.key == key and i.resolved_at is None:
                self.incidents[n] = Incident(**{**i.__dict__, "resolved_at": now})
                return True
        return False

    async def pending(self, keys: set[str]) -> list[Incident]:
        return [
            i
            for i in self.incidents
            if i.key in keys
            and (not i.notified or (i.resolved_at is not None and not i.resolved_notified))
        ]

    async def mark_notified(self, incident_id: int, resolved: bool) -> None:
        for n, i in enumerate(self.incidents):
            if i.id == incident_id:
                upd = (
                    {"notified": True, "resolved_notified": True}
                    if resolved
                    else {"notified": True}
                )
                self.incidents[n] = Incident(**{**i.__dict__, **upd})


class FakePeople:
    """PeopleRepo в памяти: строки статистики, сохранённые contact_stats, запуски."""

    def __init__(self, rows: dict[int, list[Msg]] | None = None) -> None:
        self.rows = rows or {}
        self.saved: list[dict[int, tuple[Stats, int, bool]]] = []
        self.runs: dict[str, datetime] = {}
        self.fail = 0
        self.person_list: list[PersonRow] = []
        self.counts = (0, 0)
        self.targets: list[MemoryInput] = []
        self.cards: list[dict[str, object]] = []

    async def stats_rows(self, since: datetime) -> dict[int, list[Msg]]:
        if self.fail:
            self.fail -= 1
            raise RuntimeError("db down")
        return {k: [m for m in v if m.at >= since] for k, v in self.rows.items()}

    async def save_stats(self, rows: dict[int, tuple[Stats, int, bool]], now: datetime) -> None:
        self.saved.append(rows)

    async def person_rows(self) -> list[PersonRow]:
        return self.person_list

    async def item_counts(self, today: date) -> tuple[int, int]:
        return self.counts

    async def memory_targets(self, limit: int, max_episodes: int) -> list[MemoryInput]:
        return self.targets[:limit]

    async def save_card(self, **kw: object) -> None:
        self.cards.append(kw)

    async def last_slot(self, name: str) -> datetime | None:
        return self.runs.get(name)

    async def mark_run(self, name: str, slot: datetime, now: datetime) -> None:
        self.runs[name] = slot


_WORD = re.compile(r"\w+")


class HashEmbedder:
    """Детерминированные векторы без модели: слово → измерение по хешу.

    Нижний регистр, без пунктуации, вектор нормализован: общие слова дают большее
    косинусное сходство. Запросы и тексты в одном пространстве.
    """

    def __init__(self) -> None:
        self.query_calls: list[list[str]] = []
        self.passage_calls: list[list[str]] = []

    def load(self) -> None:
        pass

    @staticmethod
    def vector(text: str) -> list[float]:
        v = [0.0] * EMBED_DIM
        for word in _WORD.findall(text.lower()):
            h = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big")
            v[h % EMBED_DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in v))
        if norm == 0:
            v[0] = 1.0
            return v
        return [x / norm for x in v]

    async def queries(self, texts: list[str]) -> list[list[float]]:
        self.query_calls.append(list(texts))
        return [self.vector(t) for t in texts]

    async def passages(self, texts: list[str]) -> list[list[float]]:
        self.passage_calls.append(list(texts))
        return [self.vector(t) for t in texts]


class FakeToolBox:
    """Инструменты агента в памяти: заданные ответы, журнал вызовов (имя, аргументы)."""

    def __init__(
        self,
        hits: list[Hit] | None = None,
        episodes: dict[int, EpisodeDetail] | None = None,
        people: list[PersonRef] | None = None,
        briefs: dict[int, PersonBrief] | None = None,
        items: list[ItemRef] | None = None,
    ) -> None:
        self.hits = list(hits or [])
        self.episodes = dict(episodes or {})
        self.people = list(people or [])
        self.briefs = dict(briefs or {})
        self.item_refs = list(items or [])
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def search(
        self,
        query: str,
        person_id: int | None = None,
        chat_id: int | None = None,
        since: date | None = None,
        until: date | None = None,
    ) -> SearchResult:
        self.calls.append(("search", (query, person_id, chat_id, since, until)))
        return SearchResult(hits=list(self.hits), semantic=True)

    async def episode(self, episode_id: int) -> EpisodeDetail | None:
        self.calls.append(("episode", (episode_id,)))
        return self.episodes.get(episode_id)

    async def find_people(self, name: str) -> list[PersonRef]:
        self.calls.append(("find_people", (name,)))
        return list(self.people)

    async def person_brief(self, person_id: int) -> PersonBrief | None:
        self.calls.append(("person_brief", (person_id,)))
        return self.briefs.get(person_id)

    async def items(
        self, person_id: int | None = None, chat_id: int | None = None, kind: str = "all"
    ) -> list[ItemRef]:
        self.calls.append(("items", (person_id, chat_id, kind)))
        return list(self.item_refs)


def make_hit(
    episode_id: int | None = 11,
    text: str = "Решили везти плитку в четверг",
    chat_kind: str = "supergroup",
    chat_title: str = "Ремонт",
    at: datetime = datetime(2026, 10, 5, 11, 0, tzinfo=UTC),
) -> Hit:
    link = "https://t.me/c/123/45" if chat_kind == "supergroup" else None
    chat_id = -1000000000123 if chat_kind == "supergroup" else 501
    return Hit(episode_id, chat_id, chat_title, chat_kind, 45, at, text, 1.0, link)


@dataclass
class FakeAlertRow:
    id: int
    episode_id: int
    status: str
    item_ids: list[int]
    end_at: datetime
    attempts: int = 0
    sent_at: datetime | None = None
    message_id: int | None = None
    reaction: str | None = None


class FakeAlerts:
    """AlertsRepo в памяти. `episodes` — разобранные эпизоды важности 3 (кандидаты),
    `items` — пункты по id (текущий статус)."""

    def __init__(self) -> None:
        self.episodes: list[Candidate] = []
        self.items: dict[int, ItemView] = {}
        self.rows: dict[int, FakeAlertRow] = {}
        self.feedback: list[tuple[int, str]] = []

    def add_episode(
        self,
        episode_id: int,
        end_at: datetime,
        items: list[ItemView],
        reseen: list[ItemView] | None = None,
    ) -> None:
        for it in items:
            self.items[it.id] = it
        found = [(i.id, i.type, True) for i in items] + [
            (i.id, i.type, False) for i in reseen or []
        ]
        self.episodes.append(Candidate(episode_id, -1, end_at, found))

    def close_item(self, item_id: int, status: str = "done") -> None:
        self.items[item_id] = replace(self.items[item_id], status=status)

    def by_episode(self, episode_id: int) -> FakeAlertRow:
        return next(r for r in self.rows.values() if r.episode_id == episode_id)

    async def fresh_candidates(self, since: datetime, min_importance: int) -> list[Candidate]:
        taken = {r.episode_id for r in self.rows.values()}
        fresh = [c for c in self.episodes if c.end_at >= since and c.episode_id not in taken]
        return [
            replace(c, items=[it for it in c.items if self.items[it[0]].status == "open"])
            for c in sorted(fresh, key=lambda c: c.end_at)
        ]

    async def signaled_item_ids(self) -> set[int]:
        return {
            i for r in self.rows.values() if r.status in ("pending", "sent") for i in r.item_ids
        }

    async def create(self, c: Candidate, item_ids: list[int], status: str) -> int | None:
        if any(r.episode_id == c.episode_id for r in self.rows.values()):
            return None
        new_id = len(self.rows) + 1
        self.rows[new_id] = FakeAlertRow(new_id, c.episode_id, status, item_ids, c.end_at)
        return new_id

    async def pending(self) -> list[PendingAlert]:
        rows = sorted(
            (r for r in self.rows.values() if r.status == "pending"), key=lambda r: r.end_at
        )
        return [PendingAlert(r.id, r.end_at, r.attempts) for r in rows]

    async def sent_since(self, since: datetime) -> int:
        return sum(
            1
            for r in self.rows.values()
            if r.status == "sent" and r.sent_at is not None and r.sent_at >= since
        )

    async def mark_sent(self, alert_id: int, message_id: int | None, now: datetime) -> None:
        r = self.rows[alert_id]
        r.status, r.message_id, r.sent_at = "sent", message_id, now
        r.attempts += 1

    async def set_status(self, alert_id: int, status: str) -> None:
        self.rows[alert_id].status = status

    async def set_items(self, alert_id: int, item_ids: list[int]) -> None:
        self.rows[alert_id].item_ids = item_ids

    async def send_failed(self, alert_id: int) -> int:
        self.rows[alert_id].attempts += 1
        return self.rows[alert_id].attempts

    async def view(self, alert_id: int) -> SignalView | None:
        r = self.rows.get(alert_id)
        if r is None:
            return None
        return SignalView(
            alert_id=r.id,
            chat_title="Петя",
            summary=f"сводка {r.episode_id}",
            reason="потому",
            end_at=r.end_at,
            items=[self.items[i] for i in r.item_ids],
            reaction=r.reaction,
        )

    async def react(
        self, alert_id: int, kind: str, now: datetime
    ) -> tuple[SignalView | None, bool]:
        r = self.rows.get(alert_id)
        if r is None:
            return None, False
        changed = r.reaction != kind
        if changed:
            r.reaction = kind
            self.feedback.append((alert_id, kind))
        return await self.view(alert_id), changed


class FakeDrafts:
    """AgentRepo для черновика: цель пункта, контекст чата, «плохой черновик»."""

    def __init__(self, target: ItemTarget | None, ctx: DraftContext | None) -> None:
        self.target = target
        self.ctx = ctx
        self.asked: list[tuple[int, datetime | None, int, int]] = []
        self.bad: list[int] = []

    async def item_target(self, item_id: int) -> ItemTarget | None:
        return self.target

    async def draft_context(
        self, chat_id: int, before: datetime | None, messages: int, style: int
    ) -> DraftContext | None:
        self.asked.append((chat_id, before, messages, style))
        return self.ctx

    async def bad_draft(self, item_id: int, now: datetime) -> bool:
        if self.target is None or self.target.id != item_id:
            return False
        self.bad.append(item_id)
        return True


class FakeForwards:
    """AgentRepo для пересылок: заданный итог поиска, журнал запросов и созданных пунктов.
    Первый созданный пункт получает id `new_id`, дальше возвращается он же."""

    def __init__(self, match: ForwardMatch | None = None, new_id: int = 77) -> None:
        self.match = match
        self.new_id = new_id
        self.existing: int | None = None
        self.asked: list[tuple[int | None, bool, datetime, str]] = []
        self.created: list[tuple[ForwardMatch, ForwardItem, datetime | None]] = []

    async def match_forward(
        self, sender_id: int | None, from_owner: bool, at: datetime, text: str
    ) -> ForwardMatch | None:
        self.asked.append((sender_id, from_owner, at, text))
        return self.match

    async def forward_item_id(self, m: ForwardMatch) -> int | None:
        return self.existing

    async def create_forward_item(
        self, m: ForwardMatch, fi: ForwardItem, now: datetime, remind_at: datetime | None
    ) -> int:
        self.created.append((m, fi, remind_at))
        if self.existing is None:
            self.existing = self.new_id
        return self.existing


class FakeReminders:
    """Напоминания в памяти: `due` — пункты к отправке, `marked` — отмеченные."""

    def __init__(self, due: list[ItemView]) -> None:
        self.due = list(due)
        self.marked: list[tuple[int, datetime]] = []

    async def due_reminders(self, now: datetime) -> list[ItemView]:
        done = {i for i, _ in self.marked}
        return [v for v in self.due if v.id not in done]

    async def mark_reminded(self, item_id: int, now: datetime, seen: datetime | None) -> None:
        self.marked.append((item_id, now))
