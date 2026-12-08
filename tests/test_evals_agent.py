"""Evals агента: кейсы, выдуманный мир FakeTools, оценка ответа, прогон на FakeLLM."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from fakes import FakeLLM, make_settings

from diane.agent.types import AgentAnswer, Source
from diane.evals_agent import (
    FakeTools,
    is_passed,
    load_agent_cases,
    run_agent_case,
    score,
    stems,
)

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "agent_cases"


def test_stems_simple_russian() -> None:
    assert stems("Что решили с ПОСТАВКОЙ плитки?") == {"решил", "поста", "плитк"}
    assert stems("поставка, плитка!") == {"поста", "плитк"}


def test_agent_cases_load_and_score() -> None:
    cases = load_agent_cases(CASES)
    assert len(cases) >= 5
    assert len({c.name for c in cases}) == len(cases)
    nothing = [c for c in cases if c.expect.no_sources]
    assert len(nothing) == 1 and not nothing[0].expect.episodes
    for c in cases:
        assert c.expect.groups
        ids = {e.id for e in c.episodes}
        assert set(c.expect.episodes) <= ids

    case = next(c for c in cases if c.expect.episodes)
    want = case.expect.episodes[0]
    ep = next(e for e in case.episodes if e.id == want)
    src = Source("S1", "чат", "private", ep.messages[0].at, None, "q", episode_id=want)
    text = " ".join(g[0] for g in case.expect.groups) + " [S1]"
    good = AgentAnswer(text, [src], 2, Decimal("0.001"), 1, "answer")
    sc = score(case, good)
    assert sc.groups == (len(case.expect.groups), len(case.expect.groups))
    assert sc.episodes[0] == 1 and sc.problems == []

    bad = AgentAnswer(
        case.expect.must_not[0] if case.expect.must_not else "", [], 9, Decimal(0), 0, "steps"
    )
    sc = score(case, bad)
    assert sc.groups[0] < sc.groups[1] and sc.problems


async def test_fake_tools_search_and_filters() -> None:
    case = next(c for c in load_agent_cases(CASES) if c.name == "supply_decision")
    tools = FakeTools(case)
    res = await tools.search("поставка плитки")
    assert res.hits and res.hits[0].episode_id in case.expect.episodes
    oct_only = await tools.search("плитка", since=date(2026, 10, 1), until=date(2026, 10, 31))
    assert all(h.at.month == 10 for h in oct_only.hits)
    assert (await tools.search("абракадабра")).hits == []
    ep = await tools.episode(res.hits[0].episode_id or 0)
    assert ep is not None and ep.messages
    assert await tools.episode(999999) is None


async def test_agent_cases_run_on_fake() -> None:
    cases = load_agent_cases(CASES)

    def responder(req: object) -> str:
        return json.dumps({"calls": [], "answer": "Ничего не нашла.", "sources": []})

    results = [
        await run_agent_case(c, FakeLLM(responder=responder), make_settings()) for c in cases
    ]
    assert all(r.schema_ok for r in results)
    assert not is_passed(results)
    broken = await run_agent_case(cases[0], FakeLLM(["x", "y"]), make_settings())
    assert not broken.schema_ok and "стоп error" in broken.score.problems
