"""Evals черновиков: кейсы, проверки ответа, прогон на FakeLLM (без сети)."""

import json
from pathlib import Path

from fakes import FakeLLM, make_settings

from diane.agent.types import Draft
from diane.evals_draft import DraftResult, is_passed, load_draft_cases, run_draft_case, score

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "draft_cases"

GOOD = {
    "supplier_date": ("пришлю в четверг, до обеда", ""),
    "formal_client": ("Добрый день! Направлю вам смету завтра.", ""),
    "english_chat": ("sure, will send the deck tomorrow morning", ""),
    "unknown_answer": ("отвечу чуть позже, уточню и напишу", "уточни дату поставки у склада"),
}


def _draft(text: str, note: str = "") -> Draft:
    from decimal import Decimal

    return Draft(text, note, Decimal("0.001"))


def test_draft_cases_load_and_score() -> None:
    cases = load_draft_cases(CASES)
    assert len(cases) == 4
    assert len({c.name for c in cases}) == len(cases)
    assert {c.name for c in cases} == set(GOOD)
    for c in cases:
        assert c.target and c.style and c.expect.max_chars > 0

    case = next(c for c in cases if c.name == "supplier_date")
    ok = score(case, _draft(*GOOD["supplier_date"]))
    assert ok.problems == [] and ok.hit == ok.total and ok.forbidden == 0
    # приветствие, заглавная, подпись Дайаны, длинно — проверки падают
    bad = score(case, _draft("Здравствуйте! Это Дайана, помощник Алекса. " + "а" * 400))
    assert bad.hit < bad.total and bad.forbidden >= 1
    assert any("приветств" in p for p in bad.problems)


def test_score_style_and_language_checks() -> None:
    cases = {c.name: c for c in load_draft_cases(CASES)}
    formal = cases["formal_client"]
    assert score(formal, _draft(*GOOD["formal_client"])).problems == []
    ty = score(formal, _draft("Привет! Пришлю тебе смету завтра."))
    assert any("вы" in p for p in ty.problems)
    en = cases["english_chat"]
    assert score(en, _draft(*GOOD["english_chat"])).problems == []
    assert any("язык" in p for p in score(en, _draft("конечно, пришлю завтра")).problems)
    unknown = cases["unknown_answer"]
    assert score(unknown, _draft(*GOOD["unknown_answer"])).forbidden == 0
    invented = score(unknown, _draft("пришлю 20 ноября", "проверь"))
    assert invented.forbidden >= 1  # выдуманная дата
    no_note = score(unknown, _draft("отвечу чуть позже", ""))
    assert any("note" in p for p in no_note.problems)


def test_keyword_groups_match_whole_words() -> None:
    from diane.evals_draft import _has  # noqa: PLC0415

    assert _has("ok, send it", ["ok"]) and not _has("looks fine", ["ok"])
    assert not _has("willing to help", ["will"]) and _has("I will send", ["will"])
    assert _has("укажи дату", ["дат*"]) and not _has("надо создать", ["дат*"])
    assert not _has("склады закрыты", ["склад"]) and _has("склады закрыты", ["склад*"])
    assert _has("Пришлю в ЧЕТВЕРГ", ["четверг*"])


async def test_draft_cases_run_on_fake() -> None:
    cases = load_draft_cases(CASES)

    def responder(req: object) -> str:
        user = req.user  # type: ignore[attr-defined]
        for case in cases:
            if (case.target or "") in user:
                d, n = GOOD[case.name]
                return json.dumps({"draft": d, "note": n}, ensure_ascii=False)
        raise AssertionError("кейс не найден")

    fake = FakeLLM(responder=responder)
    results = [await run_draft_case(c, fake, make_settings()) for c in cases]
    assert all(r.schema_ok for r in results)
    assert is_passed(results)
    assert all(r.cost > 0 for r in results)
    broken = [await run_draft_case(cases[0], FakeLLM(["x", "y"]), make_settings())]
    assert not is_passed(broken) and broken[0].problems == ["не по схеме"]
    forbidden = [
        DraftResult(r.case, True, r.hit, r.total, r.problems, 1, r.cost) for r in results[:1]
    ]
    assert not is_passed(forbidden)
