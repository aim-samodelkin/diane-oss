"""Клиент OpenRouter (chat/completions со строгой JSON-схемой).

Ключ, тело запроса, тело ответа и тексты ошибок httpx в лог и в исключения не попадают:
только код ошибки (`LLMError.kind`).
"""

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Protocol

import httpx

from diane.config import AnalysisSettings
from diane.llm.types import LLMError, LLMRequest, LLMResult

log = logging.getLogger(__name__)

# В адресе и заголовках httpx бывает ключ — не даём ему писать в лог на INFO.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

Sleep = Callable[[float], Awaitable[None]]

ATTEMPTS = 3
PAUSES = (2.0, 8.0)
RETRY_AFTER_MAX = 60.0
_MILLION = Decimal(1_000_000)
# Сбой после отправки запроса: провайдер мог его получить и взять деньги. Сбой на
# подключении (ConnectError, ConnectTimeout, PoolTimeout) — запрос не ушёл, трат нет.
_SENT_ERRORS = (
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.ReadError,
    httpx.RemoteProtocolError,
)


class LLMClient(Protocol):
    async def complete(self, req: LLMRequest) -> LLMResult: ...


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("retry-after")
    if raw is None:
        return None
    try:
        return min(max(float(raw), 0.0), RETRY_AFTER_MAX)
    except ValueError:
        return None


class OpenRouterClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        timeout: float,
        price_in_per_m: Decimal,
        price_out_per_m: Decimal,
        http: httpx.AsyncClient | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._api_key = api_key
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._price_in = price_in_per_m
        self._price_out = price_out_per_m
        self._sleep = sleep
        self._own_http = http is None
        self._http = http if http is not None else httpx.AsyncClient(timeout=timeout)

    def __repr__(self) -> str:
        return "OpenRouterClient()"

    async def aclose(self) -> None:
        if self._own_http:
            await self._http.aclose()

    def _body(self, req: LLMRequest) -> dict[str, object]:
        return {
            "model": req.model,
            "messages": [
                {"role": "system", "content": req.system},
                {"role": "user", "content": req.user},
            ],
            "max_tokens": req.max_tokens,
            "temperature": req.temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": req.schema_name, "strict": True, "schema": req.schema},
            },
            "usage": {"include": True},
            "provider": {"data_collection": "deny", "require_parameters": True},
            "reasoning": {"enabled": req.reasoning},
        }

    async def complete(self, req: LLMRequest) -> LLMResult:
        body = self._body(req)
        headers = {"Authorization": f"Bearer {self._api_key}"}
        started = time.monotonic()
        last_kind = "network"
        maybe_paid = False  # хоть одна попытка могла дойти до провайдера
        for attempt in range(ATTEMPTS):
            wait: float | None = None
            try:
                response = await self._http.post(self._url, json=body, headers=headers)
            except httpx.HTTPError as e:
                last_kind = "timeout" if isinstance(e, httpx.TimeoutException) else "network"
                maybe_paid = maybe_paid or isinstance(e, _SENT_ERRORS)
            else:
                if response.is_success:
                    return self._parse(response, req, started)
                last_kind = f"http_{response.status_code}"
                if response.status_code != 429 and response.status_code < 500:
                    raise LLMError(last_kind)
                wait = _retry_after(response)
            if attempt < ATTEMPTS - 1:
                pause = wait if wait is not None else PAUSES[attempt]
                log.warning("вызов модели: %s, повтор через %s с", last_kind, pause)
                await self._sleep(pause)
        if maybe_paid:
            prompt, completion = self._estimate_tokens(req)
            raise LLMError(last_kind, self._price(prompt, completion), prompt, completion)
        raise LLMError(last_kind)

    def _estimate_tokens(self, req: LLMRequest) -> tuple[int, int]:
        """Осторожная оценка: ~2.5 символа на токен на входе, весь max_tokens на выходе."""
        return math.ceil(len(req.system + req.user) / 2.5), req.max_tokens

    def _price(self, prompt: int, completion: int) -> Decimal:
        return self._price_in / _MILLION * prompt + self._price_out / _MILLION * completion

    def _parse(self, response: httpx.Response, req: LLMRequest, started: float) -> LLMResult:
        # Ответ 200 оплачен, даже если он битый: сначала считаем стоимость.
        est_prompt, est_completion = self._estimate_tokens(req)
        prompt, completion = est_prompt, est_completion
        cost: Decimal | None = None
        data: object = None
        try:
            data = json.loads(response.content, parse_float=Decimal)
            usage = data.get("usage") if isinstance(data, dict) else None
            if isinstance(usage, dict):
                if usage.get("cost") is not None:
                    cost = Decimal(str(usage["cost"]))
                if usage.get("prompt_tokens") is not None:
                    prompt = int(usage["prompt_tokens"])
                    if usage.get("completion_tokens") is not None:
                        completion = int(usage["completion_tokens"])
                    else:
                        completion = 0 if cost is not None else est_completion
                elif cost is not None:
                    prompt = completion = 0
        except (ValueError, TypeError, ArithmeticError):
            cost = None
            prompt, completion = est_prompt, est_completion
        if cost is None:
            cost = self._price(prompt, completion)
        try:
            choice = data["choices"][0]  # type: ignore[index]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise LLMError("bad_response", cost, prompt, completion) from None
        if isinstance(choice, dict) and choice.get("finish_reason") == "length":
            # ответ обрезан по max_tokens: JSON неполный или его нет совсем
            raise LLMError("truncated", cost, prompt, completion)
        if not isinstance(content, str):
            raise LLMError("bad_response", cost, prompt, completion)
        return LLMResult(
            content=content,
            model=req.model,
            prompt_tokens=prompt,
            completion_tokens=completion,
            cost_usd=cost,
            duration_ms=int((time.monotonic() - started) * 1000),
        )


def make_client(settings: AnalysisSettings) -> OpenRouterClient | None:
    """Клиент OpenRouter по настройкам. Нет ключа — None."""
    key = settings.openrouter_api_key
    if key is None or not key.get_secret_value():
        return None
    return OpenRouterClient(
        key.get_secret_value(),
        settings.llm_base_url,
        settings.llm_timeout,
        settings.llm_price_in_per_m,
        settings.llm_price_out_per_m,
    )
