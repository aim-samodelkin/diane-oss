"""Фоновая векторизация: эпизоды, потом длинные сообщения, пачками с паузами."""

import logging
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from typing import Protocol

from diane.config import Settings
from diane.search.docs import episode_doc, message_doc
from diane.search.embed import Embedder, EmbedUnavailable
from diane.storage.search import EpisodeDoc, MessageDoc

Sleep = Callable[[float], Awaitable[None]]

log = logging.getLogger("diane.embedder")


class EmbedQueue(Protocol):
    async def pending_episodes(
        self, model: str, limit: int, exclude: Collection[int] = ()
    ) -> list[EpisodeDoc]: ...

    async def pending_messages(
        self, model: str, min_chars: int, limit: int, exclude: Collection[tuple[int, int]] = ()
    ) -> list[MessageDoc]: ...

    async def save_episode_vectors(
        self, model: str, rows: list[tuple[EpisodeDoc, list[float]]]
    ) -> None: ...

    async def save_message_vectors(
        self, model: str, rows: list[tuple[MessageDoc, list[float]]]
    ) -> None: ...


@dataclass
class EmbedSkip:
    """Битые документы: падают и поодиночке. Живут до перезапуска процесса, очередь их
    обходит (исключаются в запросе, лимит прохода не занимают)."""

    episodes: set[int] = field(default_factory=set)
    messages: set[tuple[int, int]] = field(default_factory=set)


async def _embed_batch[T](
    chunk: list[T],
    text: Callable[[T], str],
    embedder: Embedder,
    save: Callable[[list[tuple[T, list[float]]]], Awaitable[None]],
    on_bad: Callable[[T, Exception], None],
) -> int:
    """Векторы пачки и запись. Сбой пачки (кроме `EmbedUnavailable`) — по одному документу:
    упавший отдаётся в `on_bad`. Упали все документы пачки больше одного — сбой не в них
    (база, модель): последняя ошибка наружу, никого не пропускаем. Итог — сколько записано."""
    try:
        vectors = await embedder.passages([text(d) for d in chunk])
        await save(list(zip(chunk, vectors, strict=True)))
        return len(chunk)
    except EmbedUnavailable:
        raise
    except Exception as e:
        if len(chunk) == 1:
            on_bad(chunk[0], e)
            return 0
    saved = 0
    failed: list[tuple[T, Exception]] = []
    for d in chunk:
        try:
            vectors = await embedder.passages([text(d)])
            await save([(d, vectors[0])])
            saved += 1
        except EmbedUnavailable:
            raise
        except Exception as one:
            failed.append((d, one))
    if not saved:
        raise failed[-1][1]
    for d, err in failed:
        on_bad(d, err)
    return saved


async def embed_pending(
    repo: EmbedQueue,
    embedder: Embedder,
    s: Settings,
    sleep: Sleep,
    skip: EmbedSkip | None = None,
) -> dict[str, int]:
    """Один проход: не больше EMBED_MAX_PER_TICK текстов, пачки по EMBED_BATCH.

    Между пачками — пауза EMBED_PAUSE (второй CPU остаётся reader и worker). Каждая пачка
    сохраняется сразу. Документ, который падает и поодиночке, попадает в `skip` и дальше
    не берётся (в лог — id и тип ошибки). `EmbedUnavailable` и сбой всей пачки — наружу;
    сохранённое остаётся. Итог: `{"episodes": n, "messages": n, "skipped": n}` — записано
    и пропущено за проход.
    """
    model, batch = s.embed_model, s.embed_batch
    skip = skip if skip is not None else EmbedSkip()
    paused = False
    skipped = 0

    async def pause() -> None:
        nonlocal paused
        if paused:
            await sleep(s.embed_pause)
        paused = True

    def bad_episode(d: EpisodeDoc, e: Exception) -> None:
        nonlocal skipped
        skip.episodes.add(d.id)
        skipped += 1
        log.warning("эпизод пропущен: episode_id=%d %s", d.id, type(e).__name__)

    def bad_message(d: MessageDoc, e: Exception) -> None:
        nonlocal skipped
        skip.messages.add((d.chat_id, d.message_id))
        skipped += 1
        log.warning(
            "сообщение пропущено: chat_id=%d message_id=%d %s",
            d.chat_id,
            d.message_id,
            type(e).__name__,
        )

    async def save_episodes(rows: list[tuple[EpisodeDoc, list[float]]]) -> None:
        await repo.save_episode_vectors(model, rows)

    async def save_messages(rows: list[tuple[MessageDoc, list[float]]]) -> None:
        await repo.save_message_vectors(model, rows)

    def ep_text(d: EpisodeDoc) -> str:
        return episode_doc(d.chat_title, d.summary, d.topics, d.texts, s.embed_episode_chars)

    def msg_text(d: MessageDoc) -> str:
        return message_doc(d.text, s.embed_episode_chars)

    episodes = await repo.pending_episodes(model, s.embed_max_per_tick, skip.episodes)
    done_ep = 0
    for i in range(0, len(episodes), batch):
        await pause()
        done_ep += await _embed_batch(
            episodes[i : i + batch], ep_text, embedder, save_episodes, bad_episode
        )

    left = s.embed_max_per_tick - len(episodes)
    messages: list[MessageDoc] = []
    if left > 0:
        messages = await repo.pending_messages(
            model, s.embed_message_min_chars, left, skip.messages
        )
    done_msg = 0
    for i in range(0, len(messages), batch):
        await pause()
        done_msg += await _embed_batch(
            messages[i : i + batch], msg_text, embedder, save_messages, bad_message
        )
    return {"episodes": done_ep, "messages": done_msg, "skipped": skipped}
