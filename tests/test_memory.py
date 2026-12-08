import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from fakes import FakeLLM, FakeSpendRepo, make_settings

from diane.llm.budget import Budget, BudgetedLLM
from diane.llm.types import BudgetExceeded, LLMError
from diane.people.memory import (
    Card,
    MemoryEpisode,
    MemoryInput,
    build_request,
    clip,
    render_card,
    update_cards,
)

NOW = datetime(2026, 11, 14, 2, 0, tzinfo=UTC)  # 05:00 МСК
S = make_settings()


def card(**kw: object) -> Card:
    base = {"who": "Коллега", "topics": ["поставки"], "open": [], "recent": [], "style": "на ты"}
    return Card.model_validate({**base, **kw})


def answer(**kw: object) -> str:
    return card(**kw).model_dump_json()


def ep(i: int, days: int = 1) -> MemoryEpisode:
    return MemoryEpisode(
        id=i,
        at=NOW - timedelta(days=days),
        summary=f"обсудили поставку {i}",
        topics=["поставки"],
        importance=2,
    )


def target(tid: int = 500, old: Card | None = None, version: int = 0) -> MemoryInput:
    return MemoryInput(
        kind="person",
        target_id=tid,
        name="Петя",
        old=old,
        old_version=version,
        episodes=[ep(10, 3), ep(12, 1)],
        open_items=["Петя — пришлёт счёт, 20.11"],
    )


class Repo:
    def __init__(self, targets: list[MemoryInput]) -> None:
        self.targets = targets
        self.saved: list[dict[str, object]] = []

    async def memory_targets(self, limit: int, max_episodes: int) -> list[MemoryInput]:
        return self.targets[:limit]

    async def save_card(self, **kw: object) -> None:
        self.saved.append(kw)


def llm(fake: FakeLLM, spend_cost: str | None = None) -> BudgetedLLM:
    spend = FakeSpendRepo(lambda: NOW)
    if spend_cost is not None:
        spend.add_spent(NOW, spend_cost)
    budget = Budget(
        spend, Decimal("0.30"), Decimal("10"), Decimal("0.05"), ZoneInfo("Europe/Moscow"),
        lambda: NOW,
    )  # fmt: skip
    return BudgetedLLM(fake, budget, spend)


def test_request_has_old_card_and_episodes() -> None:
    req = build_request(target(old=card(who="Поставщик"), version=3), S)
    assert req.task == "memory_card" and req.model == S.llm_model_memory
    assert "Поставщик" in req.user and "версия 3" in req.user
    assert "11.11" in req.user and "обсудили поставку 12" in req.user
    assert "пришлёт счёт" in req.user
    assert req.user.index("поставку 10") < req.user.index("поставку 12")
    assert "Ты — Дайана" in req.system


def test_request_without_old_card() -> None:
    assert "Старая карточка: нет" in build_request(target(), S).user


def test_clip_limits() -> None:
    c = clip(card(topics=[f"т{i}" for i in range(9)], who="а" * 500))
    assert len(c.topics) == 5 and len(c.who) == 200


def test_render_card_sections() -> None:
    text = render_card(card(open=["Петя — счёт"], recent=["12.11 — поставка"]))
    assert text.splitlines()[0] == "Кто: Коллега"
    assert "О чём говорим: поставки" in text
    assert "Висит:\n• Петя — счёт" in text
    assert "Последнее:\n• 12.11 — поставка" in text
    assert "Стиль: на ты" in text


def test_render_card_skips_empty() -> None:
    text = render_card(card(open=[], style=""))
    assert "Висит" not in text and "Стиль" not in text


async def test_update_saves_new_version() -> None:
    repo = Repo([target(old=card(), version=1)])
    counts = await update_cards(repo, llm(FakeLLM([answer(who="Поставщик")])), S, NOW)
    assert counts == {"updated": 1, "failed": 0, "budget": 0, "unavailable": 0}
    saved = repo.saved[0]
    assert saved["version"] == 2 and saved["last_episode_id"] == 12
    assert saved["kind"] == "person" and saved["target_id"] == 500
    assert isinstance(saved["card"], Card) and saved["card"].who == "Поставщик"
    assert saved["text"] == render_card(saved["card"])
    assert len(str(saved["prompt_version"])) == 12


async def test_bad_schema_retried_then_skipped() -> None:
    fake = FakeLLM(["не json", json.dumps({"who": 1})])
    repo = Repo([target()])
    counts = await update_cards(repo, llm(fake), S, NOW)
    assert counts["failed"] == 1 and repo.saved == [] and fake.calls == 2


async def test_bad_schema_then_good() -> None:
    repo = Repo([target()])
    counts = await update_cards(repo, llm(FakeLLM(["{}", answer()])), S, NOW)
    assert counts["updated"] == 1


async def test_memory_budget_stops_and_keeps_old() -> None:
    fake = FakeLLM([answer(), BudgetExceeded("daily")])
    repo = Repo([target(500), target(501), target(502)])
    counts = await update_cards(repo, llm(fake), S, NOW)
    assert counts == {"updated": 1, "failed": 0, "budget": 1, "unavailable": 0}
    assert [s["target_id"] for s in repo.saved] == [500]
    assert fake.calls == 2


async def test_budget_exhausted_before_start() -> None:
    fake = FakeLLM([])
    counts = await update_cards(Repo([target()]), llm(fake, spend_cost="0.26"), S, NOW)
    assert counts["budget"] == 1 and fake.calls == 0


async def test_systemic_error_stops() -> None:
    fake = FakeLLM([LLMError("http_503")])
    counts = await update_cards(Repo([target(500), target(501)]), llm(fake), S, NOW)
    assert counts["unavailable"] == 1 and fake.calls == 1


async def test_card_error_skips_to_next() -> None:
    fake = FakeLLM([LLMError("http_400"), answer()])
    repo = Repo([target(500), target(501)])
    counts = await update_cards(repo, llm(fake), S, NOW)
    assert counts == {"updated": 1, "failed": 1, "budget": 0, "unavailable": 0}
    assert [s["target_id"] for s in repo.saved] == [501]
