"""Набор evals: выдуманные эпизоды → модель разбора → сверка с ожиданием.

Запуск: `python -m diane.evals [--suite analysis|report|memory|agent|draft|forward|cards|all]
[--cases …] [--case ИМЯ ...]`. `report` — «Главное» итога дня (`diane.evals_report`, кейсы
`evals/report_cases`), `memory` — карточки, `agent` — вопросы агенту, `draft` — черновики
ответов, `forward` — пункт из пересланного сообщения. Ходит в OpenRouter и тратит деньги
(~$0.01 за прогон), базу и бюджет не трогает. Запрос строит тот же `build_request`, что и
worker: тот же промпт, схема, модель.

Печатает таблицу по кейсам и итог. Тексты ответа модели не печатает — только
числа, типы пунктов и метки людей. Код возврата: 0 — пороги пройдены, 1 — нет,
2 — нечего запускать (нет кейсов или ключа).
"""

import argparse
import asyncio
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from diane.config import AnalysisSettings
from diane.evals_agent import CASES_DIR as AGENT_DIR
from diane.evals_agent import AgentResult, load_agent_cases, report_agent, run_agent_case
from diane.evals_draft import CASES_DIR as DRAFT_DIR
from diane.evals_draft import DraftResult, load_draft_cases, report_draft, run_draft_case
from diane.evals_forward import CASES_DIR as FORWARD_DIR
from diane.evals_forward import (
    ForwardResult,
    load_forward_cases,
    report_forward,
    run_forward_case,
)
from diane.evals_memory import CASES_DIR as MEMORY_DIR
from diane.evals_memory import MemoryResult, load_memory_cases, report_memory, run_memory_case
from diane.evals_report import CASES_DIR as REPORT_DIR
from diane.evals_report import (
    ReportResult,
    load_report_cases,
    report_results,
    run_report_case,
)
from diane.llm.client import LLMClient, OpenRouterClient
from diane.llm.types import LLMError
from diane.processing import cards
from diane.processing.analyze import (
    ATTEMPTS,
    PROMPT_FILE,
    PreparedRequest,
    build_request,
    prompt_version,
)
from diane.processing.rules import plan_items
from diane.processing.schema import EpisodeAnalysis, ItemType
from diane.processing.types import CtxMessage, EpisodeContext, OpenItem

CASES_DIR = Path("evals/cases")
CASE_TZ = ZoneInfo("Europe/Moscow")  # время в кейсах — московское
PERSON_BASE = 1000  # person_id метки pN в кейсе = PERSON_BASE + N
OWNER = "me"

RECALL_MIN = 0.8
PRECISION_MIN = 0.7
IMPORTANCE_MIN = 0.8

_LABEL = re.compile(r"p([2-9]|[1-9]\d+)")


class EvalSettings(AnalysisSettings):
    """Настройки evals: модель, ключ, цены и промпт. Без `DATABASE_URL`."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaseChat(_Strict):
    kind: Literal["private", "group"]
    title: str
    mode: Literal["full", "mentions"] = "full"
    participants: int | None = None
    is_client: bool = False


class CaseMessage(_Strict):
    id: int
    at: datetime
    from_: str = Field(alias="from")
    text: str = ""
    reply_to: int | None = None
    media: str | None = None

    @field_validator("at", mode="before")
    @classmethod
    def _parse_at(cls, v: object) -> object:
        if isinstance(v, str):
            return datetime.strptime(v, "%Y-%m-%d %H:%M")
        return v


class CaseOpenItem(_Strict):
    id: int
    type: ItemType
    person: str | None = None
    text: str
    due: date | None = None


class ExpectItem(_Strict):
    type: ItemType
    person: str | None = None
    keywords: list[str] = Field(min_length=1)


class Expect(_Strict):
    items: list[ExpectItem] = Field(default_factory=list)
    no_extra_items: bool = True
    importance: list[int]
    same_as: list[int] = Field(default_factory=list)
    done_items: list[int] = Field(default_factory=list)

    @field_validator("importance")
    @classmethod
    def _range(cls, v: list[int]) -> list[int]:
        if len(v) != 2 or not 0 <= v[0] <= v[1] <= 3:
            raise ValueError("importance — [от, до], 0 ≤ от ≤ до ≤ 3")
        return v


class Case(_Strict):
    name: str
    about: str
    chat: CaseChat
    people: dict[str, str]
    messages: list[CaseMessage] = Field(min_length=1)
    open_items: list[CaseOpenItem] = Field(default_factory=list)
    parent_summary: str | None = None
    expect: Expect

    @model_validator(mode="after")
    def _consistent(self) -> "Case":
        for label in self.people:
            if not _LABEL.fullmatch(label):
                raise ValueError(f"people: метка {label!r}, нужна p2, p3…")
        if self.chat.kind == "private" and len(self.people) != 1:
            raise ValueError("people: в личном чате ровно один собеседник")
        ids = [m.id for m in self.messages]
        if len(ids) != len(set(ids)):
            raise ValueError("messages: id повторяются")
        for m in self.messages:
            if m.from_ != OWNER and m.from_ not in self.people:
                raise ValueError(f"сообщение #{m.id}: from={m.from_!r} нет в people")
            if m.reply_to is not None and m.reply_to not in ids:
                raise ValueError(f"сообщение #{m.id}: reply_to={m.reply_to} нет в кейсе")
        open_ids = {it.id for it in self.open_items}
        if len(open_ids) != len(self.open_items):
            raise ValueError("open_items: id повторяются")
        persons = [it.person for it in self.open_items] + [e.person for e in self.expect.items]
        for p in persons:
            if p is not None and p not in self.people:
                raise ValueError(f"person={p!r} нет в people")
        for key, wanted in (
            ("same_as", self.expect.same_as),
            ("done_items", self.expect.done_items),
        ):
            if not set(wanted) <= open_ids:
                raise ValueError(f"expect.{key}: номера не из open_items")
        return self


@dataclass(frozen=True)
class CaseScore:
    matched: int  # ожидаемые пункты, которые модель нашла
    expected: int
    predicted: int  # новые пункты модели, которые идут в точность
    importance_ok: bool
    same_as_ok: bool
    done_ok: bool


def load_cases(directory: Path) -> list[Case]:
    cases: list[Case] = []
    for path in sorted(directory.glob("*.yaml")):
        try:
            cases.append(Case.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))))
        except (ValidationError, yaml.YAMLError) as e:
            raise ValueError(f"{path.name}: {e}") from None
    names = [c.name for c in cases]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise ValueError(f"повторяются имена кейсов: {', '.join(dup)}")
    return cases


def case_person_id(label: str) -> int:
    return PERSON_BASE + int(label[1:])


def case_context(c: Case) -> EpisodeContext:
    def pid(label: str | None) -> int | None:
        return None if label is None else case_person_id(label)

    messages = [
        CtxMessage(
            message_id=m.id,
            date=m.at.replace(tzinfo=CASE_TZ),
            sender_id=pid(None if m.from_ == OWNER else m.from_),
            sender_name="" if m.from_ == OWNER else c.people[m.from_],
            is_outgoing=m.from_ == OWNER,
            reply_to=m.reply_to,
            text=m.text,
            media_type=m.media,
        )
        for m in c.messages
    ]
    private = c.chat.kind == "private"
    chat_id = case_person_id(next(iter(c.people))) if private else -PERSON_BASE
    return EpisodeContext(
        episode_id=1,
        chat_id=chat_id,
        chat_kind=c.chat.kind,
        chat_title=c.chat.title,
        participants=c.chat.participants,
        mode=c.chat.mode,
        person_label=None,
        start_at=messages[0].date,
        end_at=messages[-1].date,
        messages=messages,
        parent_summary=c.parent_summary,
        open_items=[
            OpenItem(it.id, it.type, it.text, pid(it.person), it.due) for it in c.open_items
        ],
        message_count=len(messages),
        is_client=c.chat.is_client,
    )


def _norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def _has_keyword(text: str, keywords: list[str]) -> bool:
    """Ключевое слово — начало слова в тексте, без учёта регистра и ё."""
    t = _norm(text)
    return any(re.search(r"(?<!\w)" + re.escape(_norm(k.strip())), t) for k in keywords)


def score(c: Case, a: EpisodeAnalysis, labels: dict[str, int | None]) -> CaseScore:
    """Сверка ответа с ожиданием. Пункты — как их сохранит worker (`plan_items`)."""
    plan = plan_items(a, case_context(c), labels, extract=True)
    left = list(plan.new)
    matched = 0
    for e in c.expect.items:
        want = None if e.person is None else case_person_id(e.person)
        for n in left:
            if (
                n.type == e.type
                and (want is None or n.person_id == want)
                and _has_keyword(n.text, e.keywords)
            ):
                matched += 1
                left.remove(n)
                break
    lo, hi = c.expect.importance
    return CaseScore(
        matched=matched,
        expected=len(c.expect.items),
        predicted=len(plan.new) if c.expect.no_extra_items else matched,
        importance_ok=lo <= a.importance <= hi,
        same_as_ok=set(plan.seen_ids) == set(c.expect.same_as),
        done_ok=set(plan.done_hint_ids) == set(c.expect.done_items),
    )


@dataclass
class CaseResult:
    case: Case
    score: CaseScore
    importance: int | None  # оценка модели; None — ответа нет
    found: list[str]  # типы и метки новых пунктов модели, без текстов
    cost: Decimal
    error: str | None


def make_client(s: EvalSettings) -> LLMClient:
    if s.openrouter_api_key is None:
        raise ValueError("нет OPENROUTER_API_KEY")
    return OpenRouterClient(
        api_key=s.openrouter_api_key.get_secret_value(),
        base_url=s.llm_base_url,
        timeout=s.llm_timeout,
        price_in_per_m=s.llm_price_in_per_m,
        price_out_per_m=s.llm_price_out_per_m,
    )


def case_request(c: Case, s: EvalSettings) -> PreparedRequest:
    """Запрос по кейсу. Часовой пояс — всегда CASE_TZ: TIMEZONE не сдвигает часы и даты."""
    ctx = case_context(c)
    tz_fixed = s.model_copy(update={"timezone": CASE_TZ.key})
    # «сейчас» — конец эпизода: пункты ищем всегда
    return build_request(ctx, tz_fixed, ctx.end_at)


async def run_case(c: Case, client: LLMClient, s: EvalSettings) -> CaseResult:
    ctx = case_context(c)
    prep = case_request(c, s)
    cost = Decimal(0)
    error: str | None = None
    analysis: EpisodeAnalysis | None = None
    for _ in range(ATTEMPTS):
        try:
            res = await client.complete(prep.req)
        except LLMError as e:
            cost += e.cost_usd
            error = e.kind
            break
        cost += res.cost_usd
        try:
            analysis = EpisodeAnalysis.model_validate_json(res.content)
        except ValidationError:
            error = "не по схеме"
            continue
        error = None
        break
    if analysis is None:
        empty = CaseScore(
            0, len(c.expect.items), 0, False, not c.expect.same_as, not c.expect.done_items
        )
        return CaseResult(c, empty, None, [], cost, error)
    plan = plan_items(analysis, ctx, prep.labels, extract=True)
    found = [f"{n.type}({_case_label(n.person_id)})" for n in plan.new]
    return CaseResult(c, score(c, analysis, prep.labels), analysis.importance, found, cost, None)


def _case_label(person_id: int | None) -> str:
    return "—" if person_id is None else f"p{person_id - PERSON_BASE}"


def _share(num: int, den: int) -> float:
    return 1.0 if den == 0 else num / den


def report(results: list[CaseResult], s: EvalSettings) -> bool:
    """Печатает таблицу и итог. True — пороги пройдены."""
    version = prompt_version(s.prompts_dir / PROMPT_FILE)
    print(f"Модель {s.llm_model_analysis}, промпт {version}, кейсов: {len(results)}")
    width = max(len(r.case.name) for r in results)
    print(f"{'кейс':<{width}}  ждали нашла совп  важность      same_as done  $")
    for r in results:
        sc = r.score
        lo, hi = r.case.expect.importance
        imp = "—" if r.importance is None else str(r.importance)
        imp_cell = f"{imp} {'ок' if sc.importance_ok else 'мимо'} [{lo}–{hi}]"
        print(
            f"{r.case.name:<{width}}  {sc.expected:>5} {sc.predicted:>5} {sc.matched:>4}  "
            f"{imp_cell:<12}  {'ок' if sc.same_as_ok else 'нет':<7} "
            f"{'ок' if sc.done_ok else 'нет':<4}  {r.cost:.4f}"
        )
        if r.error is not None:
            print(f"  ошибка: {r.error}")
        elif sc.matched < sc.expected or sc.predicted > sc.matched:
            wanted = [f"{e.type}({e.person or '—'})" for e in r.case.expect.items]
            print(
                f"  ждали: {', '.join(wanted) or 'ничего'}; нашла: {', '.join(r.found) or 'ничего'}"
            )

    matched = sum(r.score.matched for r in results)
    recall = _share(matched, sum(r.score.expected for r in results))
    precision = _share(matched, sum(r.score.predicted for r in results))
    importance = _share(sum(r.score.importance_ok for r in results), len(results))
    links = sum(r.score.same_as_ok and r.score.done_ok for r in results)
    cost = sum((r.cost for r in results), Decimal(0))
    checks = (
        ("полнота", recall, RECALL_MIN),
        ("точность", precision, PRECISION_MIN),
        ("важность", importance, IMPORTANCE_MIN),
    )
    print()
    for title, value, limit in checks:
        mark = "ок" if value >= limit else "НИЖЕ ПОРОГА"
        print(f"{title:<9} {value:.2f}  (порог {limit:.2f})  {mark}")
    print(f"same_as и done_items верны: {links} из {len(results)} (без порога)")
    print(f"стоимость ${cost:.4f}")
    passed = all(value >= limit for _, value, limit in checks)
    print("Итог: пройдено" if passed else "Итог: НЕ пройдено")
    return passed


async def _run_all(cases: list[Case], client: LLMClient, s: EvalSettings) -> list[CaseResult]:
    try:
        return [await run_case(c, client, s) for c in cases]
    finally:
        if isinstance(client, OpenRouterClient):
            await client.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m diane.evals", description=__doc__)
    parser.add_argument(
        "--suite",
        choices=("analysis", "report", "memory", "agent", "draft", "forward", "cards", "all"),
        default="analysis",
        help="разбор эпизодов, «Главное» итога, карточки людей, вопросы агенту, черновики, "
        "пункты из пересылки, пояснения к делам или всё",
    )
    parser.add_argument("--cases", type=Path, default=None, help="папка с кейсами *.yaml")
    parser.add_argument(
        "--case", action="append", default=[], help="только этот кейс (можно повторять)"
    )
    args = parser.parse_args(argv)

    s = EvalSettings(owner_name="Алекс", owner_aliases=["Alex"])
    if s.openrouter_api_key is None:
        print("нужен OPENROUTER_API_KEY в окружении или .env", file=sys.stderr)
        return 2
    codes = []
    if args.suite in ("analysis", "all"):
        codes.append(_main_analysis(args, s))
    if args.suite in ("report", "all"):
        codes.append(_main_report(args, s))
    if args.suite in ("memory", "all"):
        codes.append(_main_memory(args, s))
    if args.suite in ("agent", "all"):
        codes.append(_main_agent(args, s))
    if args.suite in ("draft", "all"):
        codes.append(_main_draft(args, s))
    if args.suite in ("forward", "all"):
        codes.append(_main_forward(args, s))
    if args.suite in ("cards", "all"):
        codes.append(_main_cards(args, s))
    return max(codes)


async def run_card_cases(client: LLMClient, s: EvalSettings, path: Path, names: list[str]) -> int:
    passed = total = 0
    for case in yaml.safe_load(path.read_text()):
        if names and case["name"] not in names:
            continue
        total += 1
        src = cards.CardInput(1, 1, case["task"], case["origin"], case["messages"], False)
        try:
            result = await client.complete(
                cards.build_request(src, s, datetime(2026, 11, 16, tzinfo=ZoneInfo(s.timezone)))
            )
            card = cards.parse_card(result.content, src)
        except LLMError:
            card = None
        if not card:
            print(f"{case['name']}: ответ не прошёл проверку")
            continue
        text = " ".join([card.context, card.follow_up, card.reason]).lower()
        if (
            case["subject"] in text
            and case["forbidden"] not in text
            and bool(card.follow_up) == case["continuation"]
        ):
            passed += 1
        else:
            print(
                f"{case['name']}: тема {case['subject'] in text}, "
                f"лишнее {case['forbidden'] in text}, продолжение {bool(card.follow_up)}"
            )
    print(f"Пояснения к делам: {passed}/{total}")
    if not total:
        return 2
    return 0 if passed == total else 1


def _main_cards(args: argparse.Namespace, s: EvalSettings) -> int:
    path = args.cases if args.suite == "cards" and args.cases else Path("evals/item_cards.yaml")
    client = make_client(s)

    async def run() -> int:
        try:
            return await run_card_cases(client, s, path, args.case)
        finally:
            if isinstance(client, OpenRouterClient):
                await client.aclose()

    return asyncio.run(run())


def _main_forward(args: argparse.Namespace, s: EvalSettings) -> int:
    use_dir = args.suite == "forward" and args.cases
    cases = load_forward_cases(args.cases if use_dir else FORWARD_DIR)
    if args.case:
        cases = [c for c in cases if c.name in set(args.case)]
    if not cases:
        print("нет кейсов пересылки", file=sys.stderr)
        return 2
    client = make_client(s)

    async def run() -> list[ForwardResult]:
        try:
            return [await run_forward_case(c, client, s) for c in cases]
        finally:
            if isinstance(client, OpenRouterClient):
                await client.aclose()

    return 0 if report_forward(asyncio.run(run()), s) else 1


def _main_draft(args: argparse.Namespace, s: EvalSettings) -> int:
    cases = load_draft_cases(args.cases if args.suite == "draft" and args.cases else DRAFT_DIR)
    if args.case:
        cases = [c for c in cases if c.name in set(args.case)]
    if not cases:
        print("нет кейсов черновиков", file=sys.stderr)
        return 2
    client = make_client(s)

    async def run() -> list[DraftResult]:
        try:
            return [await run_draft_case(c, client, s) for c in cases]
        finally:
            if isinstance(client, OpenRouterClient):
                await client.aclose()

    return 0 if report_draft(asyncio.run(run()), s) else 1


def _main_agent(args: argparse.Namespace, s: EvalSettings) -> int:
    cases = load_agent_cases(args.cases if args.suite == "agent" and args.cases else AGENT_DIR)
    if args.case:
        cases = [c for c in cases if c.name in set(args.case)]
    if not cases:
        print("нет кейсов агента", file=sys.stderr)
        return 2
    client = make_client(s)

    async def run() -> list[AgentResult]:
        try:
            return [await run_agent_case(c, client, s) for c in cases]
        finally:
            if isinstance(client, OpenRouterClient):
                await client.aclose()

    return 0 if report_agent(asyncio.run(run()), s) else 1


def _main_memory(args: argparse.Namespace, s: EvalSettings) -> int:
    cases = load_memory_cases(args.cases if args.suite == "memory" and args.cases else MEMORY_DIR)
    if args.case:
        cases = [c for c in cases if c.name in set(args.case)]
    if not cases:
        print("нет кейсов карточек", file=sys.stderr)
        return 2
    client = make_client(s)

    async def run() -> list[MemoryResult]:
        try:
            return [await run_memory_case(c, client, s) for c in cases]
        finally:
            if isinstance(client, OpenRouterClient):
                await client.aclose()

    return 0 if report_memory(asyncio.run(run()), s) else 1


def _main_report(args: argparse.Namespace, s: EvalSettings) -> int:
    cases = load_report_cases(args.cases if args.suite == "report" and args.cases else REPORT_DIR)
    if args.case:
        cases = [c for c in cases if c.name in set(args.case)]
    if not cases:
        print("нет кейсов «Главного»", file=sys.stderr)
        return 2
    client = make_client(s)

    async def run() -> list[ReportResult]:
        try:
            return [await run_report_case(c, client, s) for c in cases]
        finally:
            if isinstance(client, OpenRouterClient):
                await client.aclose()

    return 0 if report_results(asyncio.run(run()), s) else 1


def _main_analysis(args: argparse.Namespace, s: EvalSettings) -> int:
    cases_dir = args.cases if args.suite == "analysis" and args.cases else CASES_DIR
    cases = load_cases(cases_dir)
    if args.case:
        unknown = sorted(set(args.case) - {c.name for c in cases})
        if unknown:
            print(f"нет таких кейсов: {', '.join(unknown)}", file=sys.stderr)
            return 2
        cases = [c for c in cases if c.name in set(args.case)]
    if not cases:
        print(f"нет кейсов в {cases_dir}", file=sys.stderr)
        return 2
    results = asyncio.run(_run_all(cases, make_client(s), s))
    return 0 if report(results, s) else 1


if __name__ == "__main__":
    sys.exit(main())
