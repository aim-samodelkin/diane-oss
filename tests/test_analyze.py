import hashlib
import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeLLM, FakeProcessingRepo, FakeSpendRepo

from diane.config import Settings
from diane.llm.budget import Budget, BudgetedLLM
from diane.llm.types import BudgetExceeded, LLMError, ModelUnavailable
from diane.processing.analyze import (
    AnalyzeDeps,
    analyze_episode,
    build_request,
    prompt_version,
)
from diane.processing.schema import EpisodeAnalysis, strict_schema
from diane.processing.types import CtxMessage, EpisodeContext, OpenItem

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
T = NOW - timedelta(hours=3)


def settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql+asyncpg://u:p@localhost/x",
        prompts_dir=PROMPTS,
        owner_name="Алекс",
        owner_aliases=["Алекс", "Alex"],
        urgent_words=["срочно"],
        analysis_min_chars=15,
        analysis_items_max_age_days=30,
    )


def episode(
    episode_id: int = 7,
    texts: tuple[str, ...] = ("Пришлёшь договор завтра?", "Да, пришлю до обеда"),
    at: datetime = T,
    **kw: Any,
) -> EpisodeContext:
    msgs = [
        CtxMessage(
            i + 1,
            at + timedelta(minutes=i),
            42 if i % 2 else 555,
            "Олег",
            bool(i % 2),
            None,
            t,
            None,
        )
        for i, t in enumerate(texts)
    ]
    base: dict[str, Any] = {
        "episode_id": episode_id,
        "chat_id": 555,
        "chat_kind": "private",
        "chat_title": "Олег",
        "participants": None,
        "mode": "full",
        "person_label": None,
        "start_at": at,
        "end_at": msgs[-1].date,
        "messages": msgs,
        "parent_summary": None,
        "open_items": [],
        "message_count": len(msgs),
    }
    base.update(kw)
    return EpisodeContext(**base)


def answer(**kw: Any) -> str:
    data: dict[str, Any] = {
        "summary": "Олег попросил договор, Алекс обещал прислать завтра.",
        "topics": ["договор"],
        "entities": [{"kind": "person", "value": "Олег"}],
        "importance": 1,
        "importance_reason": "обычная договорённость",
        "items": [
            {
                "type": "promise_mine",
                "text": "Прислать Олегу договор",
                "person": "p2",
                "due": "2026-11-15",
                "due_text": "завтра до обеда",
                "source": 2,
                "same_as": None,
            }
        ],
        "done_items": [],
    }
    data.update(kw)
    return json.dumps(data, ensure_ascii=False)


def make(
    llm: FakeLLM, spent: str | None = None
) -> tuple[AnalyzeDeps, FakeProcessingRepo, FakeSpendRepo]:
    repo = FakeProcessingRepo()
    spend = FakeSpendRepo(lambda: NOW)
    if spent is not None:
        spend.add_spent(NOW, spent)
    budget = Budget(
        spend,
        daily=Decimal("0.30"),
        monthly=Decimal("10"),
        reserve=Decimal("0.05"),
        tz=ZoneInfo("Europe/Moscow"),
        clock=lambda: NOW,
    )
    deps = AnalyzeDeps(
        repo=repo, llm=BudgetedLLM(llm, budget, spend), settings=settings(), clock=lambda: NOW
    )
    return deps, repo, spend


async def test_analyzed_episode_saved_with_items_and_cost() -> None:
    llm = FakeLLM([answer()], cost=Decimal("0.0007"))
    deps, repo, spend = make(llm)
    repo.add(episode())
    assert await analyze_episode(7, deps) == "analyzed"
    rec, new, seen, done = repo.saved[7]
    assert rec.summary.startswith("Олег попросил")
    assert rec.topics == ["договор"]
    assert rec.entities == [{"kind": "person", "value": "Олег"}]
    assert rec.importance == 1 and rec.importance_model == 1
    assert rec.cost_usd == Decimal("0.0007")
    assert rec.model == "deepseek/deepseek-v4-flash-0731"
    assert rec.prompt_version == prompt_version(PROMPTS / "episode_analysis.md")
    assert len(rec.prompt_version) == 12
    assert len(new) == 1
    assert new[0].type == "promise_mine"
    assert new[0].person_id == 555
    assert new[0].source_message_id == 2
    assert new[0].due_date == date(2026, 11, 15)
    assert seen == [] and done == []
    # запрос: задача, модель, системный промпт из файла, строгая схема, эпизод
    req = llm.requests[0]
    assert req.task == "episode_analysis"
    assert req.episode_id == 7
    assert req.system == (PROMPTS / "episode_analysis.md").read_text(encoding="utf-8")
    assert req.schema == strict_schema(EpisodeAnalysis)
    assert "Пришлёшь договор завтра?" in req.user
    assert [r.ok for _, r in spend.calls] == [True]


async def test_importance_raised_by_floor() -> None:
    llm = FakeLLM([answer(importance=0)])
    deps, repo, _ = make(llm)
    repo.add(episode(person_label="important"))
    assert await analyze_episode(7, deps) == "analyzed"
    rec = repo.saved[7][0]
    assert rec.importance == 2
    assert rec.importance_model == 0


async def test_old_episode_analyzed_without_items() -> None:
    llm = FakeLLM([answer()])
    deps, repo, _ = make(llm)
    repo.add(episode(at=NOW - timedelta(days=40)))
    assert await analyze_episode(7, deps) == "analyzed"
    assert repo.saved[7][1] == []
    assert "Пункты: не искать" in llm.requests[0].user


async def test_skipped_episode_makes_no_llm_call() -> None:
    llm = FakeLLM([])
    deps, repo, _ = make(llm)
    repo.add(episode(texts=("ок", "да")))
    repo.add(episode(8, mode="off"))
    assert await analyze_episode(7, deps) == "skipped"
    assert await analyze_episode(8, deps) == "skipped"
    assert llm.calls == 0
    assert repo.status == {7: "skipped", 8: "skipped"}
    assert repo.skip_reasons == {7: "trivial", 8: "mode_off"}
    assert repo.attempts == {7: 0, 8: 0}


async def test_retry_once_on_bad_json_then_ok() -> None:
    llm = FakeLLM(["не json", answer()], cost=Decimal("0.001"))
    deps, repo, spend = make(llm)
    repo.add(episode())
    assert await analyze_episode(7, deps) == "analyzed"
    assert llm.calls == 2
    assert repo.saved[7][0].cost_usd == Decimal("0.002")
    assert len(spend.calls) == 2


async def test_invalid_answer_marks_failed_without_text_in_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    bad = '{"summary": "SECRET_ANSWER_7", "items": [{"type": "bogus"}]}'
    llm = FakeLLM([bad, bad])
    deps, repo, _ = make(llm)
    repo.add(episode(texts=("SECRET_MSG_8 пришлёшь договор?", "да")))
    out = await analyze_episode(7, deps)
    assert out == "failed" and out.error_kind is None
    assert llm.calls == 2
    assert repo.status[7] == "failed"
    assert repo.attempts[7] == 1
    assert 7 not in repo.saved
    assert "SECRET_ANSWER_7" not in caplog.text
    assert "SECRET_MSG_8" not in caplog.text
    assert "bogus" not in caplog.text
    assert "ValidationError" in caplog.text


async def test_llm_error_marks_failed() -> None:
    llm = FakeLLM([LLMError("http_400")])
    deps, repo, _ = make(llm)
    repo.add(episode())
    out = await analyze_episode(7, deps)
    assert out == "failed"
    assert out.error_kind == "http_400"  # worker видит код и ловит сбой конфига модели
    assert llm.calls == 1
    assert repo.status[7] == "failed" and repo.attempts[7] == 1


async def test_llm_error_on_retry_marks_failed() -> None:
    llm = FakeLLM(["{", LLMError("http_400")])
    deps, repo, _ = make(llm)
    repo.add(episode())
    assert await analyze_episode(7, deps) == "failed"
    assert llm.calls == 2
    assert repo.attempts[7] == 1


@pytest.mark.parametrize(
    "kind",
    ["network", "timeout", "http_500", "http_502", "http_401", "http_402", "http_403", "http_429"],
)
async def test_systemic_error_keeps_episode_in_queue(kind: str) -> None:
    llm = FakeLLM([LLMError(kind, cost_usd=Decimal("0.002"))])
    deps, repo, spend = make(llm)
    repo.add(episode())
    with pytest.raises(ModelUnavailable) as e:
        await analyze_episode(7, deps)
    assert str(e.value) == kind and e.value.kind == kind
    assert repo.status[7] == "closed" and repo.attempts[7] == 0
    assert llm.calls == 1
    # оплаченная стоимость записана в журнал
    assert [r.cost_usd for _, r in spend.calls] == [Decimal("0.002")]


async def test_systemic_error_on_retry_keeps_episode_in_queue() -> None:
    llm = FakeLLM(["{", LLMError("http_401")])
    deps, repo, _ = make(llm)
    repo.add(episode())
    with pytest.raises(ModelUnavailable):
        await analyze_episode(7, deps)
    assert repo.status[7] == "closed" and repo.attempts[7] == 0


async def test_same_as_and_done_items_passed_to_repo() -> None:
    open_items = [
        OpenItem(12, "promise_mine", "Прислать Олегу договор", 555, None),
        OpenItem(13, "request_to_me", "Посмотреть смету", 555, None),
    ]
    items = json.loads(answer())["items"]
    items[0]["same_as"] = 12
    llm = FakeLLM([answer(items=items, done_items=[13, 99])])
    deps, repo, _ = make(llm)
    repo.add(episode(open_items=open_items))
    assert await analyze_episode(7, deps) == "analyzed"
    _, new, seen, done = repo.saved[7]
    assert new == [] and seen == [12] and done == [13]
    assert "#12 promise_mine p2" in llm.requests[0].user


async def test_budget_exceeded_propagates() -> None:
    llm = FakeLLM([answer()])
    deps, repo, _ = make(llm, spent="0.30")
    repo.add(episode())
    with pytest.raises(BudgetExceeded):
        await analyze_episode(7, deps)
    assert llm.calls == 0
    assert repo.status[7] == "closed"
    assert repo.attempts[7] == 0


def test_prompt_version_is_sha256_prefix(tmp_path: Path) -> None:
    p = tmp_path / "p.md"
    p.write_text("привет", encoding="utf-8")
    assert prompt_version(p) == hashlib.sha256(p.read_bytes()).hexdigest()[:12]


async def test_background_priority_keeps_owner_reserve() -> None:
    # 0.26 — меньше дневного лимита, но больше «лимит - резерв»: фоновый вызов не идёт
    llm = FakeLLM([answer()])
    deps, repo, _ = make(llm, spent="0.26")
    repo.add(episode())
    with pytest.raises(BudgetExceeded):
        await analyze_episode(7, deps)
    assert llm.calls == 0


def test_build_request_includes_client_chat_flag() -> None:
    s = settings()
    regular = episode(chat_kind="group", chat_id=-5, participants=5)
    client = episode(chat_kind="group", chat_id=-5, participants=5, is_client=True)
    assert "Клиентский чат: нет" in build_request(regular, s, NOW).req.user
    assert "Клиентский чат: да" in build_request(client, s, NOW).req.user


def test_build_request_same_as_production() -> None:
    s = settings()
    prep = build_request(episode(), s, NOW)
    assert prep.extract is True
    assert prep.labels == {"p1": None, "p2": 555}
    assert prep.prompt_version == prompt_version(PROMPTS / "episode_analysis.md")
    req = prep.req
    assert req.system == (PROMPTS / "episode_analysis.md").read_text(encoding="utf-8")
    assert req.schema == strict_schema(EpisodeAnalysis)
    assert req.model == s.llm_model_analysis and req.max_tokens == s.llm_max_output_tokens
    assert req.reasoning is False and s.llm_reasoning is False
    assert build_request(episode(), s.model_copy(update={"llm_reasoning": True}), NOW).req.reasoning
    assert req.episode_id == 7 and req.task == "episode_analysis"
    assert "Пункты: искать" in req.user
    old = build_request(episode(at=NOW - timedelta(days=40)), s, NOW)
    assert old.extract is False and "Пункты: не искать" in old.req.user


async def test_episode_changed_during_analysis_stays_in_queue(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    llm = FakeLLM([answer()])
    deps, repo, _ = make(llm)
    repo.add(episode())
    real = llm.complete

    async def complete(req: Any) -> Any:
        repo.message_counts[7] += 1  # склейка дописала сообщение во время вызова
        return await real(req)

    llm.complete = complete  # type: ignore[method-assign]
    out = await analyze_episode(7, deps)
    assert out == "changed"
    assert repo.status[7] == "closed" and repo.attempts[7] == 0
    assert 7 not in repo.saved
    assert "Пришлёшь" not in caplog.text and "Олег" not in caplog.text
