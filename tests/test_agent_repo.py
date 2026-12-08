from datetime import timedelta

import pytest
import pytest_asyncio
from dbhelpers import NOW, chat, episode_of, item, msg, sql

from diane.agent.types import EpisodeLine, ItemRef, PersonRef
from diane.people.memory import Card
from diane.people.stats import Msg, compute
from diane.reader.types import ChatKind, ChatMode, PersonInfo
from diane.storage.agent import AgentRepo
from diane.storage.people import PeopleRepo
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo

pytestmark = pytest.mark.db

SG = -1001234567890
DAY = timedelta(days=1)


@pytest_asyncio.fixture
async def arepo(repo: Repo) -> AgentRepo:
    return AgentRepo(repo._sf)  # noqa: SLF001


async def _person(
    repo: Repo,
    pid: int,
    first: str,
    last: str | None = None,
    username: str | None = None,
    *,
    private: str | None = None,
    bot: bool = False,
    mode: ChatMode = ChatMode.FULL,
) -> None:
    await repo.upsert_person(PersonInfo(pid, first, last, username, bot))
    if private is not None:
        await chat(repo, pid, mode=mode, kind=ChatKind.PRIVATE, title=private)
        if bot:
            await sql(repo, "UPDATE chats SET is_bot = true WHERE id = :c", c=pid)


async def _people(repo: Repo) -> None:
    await _person(repo, 500, "Петя", "Иванов", "petya_i", private="Петя Иванов")
    await _person(repo, 501, "Пётр", "Петров", "petrov", private="Пётр")
    await sql(repo, "UPDATE people SET label = 'important' WHERE id = 501")
    await _person(repo, 502, "Петябот", private="Петябот", bot=True)
    await _person(repo, 503, "Петра", "Смирнова")  # только в группах
    await _person(repo, 504, "Петька", private="Петька", mode=ChatMode.OFF)
    await _person(repo, 505, "Вася", username="vasya", private="Вася")
    stats = PeopleRepo(repo._sf)  # noqa: SLF001
    await stats.save_stats(
        {
            500: (compute([Msg(NOW - DAY, False)], NOW, timedelta(hours=6)), 1, False),
            501: (compute([Msg(NOW - 10 * DAY, True)], NOW, timedelta(hours=6)), 2, False),
        },
        NOW,
    )


async def test_find_people_by_name_and_username(repo: Repo, arepo: AgentRepo) -> None:
    await _people(repo)
    found = await arepo.find_people("пет", 10)
    # сначала важные, потом по последнему контакту; без ботов и выключенных чатов
    assert [p.id for p in found] == [501, 500, 503]
    assert found[0] == PersonRef(
        id=501, name="Пётр", username="petrov", important=True, last_contact_at=NOW - 10 * DAY
    )
    assert found[2] == PersonRef(
        id=503, name="Петра Смирнова", username=None, important=False, last_contact_at=None
    )
    assert [p.id for p in await arepo.find_people("@petya", 10)] == [500]
    assert [p.id for p in await arepo.find_people("иванов", 10)] == [500]
    assert [p.id for p in await arepo.find_people("ВАСЯ", 10)] == [505]
    assert [p.id for p in await arepo.find_people("пет", 1)] == [501]
    # % и _ — обычные символы, не шаблон
    assert await arepo.find_people("%", 10) == []
    assert await arepo.find_people("  ", 10) == []


async def test_person_brief_collects_card_stats_items_recent(
    repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo
) -> None:
    await _people(repo)
    await chat(repo, -2, title="Друзья")
    people = PeopleRepo(repo._sf)  # noqa: SLF001
    await people.save_card(
        kind="person",
        target_id=500,
        card=Card(who="сосед", topics=[], open=[], recent=[], style=""),
        text="Петя — сосед по даче",
        prompt_version="p",
        model="m",
        last_episode_id=0,
        version=1,
        now=NOW,
    )
    # пункты: в личном чате, в группе про Петю, закрытый, чужой
    mine = await item(repo, prepo, 1, key="a", chat_id=500, end_at=NOW - 3 * DAY)
    theirs = await item(repo, prepo, 1, key="b", type_="request_to_me", chat_id=-2)
    await sql(repo, "UPDATE items SET person_id = 500, status = 'snoozed' WHERE id = :i", i=theirs)
    done = await item(repo, prepo, 2, key="c", chat_id=500, end_at=NOW - 2 * DAY)
    await sql(repo, "UPDATE items SET status = 'done' WHERE id = :i", i=done)
    await item(repo, prepo, 2, key="d", chat_id=-2)
    # эпизоды: личный чат (с итогом) и группа, где Петя писал; чужой эпизод группы
    await msg(repo, 3, NOW - DAY, chat_id=500, text_="созвон завтра", sender_id=500)
    talk = await episode_of(repo, prepo, 500)
    await sql(
        repo, "UPDATE episodes SET summary = 'договорились созвониться' WHERE id = :e", e=talk
    )
    await msg(repo, 3, NOW - 12 * timedelta(hours=1), chat_id=-2, text_="я тоже", sender_id=500)
    group = await episode_of(repo, prepo, -2)
    await msg(repo, 4, NOW - 2 * timedelta(hours=1), chat_id=-2, text_="без Пети", sender_id=11)
    await episode_of(repo, prepo, -2)

    brief = await arepo.person_brief(500, recent=2)
    assert brief is not None
    assert brief.person.id == 500
    assert brief.person.name == "Петя Иванов"
    assert brief.card_text == "Петя — сосед по даче"
    assert brief.stats is not None
    assert brief.stats.last_contact_at == NOW - DAY
    assert sorted(i.id for i in brief.open_items) == sorted([mine, theirs])
    assert [(h.episode_id, h.chat_id) for h in brief.recent] == [(group, -2), (talk, 500)]
    assert brief.recent[1].text == "договорились созвониться"
    assert brief.recent[0].text == "я тоже"

    assert await arepo.person_brief(502, recent=2) is None  # бот
    assert await arepo.person_brief(504, recent=2) is None  # чат выключен
    assert await arepo.person_brief(999, recent=2) is None
    only_groups = await arepo.person_brief(503, recent=2)
    assert only_groups is not None
    assert (only_groups.card_text, only_groups.stats, only_groups.recent) == (None, None, [])


async def test_items_filters(repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo) -> None:
    await chat(repo, 500, kind=ChatKind.PRIVATE, title="Петя")
    await chat(repo, -2, title="Друзья")
    await chat(repo, -7, mode=ChatMode.OFF, title="Выключен")
    a = await item(repo, prepo, 1, key="a", chat_id=500, end_at=NOW - 2 * DAY)
    b = await item(repo, prepo, 1, key="b", type_="question_to_me", chat_id=-2)
    await item(repo, prepo, 1, key="c", chat_id=-7)
    closed = await item(repo, prepo, 2, key="d", chat_id=-2)
    await sql(repo, "UPDATE items SET status = 'cancelled' WHERE id = :i", i=closed)
    await sql(repo, "UPDATE items SET due_date = :d WHERE id = :i", d=(NOW + DAY).date(), i=b)

    got = await arepo.items(None, None, None, 10)
    # срок — первым; закрытые и выключенные чаты не берём
    assert [i.id for i in got] == [b, a]
    assert got[0] == ItemRef(
        id=b,
        type="question_to_me",
        text="пункт b",
        status="open",
        chat_title="Друзья",
        due_date=(NOW + DAY).date(),
        seen_at=NOW - timedelta(hours=3),
    )
    assert [i.id for i in await arepo.items(500, None, None, 10)] == [a]
    assert [i.id for i in await arepo.items(None, -2, None, 10)] == [b]
    assert [i.id for i in await arepo.items(None, None, ["promise_mine"], 10)] == [a]
    assert len(await arepo.items(None, None, None, 1)) == 1


async def test_episode_detail_last_messages_and_links(
    repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo
) -> None:
    await chat(repo, SG, kind=ChatKind.SUPERGROUP, title="Дача")
    await repo.upsert_person(PersonInfo(10, "Анна", "Кох", None, False))
    t = NOW - DAY
    await msg(repo, 1, t, chat_id=SG, text_="начало", sender_id=10)
    await msg(repo, 2, t + timedelta(minutes=1), chat_id=SG, text_="я привезу", outgoing=True)
    await msg(repo, 3, t + timedelta(minutes=2), chat_id=SG, text_="удалено", sender_id=10)
    await msg(repo, 4, t + timedelta(minutes=3), chat_id=SG, text_="", sender_id=99)
    await msg(repo, 5, t + timedelta(minutes=4), chat_id=SG, text_="спасибо", sender_id=10)
    await sql(repo, "UPDATE messages SET media_type = 'photo' WHERE message_id = 4")
    ep = await episode_of(repo, prepo, SG)
    await sql(repo, "UPDATE messages SET deleted = true WHERE message_id = 3")
    await sql(repo, "UPDATE episodes SET summary = 'про поездку' WHERE id = :e", e=ep)

    d = await arepo.episode(ep, max_messages=3)
    assert d is not None
    assert (d.id, d.chat_id, d.chat_title, d.chat_kind, d.summary) == (
        ep,
        SG,
        "Дача",
        "supergroup",
        "про поездку",
    )
    assert (d.start_at, d.end_at) == (t, t + timedelta(minutes=4))
    link = "https://t.me/c/1234567890/"
    # последние три живых сообщения по порядку
    assert d.messages == [
        EpisodeLine(2, t + timedelta(minutes=1), "Владелец", "я привезу", link + "2"),
        EpisodeLine(4, t + timedelta(minutes=3), "Неизвестный", "[photo]", link + "4"),
        EpisodeLine(5, t + timedelta(minutes=4), "Анна Кох", "спасибо", link + "5"),
    ]
    assert len((await arepo.episode(ep, max_messages=10)).messages) == 4  # type: ignore[union-attr]
    assert await arepo.episode(ep + 100, max_messages=3) is None

    await chat(repo, -7, mode=ChatMode.OFF, title="Выключен")
    await msg(repo, 1, t, chat_id=-7, text_="тайна")
    off = await episode_of(repo, prepo, -7)
    assert await arepo.episode(off, max_messages=3) is None


async def test_private_chat_incoming_named_by_chat(
    repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo
) -> None:
    await chat(repo, 500, kind=ChatKind.PRIVATE, title="Петя")
    await msg(repo, 1, NOW - DAY, chat_id=500, text_="привет", sender_id=500)
    ep = await episode_of(repo, prepo, 500)
    d = await arepo.episode(ep, max_messages=5)
    assert d is not None
    assert [(m.who, m.link) for m in d.messages] == [("Петя", None)]


async def test_draft_context_style_only_outgoing_in_chat(
    repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo
) -> None:
    await _people(repo)  # личный чат 500 «Петя Иванов», 501 «Пётр», группы нет
    await chat(repo, -2, title="Друзья")
    people = PeopleRepo(repo._sf)  # noqa: SLF001
    await people.save_card(
        kind="person",
        target_id=500,
        card=Card(who="сосед", topics=[], open=[], recent=[], style=""),
        text="Петя — сосед по даче",
        prompt_version="p",
        model="m",
        last_episode_id=0,
        version=1,
        now=NOW,
    )
    h = timedelta(hours=1)
    # личный чат 500: свои и чужие, короткое, длинное, удалённое, медиа
    await msg(repo, 1, NOW - 9 * h, chat_id=500, text_="привет, как дела?", sender_id=500)
    await msg(repo, 2, NOW - 8 * h, chat_id=500, text_="норм, а у тебя", outgoing=True, sender_id=1)
    await msg(repo, 3, NOW - 7 * h, chat_id=500, text_="ок", outgoing=True, sender_id=1)  # < 5
    await msg(repo, 4, NOW - 6 * h, chat_id=500, text_="д" * 301, outgoing=True, sender_id=1)
    await msg(repo, 5, NOW - 5 * h, chat_id=500, text_="завтра зайду", outgoing=True, sender_id=1)
    await msg(repo, 6, NOW - 4 * h, chat_id=500, text_="удалю потом", outgoing=True, sender_id=1)
    await sql(repo, "UPDATE messages SET deleted = true WHERE chat_id = 500 AND message_id = 6")
    await msg(repo, 7, NOW - 3 * h, chat_id=500, text_="когда зайдёшь?", sender_id=500)
    await msg(repo, 8, NOW - 2 * h, chat_id=500, text_="после обеда", outgoing=True, sender_id=1)
    await msg(repo, 9, NOW - 1 * h, chat_id=500, text_="а ещё позже", sender_id=500)
    # другой чат: его исходящие в образцы не попадают
    await msg(repo, 1, NOW - 5 * h, chat_id=-2, text_="чужой стиль тут", outgoing=True, sender_id=1)

    ctx = await arepo.draft_context(500, before=None, messages=30, style=25)
    assert ctx is not None
    assert (ctx.chat_title, ctx.chat_kind, ctx.person_name) == (
        "Петя Иванов",
        "private",
        "Петя Иванов",
    )
    assert ctx.card_text == "Петя — сосед по даче"
    # образцы: только исходящие, 5..300 символов, живые, в этом чате, старые первыми
    assert ctx.style == ["норм, а у тебя", "завтра зайду", "после обеда"]
    assert [(m.message_id, m.who) for m in ctx.messages] == [
        (1, "Петя Иванов"), (2, "Владелец"), (3, "Владелец"), (4, "Владелец"), (5, "Владелец"),
        (7, "Петя Иванов"), (8, "Владелец"), (9, "Петя Иванов"),
    ]  # fmt: skip

    # до `before` включительно; ограничение числа — последние, по порядку
    ctx = await arepo.draft_context(500, before=NOW - 3 * h, messages=2, style=1)
    assert ctx is not None
    assert [m.message_id for m in ctx.messages] == [5, 7]
    assert ctx.style == ["завтра зайду"]  # стиль — последний образец до before
    assert (await arepo.draft_context(500, None, 30, 0)) is not None  # 0 образцов — можно

    # группа: карточки нет, имя человека — пусто
    grp = await arepo.draft_context(-2, before=None, messages=30, style=25)
    assert grp is not None
    assert (grp.chat_kind, grp.person_name, grp.card_text) == ("group", None, None)
    assert grp.style == ["чужой стиль тут"]

    # выключенный и неизвестный чат
    assert await arepo.draft_context(504, None, 30, 25) is None
    assert await arepo.draft_context(12345, None, 30, 25) is None


async def test_item_target_and_bad_draft(
    repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo
) -> None:
    await chat(repo, 500, kind=ChatKind.PRIVATE, title="Петя")
    iid = await item(repo, prepo, 1, key="a", type_="request_to_me", chat_id=500)
    ep = (await sql(repo, "SELECT episode_id, status FROM items WHERE id = :i", i=iid))[0]
    t = await arepo.item_target(iid)
    assert t is not None
    assert (t.id, t.type, t.chat_id, t.episode_id, t.status) == (
        iid,
        "request_to_me",
        500,
        ep[0],
        "open",
    )
    assert t.text == "пункт a" and t.episode_end_at == NOW - timedelta(hours=3)
    assert await arepo.item_target(999) is None

    assert await arepo.bad_draft(iid, NOW) is True
    assert await arepo.bad_draft(999, NOW) is False
    rows = await sql(repo, "SELECT target_type, target_id, kind FROM feedback")
    assert rows == [("item", iid, "bad_draft")]


# --- пересланные сообщения: поиск, пункт, напоминания ---

from datetime import date  # noqa: E402

from diane.agent.types import ForwardItem, ForwardMatch  # noqa: E402

SEC = timedelta(seconds=1)


async def _forward_chats(repo: Repo) -> None:
    await _person(repo, 500, "Петя", "Иванов", private="Петя Иванов")
    await _person(repo, 510, "Оля")
    await chat(repo, -2, title="Друзья")
    await chat(repo, -3, title="Выключенный", mode=ChatMode.OFF)
    await chat(repo, -4, title="Ещё группа")


async def test_match_forward_by_sender_date_text(
    repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo
) -> None:
    await _forward_chats(repo)
    at = NOW - timedelta(hours=2)
    await msg(repo, 7, at, chat_id=500, text_="пришлёшь  накладную\nзавтра?", sender_id=500)
    ep = await episode_of(repo, prepo, 500)
    await msg(repo, 3, at, chat_id=-2, text_="ок", sender_id=510)  # то же время, другой текст
    # выключенный чат и удалённое — не находим
    await msg(repo, 5, at, chat_id=-3, text_="секрет", sender_id=510)
    await msg(repo, 6, at, chat_id=-2, text_="удалено", sender_id=510)
    await sql(repo, "UPDATE messages SET deleted = true WHERE chat_id = -2 AND message_id = 6")

    # текст сравниваем после схлопывания пробелов, дата ±2 с
    m = await arepo.match_forward(500, False, at + 2 * SEC, "пришлёшь накладную завтра?")
    assert m == ForwardMatch(
        chat_id=500,
        message_id=7,
        episode_id=ep,
        chat_title="Петя Иванов",
        chat_kind="private",
        is_outgoing=False,
        at=at,
    )
    assert await arepo.match_forward(500, False, at + 3 * SEC, "пришлёшь накладную завтра?") is None
    assert await arepo.match_forward(510, False, at, "пришлёшь накладную завтра?") is None
    assert await arepo.match_forward(500, False, at, "другой текст") is None
    assert await arepo.match_forward(510, False, at, "секрет") is None
    assert await arepo.match_forward(510, False, at, "удалено") is None
    # отправитель неизвестен (канал, скрытый): по дате и тексту, только если ровно одно
    hidden = await arepo.match_forward(None, False, at - SEC, "ок")
    assert hidden is not None and (hidden.chat_id, hidden.message_id) == (-2, 3)
    assert hidden.episode_id is None  # ещё не в эпизоде
    await msg(repo, 9, at + SEC, chat_id=-4, text_="ок", sender_id=511)
    assert await arepo.match_forward(None, False, at, "ок") is None  # два кандидата
    assert await arepo.match_forward(510, False, at, "ок") is not None  # отправитель решает


async def test_match_forward_outgoing_and_media(repo: Repo, arepo: AgentRepo) -> None:
    await _forward_chats(repo)
    at = NOW - timedelta(hours=1)
    await msg(repo, 1, at, chat_id=500, text_="завтра пришлю", sender_id=1, outgoing=True)
    await msg(repo, 2, at, chat_id=500, text_="завтра пришлю", sender_id=500)
    own = await arepo.match_forward(None, True, at, "завтра пришлю")
    assert own is not None and (own.message_id, own.is_outgoing) == (1, True)
    theirs = await arepo.match_forward(500, False, at, "завтра пришлю")
    assert theirs is not None and (theirs.message_id, theirs.is_outgoing) == (2, False)

    # медиа без текста: по дате и отправителю, только если кандидат один
    await msg(repo, 3, at + 10 * SEC, chat_id=500, text_="", sender_id=500)
    await sql(repo, "UPDATE messages SET media_type = 'photo' WHERE message_id = 3")
    photo = await arepo.match_forward(500, False, at + 11 * SEC, "")
    assert photo is not None and photo.message_id == 3
    assert await arepo.match_forward(None, False, at + 10 * SEC, "") is None  # кто — неизвестно
    await msg(repo, 4, at + 9 * SEC, chat_id=-2, text_="", sender_id=500)
    assert await arepo.match_forward(500, False, at + 10 * SEC, "") is None  # два кандидата


def _fi(type_: str = "request_to_me", due: date | None = None) -> ForwardItem:
    return ForwardItem(type=type_, text="Прислать Пете накладную", due_date=due, due_text=None)


async def test_create_forward_item_dedup_and_remind(
    repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo
) -> None:
    await _forward_chats(repo)
    at = NOW - timedelta(hours=2)
    await msg(repo, 7, at, chat_id=500, text_="пришлёшь накладную?", sender_id=500)
    await msg(repo, 8, at + SEC, chat_id=500, text_="пришлю завтра", sender_id=1, outgoing=True)
    ep = await episode_of(repo, prepo, 500)
    await msg(repo, 4, at, chat_id=-2, text_="решили: в пятницу", sender_id=510)
    await msg(repo, 5, at + SEC, chat_id=-2, text_="я сделаю", sender_id=1, outgoing=True)
    gep = await episode_of(repo, prepo, -2)

    m = await arepo.match_forward(500, False, at, "пришлёшь накладную?")
    assert m is not None
    assert await arepo.forward_item_id(m) is None
    iid = await arepo.create_forward_item(m, _fi(due=date(2026, 11, 20)), NOW, None)
    assert await arepo.forward_item_id(m) == iid
    rows = await sql(
        repo,
        "SELECT type, text, chat_id, episode_id, source_message_id, person_id, due_date, status,"
        " dedup_key, source, remind_at, snoozed_until FROM items WHERE id = :i",
        i=iid,
    )
    assert rows == [
        (
            "request_to_me",
            "Прислать Пете накладную",
            500,
            ep,
            7,
            500,
            date(2026, 11, 20),
            "open",
            "fwd:7",
            "forward",
            None,
            None,
        )
    ]
    # повтор — тот же пункт (даже если тип другой); с напоминанием — отложен до него
    remind = NOW + timedelta(hours=3)
    assert await arepo.create_forward_item(m, _fi("promise_mine"), NOW, remind) == iid
    rows = await sql(
        repo, "SELECT status, remind_at, snoozed_until, reminded_at FROM items WHERE id = :i", i=iid
    )
    assert rows == [("snoozed", remind, remind, None)]
    assert (await sql(repo, "SELECT count(*) FROM items"))[0][0] == 1

    # своё в личке — человек = собеседник; своё в группе — без человека
    own = await arepo.match_forward(None, True, at + SEC, "пришлю завтра")
    assert own is not None
    oid = await arepo.create_forward_item(own, _fi("promise_mine"), NOW, remind)
    rows = await sql(repo, "SELECT person_id, status, remind_at FROM items WHERE id = :i", i=oid)
    assert rows == [(500, "snoozed", remind)]
    gown = await arepo.match_forward(None, True, at + SEC, "я сделаю")
    assert gown is not None and gown.episode_id == gep
    gid = await arepo.create_forward_item(gown, _fi("promise_mine"), NOW, None)
    assert (await sql(repo, "SELECT person_id FROM items WHERE id = :i", i=gid)) == [(None,)]
    gtheirs = await arepo.match_forward(510, False, at, "решили: в пятницу")
    assert gtheirs is not None
    tid = await arepo.create_forward_item(gtheirs, _fi("decision"), NOW, None)
    assert (await sql(repo, "SELECT person_id FROM items WHERE id = :i", i=tid)) == [(510,)]

    # закрытый пункт не мешает завести новый
    await sql(repo, "UPDATE items SET status = 'done' WHERE id = :i", i=gid)
    assert await arepo.forward_item_id(gown) is None
    assert await arepo.create_forward_item(gown, _fi("promise_mine"), NOW, None) != gid


async def test_due_reminders_once(repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo) -> None:
    await _forward_chats(repo)
    at = NOW - timedelta(hours=2)
    for n in (1, 2, 3, 4):
        await msg(repo, n, at + n * SEC, chat_id=500, text_=f"сообщение {n}", sender_id=500)
    await episode_of(repo, prepo, 500)
    ids = []
    for n, remind in ((1, NOW - SEC), (2, NOW + SEC), (3, NOW - 60 * SEC), (4, NOW - SEC)):
        m = await arepo.match_forward(500, False, at + n * SEC, f"сообщение {n}")
        assert m is not None
        ids.append(await arepo.create_forward_item(m, _fi(), NOW - DAY, remind))
    # четвёртый закрыт — не напоминаем
    await sql(repo, "UPDATE items SET status = 'done' WHERE id = :i", i=ids[3])
    # третий уже открыт worker'ом (wake_snoozed) — напоминаем всё равно
    await sql(repo, "UPDATE items SET status = 'open' WHERE id = :i", i=ids[2])

    due = await arepo.due_reminders(NOW)
    assert [v.id for v in due] == [ids[2], ids[0]]  # раньше — первым
    assert due[0].chat_title == "Петя Иванов" and due[0].text == "Прислать Пете накладную"
    await arepo.mark_reminded(ids[2], NOW, due[0].remind_at)
    assert [v.id for v in await arepo.due_reminders(NOW)] == [ids[0]]
    await arepo.mark_reminded(ids[0], NOW, due[1].remind_at)
    assert await arepo.due_reminders(NOW) == []
    assert [v.id for v in await arepo.due_reminders(NOW + 2 * SEC)] == [ids[1]]
    rows = await sql(repo, "SELECT reminded_at FROM items WHERE id = :i", i=ids[0])
    assert rows == [(NOW,)]


async def test_mark_reminded_skips_moved_reminder(
    repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo
) -> None:
    """Пока шла отправка, Алекс сдвинул напоминание («Отложить»): новое не теряем."""
    await _forward_chats(repo)
    at = NOW - timedelta(hours=2)
    await msg(repo, 1, at + SEC, chat_id=500, text_="сообщение 1", sender_id=500)
    await episode_of(repo, prepo, 500)
    m = await arepo.match_forward(500, False, at + SEC, "сообщение 1")
    assert m is not None
    iid = await arepo.create_forward_item(m, _fi(), NOW - DAY, NOW - SEC)
    seen = (await arepo.due_reminders(NOW))[0].remind_at
    assert seen == NOW - SEC
    later = NOW + DAY
    await sql(repo, "UPDATE items SET remind_at = :t WHERE id = :i", t=later, i=iid)
    await arepo.mark_reminded(iid, NOW, seen)
    rows = await sql(repo, "SELECT remind_at, reminded_at FROM items WHERE id = :i", i=iid)
    assert rows == [(later, None)]
    await arepo.mark_reminded(iid, NOW, later)
    rows = await sql(repo, "SELECT remind_at, reminded_at FROM items WHERE id = :i", i=iid)
    assert rows == [(later, NOW)]


async def test_forward_reuses_analysis_item(
    repo: Repo, prepo: ProcessingRepo, arepo: AgentRepo
) -> None:
    """Разбор уже завёл пункт из этого сообщения — пересылка берёт его, а не заводит второй;
    свой пункт пересылки важнее пункта разбора."""
    from dbhelpers import rec  # noqa: PLC0415

    from diane.processing.types import NewItem  # noqa: PLC0415

    await _forward_chats(repo)
    at = NOW - timedelta(hours=2)
    await msg(repo, 7, at, chat_id=500, text_="скинь смету до пятницы", sender_id=500)
    await msg(repo, 8, at + SEC, chat_id=500, text_="и счёт", sender_id=500)
    ep = await episode_of(repo, prepo, 500)
    found = NewItem("request_to_me", "Скинуть Пете смету", 500, 7, None, None, "смета|500")
    await prepo.save_analysis(ep, rec(), [found], [], [], 2)
    analysis = (await sql(repo, "SELECT id FROM items"))[0][0]

    m = await arepo.match_forward(500, False, at, "скинь смету до пятницы")
    assert m is not None
    assert await arepo.forward_item_id(m) == analysis
    assert await arepo.create_forward_item(m, _fi("promise_mine"), NOW, None) == analysis
    remind = NOW + timedelta(hours=3)
    assert await arepo.create_forward_item(m, _fi(), NOW, remind) == analysis
    rows = await sql(repo, "SELECT count(*), max(status), max(remind_at) FROM items")
    assert rows == [(1, "snoozed", remind)]
    # закрытый пункт разбора не мешает; другое сообщение того же чата — свой пункт
    await sql(repo, "UPDATE items SET status = 'done' WHERE id = :i", i=analysis)
    fwd = await arepo.create_forward_item(m, _fi(), NOW, None)
    assert fwd != analysis
    await sql(repo, "UPDATE items SET status = 'open' WHERE id = :i", i=analysis)
    assert await arepo.forward_item_id(m) == fwd  # пункт пересылки — первым
    other = await arepo.match_forward(500, False, at + SEC, "и счёт")
    assert other is not None and await arepo.forward_item_id(other) is None


async def test_match_forward_candidates_capped(
    repo: Repo, arepo: AgentRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Отправитель неизвестен, а кандидатов в окне не меньше предела — не угадываем."""
    import diane.storage.agent as agent_mod  # noqa: PLC0415

    await _forward_chats(repo)
    at = NOW - timedelta(hours=1)
    await msg(repo, 1, at, chat_id=-2, text_="ок", sender_id=510)
    await msg(repo, 2, at, chat_id=-4, text_="да", sender_id=511)
    await msg(repo, 3, at, chat_id=500, text_="нет", sender_id=500)
    monkeypatch.setattr(agent_mod, "FORWARD_CANDIDATES", 3)
    assert await arepo.match_forward(None, False, at, "ок") is None
    assert await arepo.match_forward(510, False, at, "ок") is not None  # отправитель известен
    monkeypatch.setattr(agent_mod, "FORWARD_CANDIDATES", 4)
    assert await arepo.match_forward(None, False, at, "ок") is not None
