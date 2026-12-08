"""Векторы текстов: локальная модель (fastembed) и клиент сервиса embedder.

Модель — `intfloat/multilingual-e5-small`, 384 измерения. По инструкции модели запрос
начинается с `query: `, документ — с `passage: `. Тексты в исключения и логи не попадают:
в `EmbedUnavailable` — только вид сбоя.
"""

import asyncio
import threading
from pathlib import Path
from typing import Any, Protocol

import httpx

EMBED_DIM = 384
# Больше текстов за один запрос сервис не принимает (422).
MAX_TEXTS = 64

# Моделей нет в списке fastembed 0.9 — подключаем сами (файлы с Hugging Face).
_CUSTOM_MODELS: dict[str, dict[str, Any]] = {
    "intfloat/multilingual-e5-small": {
        "dim": 384,
        "model_file": "onnx/model.onnx",
        "additional_files": ["onnx/sentencepiece.bpe.model"],
    },
}
_registered: set[str] = set()
_register_lock = threading.Lock()


class EmbedUnavailable(Exception):
    """Векторы не получить: сервис лежит, модель грузится, сеть, ответ не той формы.

    Текст исключения — только вид сбоя (`timeout`, `http_503`, `dim`…), без текстов.
    """

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class Embedder(Protocol):
    async def queries(self, texts: list[str]) -> list[list[float]]: ...

    async def passages(self, texts: list[str]) -> list[list[float]]: ...


def _register(model: str) -> None:
    """Регистрирует модель в fastembed один раз за процесс (повтор там — ValueError)."""
    spec = _CUSTOM_MODELS.get(model)
    if spec is None:
        return
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    with _register_lock:
        if model in _registered:
            return
        known = {m["model"].lower() for m in TextEmbedding.list_supported_models()}
        if model.lower() not in known:
            TextEmbedding.add_custom_model(
                model=model,
                pooling=PoolingType.MEAN,
                normalization=True,
                sources=ModelSource(hf=model),
                **spec,
            )
        _registered.add(model)


def _check(vectors: list[list[float]], count: int) -> list[list[float]]:
    if len(vectors) != count:
        raise EmbedUnavailable("bad_response")
    if any(len(v) != EMBED_DIM for v in vectors):
        raise EmbedUnavailable("dim")
    return vectors


class LocalEmbedder:
    """fastembed в этом процессе. Модель создаётся в `load()` (скачивание при первом
    запуске, ~470 МБ в cache_dir); вычисления — в потоке, цикл событий не блокируется."""

    def __init__(self, model: str, cache_dir: Path, threads: int) -> None:
        self.model = model
        self._cache_dir = cache_dir
        self._threads = threads
        self._lock = threading.Lock()
        self._model: Any = None
        _register(model)

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        """Загрузить модель. Блокирует: звать из потока (`asyncio.to_thread`)."""
        with self._lock:
            if self._model is not None:
                return
            from fastembed import TextEmbedding

            # Арена ONNX держит пик памяти навсегда: на сервере пачка длинных текстов
            # доводила процесс до лимита контейнера (OOM). Без арены память отдаётся.
            self._model = TextEmbedding(
                self.model,
                cache_dir=str(self._cache_dir),
                threads=self._threads,
                enable_cpu_mem_arena=False,
            )

    def _embed(self, texts: list[str]) -> list[list[float]]:
        self.load()
        out = [[float(x) for x in v] for v in self._model.embed(texts, batch_size=len(texts))]
        return _check(out, len(texts))

    async def _run(self, prefix: str, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return await asyncio.to_thread(self._embed, [prefix + t for t in texts])

    async def queries(self, texts: list[str]) -> list[list[float]]:
        return await self._run("query: ", texts)

    async def passages(self, texts: list[str]) -> list[list[float]]:
        return await self._run("passage: ", texts)


class HttpEmbedder:
    """Клиент сервиса embedder: `POST {base}/embed`. Любой сбой — `EmbedUnavailable`."""

    def __init__(
        self, base_url: str, timeout: float = 10.0, http: httpx.AsyncClient | None = None
    ) -> None:
        self._url = base_url.rstrip("/") + "/embed"
        self._own = http is None
        self._http = http or httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        if self._own:
            await self._http.aclose()

    async def _post(self, kind: str, texts: list[str]) -> list[list[float]]:
        try:
            r = await self._http.post(self._url, json={"kind": kind, "texts": texts})
        except httpx.TimeoutException:
            raise EmbedUnavailable("timeout") from None
        except httpx.HTTPError:
            raise EmbedUnavailable("network") from None
        if r.status_code != 200:
            raise EmbedUnavailable(f"http_{r.status_code}")
        try:
            raw = r.json()["vectors"]
            vectors = [[float(x) for x in v] for v in raw]
        except (ValueError, KeyError, TypeError):
            raise EmbedUnavailable("bad_response") from None
        return _check(vectors, len(texts))

    async def _run(self, kind: str, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), MAX_TEXTS):
            out += await self._post(kind, texts[i : i + MAX_TEXTS])
        return out

    async def queries(self, texts: list[str]) -> list[list[float]]:
        return await self._run("query", texts)

    async def passages(self, texts: list[str]) -> list[list[float]]:
        return await self._run("passage", texts)
