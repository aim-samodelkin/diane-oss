"""Evals пункта из пересланного сообщения: выдуманное сообщение → модель → проверки пункта.

Запуск: `python -m diane.evals --suite forward`. Ходит в OpenRouter (~$0.0005 за прогон),
базу и бюджет не трогает. Запрос строит тот же `ask_model`, что и бот (промпт
`prompts/forward_item.md`, модель `LLM_MODEL_AGENT`).

Проверки на кейс: тип пункта (отдельно), срок (`due_days` от `today` кейса; null — срока
нет), группы ключевых слов в тексте пункта (слово целиком; `основа*` — любое окончание).
Запрещено (любое — провал набора): слова из `must_not` (`re:` в начале — регулярное
выражение). Набор пройден, если все ответы по схеме, тип верен не меньше чем в 5 из 6
кейсов, остальных проверок выполнено не меньше 80 % и запрещённого нет. Тексты ответа не
печатаем — только числа, типы и названия проверок.

Без базы и поиска: на сервере в образе может не быть fastembed и pgvector.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from diane.agent.forward import PROMPT_FILE, ForwardUnavailable, ask_model
from diane.agent.types import ForwardItem
from diane.config import AnalysisSettings
from diane.llm.client import LLMClient
from diane.llm.types import LLMRequest, LLMResult, Priority
from diane.processing.schema import ItemType

CASES_DIR = Path("evals/forward_cases")
TYPE_SHARE = 5 / 6
PASS_SHARE = 0.8


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaseExpect(_Strict):
    type: ItemType
    due_days: int | None = None  # срок = today + due_days; None — срока быть не должно
    check_due: bool = True  # False — срок не проверяем
    groups: list[list[str]] = Field(default_factory=list)  # в тексте: из каждой хоть одно
    must_not: list[str] = Field(default_factory=list)


class ForwardCase(_Strict):
    name: str
    about: str
    today: date
    outgoing: bool  # сообщение владельца
    sender: str  # автор; для исходящих — роль владельца
    text: str
    expect: CaseExpect


@dataclass(frozen=True)
class ForwardScore:
    type_ok: bool
    hit: int
    total: int
    forbidden: int
    problems: list[str]


@dataclass(frozen=True)
class ForwardResult:
    case: ForwardCase
    schema_ok: bool
    type_ok: bool
    hit: int
    total: int
    problems: list[str]
    forbidden: int
    cost: Decimal


def load_forward_cases(directory: Path) -> list[ForwardCase]:
    return [
        ForwardCase.model_validate(yaml.safe_load(p.read_text(encoding="utf-8")))
        for p in sorted(directory.glob("*.yaml"))
    ]


def _has(text: str, words: list[str]) -> bool:
    """Хоть одно слово из группы есть в тексте как слово; `основа*` — любое окончание."""
    low = text.lower().replace("ё", "е")
    for w in words:
        stem = w.endswith("*")
        word = w.rstrip("*").lower().replace("ё", "е")
        pattern = r"(?<!\w)" + re.escape(word) + (r"\w*" if stem else r"(?!\w)")
        if re.search(pattern, low):
            return True
    return False


def _forbidden(case: ForwardCase, text: str) -> int:
    n = 0
    for w in case.expect.must_not:
        if w.startswith("re:"):
            n += bool(re.search(w[3:], text, re.IGNORECASE))
        else:
            n += w.lower() in text.lower()
    return n


def score(case: ForwardCase, fi: ForwardItem) -> ForwardScore:
    """Проверки одного пункта: тип отдельно; срок и группы слов — в общий счёт."""
    e = case.expect
    hit = total = 0
    problems: list[str] = []

    def check(ok: bool, what: str) -> None:
        nonlocal hit, total
        total += 1
        if ok:
            hit += 1
        else:
            problems.append(what)

    type_ok = fi.type == e.type
    if not type_ok:
        problems.append(f"тип {fi.type}, ждали {e.type}")
    if e.check_due:
        want = None if e.due_days is None else case.today + timedelta(days=e.due_days)
        got = "нет" if fi.due_date is None else f"{fi.due_date:%d.%m}"
        check(
            fi.due_date == want, f"срок {got}, ждали {'нет' if want is None else f'{want:%d.%m}'}"
        )
    for i, group in enumerate(e.groups, start=1):
        check(_has(fi.text, group), f"текст: нет ни одного из группы {i}")
    bad = _forbidden(case, fi.text)
    if bad:
        problems.append(f"запрещённого: {bad}")
    return ForwardScore(type_ok, hit, total, bad, problems)


class ClientLLM:
    """Клиент OpenRouter без бюджета и журнала: evals не трогают базу."""

    def __init__(self, client: LLMClient) -> None:
        self._client = client

    async def complete(self, req: LLMRequest, priority: Priority) -> LLMResult:
        return await self._client.complete(req)


def _expected_total(case: ForwardCase) -> int:
    return int(case.expect.check_due) + len(case.expect.groups)


async def run_forward_case(
    case: ForwardCase, client: LLMClient, s: AnalysisSettings
) -> ForwardResult:
    total = _expected_total(case)
    try:
        fi = await ask_model(
            case.text, case.outgoing, case.sender, case.today, ClientLLM(client), s
        )
    except ForwardUnavailable as e:
        problems = ["не по схеме"] if e.kind == "error" else [f"недоступна: {e.kind}"]
        return ForwardResult(case, False, False, 0, total, problems, 0, Decimal(0))
    sc = score(case, fi)
    return ForwardResult(
        case, True, sc.type_ok, sc.hit, sc.total, sc.problems, sc.forbidden, fi.cost
    )


def is_passed(results: list[ForwardResult]) -> bool:
    if not results:
        return False
    hit = sum(r.hit for r in results)
    total = sum(r.total for r in results)
    types = sum(r.type_ok for r in results) / len(results)
    return (
        all(r.schema_ok for r in results)
        and types >= TYPE_SHARE - 1e-9
        and (hit / total if total else 1.0) >= PASS_SHARE
        and not any(r.forbidden for r in results)
    )


def report_forward(results: list[ForwardResult], s: AnalysisSettings) -> bool:
    from diane.processing.analyze import prompt_version  # noqa: PLC0415

    version = prompt_version(s.prompts_dir / PROMPT_FILE)
    print(
        f"Пункты из пересылки: модель {s.llm_model_agent}, промпт {version}, кейсов: {len(results)}"
    )
    for r in results:
        schema = "ок" if r.schema_ok else "НЕТ"
        kind = "ок" if r.type_ok else "НЕТ"
        print(
            f"{r.case.name}: схема {schema}, тип {kind}, проверок {r.hit}/{r.total},"
            f" запрещённого {r.forbidden}, ${r.cost:.4f}"
        )
        for p in r.problems:
            print(f"  {p}")
    hit = sum(r.hit for r in results)
    total = sum(r.total for r in results)
    ok = is_passed(results)
    print(f"тип верен в {sum(r.type_ok for r in results)} из {len(results)} (порог 5 из 6)")
    print(f"проверок {hit} из {total} (порог {PASS_SHARE:.2f})")
    print(f"запрещённого {sum(r.forbidden for r in results)} (порог 0)")
    print(f"стоимость ${sum((r.cost for r in results), Decimal(0)):.4f}")
    print("Итог: пройдено" if ok else "Итог: НЕ пройдено")
    return ok
