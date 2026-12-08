import json
import math
import os
from pathlib import Path

import httpx
import pytest
from fakes import HashEmbedder

from diane.search import docs
from diane.search.embed import EMBED_DIM, EmbedUnavailable, HttpEmbedder, LocalEmbedder

SECRET = "секретный текст переписки"


def test_episode_doc_clips_and_includes_summary() -> None:
    doc = docs.episode_doc(
        "Дача",
        "Договорились про забор.",
        ["забор", "деньги"],
        ["привет", "", "  давай в субботу  ", "x" * 5000],
        max_chars=200,
    )
    assert doc.startswith("Дача. Договорились про забор. Темы: забор, деньги. привет\n")
    assert "давай в субботу" in doc
    assert "\n\n" not in doc
    assert len(doc) == 200


def test_episode_doc_without_summary_and_topics() -> None:
    doc = docs.episode_doc("Чат", None, [], ["раз", "два"], max_chars=2000)
    assert doc == "Чат. раз\nдва"


def test_message_doc_strips_and_clips() -> None:
    assert docs.message_doc("  длинное сообщение  ", max_chars=7) == "длинное"


def _http(handler: httpx.MockTransport) -> HttpEmbedder:
    return HttpEmbedder("http://embedder:8001", http=httpx.AsyncClient(transport=handler))


async def test_http_embedder_sends_kind_and_texts() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "http://embedder:8001/embed"
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"vectors": [[0.5] * EMBED_DIM]})

    emb = _http(httpx.MockTransport(handler))
    assert await emb.queries(["вопрос"]) == [[0.5] * EMBED_DIM]
    assert await emb.passages(["текст"]) == [[0.5] * EMBED_DIM]
    assert await emb.queries([]) == []
    assert seen == [
        {"kind": "query", "texts": ["вопрос"]},
        {"kind": "passage", "texts": ["текст"]},
    ]


def _raise_timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


def _raise_connect(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


@pytest.mark.parametrize(
    ("handler", "kind"),
    [
        (lambda r: httpx.Response(500, text=SECRET), "http_500"),
        (lambda r: httpx.Response(503, json={"status": "loading"}), "http_503"),
        (_raise_timeout, "timeout"),
        (_raise_connect, "network"),
        (lambda r: httpx.Response(200, json={"vectors": [[0.1] * 383]}), "dim"),
        (lambda r: httpx.Response(200, json={"vectors": []}), "bad_response"),
        (lambda r: httpx.Response(200, text="не json"), "bad_response"),
        (lambda r: httpx.Response(200, json={"vectors": [["a"] * EMBED_DIM]}), "bad_response"),
    ],
)
async def test_http_embedder_errors_become_unavailable(handler: object, kind: str) -> None:
    emb = _http(httpx.MockTransport(handler))  # type: ignore[arg-type]
    with pytest.raises(EmbedUnavailable) as e:
        await emb.queries([SECRET])
    assert e.value.kind == kind
    assert str(e.value) == kind
    assert SECRET not in repr(e.value)


async def test_http_embedder_splits_long_lists() -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["texts"]
        sizes.append(len(texts))
        return httpx.Response(200, json={"vectors": [[0.1] * EMBED_DIM for _ in texts]})

    out = await _http(httpx.MockTransport(handler)).passages(["t"] * 100)
    assert len(out) == 100
    assert sizes == [64, 36]


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


async def test_hash_embedder_similar_words_closer() -> None:
    emb = HashEmbedder()
    q, near, far = await emb.queries(
        ["Когда забор на даче?", "забор на даче красим в субботу", "отчёт по налогам"]
    )
    assert len(q) == EMBED_DIM
    assert math.isclose(math.sqrt(_cos(q, q)), 1.0)
    assert _cos(q, near) > _cos(q, far)
    assert await emb.passages(["Забор!"]) == await emb.queries(["забор"])


def test_local_embedder_registers_model_once(tmp_path: Path) -> None:
    # регистрация модели в fastembed — без скачивания, повтор не падает
    LocalEmbedder("intfloat/multilingual-e5-small", tmp_path, threads=1)
    LocalEmbedder("intfloat/multilingual-e5-small", tmp_path, threads=1)


def test_local_embedder_without_onnx_arena(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # арена ONNX держит пик памяти: на сервере это приводило к OOM в 1200m
    import fastembed

    seen: dict[str, object] = {}

    class FakeModel:
        def __init__(self, model: str, **kw: object) -> None:
            seen.update(kw)

    monkeypatch.setattr(fastembed, "TextEmbedding", FakeModel)
    emb = LocalEmbedder("intfloat/multilingual-e5-small", tmp_path, threads=1)
    emb.load()
    assert seen["enable_cpu_mem_arena"] is False
    assert seen["threads"] == 1


@pytest.mark.skipif(
    os.environ.get("DIANE_EMBED_MODEL_TEST") != "1",
    reason="скачивает модель ~470 МБ: DIANE_EMBED_MODEL_TEST=1",
)
async def test_local_embedder_real_model() -> None:
    cache = Path(os.environ.get("DIANE_EMBED_CACHE", ".cache/models"))
    emb = LocalEmbedder("intfloat/multilingual-e5-small", cache, threads=1)
    emb.load()
    assert emb.loaded
    q = (await emb.queries(["когда красим забор на даче"]))[0]
    near, far = await emb.passages(
        [
            "Дача. Договорились покрасить забор в субботу, краску купит Алекс.",
            "Работа. Обсудили отчёт по налогам за квартал и сроки сдачи.",
        ]
    )
    assert len(q) == EMBED_DIM
    assert math.isclose(math.sqrt(_cos(q, q)), 1.0, rel_tol=1e-3)
    assert _cos(q, near) > _cos(q, far)
