import asyncio
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import httpx
import pytest
from fakes import HashEmbedder, make_settings
from fastapi import FastAPI

from diane.config import Settings
from diane.embedder.__main__ import create_app, run
from diane.embedder.jobs import EmbedSkip, embed_pending
from diane.search.embed import EMBED_DIM, EmbedUnavailable
from diane.storage.search import EpisodeDoc, MessageDoc


class FakeQueue:
    """Очередь векторизации в памяти: сохранённое из очереди уходит."""

    def __init__(self, episodes: int = 0, messages: int = 0) -> None:
        self.episodes = [
            EpisodeDoc(
                id=i, chat_title="Чат", summary=None, topics=[], texts=["т"], message_count=1
            )
            for i in range(episodes)
        ]
        self.messages = [MessageDoc(chat_id=1, message_id=i, text="м") for i in range(messages)]
        self.saved_episodes: list[int] = []
        self.saved_messages: list[int] = []
        self.calls = 0

    async def pending_episodes(
        self, model: str, limit: int, exclude: Collection[int] = ()
    ) -> list[EpisodeDoc]:
        self.calls += 1
        done = set(self.saved_episodes) | set(exclude)
        return [d for d in self.episodes if d.id not in done][:limit]

    async def pending_messages(
        self, model: str, min_chars: int, limit: int, exclude: Collection[tuple[int, int]] = ()
    ) -> list[MessageDoc]:
        done = {(1, i) for i in self.saved_messages} | set(exclude)
        return [d for d in self.messages if (d.chat_id, d.message_id) not in done][:limit]

    async def save_episode_vectors(
        self, model: str, rows: list[tuple[EpisodeDoc, list[float]]]
    ) -> None:
        assert all(len(v) == EMBED_DIM for _, v in rows)
        self.saved_episodes += [d.id for d, _ in rows]

    async def save_message_vectors(
        self, model: str, rows: list[tuple[MessageDoc, list[float]]]
    ) -> None:
        self.saved_messages += [d.message_id for d, _ in rows]

    async def embed_counts(self, model: str, min_chars: int) -> dict[str, int]:
        return {
            "episodes_done": len(self.saved_episodes),
            "episodes_pending": len(self.episodes) - len(self.saved_episodes),
            "messages_done": 0,
            "messages_pending": len(self.messages),
        }


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, s: float) -> None:
        self.calls.append(s)


async def test_embed_pending_batches_and_pauses() -> None:
    queue, emb, sleeps = FakeQueue(episodes=40), HashEmbedder(), Sleeps()
    s = make_settings(embed_batch=16, embed_pause=1.0)
    got = await embed_pending(queue, emb, s, sleeps)
    assert got == {"episodes": 40, "messages": 0, "skipped": 0}
    assert [len(c) for c in emb.passage_calls] == [16, 16, 8]
    assert sleeps.calls == [1.0, 1.0]
    assert queue.saved_episodes == list(range(40))


async def test_embed_pending_caps_per_tick_and_does_messages_after_episodes() -> None:
    queue, emb, sleeps = FakeQueue(episodes=5, messages=10), HashEmbedder(), Sleeps()
    s = make_settings(embed_batch=4, embed_pause=0.5, embed_max_per_tick=12)
    got = await embed_pending(queue, emb, s, sleeps)
    assert got == {"episodes": 5, "messages": 7, "skipped": 0}
    assert [len(c) for c in emb.passage_calls] == [4, 1, 4, 3]
    assert sleeps.calls == [0.5, 0.5, 0.5]
    assert emb.passage_calls[0][0].startswith("Чат.")


async def test_embed_pending_empty_queue_no_calls() -> None:
    queue, emb, sleeps = FakeQueue(), HashEmbedder(), Sleeps()
    assert await embed_pending(queue, emb, make_settings(), sleeps) == {
        "episodes": 0,
        "messages": 0,
        "skipped": 0,
    }
    assert emb.passage_calls == []
    assert sleeps.calls == []


class PoisonEmbedder(HashEmbedder):
    """Падает на любом наборе, где есть текст со словом «яд» (как битый документ)."""

    async def passages(self, texts: list[str]) -> list[list[float]]:
        self.passage_calls.append(list(texts))
        if any("яд" in t for t in texts):
            raise ValueError("секретный текст")
        return [self.vector(t) for t in texts]


async def test_poison_doc_is_skipped_and_queue_moves_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    queue = FakeQueue(episodes=5, messages=3)
    poison_ep = queue.episodes[2]
    queue.episodes[2] = EpisodeDoc(
        id=poison_ep.id, chat_title="Чат", summary=None, topics=[], texts=["яд"], message_count=1
    )
    queue.messages[1] = MessageDoc(chat_id=1, message_id=1, text="яд")
    emb, skip = PoisonEmbedder(), EmbedSkip()
    s = make_settings(embed_batch=4, embed_pause=0)

    got = await embed_pending(queue, emb, s, Sleeps(), skip)
    assert got == {"episodes": 4, "messages": 2, "skipped": 2}
    assert sorted(queue.saved_episodes) == [0, 1, 3, 4]
    assert sorted(queue.saved_messages) == [0, 2]
    assert skip.episodes == {2}
    assert skip.messages == {(1, 1)}
    # в логе id и тип ошибки, без текста
    assert "episode_id=2" in caplog.text
    assert "ValueError" in caplog.text
    assert "секретный" not in caplog.text

    # второй проход битые документы не берёт
    emb.passage_calls.clear()
    got = await embed_pending(queue, emb, s, Sleeps(), skip)
    assert got == {"episodes": 0, "messages": 0, "skipped": 0}
    assert emb.passage_calls == []


async def test_batch_where_every_doc_fails_is_not_skipped() -> None:
    # падает каждый документ пачки — сбой не в документах: наружу, ничего не пропускаем
    class Down(HashEmbedder):
        async def passages(self, texts: list[str]) -> list[list[float]]:
            raise RuntimeError("down")

    queue, skip = FakeQueue(episodes=3), EmbedSkip()
    with pytest.raises(RuntimeError):
        await embed_pending(queue, Down(), make_settings(embed_pause=0), Sleeps(), skip)
    assert skip.episodes == set()
    assert skip.messages == set()


async def test_embed_unavailable_in_batch_is_not_retried_one_by_one() -> None:
    class Unavailable(HashEmbedder):
        async def passages(self, texts: list[str]) -> list[list[float]]:
            self.passage_calls.append(list(texts))
            raise EmbedUnavailable("timeout")

    queue, emb, skip = FakeQueue(episodes=3), Unavailable(), EmbedSkip()
    with pytest.raises(EmbedUnavailable):
        await embed_pending(queue, emb, make_settings(embed_pause=0), Sleeps(), skip)
    assert len(emb.passage_calls) == 1
    assert skip.episodes == set()


def _factory(queue: FakeQueue) -> Callable[[Settings], AbstractAsyncContextManager[FakeQueue]]:
    @asynccontextmanager
    async def factory(settings: Settings) -> AsyncIterator[FakeQueue]:
        yield queue

    return factory


@asynccontextmanager
async def _client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Клиент с lifespan приложения: загрузка модели и фоновый цикл."""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://embedder") as c:
            yield c


async def _wait(cond: Callable[[], Awaitable[bool]], timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not await cond():
        assert time.monotonic() < end, "не дождались"
        await asyncio.sleep(0.01)


class SlowEmbedder(HashEmbedder):
    """Модель «грузится», пока тест не отпустит событие."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def load(self) -> None:
        assert self.release.wait(5)


async def test_embedder_app_embed_and_health() -> None:
    emb = SlowEmbedder()
    app = create_app(make_settings(embed_enabled=False), emb, _factory(FakeQueue()))
    async with _client(app) as client:

        async def healthy() -> bool:
            return (await client.get("/health")).status_code == 200

        assert (await client.get("/health")).status_code == 503
        r = await client.post("/embed", json={"kind": "query", "texts": ["вопрос"]})
        assert r.status_code == 503

        emb.release.set()
        await _wait(healthy)
        r = await client.post("/embed", json={"kind": "query", "texts": ["вопрос"]})
        assert r.status_code == 200
        vectors = r.json()["vectors"]
        assert len(vectors) == 1
        assert len(vectors[0]) == EMBED_DIM
        assert emb.query_calls == [["вопрос"]]

        r = await client.post("/embed", json={"kind": "passage", "texts": ["а", "б"]})
        assert len(r.json()["vectors"]) == 2

        r = await client.post("/embed", json={"kind": "query", "texts": []})
        assert r.status_code == 422
        too_many = {"kind": "query", "texts": ["т"] * 65}
        assert (await client.post("/embed", json=too_many)).status_code == 422
        r = await client.post("/embed", json={"kind": "other", "texts": ["секрет"]})
        assert r.status_code == 422
        # в ответе об ошибке нет присланного текста
        assert "секрет" not in r.text


async def test_embedder_app_runs_background_loop() -> None:
    queue = FakeQueue(episodes=3)
    s = make_settings(embed_enabled=True, embed_pause=0)
    app = create_app(s, HashEmbedder(), _factory(queue))

    async def done() -> bool:
        return len(queue.saved_episodes) == 3

    async with _client(app):
        await _wait(done)


async def test_embedder_app_loop_disabled() -> None:
    queue = FakeQueue(episodes=3)
    app = create_app(make_settings(embed_enabled=False), HashEmbedder(), _factory(queue))
    async with _client(app) as client:

        async def healthy() -> bool:
            return (await client.get("/health")).status_code == 200

        await _wait(healthy)
        await asyncio.sleep(0.05)
    assert queue.calls == 0


async def test_embedder_loop_survives_errors(caplog: pytest.LogCaptureFixture) -> None:
    class Broken(FakeQueue):
        async def pending_episodes(
            self, model: str, limit: int, exclude: Collection[int] = ()
        ) -> list[EpisodeDoc]:
            self.calls += 1
            raise RuntimeError("секретный текст")

    async def fast_sleep(_: float) -> None:
        await asyncio.sleep(0)

    async def retried() -> bool:
        return queue.calls >= 2

    queue = Broken(episodes=1)
    s = make_settings(embed_enabled=True, embed_interval=5)
    app = create_app(s, HashEmbedder(), _factory(queue), sleep=fast_sleep)
    async with _client(app):
        await _wait(retried)
    assert "RuntimeError" in caplog.text
    assert "секретный" not in caplog.text


async def test_status_prints_counts(capsys: pytest.CaptureFixture[str]) -> None:
    queue = FakeQueue(episodes=2, messages=1)
    code = await run(["status"], make_settings(), repo_factory=_factory(queue))
    assert code == 0
    out = capsys.readouterr().out.strip()
    assert out == "episodes_done=0 episodes_pending=2 messages_done=0 messages_pending=1"
