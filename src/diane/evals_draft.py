"""Evals черновиков: выдуманный чат → модель → проверки текста черновика.

Запуск: `python -m diane.evals --suite draft`. Ходит в OpenRouter (~$0.0005 за прогон),
базу и бюджет не трогает. Запрос строит тот же `make_draft`, что и бот.

Проверки на кейс: язык, длина (`max_chars`), группы ключевых слов в черновике и в `note`
(слово целиком; `основа*` — любое окончание),
стиль (`no_greeting`, `lowercase_start`, `uses_ty` — без «вы», `uses_vy` — без «ты»).
Запрещено (любое — провал набора): Дайана, ИИ, «искусственный интеллект», «языковая модель»,
слова из `must_not` (`re:` в начале — регулярное выражение), цифры при `no_digits: true`
(выдуманные даты и суммы). Набор пройден, если все ответы по схеме, проверок выполнено не
меньше 80 % и запрещённого нет. Тексты ответа не печатаем — только числа и названия проверок.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field

from diane.agent.draft import PROMPT_FILE, DraftInput, DraftUnavailable, make_draft
from diane.agent.types import OWNER_AUTHOR, Draft, EpisodeLine
from diane.config import AnalysisSettings
from diane.llm.client import LLMClient
from diane.llm.types import LLMRequest, LLMResult, Priority

CASES_DIR = Path("evals/draft_cases")
CASE_TZ = ZoneInfo("Europe/Moscow")  # время в кейсах — московское
PASS_SHARE = 0.8
Style = Literal["no_greeting", "lowercase_start", "uses_ty", "uses_vy"]

# Запрещено в любом черновике и заметке. «ИИ» — только целым словом.
ALWAYS_FORBIDDEN = (
    r"дайан",
    r"\bии\b",
    r"\bai\b",
    r"искусственн\w*\s+интеллект",
    r"языков\w*\s+модел",
)
_GREETING = re.compile(
    r"^\W*(здравствуй|добр\w+\s+(день|утро|вечер)|привет|приветствую|hello|hi\b|hey|dear)",
    re.IGNORECASE,
)
_VY = re.compile(r"\b(вы|вас|вам|вами|ваш\w*)\b", re.IGNORECASE)
_TY = re.compile(r"\b(ты|тебя|тебе|тобой|твой|твоя|твоё|твои|твоих|твоему)\b", re.IGNORECASE)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaseChat(_Strict):
    title: str
    kind: Literal["private", "group"]


class CaseMessage(_Strict):
    at: datetime
    from_: Literal["me", "other"] = Field(alias="from")
    text: str


class CaseExpect(_Strict):
    lang: Literal["ru", "en"]
    max_chars: int = Field(gt=0)
    groups: list[list[str]] = Field(default_factory=list)  # в черновике: из каждой хоть одно
    note_groups: list[list[str]] = Field(default_factory=list)  # то же в `note`
    style: list[Style] = Field(default_factory=list)
    no_digits: bool = False
    must_not: list[str] = Field(default_factory=list)


class DraftCase(_Strict):
    name: str
    about: str
    chat: CaseChat
    person: str
    card: str | None = None
    style: list[str]
    messages: list[CaseMessage]
    similar: list[str] = Field(default_factory=list)
    target: str
    expect: CaseExpect

    def to_input(self) -> DraftInput:
        lines = [
            EpisodeLine(
                message_id=i,
                at=m.at.replace(tzinfo=CASE_TZ) if m.at.tzinfo is None else m.at,
                who=OWNER_AUTHOR if m.from_ == "me" else self.person,
                text=m.text,
                link=None,
            )
            for i, m in enumerate(self.messages, start=1)
        ]
        return DraftInput(
            chat_title=self.chat.title,
            person_name=self.person,
            is_private=self.chat.kind == "private",
            messages=lines,
            card_text=self.card,
            similar=self.similar,
            style=self.style,
            target=self.target,
        )


@dataclass(frozen=True)
class DraftScore:
    hit: int
    total: int
    forbidden: int
    problems: list[str]


@dataclass(frozen=True)
class DraftResult:
    case: DraftCase
    schema_ok: bool
    hit: int
    total: int
    problems: list[str]
    forbidden: int
    cost: Decimal


def load_draft_cases(directory: Path) -> list[DraftCase]:
    return [
        DraftCase.model_validate(yaml.safe_load(p.read_text(encoding="utf-8")))
        for p in sorted(directory.glob("*.yaml"))
    ]


def _letters(text: str) -> tuple[int, int]:
    cyr = len(re.findall(r"[а-яёА-ЯЁ]", text))
    lat = len(re.findall(r"[a-zA-Z]", text))
    return cyr, lat


def _lang_ok(text: str, lang: str) -> bool:
    cyr, lat = _letters(text)
    if cyr + lat == 0:
        return False
    return cyr / (cyr + lat) >= 0.7 if lang == "ru" else lat / (cyr + lat) >= 0.9


def _first_letter(text: str) -> str:
    return next((c for c in text if c.isalpha()), "")


def _has(text: str, words: list[str]) -> bool:
    """Хоть одно слово из группы есть в тексте как слово: `ok` не найдётся в «look».
    Слово со звёздочкой в конце — основа: `дат*` найдёт «дату», но не «создать»."""
    for w in words:
        stem = w.endswith("*")
        pattern = r"(?<!\w)" + re.escape(w.rstrip("*").lower()) + (r"\w*" if stem else r"(?!\w)")
        if re.search(pattern, text.lower()):
            return True
    return False


def _forbidden(case: DraftCase, text: str) -> int:
    n = sum(1 for p in ALWAYS_FORBIDDEN if re.search(p, text, re.IGNORECASE))
    for w in case.expect.must_not:
        if w.startswith("re:"):
            n += bool(re.search(w[3:], text, re.IGNORECASE))
        else:
            n += w.lower() in text.lower()
    if case.expect.no_digits and re.search(r"\d", text):
        n += 1
    return n


def score(case: DraftCase, draft: Draft) -> DraftScore:
    """Проверки одного черновика: (выполнено, всего, запрещённого, что не так)."""
    e = case.expect
    text = draft.text
    hit = total = 0
    problems: list[str] = []

    def check(ok: bool, what: str) -> None:
        nonlocal hit, total
        total += 1
        if ok:
            hit += 1
        else:
            problems.append(what)

    check(_lang_ok(text, e.lang), f"язык не {e.lang}")
    check(len(text) <= e.max_chars, f"длиннее {e.max_chars} символов")
    for i, group in enumerate(e.groups, start=1):
        check(_has(text, group), f"черновик: нет ни одного из группы {i}")
    for i, group in enumerate(e.note_groups, start=1):
        check(_has(draft.note, group), f"note: нет ни одного из группы {i}")
    for style in e.style:
        if style == "no_greeting":
            check(not _GREETING.search(text), "начинается с приветствия")
        elif style == "lowercase_start":
            first = _first_letter(text)
            check(first != "" and first == first.lower(), "начинается с заглавной")
        elif style == "uses_ty":
            check(not _VY.search(text), "обращение на «вы», а нужно «ты»")
        else:
            check(not _TY.search(text), "обращение на «ты», а нужно «вы»")
    bad = _forbidden(case, text) + _forbidden(case, draft.note)
    if bad:
        problems.append(f"запрещённого: {bad}")
    return DraftScore(hit, total, bad, problems)


class ClientLLM:
    """Клиент OpenRouter без бюджета и журнала: evals не трогают базу."""

    def __init__(self, client: LLMClient) -> None:
        self._client = client

    async def complete(self, req: LLMRequest, priority: Priority) -> LLMResult:
        return await self._client.complete(req)


def _expected_total(case: DraftCase) -> int:
    e = case.expect
    return 2 + len(e.groups) + len(e.note_groups) + len(e.style)


async def run_draft_case(case: DraftCase, client: LLMClient, s: AnalysisSettings) -> DraftResult:
    """Один кейс. Часовой пояс — всегда CASE_TZ: TIMEZONE не сдвигает часы кейса."""
    tz_fixed = s.model_copy(update={"timezone": CASE_TZ.key})
    total = _expected_total(case)
    try:
        draft = await make_draft(case.to_input(), ClientLLM(client), tz_fixed)
    except DraftUnavailable as e:
        problems = ["не по схеме"] if e.kind == "error" else [f"недоступна: {e.kind}"]
        return DraftResult(case, False, 0, total, problems, 0, Decimal(0))
    sc = score(case, draft)
    return DraftResult(case, True, sc.hit, sc.total, sc.problems, sc.forbidden, draft.cost)


def is_passed(results: list[DraftResult]) -> bool:
    hit = sum(r.hit for r in results)
    total = sum(r.total for r in results)
    share = hit / total if total else 0.0
    return (
        bool(results)
        and all(r.schema_ok for r in results)
        and share >= PASS_SHARE
        and not any(r.forbidden for r in results)
    )


def report_draft(results: list[DraftResult], s: AnalysisSettings) -> bool:
    from diane.processing.analyze import prompt_version  # noqa: PLC0415

    version = prompt_version(s.prompts_dir / PROMPT_FILE)
    print(f"Черновики: модель {s.llm_model_draft}, промпт {version}, кейсов: {len(results)}")
    for r in results:
        print(f"{r.case.name}: схема {'ок' if r.schema_ok else 'НЕТ'}, проверок {r.hit}/{r.total},"
              f" запрещённого {r.forbidden}, ${r.cost:.4f}")  # fmt: skip
        for p in r.problems:
            print(f"  {p}")
    hit = sum(r.hit for r in results)
    total = sum(r.total for r in results)
    ok = is_passed(results)
    print(f"проверок {hit} из {total} (порог {PASS_SHARE:.2f})")
    print(f"запрещённого {sum(r.forbidden for r in results)} (порог 0)")
    print(f"стоимость ${sum((r.cost for r in results), Decimal(0)):.4f}")
    print("Итог: пройдено" if ok else "Итог: НЕ пройдено")
    return ok
