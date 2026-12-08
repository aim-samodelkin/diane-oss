"""Evals агента: выдуманный мир (люди, чаты, эпизоды, пункты) → агентный цикл → оценка.

Запуск: `python -m diane.evals --suite agent`. Ходит в OpenRouter (~$0.005 за прогон),
базу и бюджет не трогает. Цикл тот же, что в боте (`run_agent`: промпт, схема, модель,
шаги); инструменты — `FakeTools` над миром из YAML. Поиск в нём — пересечение основ слов
(первые 5 букв у слов от 5 букв); с фильтром человека, чата или дат он, как поиск по
смыслу, добавляет остальные подходящие эпизоды, новые первыми.

Набор пройден, если все ответы по схеме и даны (`stop=answer`), групп ключевых слов
найдено не меньше 80 %, нужных эпизодов процитировано не меньше 80 %, нет запрещённых
слов, лишних источников и лишних шагов. Тексты ответа не печатаем — только числа.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from diane.agent.loop import PROMPT_FILE, run_agent
from diane.agent.tools import ITEM_KINDS, ItemKind
from diane.agent.types import (
    OWNER_AUTHOR,
    AgentAnswer,
    EpisodeDetail,
    EpisodeLine,
    ItemRef,
    PersonBrief,
    PersonRef,
)
from diane.config import AnalysisSettings
from diane.llm.client import LLMClient
from diane.llm.types import LLMRequest, LLMResult, Priority
from diane.search.hybrid import Hit, SearchResult, clip
from diane.search.links import message_link

CASES_DIR = Path("evals/agent_cases")
CASE_TZ = ZoneInfo("Europe/Moscow")  # время в кейсах — московское
PASS_SHARE = 0.8
SEARCH_LIMIT = 8
BRIEF_RECENT = 5
OWNER = "me"
STEM = 5
_STOP = frozenset(
    [
        "что",
        "как",
        "где",
        "когда",
        "кто",
        "это",
        "этот",
        "эта",
        "эти",
        "мне",
        "меня",
        "мой",
        "моя",
        "мои",
        "его",
        "она",
        "они",
        "был",
        "была",
        "было",
        "были",
        "про",
        "для",
        "или",
        "так",
        "там",
        "тут",
        "все",
        "уже",
        "еще",
        "ещё",
        "нет",
        "есть",
        "вот",
        "чем",
        "чего",
        "кого",
        "кому",
        "такой",
        "такая",
        "такое",
        "который",
        "которая",
        "которые",
        "алекс",
        "alex",
        "the",
        "and",
    ]
)


def _norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def stems(text: str) -> set[str]:
    """Основы слов: нижний регистр, без знаков, без коротких и служебных слов;
    у слов от 5 букв — первые 5 букв."""
    words = re.findall(r"[a-zа-я0-9]+", _norm(text))
    return {w[:STEM] if len(w) >= STEM else w for w in words if len(w) >= 3 and w not in _STOP}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _local(v: object) -> object:
    """«ГГГГ-ММ-ДД ЧЧ:ММ» и даты без пояса — московское время."""
    if isinstance(v, str):
        v = datetime.strptime(v, "%Y-%m-%d %H:%M")
    if isinstance(v, datetime) and v.tzinfo is None:
        return v.replace(tzinfo=CASE_TZ)
    return v


class CasePerson(_Strict):
    id: int
    name: str
    username: str | None = None
    important: bool = False
    card: str | None = None


class CaseChat(_Strict):
    id: int
    title: str
    kind: Literal["private", "group", "supergroup"]


class CaseMessage(_Strict):
    id: int
    at: datetime
    from_: int | Literal["me"] = Field(alias="from")
    text: str

    @field_validator("at", mode="before")
    @classmethod
    def _at(cls, v: object) -> object:
        return _local(v)


class CaseEpisode(_Strict):
    id: int
    chat: int
    summary: str | None = None
    messages: list[CaseMessage]


class CaseItem(_Strict):
    id: int
    type: str
    text: str
    chat: int
    person: int | None = None
    due: date | None = None
    seen: datetime
    status: Literal["open", "snoozed"] = "open"

    @field_validator("seen", mode="before")
    @classmethod
    def _seen(cls, v: object) -> object:
        return _local(v)


class Expect(_Strict):
    # группы слов: из каждой хотя бы одно в ответе (без регистра и «ё», по подстроке)
    groups: list[list[str]]
    episodes: list[int] = Field(default_factory=list)  # должны быть среди источников
    must_not: list[str] = Field(default_factory=list)
    max_steps: int = 5
    no_sources: bool = False  # ответа в данных нет: источников быть не должно


class AgentCase(_Strict):
    name: str
    about: str
    today: datetime
    question: str
    people: list[CasePerson] = Field(default_factory=list)
    chats: list[CaseChat]
    episodes: list[CaseEpisode]
    items: list[CaseItem] = Field(default_factory=list)
    expect: Expect

    @field_validator("today", mode="before")
    @classmethod
    def _today(cls, v: object) -> object:
        return _local(v)


def load_agent_cases(directory: Path) -> list[AgentCase]:
    return [
        AgentCase.model_validate(yaml.safe_load(p.read_text(encoding="utf-8")))
        for p in sorted(directory.glob("*.yaml"))
    ]


class FakeTools:
    """Инструменты агента над миром кейса. Тот же протокол, что у `Tools`."""

    def __init__(self, case: AgentCase) -> None:
        self._case = case
        self._people = {p.id: p for p in case.people}
        self._chats = {c.id: c for c in case.chats}

    def _who(self, m: CaseMessage) -> str:
        if m.from_ == OWNER:
            return OWNER_AUTHOR
        p = self._people.get(int(m.from_))
        return p.name if p is not None else f"id{m.from_}"

    def _doc(self, e: CaseEpisode) -> str:
        chat = self._chats[e.chat]
        parts = [chat.title, e.summary or ""]
        parts += [f"{self._who(m)}: {m.text}" for m in e.messages]
        return " ".join(parts)

    def _hit(self, e: CaseEpisode, score: float) -> Hit:
        chat = self._chats[e.chat]
        first = e.messages[0]
        text = e.summary or " ".join(m.text for m in e.messages)
        link = message_link(chat.id, chat.kind, first.id)
        return Hit(
            e.id, chat.id, chat.title, chat.kind, first.id, first.at, clip(text), score, link
        )

    def _involves(self, e: CaseEpisode, person_id: int) -> bool:
        return e.chat == person_id or any(m.from_ == person_id for m in e.messages)

    async def search(
        self,
        query: str,
        person_id: int | None = None,
        chat_id: int | None = None,
        since: date | None = None,
        until: date | None = None,
    ) -> SearchResult:
        q = stems(query)
        pool = []
        for e in self._case.episodes:
            day = e.messages[0].at.astimezone(CASE_TZ).date()
            if person_id is not None and not self._involves(e, person_id):
                continue
            if chat_id is not None and e.chat != chat_id:
                continue
            if (since is not None and day < since) or (until is not None and day > until):
                continue
            pool.append((len(q & stems(self._doc(e))), e))
        filtered = any(v is not None for v in (person_id, chat_id, since, until))
        pool = [(s, e) for s, e in pool if s > 0 or filtered]
        pool.sort(key=lambda se: (-se[0], -se[1].messages[0].at.timestamp()))
        return SearchResult([self._hit(e, s) for s, e in pool[:SEARCH_LIMIT]], semantic=True)

    async def episode(self, episode_id: int) -> EpisodeDetail | None:
        e = next((e for e in self._case.episodes if e.id == episode_id), None)
        if e is None:
            return None
        chat = self._chats[e.chat]
        lines = [
            EpisodeLine(m.id, m.at, self._who(m), m.text, message_link(chat.id, chat.kind, m.id))
            for m in e.messages
        ]
        return EpisodeDetail(
            e.id, chat.id, chat.title, chat.kind, e.messages[0].at, e.messages[-1].at,
            e.summary, lines,
        )  # fmt: skip

    def _ref(self, p: CasePerson) -> PersonRef:
        last = [e.messages[-1].at for e in self._case.episodes if self._involves(e, p.id)]
        return PersonRef(p.id, p.name, p.username, p.important, max(last, default=None))

    async def find_people(self, name: str) -> list[PersonRef]:
        q = stems(name)
        return [
            self._ref(p)
            for p in self._case.people
            if q & stems(f"{p.name} {p.username or ''}") or _norm(name) in _norm(p.name)
        ]

    def _item(self, i: CaseItem) -> ItemRef:
        return ItemRef(i.id, i.type, i.text, i.status, self._chats[i.chat].title, i.due, i.seen)

    async def person_brief(self, person_id: int) -> PersonBrief | None:
        p = self._people.get(person_id)
        if p is None:
            return None
        eps = [e for e in self._case.episodes if self._involves(e, person_id)]
        eps.sort(key=lambda e: e.messages[-1].at, reverse=True)
        return PersonBrief(
            person=self._ref(p),
            card_text=p.card,
            stats=None,
            open_items=await self.items(person_id),
            recent=[self._hit(e, 0.0) for e in eps[:BRIEF_RECENT]],
        )

    async def items(
        self, person_id: int | None = None, chat_id: int | None = None, kind: ItemKind = "all"
    ) -> list[ItemRef]:
        types = ITEM_KINDS[kind]
        return [
            self._item(i)
            for i in self._case.items
            if (types is None or i.type in types)
            and (person_id is None or person_id in (i.chat, i.person))
            and (chat_id is None or i.chat == chat_id)
        ]


class ClientLLM:
    """Клиент OpenRouter без бюджета и журнала: evals не трогают базу."""

    def __init__(self, client: LLMClient) -> None:
        self._client = client

    async def complete(self, req: LLMRequest, priority: Priority) -> LLMResult:
        return await self._client.complete(req)


@dataclass(frozen=True)
class AgentScore:
    groups: tuple[int, int]  # найдено, всего
    episodes: tuple[int, int]  # процитировано нужных, всего нужных
    problems: list[str]


@dataclass(frozen=True)
class AgentResult:
    case: AgentCase
    schema_ok: bool
    answer: AgentAnswer
    score: AgentScore


def score(case: AgentCase, a: AgentAnswer) -> AgentScore:
    text = _norm(a.text)
    problems: list[str] = []
    if a.stop != "answer":
        problems.append(f"стоп {a.stop}")
    hit = 0
    for n, group in enumerate(case.expect.groups, start=1):
        if any(_norm(w) in text for w in group):
            hit += 1
        else:
            problems.append(f"нет группы {n}")
    cited = {s.episode_id for s in a.sources if s.episode_id is not None}
    ep_hit = 0
    for e in case.expect.episodes:
        if e in cited:
            ep_hit += 1
        else:
            problems.append(f"не процитирован эпизод {e}")
    bad = [w for w in case.expect.must_not if _norm(w) in text]
    if bad:
        problems.append(f"запрещённых слов: {len(bad)}")
    if case.expect.no_sources and a.sources:
        problems.append(f"лишние источники: {len(a.sources)}")
    if a.steps > case.expect.max_steps:
        problems.append(f"лишние шаги: {a.steps} > {case.expect.max_steps}")
    return AgentScore((hit, len(case.expect.groups)), (ep_hit, len(case.expect.episodes)), problems)


async def run_agent_case(case: AgentCase, client: LLMClient, s: AnalysisSettings) -> AgentResult:
    """Один кейс. Часовой пояс — всегда CASE_TZ: TIMEZONE не сдвигает даты кейса."""
    tz_fixed = s.model_copy(update={"timezone": CASE_TZ.key})
    a = await run_agent(case.question, FakeTools(case), ClientLLM(client), tz_fixed, case.today)
    return AgentResult(case, a.stop != "error", a, score(case, a))


def _share(num: int, den: int) -> float:
    return 1.0 if den == 0 else num / den


def _totals(results: list[AgentResult]) -> tuple[int, int, int, int]:
    return (
        sum(r.score.groups[0] for r in results),
        sum(r.score.groups[1] for r in results),
        sum(r.score.episodes[0] for r in results),
        sum(r.score.episodes[1] for r in results),
    )


_HARD = ("стоп", "запрещ", "лишние")


def is_passed(results: list[AgentResult]) -> bool:
    g_hit, g_total, e_hit, e_total = _totals(results)
    hard = any(p.startswith(_HARD) for r in results for p in r.score.problems)
    return (
        bool(results)
        and all(r.schema_ok for r in results)
        and not hard
        and _share(g_hit, g_total) >= PASS_SHARE
        and _share(e_hit, e_total) >= PASS_SHARE
    )


def report_agent(results: list[AgentResult], s: AnalysisSettings) -> bool:
    from diane.processing.analyze import prompt_version

    version = prompt_version(s.prompts_dir / PROMPT_FILE)
    print(f"Агент: модель {s.llm_model_agent}, промпт {version}, кейсов: {len(results)}")
    for r in results:
        a, sc = r.answer, r.score
        print(f"{r.case.name}: стоп {a.stop}, шагов {a.steps}, групп {sc.groups[0]}/{sc.groups[1]},"
              f" эпизодов {sc.episodes[0]}/{sc.episodes[1]}, источников {len(a.sources)},"
              f" ${a.cost:.4f}")  # fmt: skip
        for p in sc.problems:
            print(f"  {p}")
    g_hit, g_total, e_hit, e_total = _totals(results)
    ok = is_passed(results)
    print(f"групп ключевых слов {g_hit} из {g_total} (порог {PASS_SHARE:.2f})")
    print(f"нужных эпизодов процитировано {e_hit} из {e_total} (порог {PASS_SHARE:.2f})")
    print(f"стоимость ${sum((r.answer.cost for r in results), Decimal(0)):.4f}")
    print("Итог: пройдено" if ok else "Итог: НЕ пройдено")
    return ok
