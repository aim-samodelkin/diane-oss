"""Агентный цикл: модель просит инструменты, цикл их выполняет, на последнем шаге — ответ.

Шаг — один вызов модели со строгой JSON-схемой (`AgentStep`), задача `agent`, приоритет
`USER`. В запросе: сегодня с днём недели, вопрос, контекст и журнал прошлых шагов. Каждая
строка результатов получает сквозную метку `[S1]`, `[S2]`…; цикл помнит, какое место
переписки за ней стоит (`Source`). Модель ставит метки в ответ; ответ проверяет рендер.

Ответ не по схеме или ошибка модели не из «системных» — один повтор, потом `error`.
Бюджет исчерпан — `budget`; нет ключа, сеть, деньги, 5xx — `unavailable`. В лог — только
числа и тип ошибки: ни вопроса, ни результатов, ни ответа.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol, cast
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from diane.agent.markers import find_refs, refs_in
from diane.agent.tools import ITEM_KINDS, ItemKind, ToolBox
from diane.agent.types import (
    AgentAnswer,
    EpisodeDetail,
    ItemRef,
    PersonRef,
    Source,
    StopReason,
)
from diane.config import AnalysisSettings
from diane.items import TYPE_LABELS
from diane.llm.types import (
    BudgetExceeded,
    LLMError,
    LLMRequest,
    LLMResult,
    Priority,
    is_systemic,
)
from diane.processing.schema import strict_schema
from diane.search.hybrid import Hit

log = logging.getLogger(__name__)

TASK = "agent"
PROMPT_FILE = "agent.md"
MAX_TOKENS = 1500
ATTEMPTS = 2
MAX_CALLS = 3
LAST_STEP = "Инструменты больше нельзя, ответь по найденному."
# Модель любила отвечать по одной строке find_people («подробностей нет»).
PEOPLE_HINT = (
    "(здесь только имя и дата контакта; кто это, о чём говорили, что висит — "
    "person_brief или search с person_id)"
)
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
_WD = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
_KIND_NAMES = {"private": "личный", "group": "группа", "supergroup": "группа"}

ToolName = Literal["search", "episode", "find_people", "person_brief", "items"]


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: ToolName
    query: str | None
    name: str | None
    kind: str | None
    person_id: int | None
    chat_id: int | None
    episode_id: int | None
    since: str | None  # ГГГГ-ММ-ДД
    until: str | None  # ГГГГ-ММ-ДД, включительно


class AgentStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calls: list[ToolCall]
    answer: str | None
    sources: list[str]

    @field_validator("calls")
    @classmethod
    def _cap_calls(cls, v: list[ToolCall]) -> list[ToolCall]:
        return v[:MAX_CALLS]


class AgentLLM(Protocol):
    """Модель с бюджетом: `BudgetedLLM` или обёртка клиента в evals."""

    async def complete(self, req: LLMRequest, priority: Priority) -> LLMResult: ...


class _ArgError(Exception):
    """Вызов инструмента с негодными аргументами: текст — модели, не в лог."""


@dataclass
class _Run:
    """Состояние одного вопроса: метки, эпизоды, журнал, траты."""

    tz: ZoneInfo
    now: datetime
    tool_chars: int
    refs: dict[str, Source] = field(default_factory=dict)
    episodes: set[int] = field(default_factory=set)
    journal: list[str] = field(default_factory=list)
    cost: Decimal = Decimal(0)
    steps: int = 0

    def ref(self, src: Source) -> str:
        ref = f"S{len(self.refs) + 1}"
        self.refs[ref] = Source(
            ref, src.chat_title, src.chat_kind, src.at, src.link, src.quote, src.episode_id
        )
        return ref

    def when(self, at: datetime, with_time: bool = True) -> str:
        local = at.astimezone(self.tz)
        fmt = "%d.%m.%Y %H:%M" if with_time else "%d.%m.%Y"
        return f"{_WD[local.weekday()]} {local.strftime(fmt)}"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _chat(title: str, kind: str, chat_id: int) -> str:
    return f"«{_flat(title)}» ({_KIND_NAMES.get(kind, kind)}, chat_id {chat_id})"


def _date(value: str | None) -> date | None:
    if value is None or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise _ArgError(f"дата не в формате ГГГГ-ММ-ДД: {value[:20]}") from None


def _need[T](value: T | None, name: str) -> T:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise _ArgError(f"нужен {name}")
    return value


def _hit_line(run: _Run, h: Hit) -> str:
    if h.episode_id is not None:
        run.episodes.add(h.episode_id)
    src = Source("", h.chat_title, h.chat_kind, h.at, h.link, h.text, h.episode_id)
    ref = run.ref(src)
    ep = f"эпизод {h.episode_id}" if h.episode_id is not None else "сообщение"
    chat = _chat(h.chat_title, h.chat_kind, h.chat_id)
    return f"[{ref}] {ep} · {chat} · {run.when(h.at)}: {_flat(h.text)}"


def _person_line(run: _Run, p: PersonRef) -> str:
    at = p.last_contact_at
    ref = run.ref(Source("", p.name, "private", at or run.now, None, ""))
    user = f" @{p.username}" if p.username else ""
    mark = ", важный" if p.important else ""
    last = f", последний контакт {run.when(at, False)}" if at is not None else ""
    return f"[{ref}] {_flat(p.name)}{user} · person_id {p.id}{mark}{last}"


def _item_line(run: _Run, i: ItemRef) -> str:
    ref = run.ref(Source("", i.chat_title, "", i.seen_at, None, i.text))
    label = TYPE_LABELS.get(i.type, i.type)
    due = f", срок {i.due_date:%d.%m.%Y}" if i.due_date is not None else ""
    seen = run.when(i.seen_at, False)
    return f"[{ref}] {label}: {_flat(i.text)} · чат «{_flat(i.chat_title)}» · {seen}{due}"


def _episode_lines(run: _Run, e: EpisodeDetail) -> list[str]:
    run.episodes.add(e.id)
    head = (
        f"Эпизод {e.id} · {_chat(e.chat_title, e.chat_kind, e.chat_id)} · "
        f"{run.when(e.start_at)} — {run.when(e.end_at)}"
    )
    lines = [head]
    if e.summary:
        lines.append(f"Кратко: {_flat(e.summary)}")
    for m in e.messages:
        src = Source("", e.chat_title, e.chat_kind, m.at, m.link, m.text, e.id)
        lines.append(f"[{run.ref(src)}] {run.when(m.at)} {_flat(m.who)}: {_flat(m.text)}")
    return lines


async def _call(run: _Run, c: ToolCall, tools: ToolBox) -> list[str]:
    """Результат вызова строками. Метки выдаются по ходу — лишние потом отбрасываются."""
    if c.tool == "search":
        res = await tools.search(
            _need(c.query, "query"),
            person_id=c.person_id,
            chat_id=c.chat_id,
            since=_date(c.since),
            until=_date(c.until),
        )
        note = [] if res.semantic else ["(поиск только по словам)"]
        return note + ([_hit_line(run, h) for h in res.hits] or ["ничего не найдено"])
    if c.tool == "episode":
        e = await tools.episode(_need(c.episode_id, "episode_id"))
        return ["эпизод не найден"] if e is None else _episode_lines(run, e)
    if c.tool == "find_people":
        people = await tools.find_people(_need(c.name, "name"))
        if not people:
            return ["никого не найдено"]
        return [*[_person_line(run, p) for p in people], PEOPLE_HINT]
    if c.tool == "person_brief":
        b = await tools.person_brief(_need(c.person_id, "person_id"))
        if b is None:
            return ["человек не найден"]
        lines = [_person_line(run, b.person)]
        st = b.stats
        if st is not None:
            lines.append(
                f"Личный чат: за 30 дн. {st.msgs_30d} сообщ., за год {st.msgs_365d}"
                + (f", обычно раз в {st.median_gap_days:.0f} дн." if st.median_gap_days else "")
            )
        lines.append(f"Карточка: {_flat(b.card_text)}" if b.card_text else "Карточки нет")
        lines.append("Открытые пункты:" if b.open_items else "Открытых пунктов нет")
        lines += [_item_line(run, i) for i in b.open_items]
        lines.append("Последние эпизоды:" if b.recent else "Эпизодов нет")
        lines += [_hit_line(run, h) for h in b.recent]
        return lines
    # items
    kind = c.kind.strip() if c.kind and c.kind.strip() else "all"
    if kind not in ITEM_KINDS:
        raise _ArgError("kind — mine, theirs, wait или all")
    found = await tools.items(c.person_id, c.chat_id, cast(ItemKind, kind))
    return [_item_line(run, i) for i in found] or ["пунктов нет"]


def _signature(c: ToolCall) -> str:
    args = [
        f"{k}={v!r}" for k, v in c.model_dump(exclude={"tool"}).items() if v is not None and v != ""
    ]
    return f"→ {c.tool}({', '.join(args)})"


def _clip_block(run: _Run, lines: list[str], before: int) -> list[str]:
    """Результат до `tool_chars` символов. Метки строк, которые не вошли, освобождаются:
    это всегда хвост (строка — не больше одной метки, в начале), модель их не видела."""
    out: list[str] = []
    size = 0
    for line in lines:
        if out and size + len(line) + 1 > run.tool_chars:
            out.append("… обрезано, уточни запрос")
            break
        out.append(line[: run.tool_chars])
        size += len(line) + 1
    kept = {m for line in out for m in re.findall(r"^\[(S\d+)\]", line)}
    for ref in list(run.refs)[before:]:
        if ref not in kept:
            del run.refs[ref]
    return out


async def _execute(run: _Run, calls: list[ToolCall], tools: ToolBox) -> list[str]:
    block: list[str] = []
    for c in calls:
        block.append(_signature(c))
        before = len(run.refs)
        try:
            lines = await _call(run, c, tools)
        except _ArgError as e:
            lines = [f"ошибка: {e}"]
        except Exception as e:
            log.warning("агент: инструмент %s не сработал: %s", c.tool, type(e).__name__)
            lines = ["ошибка: инструмент не сработал"]
        block += _clip_block(run, lines, before)
    return block


def _user(question: str, context: str | None, now: datetime, run: _Run, last: bool) -> str:
    local = now.astimezone(run.tz)
    lines = [
        f"Сегодня: {WEEKDAYS[local.weekday()]}, {local:%d.%m.%Y}, {local:%H:%M} ({run.tz.key}).",
        f"Вопрос владельца: {question.strip()}",
    ]
    if context:
        lines.append(f"Контекст: {context.strip()}")
    if run.journal:
        lines += ["", "Журнал:", *run.journal]
    lines += ["", f"Шаг {run.steps}." + (f" {LAST_STEP}" if last else "")]
    return "\n".join(lines)


def _cited(run: _Run, step: AgentStep, text: str) -> list[Source]:
    """Источники ответа: метки из текста, потом из `sources`; только найденные."""
    seen: list[str] = []
    listed = [r for raw in step.sources for r in refs_in(raw.upper())]
    for ref in find_refs(text) + listed:
        if ref in run.refs and ref not in seen:
            seen.append(ref)
    return [run.refs[r] for r in seen]


async def _ask(llm: AgentLLM, req: LLMRequest, run: _Run) -> AgentStep | StopReason:
    for attempt in range(1, ATTEMPTS + 1):
        try:
            res = await llm.complete(req, Priority.USER)
        except BudgetExceeded:
            return "budget"
        except LLMError as e:
            run.cost += e.cost_usd
            if e.kind == "no_key" or is_systemic(e.kind):
                log.warning("агент: модель недоступна: %s", e.kind)
                return "unavailable"
            log.warning("агент: ошибка модели %s, шаг %d, попытка %d", e.kind, run.steps, attempt)
            continue
        run.cost += res.cost_usd
        try:
            return AgentStep.model_validate_json(res.content)
        except ValidationError as e:
            log.warning(
                "агент: ответ не по схеме (ошибок: %d), шаг %d, попытка %d",
                e.error_count(),
                run.steps,
                attempt,
            )
    return "error"


async def run_agent(
    question: str,
    tools: ToolBox,
    llm: AgentLLM,
    s: AnalysisSettings,
    now: datetime,
    context: str | None = None,
) -> AgentAnswer:
    run = _Run(ZoneInfo(s.timezone), now, s.agent_tool_chars)
    system = (s.prompts_dir / PROMPT_FILE).read_text(encoding="utf-8")
    schema = strict_schema(AgentStep)
    text = ""
    sources: list[Source] = []
    stop: StopReason = "steps"
    for n in range(1, s.agent_max_steps + 1):
        run.steps = n
        last = n == s.agent_max_steps
        req = LLMRequest(
            task=TASK,
            model=s.llm_model_agent,
            system=system,
            user=_user(question, context, now, run, last),
            schema_name="agent_step",
            schema=schema,
            max_tokens=MAX_TOKENS,
            reasoning=False,
        )
        got = await _ask(llm, req, run)
        if isinstance(got, str):
            stop = got
            break
        answer = (got.answer or "").strip()
        if answer:
            text, sources, stop = answer, _cited(run, got, answer), "answer"
            break
        if last:
            break
        run.journal.append(f"Шаг {n}:")
        if got.calls:
            run.journal += await _execute(run, got.calls, tools)
        else:
            run.journal.append("(нет ни вызовов, ни ответа — вызови инструмент или ответь)")
    log.info(
        "вопрос: шагов %d, источников %d, эпизодов %d, стоп %s, $%.4f",
        run.steps,
        len(sources),
        len(run.episodes),
        stop,
        run.cost,
    )
    return AgentAnswer(text, sources, run.steps, run.cost, len(run.episodes), stop)
