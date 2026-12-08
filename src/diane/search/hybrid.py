"""Поиск по словам и смыслу: фильтр, попадание, слияние списков RRF.

Слова — FTS по `messages.tsv`; смысл — косинус векторов эпизодов и длинных сообщений.
Списки сливаются Reciprocal Rank Fusion: у попадания сумма 1 / (k + место) по спискам.
Сервис эмбеддингов лежит — ищем только по словам. Текст запроса в логи не пишем.
"""

import logging
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from diane.search.embed import Embedder, EmbedUnavailable

log = logging.getLogger(__name__)

RRF_K = 60
# Из каждого списка берём больше кандидатов, чем покажем: слияние меняет порядок.
CANDIDATES_FACTOR = 3
# Текст попадания — до стольких символов.
HIT_TEXT_CHARS = 300


@dataclass(frozen=True)
class SearchFilter:
    """Человек — личный чат с ним (`chat_id == person_id`) или его сообщения в группах.

    `since` включительно, `until` — не включая.
    """

    person_id: int | None = None
    chat_id: int | None = None
    since: datetime | None = None
    until: datetime | None = None


@dataclass(frozen=True)
class Hit:
    """Попадание поиска: эпизод или сообщение.

    У эпизода `text` — краткое содержание (нет — начало сообщений), `message_id` —
    первое живое сообщение, `at` — начало эпизода. У сообщения — его текст и дата.
    `text` — до 300 символов. `link` — только у супергрупп.
    """

    episode_id: int | None
    chat_id: int
    chat_title: str
    chat_kind: str
    message_id: int | None
    at: datetime
    text: str
    score: float
    link: str | None


@dataclass(frozen=True)
class SearchResult:
    hits: list[Hit]
    semantic: bool  # искали ли по смыслу (False — эмбеддер недоступен)


class SearchSource(Protocol):
    async def keyword(self, query: str, f: SearchFilter, limit: int) -> list[Hit]: ...

    async def semantic(
        self, vector: list[float], f: SearchFilter, limit: int, model: str | None = None
    ) -> list[Hit]: ...


def clip(text: str, limit: int = HIT_TEXT_CHARS) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _key(h: Hit) -> tuple[object, ...]:
    if h.episode_id is not None:
        return ("e", h.episode_id)
    return ("m", h.chat_id, h.message_id)


def fuse(lists: list[list[Hit]], k: int, limit: int) -> list[Hit]:
    """RRF: попадания одного эпизода склеиваются (очки складываются), остальное — по
    (чат, сообщение). Сообщение, ссылку, дату и текст даёт лучшее по месту попадание
    (при равенстве — из более раннего списка)."""
    scores: dict[tuple[object, ...], float] = {}
    best: dict[tuple[object, ...], tuple[int, Hit]] = {}
    for hits in lists:
        for rank, h in enumerate(hits, start=1):
            key = _key(h)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
            if key not in best or rank < best[key][0]:
                best[key] = (rank, h)
    out = [replace(best[key][1], score=score) for key, score in scores.items()]
    out.sort(key=lambda h: (-h.score, -h.at.timestamp(), h.chat_id, h.message_id or 0))
    return out[:limit]


async def search(
    query: str,
    f: SearchFilter,
    repo: SearchSource,
    embedder: Embedder | None,
    limit: int,
    *,
    model: str | None = None,
) -> SearchResult:
    """Слова + смысл, RRF. `model` — брать векторы только этой модели (None — любые)."""
    candidates = limit * CANDIDATES_FACTOR
    lists = [await repo.keyword(query, f, candidates)]
    semantic = False
    if embedder is not None:
        try:
            vector = (await embedder.queries([query]))[0]
        except EmbedUnavailable as e:
            log.warning("embed unavailable: %s, поиск только по словам", e.kind)
        else:
            lists.append(await repo.semantic(vector, f, candidates, model=model))
            semantic = True
    hits = fuse(lists, RRF_K, limit)
    log.info(
        "поиск: слова=%d смысл=%s найдено=%d",
        len(lists[0]),
        len(lists[1]) if semantic else "-",
        len(hits),
    )
    return SearchResult(hits=hits, semantic=semantic)
