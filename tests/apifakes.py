"""Фейки для тестов API Mini App: подпись initData, хранилища без базы, клиент."""

import hashlib
import hmac
import json
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from diane.api.tokens import token_hash
from diane.llm.budget import Budget, BudgetedLLM
from diane.miniapp.views import (
    EpisodeView,
    ItemDetail,
    MessageView,
    PersonView,
    ReportView,
    SearchHit,
)
from diane.storage.tokens import TokenInfo
from diane.views import ItemView

TOKEN = "123456:test-token"
OWNER = 1001
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)


def sign_init_data(fields: dict[str, str], bot_token: str = TOKEN) -> str:
    """initData, подписанный как в Telegram: HMAC от строки проверки ключом от токена."""
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": digest})


def init_data(uid: int = OWNER, auth: datetime = NOW, bot_token: str = TOKEN, **extra: str) -> str:
    fields = {
        "auth_date": str(int(auth.timestamp())),
        "query_id": "AAH-test",
        "user": json.dumps({"id": uid, "first_name": "Алекс"}, ensure_ascii=False),
        **extra,
    }
    return sign_init_data(fields, bot_token)


def auth_header(data: str | None = None) -> dict[str, str]:
    return {"Authorization": f"tma {data if data is not None else init_data()}"}


def make_message(message_id: int, chat_id: int = -1, outgoing: bool = False) -> MessageView:
    return MessageView(
        chat_id=chat_id,
        message_id=message_id,
        date=NOW,
        sender_name=None if outgoing else "Иван",
        outgoing=outgoing,
        text=f"сообщение {message_id}",
        reply_to=None,
        media_type=None,
        edited=False,
        deleted=False,
    )


def make_detail(item: ItemView) -> ItemDetail:
    episode = EpisodeView(
        id=7,
        chat_id=item.chat_id,
        start_at=NOW,
        end_at=NOW,
        message_count=2,
        summary="кратко",
        importance=2,
        importance_reason="потому",
        messages=[make_message(1), make_message(2, outgoing=True)],
    )
    return ItemDetail(
        item=item,
        chat_kind="supergroup",
        person_name="Иван",
        episode=episode,
        source_message_id=1,
        done_episode=None,
        link="https://t.me/c/1/1",
    )


def make_person() -> PersonView:
    return PersonView(
        id=10,
        name="Иван",
        username="ivan",
        label=None,
        chat_id=10,
        messages_30d=12,
        last_contact=NOW,
        open_items=1,
        important=True,
    )


class FakeMiniApp:
    """MiniAppRepo в памяти. `calls` — какие методы вызывались."""

    def __init__(self, details: list[ItemDetail] | None = None) -> None:
        self.details = {d.item.id: d for d in details or []}
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.counts: dict[str, tuple[int, int, int]] = {}
        self.label: str | None = "-"  # «-» — метка как в make_person

    async def item_detail(self, item_id: int) -> ItemDetail | None:
        self.calls.append(("item_detail", (item_id,)))
        return self.details.get(item_id)

    async def items(
        self,
        types: list[str] | None,
        closed: bool,
        chat_id: int | None,
        offset: int,
        limit: int,
        person_id: int | None = None,
        archived: bool = False,
    ) -> tuple[list[ItemView], int]:
        self.calls.append(
            ("archive" if archived else "items", (types, closed, chat_id, offset, limit, person_id))
        )
        views = [d.item for d in self.details.values()]
        return views, len(views)

    async def priorities(self, *args: object) -> tuple[list[ItemView], int]:
        self.calls.append(("priorities", args))
        views = [d.item for d in self.details.values()]
        return views, len(views)

    async def open_counts(
        self, chat_id: int | None, person_id: int | None, today: date
    ) -> dict[str, tuple[int, int, int]]:
        self.calls.append(("open_counts", (chat_id, person_id, today)))
        return self.counts

    async def people(
        self, query: str | None, now: datetime, offset: int, limit: int
    ) -> tuple[list[PersonView], int]:
        self.calls.append(("people", (query, now, offset, limit)))
        return [make_person()], 1

    async def person(self, person_id: int, now: datetime) -> PersonView | None:
        self.calls.append(("person", (person_id, now)))
        if person_id != 10:
            return None
        p = make_person()
        return replace(p, label=self.label) if self.label != "-" else p

    async def person_weeks(
        self, person_id: int, now: datetime, tz: ZoneInfo, weeks: int
    ) -> list[tuple[date, int, int]]:
        self.calls.append(("person_weeks", (person_id, now, tz, weeks)))
        return [(date(2026, 11, 9), 2, 1)]

    async def reports(self, offset: int, limit: int) -> tuple[list[ReportView], int]:
        self.calls.append(("reports", (offset, limit)))
        return [], 0

    async def report(self, report_id: int) -> ReportView | None:
        self.calls.append(("report", (report_id,)))
        return None

    async def search(
        self,
        q: str,
        chat_id: int | None,
        since: datetime | None,
        until: datetime | None,
        offset: int,
        limit: int,
        person_id: int | None = None,
    ) -> tuple[list[SearchHit], int]:
        self.calls.append(("search", (q, chat_id, since, until, offset, limit, person_id)))
        return [], 0

    async def episode(self, episode_id: int) -> EpisodeView | None:
        self.calls.append(("episode", (episode_id,)))
        for d in self.details.values():
            if d.episode.id == episode_id:
                return d.episode
        return None

    async def messages(
        self, chat_id: int, anchor: int | None, direction: str, limit: int
    ) -> list[MessageView]:
        self.calls.append(("messages", (chat_id, anchor, direction, limit)))
        return [make_message(k, chat_id) for k in range(1, 4)]


class FakeTokens:
    """TokensRepo в памяти: токен → имя; отозванные; журнал обращений."""

    def __init__(self, tokens: dict[str, str] | None = None) -> None:
        items = enumerate((tokens or {}).items(), start=1)
        self._by_hash = {token_hash(t): (i, n) for i, (t, n) in items}
        self.revoked: set[str] = set()
        self.checks: list[str] = []
        self.requests: list[tuple[int, str, str, int]] = []

    async def check(self, hashed: str, now: datetime) -> TokenInfo | None:
        self.checks.append(hashed)
        found = self._by_hash.get(hashed)
        if found is None or found[1] in self.revoked:
            return None
        return TokenInfo(found[0], found[1], "read", NOW, now, None)

    async def log_request(
        self, token_id: int, method: str, route: str, status: int, duration_ms: int
    ) -> None:
        assert duration_ms >= 0
        self.requests.append((token_id, method, route, status))


def budgeted(fake: Any, spent: str | None = None) -> BudgetedLLM:
    """FakeLLM за бюджетом: 0.3 $ в день, 10 $ в месяц; `spent` — уже потрачено сегодня."""
    from fakes import FakeSpendRepo  # fakes тяжёлый: только здесь

    spend = FakeSpendRepo(lambda: NOW)
    if spent is not None:
        spend.add_spent(NOW, spent)
    budget = Budget(
        spend,
        Decimal("0.3"),
        Decimal("10"),
        Decimal("0.05"),
        ZoneInfo("Europe/Moscow"),
        lambda: NOW,
    )
    return BudgetedLLM(fake, budget, spend)
