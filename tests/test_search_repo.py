from datetime import timedelta

import pytest
import sqlalchemy as sa
from dbhelpers import NOW, chat, episode, episode_of, msg, sql
from fakes import HashEmbedder

from diane.reader.types import ChatKind, ChatMode
from diane.search.embed import EMBED_DIM
from diane.search.hybrid import Hit, SearchFilter
from diane.storage.models import EpisodeEmbedding
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo
from diane.storage.search import EpisodeDoc, MessageDoc, SearchRepo

pytestmark = pytest.mark.db

MODEL = "intfloat/multilingual-e5-small"


def vec(i: int) -> list[float]:
    v = [0.0] * EMBED_DIM
    v[i] = 1.0
    return v


@pytest.fixture
def srepo(repo: Repo) -> SearchRepo:
    return SearchRepo(repo._sf)  # noqa: SLF001


async def test_pending_episodes_requeue_on_summary_and_growth(
    repo: Repo, prepo: ProcessingRepo, srepo: SearchRepo
) -> None:
    await chat(repo, title="Дача")
    old = await episode(repo, prepo, 1, NOW - timedelta(hours=5))
    new = await episode(repo, prepo, 2, NOW - timedelta(hours=3))
    await sql(repo, "UPDATE episodes SET status = 'open' WHERE id = :e", e=new)
    opened = new
    new = await episode(repo, prepo, 3, NOW - timedelta(hours=2))
    await sql(repo, "UPDATE episodes SET topics = '[\"забор\"]' WHERE id = :e", e=new)

    pending = await srepo.pending_episodes(MODEL, limit=10)
    # открытый эпизод не берём, новые — первыми
    assert [d.id for d in pending] == [new, old]
    assert pending[0] == EpisodeDoc(
        id=new, chat_title="Дача", summary=None, topics=["забор"], texts=["привет"], message_count=1
    )
    assert opened not in [d.id for d in pending]
    assert [d.id for d in await srepo.pending_episodes(MODEL, limit=1)] == [new]

    await srepo.save_episode_vectors(MODEL, [(d, vec(0)) for d in pending])
    assert await srepo.pending_episodes(MODEL, limit=10) == []

    # появилось краткое содержание — пересчёт
    await sql(repo, "UPDATE episodes SET summary = 'итог' WHERE id = :e", e=old)
    assert [d.id for d in await srepo.pending_episodes(MODEL, limit=10)] == [old]
    redo = await srepo.pending_episodes(MODEL, limit=10)
    assert redo[0].summary == "итог"
    await srepo.save_episode_vectors(MODEL, [(redo[0], vec(1))])
    assert await srepo.pending_episodes(MODEL, limit=10) == []

    # эпизод вырос — пересчёт; другая модель — всё заново
    await sql(repo, "UPDATE episodes SET message_count = 2 WHERE id = :e", e=new)
    assert [d.id for d in await srepo.pending_episodes(MODEL, limit=10)] == [new]
    assert len(await srepo.pending_episodes("other/model", limit=10)) == 2


async def test_pending_messages_long_and_edited_only(repo: Repo, srepo: SearchRepo) -> None:
    await chat(repo)
    long_ = "длинное сообщение " * 20
    await msg(repo, 1, NOW - timedelta(hours=3), text_=long_)
    await msg(repo, 2, NOW - timedelta(hours=2), text_="коротко")
    await msg(repo, 3, NOW - timedelta(hours=1), text_=long_ + "!")
    await msg(repo, 4, NOW, text_=long_ + "?")
    await sql(repo, "UPDATE messages SET deleted = true WHERE message_id = 4")

    pending = await srepo.pending_messages(MODEL, min_chars=300, limit=10)
    assert pending == [
        MessageDoc(chat_id=-1001, message_id=3, text=long_ + "!"),
        MessageDoc(chat_id=-1001, message_id=1, text=long_),
    ]
    assert len(await srepo.pending_messages(MODEL, min_chars=300, limit=1)) == 1

    await srepo.save_message_vectors(MODEL, [(d, vec(2)) for d in pending])
    assert await srepo.pending_messages(MODEL, min_chars=300, limit=10) == []

    # правка текста — пересчёт
    await sql(repo, "UPDATE messages SET text = :t WHERE message_id = 1", t=long_ + " правка")
    again = await srepo.pending_messages(MODEL, min_chars=300, limit=10)
    assert [d.message_id for d in again] == [1]
    assert len(await srepo.pending_messages("other/model", min_chars=300, limit=10)) == 2


async def test_save_vectors_upsert(repo: Repo, prepo: ProcessingRepo, srepo: SearchRepo) -> None:
    await chat(repo)
    ep = await episode(repo, prepo, 1, NOW - timedelta(hours=3))
    doc = (await srepo.pending_episodes(MODEL, limit=10))[0]
    await srepo.save_episode_vectors(MODEL, [(doc, vec(0))])
    await srepo.save_episode_vectors("m2", [(doc, vec(1))])
    rows = await sql(
        repo,
        "SELECT model, with_summary, message_count FROM episode_embeddings WHERE episode_id = :e",
        e=ep,
    )
    assert rows == [("m2", False, 1)]

    m = MessageDoc(chat_id=-1001, message_id=1, text="привет")
    await srepo.save_message_vectors(MODEL, [(m, vec(0))])
    await srepo.save_message_vectors(MODEL, [(m, vec(3))])
    rows = await sql(repo, "SELECT model, text_hash = md5('привет') FROM message_embeddings")
    assert rows == [(MODEL, True)]


async def test_vectors_order_by_cosine(
    repo: Repo, prepo: ProcessingRepo, srepo: SearchRepo
) -> None:
    # pgvector через asyncpg: запись и сортировка по косинусу
    await chat(repo)
    ids = [await episode(repo, prepo, i, NOW - timedelta(hours=10 - i)) for i in (1, 2, 3)]
    docs = {d.id: d for d in await srepo.pending_episodes(MODEL, limit=10)}
    near = [0.0] * EMBED_DIM
    near[0], near[1] = 0.9, 0.1
    await srepo.save_episode_vectors(
        MODEL, [(docs[ids[0]], vec(5)), (docs[ids[1]], near), (docs[ids[2]], vec(0))]
    )
    rows = await sql(
        repo,
        "SELECT episode_id FROM episode_embeddings ORDER BY embedding <=> CAST(:q AS vector)",
        q="[" + ",".join(str(x) for x in vec(0)) + "]",
    )
    assert [r[0] for r in rows] == [ids[2], ids[1], ids[0]]
    # тот же порядок через тип колонки SQLAlchemy (параметр — список float)
    stmt = (
        sa.select(EpisodeEmbedding.episode_id, EpisodeEmbedding.embedding)
        .order_by(EpisodeEmbedding.embedding.cosine_distance(vec(0)))
        .limit(2)
    )
    async with repo._sf() as s:  # noqa: SLF001
        got = (await s.execute(stmt)).all()
    assert [r[0] for r in got] == [ids[2], ids[1]]
    assert got[0][1] == vec(0)


async def test_embed_counts(repo: Repo, prepo: ProcessingRepo, srepo: SearchRepo) -> None:
    await chat(repo)
    await episode(repo, prepo, 1, NOW - timedelta(hours=5))
    await episode(repo, prepo, 2, NOW - timedelta(hours=3))
    await msg(repo, 3, NOW, text_="x" * 400)
    docs = await srepo.pending_episodes(MODEL, limit=1)
    await srepo.save_episode_vectors(MODEL, [(docs[0], vec(0))])
    counts = await srepo.embed_counts(MODEL, min_chars=300)
    assert counts == {
        "episodes_done": 1,
        "episodes_pending": 1,
        "messages_done": 0,
        "messages_pending": 1,
    }


async def test_pending_excludes_skipped(
    repo: Repo, prepo: ProcessingRepo, srepo: SearchRepo
) -> None:
    # пропущенные битые документы не занимают место в лимите очереди
    await chat(repo)
    first = await episode(repo, prepo, 1, NOW - timedelta(hours=5))
    second = await episode(repo, prepo, 2, NOW - timedelta(hours=3))
    got = await srepo.pending_episodes(MODEL, limit=1, exclude={second})
    assert [d.id for d in got] == [first]
    assert await srepo.pending_episodes(MODEL, limit=1, exclude=set()) != got

    long_ = "x" * 400
    await msg(repo, 10, NOW - timedelta(minutes=2), text_=long_)
    await msg(repo, 11, NOW - timedelta(minutes=1), text_=long_)
    got_m = await srepo.pending_messages(MODEL, 300, limit=1, exclude={(-1001, 11)})
    assert [d.message_id for d in got_m] == [10]


SG = -1001234567890
DAY = timedelta(days=1)


def keys(hits: list[Hit]) -> set[tuple[int, int | None]]:
    return {(h.chat_id, h.message_id) for h in hits}


async def _chats(repo: Repo) -> None:
    await chat(repo, SG, kind=ChatKind.SUPERGROUP, title="Дача")
    await chat(repo, 500, kind=ChatKind.PRIVATE, title="Петя")
    await chat(repo, -7, mode=ChatMode.OFF, title="Выключен")
    await chat(repo, -2, title="Друзья")


async def test_keyword_search_ru_en_and_filters(
    repo: Repo, prepo: ProcessingRepo, srepo: SearchRepo
) -> None:
    await _chats(repo)
    await msg(repo, 1, NOW - 3 * DAY, chat_id=SG, text_="Забор на даче покрасили")
    await msg(repo, 2, NOW - 3 * DAY, chat_id=SG, text_="ок", sender_id=11)
    ep = await episode_of(repo, prepo, SG)
    await msg(repo, 3, NOW - 2 * DAY, chat_id=SG, text_="The fence painting is done")
    await msg(repo, 4, NOW - 2 * DAY, chat_id=SG, text_="удалённый забор")
    await sql(
        repo, "UPDATE messages SET deleted = true WHERE chat_id = :c AND message_id = 4", c=SG
    )
    await msg(repo, 1, NOW - DAY, chat_id=500, text_="про забор поговорим", sender_id=500)
    await msg(repo, 1, NOW - DAY, chat_id=-7, text_="забор в выключенном чате")
    await msg(repo, 1, NOW - 5 * DAY, chat_id=-2, text_="забор у Пети", sender_id=500)

    hits = await srepo.keyword("заборы", SearchFilter(), 10)
    # удалённое сообщение и выключенный чат не находятся
    assert keys(hits) == {(SG, 1), (500, 1), (-2, 1)}
    sg = next(h for h in hits if h.chat_id == SG)
    assert sg == Hit(
        episode_id=ep,
        chat_id=SG,
        chat_title="Дача",
        chat_kind="supergroup",
        message_id=1,
        at=NOW - 3 * DAY,
        text="Забор на даче покрасили",
        score=sg.score,
        link="https://t.me/c/1234567890/1",
    )
    assert sg.score > 0
    private = next(h for h in hits if h.chat_id == 500)
    assert (private.episode_id, private.link, private.chat_kind) == (None, None, "private")

    assert keys(await srepo.keyword("fences painted", SearchFilter(), 10)) == {(SG, 3)}
    assert len(await srepo.keyword("забор", SearchFilter(), 1)) == 1
    assert await srepo.keyword("   ", SearchFilter(), 10) == []

    # человек: личный чат с ним и его сообщения в группах
    assert keys(await srepo.keyword("забор", SearchFilter(person_id=500), 10)) == {
        (500, 1),
        (-2, 1),
    }
    assert keys(await srepo.keyword("забор", SearchFilter(chat_id=SG), 10)) == {(SG, 1)}
    # until — не включая
    window = SearchFilter(since=NOW - 4 * DAY, until=NOW - DAY)
    assert keys(await srepo.keyword("забор", window, 10)) == {(SG, 1)}


async def test_keyword_ranks_better_match_first(repo: Repo, srepo: SearchRepo) -> None:
    await chat(repo, -2, title="Друзья")
    await msg(repo, 1, NOW - DAY, chat_id=-2, text_="купили забор, ещё про покраску")
    await msg(repo, 2, NOW - 2 * DAY, chat_id=-2, text_="забор забор забор, сколько можно")
    hits = await srepo.keyword("забор", SearchFilter(), 10)
    assert [h.message_id for h in hits] == [2, 1]
    assert hits[0].score > hits[1].score


async def test_semantic_search_orders_by_cosine(
    repo: Repo, prepo: ProcessingRepo, srepo: SearchRepo
) -> None:
    await _chats(repo)
    vec_of = HashEmbedder.vector
    # E1: первое сообщение потом удалят — ссылка на первое живое
    await msg(repo, 1, NOW - 3 * DAY, chat_id=SG, text_="старт")
    await msg(repo, 2, NOW - 3 * DAY + timedelta(minutes=1), chat_id=SG, text_="про забор")
    e1 = await episode_of(repo, prepo, SG)
    await sql(repo, "UPDATE episodes SET summary = 'покраска забора на даче' WHERE id = :e", e=e1)
    # E4: все сообщения удалены
    await msg(repo, 10, NOW - 2 * DAY, chat_id=SG, text_="удалённое")
    e4 = await episode_of(repo, prepo, SG)
    # E2: без краткого содержания — текст из первых сообщений
    await msg(repo, 1, NOW - DAY, chat_id=500, text_="билеты в театр", sender_id=500)
    await msg(repo, 2, NOW - DAY + timedelta(minutes=1), chat_id=500, text_="завтра в семь")
    e2 = await episode_of(repo, prepo, 500)
    # E3: выключенный чат
    await msg(repo, 1, NOW - DAY, chat_id=-7, text_="забор")
    e3 = await episode_of(repo, prepo, -7)
    await sql(
        repo,
        "UPDATE messages SET deleted = true WHERE (chat_id = :c AND message_id IN (1, 10))",
        c=SG,
    )
    docs = {d.id: d for d in await srepo.pending_episodes(MODEL, limit=10)}
    await srepo.save_episode_vectors(
        MODEL,
        [
            (docs[e1], vec_of("покраска забора на даче")),
            (docs[e2], vec_of("забора и театр")),
            (docs[e3], vec_of("покраска забора на даче")),
            (docs[e4], vec_of("покраска забора на даче")),
        ],
    )
    long_ = "покраска забора скоро " * 20
    await msg(repo, 5, NOW - 5 * DAY, chat_id=-2, text_=long_, sender_id=500)
    await msg(repo, 6, NOW - 5 * DAY, chat_id=-2, text_=long_ + "!", sender_id=500)
    await sql(repo, "UPDATE messages SET deleted = true WHERE chat_id = -2 AND message_id = 6")
    await srepo.save_message_vectors(
        MODEL,
        [
            (MessageDoc(-2, 5, long_), vec_of(long_)),
            (MessageDoc(-2, 6, long_), vec_of("покраска забора на даче")),
        ],
    )

    q = vec_of("покраска забора на даче")
    hits = await srepo.semantic(q, SearchFilter(), 10)
    assert [(h.episode_id, h.chat_id, h.message_id) for h in hits] == [
        (e1, SG, 2),
        (None, -2, 5),
        (e2, 500, 1),
    ]
    first, message, fallback = hits
    assert first.text == "покраска забора на даче"
    assert first.link == "https://t.me/c/1234567890/2"
    assert first.at == NOW - 3 * DAY
    assert first.score == pytest.approx(1.0)
    assert first.score > message.score > fallback.score
    assert len(message.text) <= 300
    assert message.text.startswith("покраска забора скоро")
    assert fallback.text == "билеты в театр\nзавтра в семь"

    assert [h.episode_id for h in await srepo.semantic(q, SearchFilter(), 1)] == [e1]
    assert [h.message_id for h in await srepo.semantic(q, SearchFilter(person_id=500), 10)] == [
        5,
        1,
    ]
    assert [
        h.episode_id for h in await srepo.semantic(q, SearchFilter(since=NOW - 2 * DAY), 10)
    ] == [e2]
    # векторы другой модели не смешиваем
    assert await srepo.semantic(q, SearchFilter(), 10, model="other/model") == []
    assert len(await srepo.semantic(q, SearchFilter(), 10, model=MODEL)) == 3
