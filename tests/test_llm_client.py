import json
import logging
from decimal import Decimal

import httpx
import pytest

from diane.llm.client import OpenRouterClient
from diane.llm.types import LLMError, LLMRequest

KEY = "sk-SECRET"
SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}}


def req() -> LLMRequest:
    return LLMRequest(
        task="analyze",
        model="deepseek/x",
        system="sys",
        user="usr",
        schema_name="out",
        schema=SCHEMA,
        max_tokens=100,
    )


def ok_body(cost: float | None = 0.00012, content: str = '{"a":"b"}') -> dict:
    usage: dict = {"prompt_tokens": 1000, "completion_tokens": 500}
    if cost is not None:
        usage["cost"] = cost
    return {"choices": [{"message": {"content": content}}], "usage": usage}


class Harness:
    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)

    def client(self, http: httpx.AsyncClient) -> OpenRouterClient:
        return OpenRouterClient(
            api_key=KEY,
            base_url="https://or.test/api/v1",
            timeout=5,
            price_in_per_m=Decimal("0.0434"),
            price_out_per_m=Decimal("0.30"),
            http=http,
            sleep=self.sleep,
        )


async def run(h: Harness) -> tuple[object, LLMError | None]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(h.handler)) as http:
        try:
            return await h.client(http).complete(req()), None
        except LLMError as e:
            return None, e


async def test_request_body_has_schema_and_privacy() -> None:
    h = Harness([httpx.Response(200, json=ok_body())])
    await run(h)
    r = h.requests[0]
    assert r.url.path == "/api/v1/chat/completions"
    assert r.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(r.content)
    assert body["model"] == "deepseek/x"
    assert body["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "usr"},
    ]
    assert body["max_tokens"] == 100
    assert body["temperature"] == 0.1
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "out", "strict": True, "schema": SCHEMA},
    }
    assert body["usage"] == {"include": True}
    assert body["provider"] == {"data_collection": "deny", "require_parameters": True}
    # Рассуждение выключено по умолчанию: иначе оно съедает max_tokens и ответа нет.
    assert body["reasoning"] == {"enabled": False}


async def test_reasoning_can_be_enabled() -> None:
    from dataclasses import replace

    h = Harness([httpx.Response(200, json=ok_body())])
    async with httpx.AsyncClient(transport=httpx.MockTransport(h.handler)) as http:
        await h.client(http).complete(replace(req(), reasoning=True))
    assert json.loads(h.requests[0].content)["reasoning"] == {"enabled": True}


async def test_parses_usage_and_cost() -> None:
    res, err = await run(Harness([httpx.Response(200, json=ok_body(0.00012))]))
    assert err is None
    assert res.content == '{"a":"b"}'  # type: ignore[attr-defined]
    assert res.cost_usd == Decimal("0.00012")  # type: ignore[attr-defined]
    assert (res.prompt_tokens, res.completion_tokens) == (1000, 500)  # type: ignore[attr-defined]


async def test_missing_cost_is_estimated() -> None:
    res, _ = await run(Harness([httpx.Response(200, json=ok_body(cost=None))]))
    expected = Decimal("0.0434") / 1_000_000 * 1000 + Decimal("0.30") / 1_000_000 * 500
    assert res.cost_usd == expected  # type: ignore[attr-defined]
    assert res.cost_usd > 0  # type: ignore[attr-defined]


async def test_retries_429_then_ok() -> None:
    h = Harness([httpx.Response(429), httpx.Response(200, json=ok_body())])
    res, err = await run(h)
    assert err is None and res is not None
    assert h.sleeps == [2]
    assert len(h.requests) == 2


async def test_retry_after_respected_and_capped() -> None:
    h = Harness(
        [
            httpx.Response(429, headers={"Retry-After": "5"}),
            httpx.Response(429, headers={"Retry-After": "999"}),
            httpx.Response(200, json=ok_body()),
        ]
    )
    await run(h)
    assert h.sleeps == [5, 60]


async def test_gives_up_after_three_5xx() -> None:
    h = Harness([httpx.Response(502)] * 3)
    res, err = await run(h)
    assert res is None and err is not None
    assert err.kind == "http_502"
    assert len(h.requests) == 3
    assert h.sleeps == [2, 8]


async def test_timeout_retried_then_kind_timeout() -> None:
    h = Harness([httpx.ReadTimeout("x")] * 3)
    _, err = await run(h)
    assert err is not None and err.kind == "timeout"
    assert len(h.requests) == 3


async def test_network_error_retried_then_ok() -> None:
    h = Harness([httpx.ConnectError("x"), httpx.Response(200, json=ok_body())])
    res, _ = await run(h)
    assert res is not None
    assert h.sleeps == [2]


async def test_400_not_retried() -> None:
    h = Harness([httpx.Response(400, text="bad")])
    _, err = await run(h)
    assert err is not None and err.kind == "http_400"
    assert len(h.requests) == 1
    assert h.sleeps == []


@pytest.mark.parametrize(
    "resp",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": {}}], "usage": {}}),
        httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
    ],
)
async def test_bad_response_not_retried(resp: httpx.Response) -> None:
    h = Harness([resp])
    _, err = await run(h)
    assert err is not None and err.kind == "bad_response"
    assert len(h.requests) == 1


async def test_error_has_no_body_and_no_key(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    h = Harness([httpx.Response(500, text="SECRET_BODY")] * 3)
    _, err = await run(h)
    assert err is not None
    assert str(err) == "http_500"
    assert "SECRET_BODY" not in caplog.text and KEY not in caplog.text
    assert "SECRET_BODY" not in repr(err)


async def test_repr_has_no_key() -> None:
    async with httpx.AsyncClient() as http:
        assert KEY not in repr(Harness([]).client(http))


def estimate() -> tuple[int, int, Decimal]:
    import math

    prompt = math.ceil(len("sys" + "usr") / 2.5)
    cost = Decimal("0.0434") / 1_000_000 * prompt + Decimal("0.30") / 1_000_000 * 100
    return prompt, 100, cost


async def test_no_usage_is_estimated_conservatively() -> None:
    body = {"choices": [{"message": {"content": "{}"}}]}
    res, err = await run(Harness([httpx.Response(200, json=body)]))
    assert err is None
    prompt, completion, cost = estimate()
    assert (res.prompt_tokens, res.completion_tokens) == (prompt, completion)  # type: ignore[attr-defined]
    assert res.cost_usd == cost > 0  # type: ignore[attr-defined]


async def test_bad_response_carries_paid_cost() -> None:
    body = {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0003}}
    _, err = await run(Harness([httpx.Response(200, json=body)]))
    assert err is not None and err.kind == "bad_response"
    assert err.cost_usd == Decimal("0.0003")
    assert (err.prompt_tokens, err.completion_tokens) == (10, 5)
    assert str(err) == "bad_response"


async def test_cut_by_max_tokens_is_truncated_and_paid() -> None:
    body = {
        "choices": [{"finish_reason": "length", "message": {"content": None}}],
        "usage": {"prompt_tokens": 4000, "completion_tokens": 100, "cost": 0.0004},
    }
    h = Harness([httpx.Response(200, json=body)])
    _, err = await run(h)
    assert err is not None and err.kind == "truncated"
    assert err.cost_usd == Decimal("0.0004")
    assert (err.prompt_tokens, err.completion_tokens) == (4000, 100)
    assert len(h.requests) == 1


async def test_cut_json_with_content_is_truncated() -> None:
    body = {
        "choices": [{"finish_reason": "length", "message": {"content": '{"a":'}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 100, "cost": 0.0001},
    }
    _, err = await run(Harness([httpx.Response(200, json=body)]))
    assert err is not None and err.kind == "truncated"


async def test_bad_response_without_usage_is_estimated() -> None:
    _, err = await run(Harness([httpx.Response(200, text="not json")]))
    assert err is not None
    assert err.cost_usd == estimate()[2]


async def test_timeout_carries_estimate() -> None:
    _, err = await run(Harness([httpx.ReadTimeout("x")] * 3))
    assert err is not None and err.kind == "timeout"
    assert err.cost_usd == estimate()[2]
    assert str(err) == "timeout"


async def test_http_error_costs_nothing() -> None:
    _, err = await run(Harness([httpx.Response(500)] * 3))
    assert err is not None and err.cost_usd == 0


@pytest.mark.parametrize("exc", [httpx.ConnectError("x"), httpx.ConnectTimeout("x")])
async def test_connect_failure_costs_nothing(exc: Exception) -> None:
    # запрос не ушёл: сбой DNS или сети не должен съедать дневной бюджет
    _, err = await run(Harness([exc] * 3))
    assert err is not None and err.kind in ("network", "timeout")
    assert err.cost_usd == 0
    assert (err.prompt_tokens, err.completion_tokens) == (0, 0)


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ReadTimeout("x"),
        httpx.WriteTimeout("x"),
        httpx.ReadError("x"),
        httpx.RemoteProtocolError("x"),
    ],
)
async def test_failure_after_send_carries_estimate(exc: Exception) -> None:
    _, err = await run(Harness([exc] * 3))
    assert err is not None
    assert err.cost_usd == estimate()[2]


async def test_connect_then_read_failure_carries_estimate() -> None:
    # хоть одна попытка могла дойти до провайдера — считаем с запасом
    h = Harness([httpx.ReadTimeout("x"), httpx.ConnectError("x"), httpx.ConnectError("x")])
    _, err = await run(h)
    assert err is not None and err.kind == "network"
    assert err.cost_usd == estimate()[2]


async def test_read_timeout_then_5xx_carries_estimate() -> None:
    h = Harness([httpx.ReadTimeout("x"), httpx.Response(502), httpx.Response(502)])
    _, err = await run(h)
    assert err is not None and err.kind == "http_502"
    assert err.cost_usd == estimate()[2]
