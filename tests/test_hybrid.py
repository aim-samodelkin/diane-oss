import logging
from datetime import UTC, datetime, timedelta

import pytest
from fakes import HashEmbedder

from diane.search.embed import EmbedUnavailable
from diane.search.hybrid import Hit, SearchFilter, fuse, search

T = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)


def hit(
    episode_id: int | None,
    message_id: int | None,
    *,
    chat_id: int = -1001,
    text: str = "т",
    at: datetime = T,
    score: float = 1.0,
) -> Hit:
    return Hit(
        episode_id=episode_id,
        chat_id=chat_id,
        chat_title="Чат",
        chat_kind="group",
        message_id=message_id,
        at=at,
        text=text,
        score=score,
        link=None if message_id is None else f"l{message_id}",
    )


def test_rrf_merges_and_groups_by_episode() -> None:
    words = [
        hit(1, 5, text="сообщение 5"),
        hit(None, 9, text="без эпизода"),
        hit(1, 6, text="сообщение 6"),
    ]
    meaning = [
        hit(2, 20, text="эпизод 2", at=T - timedelta(days=1)),
        hit(1, 4, text="итог эпизода 1"),
        hit(None, 9, chat_id=-2002, text="тот же id, другой чат"),
    ]
    got = fuse([words, meaning], k=60, limit=10)

    assert [(h.episode_id, h.chat_id, h.message_id) for h in got] == [
        (1, -1001, 5),
        (2, -1001, 20),
        (None, -1001, 9),
        (None, -2002, 9),
    ]
    ep1 = got[0]
    # три попадания эпизода 1: ранги 1 и 3 в словах, 2 в смысле
    assert ep1.score == pytest.approx(1 / 61 + 1 / 63 + 1 / 62)
    # лучшее по рангу попадание даёт сообщение, ссылку и текст
    assert (ep1.message_id, ep1.link, ep1.text) == (5, "l5", "сообщение 5")
    assert got[1].score == pytest.approx(1 / 61)
    assert got[2].score == pytest.approx(1 / 62)
    assert got[3].score == pytest.approx(1 / 63)

    assert [h.message_id for h in fuse([words, meaning], k=60, limit=2)] == [5, 20]
    assert fuse([], k=60, limit=5) == []


class FakeSearchRepo:
    def __init__(self, words: list[Hit], meaning: list[Hit]) -> None:
        self.words = words
        self.meaning = meaning
        self.semantic_calls = 0
        self.limits: list[int] = []

    async def keyword(self, query: str, f: SearchFilter, limit: int) -> list[Hit]:
        self.limits.append(limit)
        return self.words

    async def semantic(
        self, vector: list[float], f: SearchFilter, limit: int, model: str | None = None
    ) -> list[Hit]:
        self.semantic_calls += 1
        return self.meaning


class DownEmbedder:
    async def queries(self, texts: list[str]) -> list[list[float]]:
        raise EmbedUnavailable("http_503")

    async def passages(self, texts: list[str]) -> list[list[float]]:
        raise EmbedUnavailable("http_503")


async def test_search_falls_back_to_keywords(caplog: pytest.LogCaptureFixture) -> None:
    repo = FakeSearchRepo([hit(1, 5), hit(None, 9)], [hit(2, 20)])
    with caplog.at_level(logging.INFO):
        res = await search("секретный запрос", SearchFilter(), repo, DownEmbedder(), limit=8)
    assert res.semantic is False
    assert [h.message_id for h in res.hits] == [5, 9]
    assert repo.semantic_calls == 0
    assert "embed unavailable" in caplog.text
    assert "http_503" in caplog.text
    assert "секретный" not in caplog.text

    # без эмбеддера — тоже только слова
    res = await search("запрос", SearchFilter(), repo, None, limit=8)
    assert res.semantic is False
    assert repo.semantic_calls == 0


async def test_search_fuses_words_and_meaning() -> None:
    repo = FakeSearchRepo([hit(1, 5), hit(None, 9)], [hit(2, 20), hit(1, 4)])
    emb = HashEmbedder()
    res = await search("забор на даче", SearchFilter(), repo, emb, limit=2)
    assert res.semantic is True
    assert emb.query_calls == [["забор на даче"]]
    assert [h.episode_id for h in res.hits] == [1, 2]
    # кандидатов берём больше, чем показываем
    assert repo.limits[0] > 2
