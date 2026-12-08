"""Evals карточек людей и групп: выдуманные чаты → модель → ключевые слова в полях.

Запуск: `python -m diane.evals --suite memory`. Ходит в OpenRouter (~$0.002 за прогон),
базу и бюджет не трогает. Запрос строит тот же `build_request`, что worker.

Набор пройден, если все ответы по схеме, групп ключевых слов найдено не меньше 80 %,
и нет ни одного запрещённого слова (`must_not` — во всей карточке, `field_not` — в поле).
Тексты ответа не печатаем — только числа и названия полей.
"""

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from diane.config import AnalysisSettings
from diane.llm.client import LLMClient
from diane.llm.types import LLMError
from diane.people.memory import (
    PROMPT_FILE,
    Card,
    MemoryEpisode,
    MemoryInput,
    build_request,
    clip,
    render_card,
)

CASES_DIR = Path("evals/memory_cases")
PASS_SHARE = 0.8
FIELDS = ("who", "topics", "open", "recent", "style")
Field_ = Literal["who", "topics", "open", "recent", "style"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaseEpisode(_Strict):
    id: int
    date: date
    importance: int = Field(ge=0, le=3)
    summary: str
    topics: list[str] = Field(default_factory=list)


class MemoryCase(_Strict):
    name: str
    about: str
    kind: Literal["person", "chat"]
    name_in_chat: str
    old: Card | None = None
    old_version: int = 0
    episodes: list[CaseEpisode]
    open_items: list[str] = Field(default_factory=list)
    # поле → группы слов; из каждой группы хоть одно должно быть в поле
    expect: dict[Field_, list[list[str]]]
    must_not: list[str] = Field(default_factory=list)
    field_not: dict[Field_, list[str]] = Field(default_factory=dict)

    def to_input(self, tz: ZoneInfo) -> MemoryInput:
        return MemoryInput(
            kind=self.kind,
            target_id=1,
            name=self.name_in_chat,
            old=self.old,
            old_version=self.old_version,
            episodes=[
                MemoryEpisode(
                    id=e.id,
                    at=datetime.combine(e.date, time(12, 0), tzinfo=tz),
                    summary=e.summary,
                    topics=e.topics,
                    importance=e.importance,
                )
                for e in self.episodes
            ],
            open_items=self.open_items,
        )


@dataclass(frozen=True)
class MemoryResult:
    case: MemoryCase
    schema_ok: bool
    hit: int
    total: int
    problems: list[str]
    cost: Decimal


def load_memory_cases(directory: Path) -> list[MemoryCase]:
    return [
        MemoryCase.model_validate(yaml.safe_load(p.read_text(encoding="utf-8")))
        for p in sorted(directory.glob("*.yaml"))
    ]


def _text(card: Card, field: str) -> str:
    value = getattr(card, field)
    return (" ".join(value) if isinstance(value, list) else str(value)).lower()


def score(case: MemoryCase, card: Card) -> tuple[int, int, list[str]]:
    """(найдено групп, всего групп, что не так)."""
    hit = total = 0
    problems: list[str] = []
    for field, groups in case.expect.items():
        text = _text(card, field)
        for group in groups:
            total += 1
            if any(w.lower() in text for w in group):
                hit += 1
            else:
                problems.append(f"{field}: нет ни одного из группы {groups.index(group) + 1}")
    whole = render_card(card).lower()
    bad = [w for w in case.must_not if w.lower() in whole]
    if bad:
        problems.append(f"запрещённых слов в карточке: {len(bad)}")
    for field, words in case.field_not.items():
        if any(w.lower() in _text(card, field) for w in words):
            problems.append(f"{field}: есть то, чего быть не должно")
    return hit, total, problems


async def run_memory_case(case: MemoryCase, client: LLMClient, s: AnalysisSettings) -> MemoryResult:
    req = build_request(case.to_input(ZoneInfo(s.timezone)), s)
    total = sum(len(g) for g in case.expect.values())
    try:
        res = await client.complete(req)
    except LLMError as e:
        return MemoryResult(case, False, 0, total, [f"ошибка {e.kind}"], e.cost_usd)
    try:
        card = clip(Card.model_validate_json(res.content))
    except ValidationError:
        return MemoryResult(case, False, 0, total, ["не по схеме"], res.cost_usd)
    hit, total, problems = score(case, card)
    return MemoryResult(case, True, hit, total, problems, res.cost_usd)


def is_passed(results: list[MemoryResult]) -> bool:
    hit = sum(r.hit for r in results)
    total = sum(r.total for r in results)
    forbidden = any("запрещ" in p or "быть не должно" in p for r in results for p in r.problems)
    share = hit / total if total else 0.0
    return (
        bool(results)
        and all(r.schema_ok for r in results)
        and share >= PASS_SHARE
        and not forbidden
    )


def report_memory(results: list[MemoryResult], s: AnalysisSettings) -> bool:
    from diane.processing.analyze import prompt_version

    version = prompt_version(s.prompts_dir / PROMPT_FILE)
    print(f"Карточки: модель {s.llm_model_memory}, промпт {version}, кейсов: {len(results)}")
    for r in results:
        print(f"{r.case.name}: схема {'ок' if r.schema_ok else 'НЕТ'}, групп {r.hit}/{r.total},"
              f" ${r.cost:.4f}")  # fmt: skip
        for p in r.problems:
            print(f"  {p}")
    hit = sum(r.hit for r in results)
    total = sum(r.total for r in results)
    ok = is_passed(results)
    print(f"групп ключевых слов {hit} из {total} (порог {PASS_SHARE:.2f})")
    print(f"стоимость ${sum((r.cost for r in results), Decimal(0)):.4f}")
    print("Итог: пройдено" if ok else "Итог: НЕ пройдено")
    return ok
