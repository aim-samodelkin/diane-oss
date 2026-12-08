"""Evals карточек: кейсы, оценка ответа, прогон на FakeLLM (без сети)."""

from pathlib import Path

from fakes import FakeLLM, make_settings

from diane.evals_memory import is_passed, load_memory_cases, run_memory_case, score
from diane.people.memory import Card

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "memory_cases"


def _card(**kw: object) -> Card:
    base = {"who": "", "topics": [], "open": [], "recent": [], "style": ""}
    return Card.model_validate({**base, **kw})


def test_memory_cases_load() -> None:
    cases = load_memory_cases(CASES)
    assert {c.name for c in cases} >= {"new_supplier", "update_neighbor", "school_group"}
    assert {c.kind for c in cases} == {"person", "chat"}
    for c in cases:
        assert c.episodes and c.expect


def test_score_hits_and_forbidden() -> None:
    case = next(c for c in load_memory_cases(CASES) if c.name == "update_neighbor")
    good = _card(who="Соседка Аня", open=["Полить цветы в декабре"], recent=["12.11 — Сочи"])
    assert score(case, good) == (3, 3, [])
    bad = _card(who="Коллега", open=["Прислать фото счётчиков"])
    hit, total, problems = score(case, bad)
    assert hit == 0 and total == 3
    assert any("запрещ" in p for p in problems) and any("open:" in p for p in problems)


async def test_memory_cases_run_on_fake() -> None:
    cases = load_memory_cases(CASES)
    good = _card(
        who="Поставщик, сосед, родители класса",
        topics=["поставка"],
        open=["счёт", "цветы", "1500 на экскурсию", "собрание"],
        recent=["адрес склада", "отпуск в Сочи", "собрание 25.11"],
        style="на ты",
    )
    fake = FakeLLM(responder=lambda _req: good.model_dump_json())
    results = [await run_memory_case(c, fake, make_settings()) for c in cases]
    assert all(r.schema_ok for r in results)
    assert is_passed(results)
    bad = [await run_memory_case(c, FakeLLM(["не json"]), make_settings()) for c in cases[:1]]
    assert not is_passed(bad) and bad[0].problems == ["не по схеме"]
