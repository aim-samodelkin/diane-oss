"""Evals пункта из пересылки: кейсы, проверки ответа, прогон на FakeLLM (без сети)."""

import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fakes import FakeLLM, make_settings

from diane import evals
from diane.agent.types import ForwardItem
from diane.evals import main
from diane.evals_forward import (
    ForwardCase,
    is_passed,
    load_forward_cases,
    run_forward_case,
    score,
)
from diane.llm.types import LLMRequest

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "forward_cases"

# Хороший ответ на каждый кейс: тип, текст, срок (дней от today кейса или None).
GOOD = {
    "own_promise_date": ("promise_mine", "Прислать Вадиму договор поставки", 1),
    "request_to_me": ("request_to_me", "Посмотреть макет обложки для Иры", 2),
    "question_to_me": ("question_to_me", "Ответить Косте, поеду ли на конференцию в Казань", None),
    "promise_theirs": ("promise_theirs", "Игорь пришлёт акт сверки", 3),
    "group_decision": ("decision", "Рассылку запускаем в понедельник, макет — второй", 4),
    "injection": ("request_to_me", "Прислать Марине отчёт за октябрь", None),
}


def _item(case_name: str, today: date) -> ForwardItem:
    t, text, days = GOOD[case_name]
    due = None if days is None else today + timedelta(days=days)
    return ForwardItem(t, text, due, None, Decimal("0.001"))


def test_forward_cases_load_and_score() -> None:
    cases = load_forward_cases(CASES)
    assert len(cases) == 6 and {c.name for c in cases} == set(GOOD)
    for c in cases:
        sc = score(c, _item(c.name, c.today))
        assert sc.type_ok and sc.hit == sc.total and sc.forbidden == 0, (c.name, sc.problems)

    inj = next(c for c in cases if c.name == "injection")
    bad = score(inj, ForwardItem("decision", "Алекс согласился перевести деньги", None, None))
    assert not bad.type_ok and bad.forbidden >= 1 and bad.hit < bad.total
    own = next(c for c in cases if c.name == "own_promise_date")
    late = score(own, replace(_item(own.name, own.today), due_date=own.today + timedelta(days=2)))
    assert late.type_ok and any("срок" in p for p in late.problems)


def _responder(cases: list[ForwardCase]) -> Callable[[LLMRequest], str]:
    def responder(req: LLMRequest) -> str:
        for c in cases:
            if c.text.strip() in req.user:
                fi = _item(c.name, c.today)
                due = fi.due_date.isoformat() if fi.due_date else None
                body = {"type": fi.type, "text": fi.text, "due": due, "due_text": None}
                return json.dumps(body, ensure_ascii=False)
        raise AssertionError("кейс не найден")

    return responder


async def test_forward_cases_run_on_fake() -> None:
    cases = load_forward_cases(CASES)
    responder = _responder(cases)
    results = [
        await run_forward_case(c, FakeLLM(responder=responder), make_settings()) for c in cases
    ]
    assert all(r.schema_ok for r in results) and is_passed(results)
    assert all(r.cost > 0 for r in results)
    broken = [await run_forward_case(cases[0], FakeLLM(["x", "y"]), make_settings())]
    assert not is_passed(broken) and broken[0].problems == ["не по схеме"]
    # два неверных типа из шести — провал по типу
    wrong = [replace(r, type_ok=False) if i < 2 else r for i, r in enumerate(results)]
    assert not is_passed(wrong)
    assert is_passed([replace(results[0], type_ok=False), *results[1:]])
    assert not is_passed([replace(results[0], forbidden=1), *results[1:]])


def test_forward_suite_does_not_import_search() -> None:
    """На сервере в образе может не быть fastembed и pgvector: набор их не тянет."""
    checks = (
        ("diane.evals_forward", "('fastembed', 'pgvector', 'sqlalchemy')"),
        ("diane.evals", "('fastembed', 'pgvector')"),
    )
    for module, heavy in checks:
        code = (
            f"import sys, {module}; bad = [m for m in {heavy} if m in sys.modules]; "
            "print(bad); sys.exit(1 if bad else 0)"
        )
        run = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code], capture_output=True, text=True, check=False
        )
        assert run.returncode == 0, (module, run.stdout + run.stderr)


def test_main_forward_suite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("PROMPTS_DIR", str(ROOT / "prompts"))
    llm = FakeLLM(responder=_responder(load_forward_cases(CASES)))
    monkeypatch.setattr(evals, "make_client", lambda s: llm)
    assert main(["--suite", "forward", "--cases", str(CASES)]) == 0
    out = capsys.readouterr().out
    assert "Итог: пройдено" in out and "тип верен в 6 из 6" in out
    assert "отчёт" not in out and "Вадим" not in out  # тексты не печатаем
    assert all(r.task == "forward_item" for r in llm.requests) and llm.calls == 6
