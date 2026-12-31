import json
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from dbhelpers import NOW, chat, item, msg, sql
from fakes import FakeLLM, make_settings

from diane.bot.screens import item_card
from diane.items import ItemAction
from diane.llm.budget import budgeted_llm
from diane.processing.cards import build_request, parse_card, refresh_cards
from diane.reader.types import ChatKind
from diane.storage.cards import CardRepo

GOOD = dict(
    context="Лена попросила расчёт по сцене.",
    follow_up="Ты обещал ответить завтра.",
    reason="Нужно отправить расчёт.",
    evidence=[2],
)


async def setup(repo, prepo):
    await chat(repo, kind=ChatKind.PRIVATE, title="Лена")
    i = await item(repo, prepo, 1, "stage", "request_to_me")
    await sql(repo, "update items set source_message_id=1,text='Отправить расчёт' where id=:i", i=i)
    await sql(
        repo,
        "update messages set text='Когда будет расчёт? https://example.com/key' where message_id=1",
    )
    await msg(repo, 2, NOW - timedelta(hours=1), text_="Завтра отвечу", outgoing=True)
    await msg(repo, 3, NOW, chat_id=-1001, text_="Другая тема")
    return i


@pytest.mark.db
async def test_explanation_in_owner_views_and_refresh(repo, prepo, irepo, mrepo):
    i = await setup(repo, prepo)
    store = CardRepo(repo._sf)
    settings = make_settings(analysis_enabled=True)
    fake = FakeLLM(
        [
            json.dumps(GOOD),
            json.dumps({**GOOD, "follow_up": "Лена напомнила про расчёт.", "evidence": [4]}),
        ]
    )
    llm = budgeted_llm(settings, prepo, fake, lambda: NOW)
    assert await refresh_cards(store, llm, settings, NOW) == 1
    assert "example.com" not in fake.requests[0].user
    assert await refresh_cards(store, llm, settings, NOW + timedelta(minutes=30)) == 0
    assert fake.calls == 1
    view = (await mrepo.items(None, False, None, 0, 10))[0][0]
    assert view.explanation.context == GOOD["context"]
    assert view.explanation == (await mrepo.item_detail(i)).item.explanation
    assert (
        view.explanation
        == (await mrepo.priorities("focus", NOW, timedelta(days=5), 7, None, None, 0, 20))[0][
            0
        ].explanation
    )
    assert GOOD["reason"] in item_card(await irepo.get(i), ZoneInfo("UTC")).text
    await msg(repo, 4, NOW + timedelta(hours=1), text_="Как там расчёт?")
    assert await refresh_cards(store, llm, settings, NOW + timedelta(hours=2)) == 1
    assert (await irepo.get(i)).explanation.follow_up == "Лена напомнила про расчёт."
    assert (await irepo.get(i)).status == "open"
    assert (await irepo.apply(i, ItemAction.DONE, NOW)).view.explanation is None
    assert await refresh_cards(store, llm, settings, NOW + timedelta(days=1)) == 0


@pytest.mark.db
async def test_card_source_evidence_and_privacy(repo, prepo, irepo):
    i = await setup(repo, prepo)
    store = CardRepo(repo._sf)
    settings = make_settings(analysis_enabled=True)
    src = await store.load(i, settings)
    assert src
    assert build_request(src, settings, NOW).task == "item_card"
    for reply in [
        dict(evidence=[1]),
        dict(evidence=[42]),
        dict(evidence=[]),
        dict(context="Пароль: mypassword"),
        dict(reason="https://example.com"),
        dict(reason=""),
    ]:
        assert parse_card(json.dumps({**GOOD, **reply}), src) is None
    assert parse_card("not json", src) is None
    await sql(repo, "update messages set deleted=true,deleted_at=:t where message_id=2", t=NOW)
    assert parse_card(json.dumps(GOOD), await store.load(i, settings)) is None
    await sql(repo, "update chats set mode='off'")
    assert await store.load(i, settings) is None
    await sql(repo, "update chats set mode='full'")
    await irepo.apply(i, ItemAction.ARCHIVE, NOW)
    assert await store.load(i, settings) is None


@pytest.mark.db
async def test_card_skips_when_disabled_or_invalid(repo, prepo, irepo):
    i = await setup(repo, prepo)
    store = CardRepo(repo._sf)
    s = make_settings(analysis_enabled=True)
    fake = FakeLLM(["bad"])
    llm = budgeted_llm(s, prepo, fake, lambda: NOW)
    for change in ({"analysis_enabled": False}, {"item_card_batch": 0}):
        assert await refresh_cards(store, llm, s.model_copy(update=change), NOW) == 0
    assert fake.calls == 0
    assert await refresh_cards(store, llm, s, NOW) == 0
    assert await refresh_cards(store, llm, s, NOW + timedelta(seconds=30)) == 0
    assert fake.calls == 1
    assert (await irepo.get(i)).explanation is None


async def test_card_quality_suite_uses_production_request():
    from pathlib import Path

    from diane.evals import EvalSettings, run_card_cases

    client = FakeLLM([json.dumps(GOOD)])
    assert (
        await run_card_cases(
            client, EvalSettings(), Path("evals/item_cards.yaml"), ["estimate_pending"]
        )
        == 0
    )
    assert client.requests[0].task == "item_card"


@pytest.mark.db
async def test_new_message_keeps_origin_and_hides_old_conclusion(repo, prepo, irepo):
    i = await setup(repo, prepo)
    store = CardRepo(repo._sf)
    settings = make_settings(analysis_enabled=True)
    fake = FakeLLM([json.dumps(GOOD)])
    llm = budgeted_llm(settings, prepo, fake, lambda: NOW)
    await refresh_cards(store, llm, settings, NOW)
    await msg(repo, 4, NOW + timedelta(seconds=10), text_="Уже не нужно")
    assert await refresh_cards(store, llm, settings, NOW + timedelta(minutes=1)) == 0
    card = (await irepo.get(i)).explanation
    assert card and card.context == GOOD["context"] and not card.follow_up and not card.reason
    await repo.mark_deleted([1], -1001, NOW + timedelta(minutes=2))
    await refresh_cards(store, llm, settings, NOW + timedelta(minutes=3))
    assert (await irepo.get(i)).explanation is None
    assert fake.calls == 1


@pytest.mark.db
async def test_card_does_not_overwrite_newer_reply_or_owner_action(repo, prepo, irepo):
    i = await setup(repo, prepo)
    store = CardRepo(repo._sf)
    card = {k: str(GOOD[k]) for k in ("context", "follow_up", "reason")}
    await msg(repo, 4, NOW + timedelta(minutes=1), text_="Ещё вопрос")
    assert not await store.save(i, card, NOW, NOW + timedelta(minutes=2))
    await irepo.apply(i, ItemAction.DONE, NOW + timedelta(minutes=2))
    assert not await store.save(i, card, NOW + timedelta(minutes=3), NOW + timedelta(minutes=4))
    assert (await irepo.get(i)).status == "done"


@pytest.mark.db
async def test_card_respects_daily_limit_and_ignore(repo, prepo, irepo):
    await setup(repo, prepo)
    store = CardRepo(repo._sf)
    s = make_settings(analysis_enabled=True, item_card_max_per_day=1)
    fake = FakeLLM([json.dumps(GOOD)])
    llm = budgeted_llm(s, prepo, fake, lambda: NOW)
    await sql(repo, "insert into people(id,is_bot,label) values (-1001,false,'ignore')")
    assert await refresh_cards(store, llm, s, NOW) == 0
    await sql(repo, "update people set label=null")
    assert await refresh_cards(store, llm, s, NOW) == 1
    await msg(repo, 4, NOW + timedelta(minutes=11))
    assert await refresh_cards(store, llm, s, NOW + timedelta(minutes=12)) == 0
    assert fake.calls == 1


@pytest.mark.db
async def test_card_carries_deadline_and_separates_origin(repo, prepo):
    i = await setup(repo, prepo)
    await sql(repo, "update items set due_date='2026-11-13'")
    s = make_settings(analysis_enabled=True)
    src = await CardRepo(repo._sf).load(i, s)
    body = json.loads(build_request(src, s, NOW).user)
    assert body["today"] == "2026-11-14" and body["due_date"] == "2026-11-13"
    assert [m["stage"] for m in body["messages"]] == ["origin", "after", "after"]
    result = parse_card(json.dumps({**GOOD, "reason": "Дело закрыто, проверь отметку."}), src)
    assert result is None
