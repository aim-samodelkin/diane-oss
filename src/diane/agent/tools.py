"""Инструменты агента: поиск, эпизод, люди, справка, пункты. Без модели.

Один слой для бота, API и агентного цикла. Даты от модели и владельца — местные даты по
TIMEZONE; `until` включительно.
"""

from datetime import date, datetime, time, timedelta
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from diane.agent.types import EpisodeDetail, ItemRef, PersonBrief, PersonRef
from diane.config import Settings
from diane.search import hybrid
from diane.search.embed import Embedder
from diane.search.hybrid import SearchFilter, SearchResult, SearchSource

ItemKind = Literal["mine", "theirs", "wait", "all"]

ITEM_KINDS: dict[str, list[str] | None] = {
    "mine": ["promise_mine"],
    "theirs": ["promise_theirs"],
    "wait": ["request_to_me", "question_to_me"],
    "all": None,
}
# Сообщений эпизода — последние столько; людей по имени, пунктов, эпизодов в справке.
EPISODE_MESSAGES = 40
PEOPLE_LIMIT = 10
ITEMS_LIMIT = 30
BRIEF_RECENT = 5


class AgentSource(Protocol):
    async def episode(self, episode_id: int, max_messages: int) -> EpisodeDetail | None: ...

    async def find_people(self, query: str, limit: int) -> list[PersonRef]: ...

    async def person_brief(self, person_id: int, recent: int) -> PersonBrief | None: ...

    async def items(
        self, person_id: int | None, chat_id: int | None, types: list[str] | None, limit: int
    ) -> list[ItemRef]: ...


class ToolBox(Protocol):
    """Инструменты агента. `Tools` — над базой; в тестах и evals — фейки."""

    async def search(
        self,
        query: str,
        person_id: int | None = None,
        chat_id: int | None = None,
        since: date | None = None,
        until: date | None = None,
    ) -> SearchResult: ...

    async def episode(self, episode_id: int) -> EpisodeDetail | None: ...

    async def find_people(self, name: str) -> list[PersonRef]: ...

    async def person_brief(self, person_id: int) -> PersonBrief | None: ...

    async def items(
        self,
        person_id: int | None = None,
        chat_id: int | None = None,
        kind: ItemKind = "all",
    ) -> list[ItemRef]: ...


class Tools:
    def __init__(
        self,
        search_repo: SearchSource,
        agent_repo: AgentSource,
        embedder: Embedder | None,
        s: Settings,
    ) -> None:
        self._search = search_repo
        self._agent = agent_repo
        self._embedder = embedder
        self._tz = ZoneInfo(s.timezone)
        self._limit = s.search_limit
        self._model = s.embed_model

    def _midnight(self, d: date) -> datetime:
        return datetime.combine(d, time(0), tzinfo=self._tz)

    async def search(
        self,
        query: str,
        person_id: int | None = None,
        chat_id: int | None = None,
        since: date | None = None,
        until: date | None = None,
    ) -> SearchResult:
        f = SearchFilter(
            person_id=person_id,
            chat_id=chat_id,
            since=None if since is None else self._midnight(since),
            until=None if until is None else self._midnight(until + timedelta(days=1)),
        )
        return await hybrid.search(
            query, f, self._search, self._embedder, self._limit, model=self._model
        )

    async def episode(self, episode_id: int) -> EpisodeDetail | None:
        return await self._agent.episode(episode_id, EPISODE_MESSAGES)

    async def find_people(self, name: str) -> list[PersonRef]:
        return await self._agent.find_people(name, PEOPLE_LIMIT)

    async def person_brief(self, person_id: int) -> PersonBrief | None:
        return await self._agent.person_brief(person_id, BRIEF_RECENT)

    async def items(
        self,
        person_id: int | None = None,
        chat_id: int | None = None,
        kind: ItemKind = "all",
    ) -> list[ItemRef]:
        return await self._agent.items(person_id, chat_id, ITEM_KINDS[kind], ITEMS_LIMIT)
