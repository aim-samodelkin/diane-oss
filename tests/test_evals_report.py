"""Evals «Главного»: кейсы, проверка ответа, прогон на FakeLLM (без сети)."""

import json
from pathlib import Path

import pytest
from fakes import FakeLLM

from diane import evals
from diane.evals import main
from diane.evals_report import ReportCase, check, load_report_cases
from diane.llm.types import LLMRequest
from diane.processing.schema import strict_schema
from diane.reports.highlights import Highlights

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "report_cases"
PROMPTS = ROOT / "prompts"


def _case(**expect: object) -> ReportCase:
    return ReportCase.model_validate(
        {
            "name": "t",
            "about": "тест",
            "episodes": [
                {"id": i, "chat": "ч", "importance": 2, "summary": "с", "reason": "п"}
                for i in (1, 2, 3)
            ],
            "expect": expect,
        }
    )


def test_cases_load_and_reference_own_episodes() -> None:
    cases = load_report_cases(CASES)
    assert len(cases) >= 4
    for c in cases:
        ids = {e.id for e in c.episodes}
        e = c.expect
        assert set(e.must) <= ids and set(e.must_not) <= ids, c.name
        assert all(set(g) <= ids for g in e.must_any), c.name
        assert all(ep.importance >= 2 for ep in c.episodes if ep.id in e.must), c.name


def test_check_ok() -> None:
    assert check(_case(must=[1], must_not=[3]), [1, 2]) == []


def test_check_problems() -> None:
    c = _case(must=[1], must_any=[[2, 3]], must_not=[3], max_lines=2)
    problems = check(c, [9, 3, 3])
    assert any("строк 3" in p for p in problems)
    assert any("чужие" in p for p in problems)
    assert any("нет [1]" in p for p in problems)
    assert any("лишние [3]" in p for p in problems)
    assert check(c, []) != []


def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("PROMPTS_DIR", str(PROMPTS))


def _perfect(req: LLMRequest) -> str:
    """Ответ, который проходит кейс: все must, по одному из must_any."""
    case = next(
        c for c in load_report_cases(CASES) if f"[{c.episodes[0].id}] " in req.user.split("\n")[0]
    )
    ids = list(case.expect.must) + [g[0] for g in case.expect.must_any]
    return json.dumps({"items": [{"episode_id": i, "text": "строка"} for i in ids]})


def test_main_report_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, tmp_path)
    llm = FakeLLM(responder=_perfect)
    monkeypatch.setattr(evals, "make_client", lambda s: llm)
    assert main(["--suite", "report", "--cases", str(CASES)]) == 0
    out = capsys.readouterr().out
    assert "Итог: пройдено" in out and "строка" not in out
    prompt = (PROMPTS / "daily_highlights.md").read_text(encoding="utf-8")
    for req in llm.requests:
        assert req.system == prompt and req.schema == strict_schema(Highlights)


def test_main_report_fails_on_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, tmp_path)
    llm = FakeLLM(responder=lambda req: json.dumps({"items": []}))
    monkeypatch.setattr(evals, "make_client", lambda s: llm)
    assert main(["--suite", "report", "--cases", str(CASES)]) == 1
    assert "НЕ пройдено" in capsys.readouterr().out
