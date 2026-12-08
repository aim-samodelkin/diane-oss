"""Типы запроса к модели. Тексты исключений — только короткий код, без тела ответа."""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any


class Priority(StrEnum):
    BACKGROUND = "background"
    USER = "user"


@dataclass(frozen=True)
class LLMRequest:
    task: str
    model: str
    system: str
    user: str
    schema_name: str
    schema: dict[str, Any]
    max_tokens: int
    temperature: float = 0.1
    episode_id: int | None = None
    # Рассуждение модели перед ответом. Тратит max_tokens: на длинных эпизодах
    # DeepSeek V4 Flash рассуждал до лимита и не успевал ответить.
    reasoning: bool = False


@dataclass(frozen=True)
class LLMResult:
    content: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal
    duration_ms: int


class LLMError(Exception):
    """Ошибка вызова модели. kind: http_4xx, http_5xx, timeout, network, bad_response, truncated."""

    def __init__(
        self,
        kind: str,
        cost_usd: Decimal = Decimal(0),
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        super().__init__(kind)
        self.kind = kind
        # Провайдер мог взять деньги, хотя ответа нет (bad_response, таймаут).
        self.cost_usd = cost_usd
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


class BudgetExceeded(Exception):
    """Лимит исчерпан. `scope`: daily, monthly, run."""

    def __init__(self, scope: str) -> None:
        super().__init__(scope)
        self.scope = scope


_SYSTEMIC_KINDS = frozenset({"network", "timeout", "http_401", "http_402", "http_403", "http_429"})


def is_systemic(kind: str) -> bool:
    """Сбой на стороне связи, ключа, денег или провайдера, а не этого эпизода."""
    return kind in _SYSTEMIC_KINDS or (kind.startswith("http_5") and len(kind) == 8)


class ModelUnavailable(Exception):
    """Модель недоступна для всех эпизодов (ключ, деньги, лимит, сеть, 5xx). Текст — только kind."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind
