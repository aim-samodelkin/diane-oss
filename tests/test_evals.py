"""Набор evals: загрузка кейсов, подсчёт совпадений, прогон на FakeLLM (без сети)."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeLLM

from diane import evals
from diane.evals import (
    Case,
    EvalSettings,
    case_context,
    case_person_id,
    case_request,
    load_cases,
    main,
    score,
)
from diane.llm.types import LLMRequest
from diane.processing.context import render_episode
from diane.processing.schema import ITEM_TYPES, EpisodeAnalysis, strict_schema

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "cases"
PROMPTS = ROOT / "prompts"
MSK = ZoneInfo("Europe/Moscow")


def make_case(**kw: Any) -> Case:
    data: dict[str, Any] = {
        "name": "t",
        "about": "тест",
        "chat": {"kind": "private", "title": "Олег", "mode": "full"},
        "people": {"p2": "Олег"},
        "messages": [
            {"id": 1, "at": "2026-11-10 14:05", "from": "p2", "text": "Пришлёшь договор?"},
            {"id": 2, "at": "2026-11-10 14:07", "from": "me", "text": "Да", "reply_to": 1},
        ],
        "open_items": [],
        "expect": {
            "items": [{"type": "promise_mine", "person": "p2", "keywords": ["договор"]}],
            "no_extra_items": True,
            "importance": [1, 2],
            "same_as": [],
            "done_items": [],
        },
    }
    data.update(kw)
    return Case.model_validate(data)


def group_case() -> Case:
    return make_case(
        chat={"kind": "group", "title": "Дача", "mode": "full", "participants": 5},
        people={"p2": "Ира", "p3": "Гена"},
        messages=[
            {"id": 1, "at": "2026-11-10 14:05", "from": "p2", "text": "Кто привезёт мангал?"},
            {"id": 2, "at": "2026-11-10 14:06", "from": "p3", "text": "Я привезу"},
        ],
        expect={
            "items": [{"type": "promise_theirs", "person": "p3", "keywords": ["мангал"]}],
            "importance": [1, 1],
        },
    )


def labels_of(c: Case) -> dict[str, int | None]:
    return render_episode(case_context(c), "Алекс", ["Алекс"], MSK, True)[1]


def label_for(c: Case, case_label: str) -> str:
    inverse = {pid: label for label, pid in labels_of(c).items() if pid is not None}
    return inverse[case_person_id(case_label)]


def item(type_: str, text: str, person: str | None = "p2", **kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "type": type_,
        "text": text,
        "person": person,
        "due": None,
        "due_text": None,
        "source": None,
        "same_as": None,
    }
    d.update(kw)
    return d


def analysis(items: list[dict[str, Any]], importance: int = 1, **kw: Any) -> EpisodeAnalysis:
    data: dict[str, Any] = {
        "summary": "Кратко.",
        "topics": [],
        "entities": [],
        "importance": importance,
        "importance_reason": "обычное",
        "items": items,
        "done_items": [],
    }
    data.update(kw)
    return EpisodeAnalysis.model_validate(data)


def test_all_cases_load_and_are_consistent() -> None:
    cases = load_cases(CASES)
    assert len(cases) >= 12
    names = [c.name for c in cases]
    assert len(names) == len(set(names))
    for c in cases:
        ids = [m.id for m in c.messages]
        assert len(ids) == len(set(ids)), c.name
        for m in c.messages:
            assert m.from_ == "me" or m.from_ in c.people, c.name
            assert m.reply_to is None or m.reply_to in ids, c.name
        open_ids = {it.id for it in c.open_items}
        for it in c.open_items:
            assert it.type in ITEM_TYPES, c.name
            assert it.person is None or it.person in c.people, c.name
        for e in c.expect.items:
            assert e.type in ITEM_TYPES, c.name
            assert e.person is None or e.person in c.people, c.name
            assert e.keywords, c.name
        assert set(c.expect.same_as) <= open_ids, c.name
        assert set(c.expect.done_items) <= open_ids, c.name
        lo, hi = c.expect.importance
        assert 0 <= lo <= hi <= 3, c.name
        if c.chat.kind == "private":
            assert len(c.people) == 1, c.name


def test_client_cases_are_explicit_and_all_others_default_false() -> None:
    cases = load_cases(CASES)
    assert {c.name for c in cases if c.chat.is_client} == {
        "client_group_unassigned_request",
        "client_group_assigned_other",
        "client_group_internal_discussion",
        "client_group_outgoing_request",
    }
    assert {
        "group_general_request",
        "group_ambiguous_owner_name",
        "group_reply_request_to_owner",
    } <= {c.name for c in cases}


def test_case_rejects_unknown_sender_and_reply(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="from"):
        make_case(messages=[{"id": 1, "at": "2026-11-10 14:05", "from": "p9", "text": "x"}])
    with pytest.raises(ValueError, match="reply_to"):
        make_case(
            messages=[{"id": 1, "at": "2026-11-10 14:05", "from": "p2", "text": "x", "reply_to": 5}]
        )
    (tmp_path / "a.yaml").write_text("name: a\nabout: x\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"a\.yaml"):
        load_cases(tmp_path)


def test_cases_cover_all_item_types() -> None:
    cases = load_cases(CASES)
    covered = {e.type for c in cases for e in c.expect.items}
    assert covered == set(ITEM_TYPES)
    assert any(not c.expect.items and c.chat.mode == "mentions" for c in cases)
    assert any(c.expect.same_as for c in cases)
    assert any(c.expect.done_items for c in cases)
    assert any(c.expect.importance[0] >= 2 for c in cases)
    assert any(c.expect.importance == [0, 0] and not c.expect.items for c in cases)


def test_case_client_flag_defaults_false_and_reaches_request() -> None:
    regular = group_case()
    assert regular.chat.is_client is False
    assert case_context(regular).is_client is False
    assert "Клиентский чат: нет" in case_request(regular, EvalSettings()).req.user

    client = make_case(
        chat={
            "kind": "group",
            "title": "Клиентский проект",
            "mode": "mentions",
            "participants": 5,
            "is_client": True,
        },
        people={"p2": "Ира", "p3": "Гена"},
    )
    assert case_context(client).is_client is True
    assert "Клиентский чат: да" in case_request(client, EvalSettings()).req.user


def test_case_context_maps_people_and_dates() -> None:
    c = make_case(open_items=[{"id": 5, "type": "promise_theirs", "person": "p2", "text": "x"}])
    ctx = case_context(c)
    assert ctx.chat_kind == "private" and ctx.chat_id == case_person_id("p2")
    assert [m.is_outgoing for m in ctx.messages] == [False, True]
    assert ctx.messages[0].sender_id == case_person_id("p2")
    assert ctx.messages[1].reply_to == 1
    assert ctx.messages[0].date.astimezone(MSK).strftime("%Y-%m-%d %H:%M") == "2026-11-10 14:05"
    assert ctx.open_items[0].person_id == case_person_id("p2")
    text, _ = render_episode(ctx, "Алекс", ["Алекс"], MSK, True)
    assert "[#1 14:05 p2] Пришлёшь договор?" in text


def test_score_matches_by_type_person_keyword() -> None:
    c = make_case()
    labels = labels_of(c)
    ok = score(c, analysis([item("promise_mine", "Прислать Олегу ДОГОВОРЫ")]), labels)
    assert (ok.matched, ok.expected, ok.predicted) == (1, 1, 1)
    wrong_type = score(c, analysis([item("promise_theirs", "Олег пришлёт договор")]), labels)
    assert wrong_type.matched == 0
    # ключевое слово — по началу слова, не в середине
    mid_word = score(c, analysis([item("promise_mine", "Прислать субдоговор")]), labels)
    assert mid_word.matched == 0

    g = group_case()
    g_labels = labels_of(g)
    right = label_for(g, "p3")
    wrong = label_for(g, "p2")
    hit = score(g, analysis([item("promise_theirs", "Гена привезёт мангал", right)]), g_labels)
    assert hit.matched == 1
    miss = score(g, analysis([item("promise_theirs", "Ира привезёт мангал", wrong)]), g_labels)
    assert miss.matched == 0


def test_score_counts_extra_items() -> None:
    c = make_case()
    labels = labels_of(c)
    a = analysis(
        [item("promise_mine", "Прислать договор"), item("question_to_me", "Как дела у Олега")]
    )
    s = score(c, a, labels)
    assert (s.matched, s.expected, s.predicted) == (1, 1, 2)
    loose = make_case(
        expect={
            "items": [{"type": "promise_mine", "person": "p2", "keywords": ["договор"]}],
            "no_extra_items": False,
            "importance": [1, 2],
        }
    )
    s2 = score(loose, a, labels)
    assert (s2.matched, s2.expected, s2.predicted) == (1, 1, 1)


def test_score_importance_range() -> None:
    c = make_case()
    labels = labels_of(c)
    got = [score(c, analysis([], importance=i), labels).importance_ok for i in range(4)]
    assert got == [False, True, True, False]


def test_score_same_as_and_done() -> None:
    c = make_case(
        open_items=[
            {"id": 5, "type": "promise_mine", "person": "p2", "text": "Прислать договор"},
            {"id": 6, "type": "request_to_me", "person": "p2", "text": "Посмотреть смету"},
        ],
        expect={"items": [], "importance": [1, 1], "same_as": [5], "done_items": [6]},
    )
    labels = labels_of(c)
    good = analysis([item("promise_mine", "да, пришлю", same_as=5)], done_items=[6])
    s = score(c, good, labels)
    assert s.same_as_ok and s.done_ok and s.predicted == 0
    bad = analysis([item("promise_mine", "Прислать договор")], done_items=[])
    s2 = score(c, bad, labels)
    assert not s2.same_as_ok and not s2.done_ok and s2.predicted == 1


def _empty_answer(req: LLMRequest) -> str:
    return analysis([], importance=0).model_dump_json()


def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # без .env из рабочей папки
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("PROMPTS_DIR", str(PROMPTS))


def test_main_fails_below_threshold(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, tmp_path)
    llm = FakeLLM(responder=_empty_answer)
    monkeypatch.setattr(evals, "make_client", lambda s: llm)
    assert main(["--cases", str(CASES)]) == 1
    out = capsys.readouterr().out
    assert "полнота" in out and "точность" in out and "важность" in out
    assert llm.calls == len(load_cases(CASES))


def _perfect(cases: list[Case], s: EvalSettings) -> dict[str, str]:
    """Ответ, который ждёт каждый кейс, по тексту запроса."""
    out: dict[str, str] = {}
    for c in cases:
        prep = case_request(c, s)
        inverse = {pid: label for label, pid in prep.labels.items() if pid is not None}
        items = [
            item(
                e.type,
                f"Дело: {e.keywords[0]}",
                None if e.person is None else inverse[case_person_id(e.person)],
            )
            for e in c.expect.items
        ]
        types = {it.id: it.type for it in c.open_items}
        items += [item(types[i], "повтор", None, same_as=i) for i in c.expect.same_as]
        a = analysis(items, importance=c.expect.importance[0], done_items=c.expect.done_items)
        out[prep.req.user] = a.model_dump_json()
    return out


def test_main_passes_with_expected_answers_and_production_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, tmp_path)
    cases = load_cases(CASES)
    answers = _perfect(cases, EvalSettings(owner_name="Алекс", owner_aliases=["Alex"]))
    llm = FakeLLM(responder=lambda req: answers[req.user])
    monkeypatch.setattr(evals, "make_client", lambda s: llm)
    assert main(["--cases", str(CASES)]) == 0
    prompt = (PROMPTS / "episode_analysis.md").read_text(encoding="utf-8")
    for req in llm.requests:
        assert req.system == prompt
        assert req.schema == strict_schema(EpisodeAnalysis)
        assert req.model == EvalSettings().llm_model_analysis
        assert req.max_tokens == EvalSettings().llm_max_output_tokens
        assert "Пункты: искать" in req.user
    out = capsys.readouterr().out
    for c in cases:
        assert c.name in out
    assert f"${Decimal('0.001') * len(cases):.4f}" in out


def test_main_counts_bad_answer_as_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, tmp_path)
    llm = FakeLLM(responder=lambda req: "не json")
    monkeypatch.setattr(evals, "make_client", lambda s: llm)
    one = tmp_path / "cases"
    one.mkdir()
    (one / "c.yaml").write_text((CASES / "promise_mine_private.yaml").read_text("utf-8"), "utf-8")
    assert main(["--cases", str(one)]) == 1
    assert llm.calls == 2  # как в разборе: одна повторная попытка
    assert "не json" not in capsys.readouterr().out


def test_eval_settings_need_no_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _env(monkeypatch, tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    s = EvalSettings()
    assert s.llm_model_analysis.startswith("deepseek/")
    assert s.prompts_dir == PROMPTS
    assert timedelta(days=s.analysis_items_max_age_days) > timedelta(0)


def test_case_times_ignore_timezone_setting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # время кейсов московское: другой TIMEZONE не сдвигает часы и день недели
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("TIMEZONE", "America/Los_Angeles")
    llm = FakeLLM(responder=_empty_answer)
    monkeypatch.setattr(evals, "make_client", lambda s: llm)
    main(["--cases", str(CASES), "--case", "promise_mine_private"])
    user = llm.requests[0].user
    assert "--- 2026-11-10, вторник ---" in user
    assert "[#1 14:05 p2]" in user
    c = next(c for c in load_cases(CASES) if c.name == "promise_mine_private")
    assert (
        case_request(c, EvalSettings(owner_name="Алекс", owner_aliases=["Alex"])).req.user == user
    )


def test_unknown_case_name_is_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, tmp_path)
    llm = FakeLLM(responder=_empty_answer)
    monkeypatch.setattr(evals, "make_client", lambda s: llm)
    rc = main(["--cases", str(CASES), "--case", "small_talk", "--case", "smal_talk"])
    assert rc == 2
    assert "smal_talk" in capsys.readouterr().err
    assert llm.calls == 0
