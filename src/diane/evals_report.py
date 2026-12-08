"""Evals «Главного» в итоге дня: выдуманные дни → модель → сверка ссылок на эпизоды.

Запуск: `python -m diane.evals --suite report`. Ходит в OpenRouter (~$0.002 за
прогон), базу и бюджет не трогает. Запрос строит тот же `build_request`, что итог.

Кейс проходит, если ответ по схеме, строк от 1 до `max_lines` (по умолчанию 5), все
`episode_id` из входа, все `must` упомянуты, из каждой группы `must_any` — хотя бы один,
ни одного `must_not`. Тексты ответа не печатаем — только id и числа.
"""

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from diane.config import AnalysisSettings
from diane.llm.client import LLMClient
from diane.llm.types import LLMError
from diane.reports.highlights import MAX_LINES, PROMPT_FILE, Highlights, build_request
from diane.views import EpisodeBrief

CASES_DIR = Path("evals/report_cases")
PASS_SHARE = 0.75


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaseEpisode(_Strict):
    id: int
    chat: str
    importance: int = Field(ge=0, le=3)
    summary: str
    reason: str


class Expect(_Strict):
    must: list[int] = Field(default_factory=list)
    must_any: list[list[int]] = Field(default_factory=list)
    must_not: list[int] = Field(default_factory=list)
    max_lines: int = Field(default=MAX_LINES, ge=1, le=MAX_LINES)


class ReportCase(_Strict):
    name: str
    about: str
    episodes: list[CaseEpisode]
    expect: Expect

    def briefs(self) -> list[EpisodeBrief]:
        return [
            EpisodeBrief(e.id, e.chat, e.importance, e.summary, e.reason) for e in self.episodes
        ]


@dataclass(frozen=True)
class ReportResult:
    case: ReportCase
    ok: bool
    lines: int
    ids: list[int]
    problems: list[str]
    cost: Decimal


def load_report_cases(directory: Path) -> list[ReportCase]:
    return [
        ReportCase.model_validate(yaml.safe_load(p.read_text(encoding="utf-8")))
        for p in sorted(directory.glob("*.yaml"))
    ]


def check(case: ReportCase, ids: list[int]) -> list[str]:
    """Что не так с ответом (пусто — кейс пройден). `ids` — episode_id строк ответа."""
    e = case.expect
    known = {ep.id for ep in case.episodes}
    got = set(ids)
    problems = []
    if not 1 <= len(ids) <= e.max_lines:
        problems.append(f"строк {len(ids)}, ждали 1–{e.max_lines}")
    if got - known:
        problems.append(f"чужие id {sorted(got - known)}")
    if missing := sorted(set(e.must) - got):
        problems.append(f"нет {missing}")
    for group in e.must_any:
        if not got & set(group):
            problems.append(f"нет ни одного из {group}")
    if extra := sorted(got & set(e.must_not)):
        problems.append(f"лишние {extra}")
    return problems


async def run_report_case(case: ReportCase, client: LLMClient, s: AnalysisSettings) -> ReportResult:
    req = build_request(case.briefs(), s)
    try:
        res = await client.complete(req)
    except LLMError as e:
        return ReportResult(case, False, 0, [], [f"ошибка {e.kind}"], e.cost_usd)
    try:
        items = Highlights.model_validate_json(res.content).items
    except ValidationError:
        return ReportResult(case, False, 0, [], ["не по схеме"], res.cost_usd)
    ids = [h.episode_id for h in items]
    problems = check(case, ids)
    return ReportResult(case, not problems, len(ids), ids, problems, res.cost_usd)


def report_results(results: list[ReportResult], s: AnalysisSettings) -> bool:
    from diane.processing.analyze import prompt_version

    version = prompt_version(s.prompts_dir / PROMPT_FILE)
    print(f"«Главное»: модель {s.llm_model_report}, промпт {version}, кейсов: {len(results)}")
    for r in results:
        mark = "ок" if r.ok else "НЕТ"
        print(f"{r.case.name}: {mark}, строк {r.lines}, id {r.ids}, ${r.cost:.4f}")
        for p in r.problems:
            print(f"  {p}")
    passed = sum(r.ok for r in results)
    share = passed / len(results) if results else 0.0
    cost = sum((r.cost for r in results), Decimal(0))
    ok = share >= PASS_SHARE
    print(f"пройдено {passed} из {len(results)} ({share:.2f}, порог {PASS_SHARE:.2f})")
    print(f"стоимость ${cost:.4f}")
    print("Итог: пройдено" if ok else "Итог: НЕ пройдено")
    return ok
