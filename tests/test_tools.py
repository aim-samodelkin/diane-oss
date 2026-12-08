from datetime import UTC, date, datetime
from typing import Any

from fakes import HashEmbedder, make_settings

from diane.agent.tools import Tools
from diane.agent.types import EpisodeDetail, ItemRef, PersonBrief, PersonRef
from diane.search.hybrid import Hit, SearchFilter


class FakeSearchRepo:
    def __init__(self) -> None:
        self.filters: list[SearchFilter] = []
        self.models: list[str | None] = []

    async def keyword(self, query: str, f: SearchFilter, limit: int) -> list[Hit]:
        self.filters.append(f)
        return []

    async def semantic(
        self, vector: list[float], f: SearchFilter, limit: int, model: str | None = None
    ) -> list[Hit]:
        self.models.append(model)
        return []


class FakeAgentRepo:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    async def episode(self, episode_id: int, max_messages: int) -> EpisodeDetail | None:
        self.calls.append(("episode", (episode_id, max_messages)))
        return None

    async def find_people(self, query: str, limit: int) -> list[PersonRef]:
        self.calls.append(("find_people", (query, limit)))
        return []

    async def person_brief(self, person_id: int, recent: int) -> PersonBrief | None:
        self.calls.append(("person_brief", (person_id, recent)))
        return None

    async def items(
        self, person_id: int | None, chat_id: int | None, types: list[str] | None, limit: int
    ) -> list[ItemRef]:
        self.calls.append(("items", (person_id, chat_id, types)))
        return []


def _tools(search: FakeSearchRepo, agent: FakeAgentRepo | None = None, **kw: object) -> Tools:
    s = make_settings(timezone="Europe/Moscow", **kw)
    return Tools(search, agent or FakeAgentRepo(), HashEmbedder(), s)  # type: ignore[arg-type]


async def test_tools_dates_inclusive_in_timezone() -> None:
    repo = FakeSearchRepo()
    tools = _tools(repo, embed_model="m1")
    res = await tools.search(
        "забор", person_id=500, chat_id=-2, since=date(2026, 11, 1), until=date(2026, 11, 3)
    )
    assert res.semantic is True
    f = repo.filters[0]
    assert f.person_id == 500
    assert f.chat_id == -2
    # полночь по Москве (UTC+3); until — включительно, т. е. до начала 4 ноября
    assert f.since == datetime(2026, 10, 31, 21, 0, tzinfo=UTC)
    assert f.until == datetime(2026, 11, 3, 21, 0, tzinfo=UTC)
    assert repo.models == ["m1"]

    await tools.search("забор")
    assert repo.filters[1] == SearchFilter()


async def test_tools_items_kinds_and_passthrough() -> None:
    agent = FakeAgentRepo()
    tools = _tools(FakeSearchRepo(), agent)
    await tools.items(kind="mine")
    await tools.items(person_id=500, kind="wait")
    await tools.items(chat_id=-2, kind="theirs")
    await tools.items()
    await tools.episode(7)
    await tools.find_people("Петя")
    await tools.person_brief(500)
    calls = agent.calls
    assert calls[:4] == [
        ("items", (None, None, ["promise_mine"])),
        ("items", (500, None, ["request_to_me", "question_to_me"])),
        ("items", (None, -2, ["promise_theirs"])),
        ("items", (None, None, None)),
    ]
    assert [c[0] for c in calls[4:]] == ["episode", "find_people", "person_brief"]
    assert calls[5][1][0] == "Петя"
