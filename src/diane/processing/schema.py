"""Ответ модели на разбор эпизода (pydantic) и JSON Schema для строгого режима.

Разбор мягкий там, где ошибка одного поля не должна ронять весь эпизод: важность
вне 0..3 приводится к краю, длинные строки и списки обрезаются, срок `due` —
строка (дату разбирает `rules.plan_items`). Неизвестный тип пункта, лишние или
пропущенные поля, не JSON — ошибка разбора.
"""

from copy import deepcopy
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, field_validator

ItemType = Literal[
    "promise_mine",
    "promise_theirs",
    "request_to_me",
    "question_to_me",
    "decision",
    "deadline",
]
ITEM_TYPES: tuple[str, ...] = get_args(ItemType)

SUMMARY_MAX = 1000
TOPICS_MAX = 5
TOPIC_MAX = 100
ENTITIES_MAX = 10
DUE_TEXT_MAX = 200
REASON_MAX = 300
ITEM_TEXT_MAX = 500


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["person", "company", "project", "date", "amount", "place", "other"]
    value: str


class ItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ItemType
    text: str
    person: str | None
    due: str | None
    due_text: str | None
    source: int | None
    same_as: int | None

    @field_validator("text")
    @classmethod
    def _cut_text(cls, v: str) -> str:
        return v[:ITEM_TEXT_MAX]

    @field_validator("due_text")
    @classmethod
    def _cut_due_text(cls, v: str | None) -> str | None:
        return None if v is None else v[:DUE_TEXT_MAX]


class EpisodeAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    topics: list[str]
    entities: list[Entity]
    importance: int
    importance_reason: str
    items: list[ItemOut]
    done_items: list[int]

    @field_validator("summary")
    @classmethod
    def _cut_summary(cls, v: str) -> str:
        return v[:SUMMARY_MAX]

    @field_validator("topics")
    @classmethod
    def _cut_topics(cls, v: list[str]) -> list[str]:
        return [t[:TOPIC_MAX] for t in v[:TOPICS_MAX]]

    @field_validator("entities")
    @classmethod
    def _cut_entities(cls, v: list[Entity]) -> list[Entity]:
        return v[:ENTITIES_MAX]

    @field_validator("importance")
    @classmethod
    def _clamp_importance(cls, v: int) -> int:
        return min(3, max(0, v))

    @field_validator("importance_reason")
    @classmethod
    def _cut_reason(cls, v: str) -> str:
        return v[:REASON_MAX]


# Ключи, которые строгий режим OpenAI/OpenRouter не принимает или которые не нужны модели.
_DROP = {"title", "default", "format", "minimum", "maximum", "minLength", "maxLength"}


def _inline(node: Any, defs: dict[str, Any]) -> Any:
    if isinstance(node, list):
        return [_inline(v, defs) for v in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        name = node["$ref"].rsplit("/", 1)[-1]
        return _inline(deepcopy(defs[name]), defs)
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _DROP or key == "$defs":
            continue
        if key == "properties":
            out[key] = {k: _inline(v, defs) for k, v in value.items()}
        else:
            out[key] = _inline(value, defs)
    if out.get("type") == "object":
        out["additionalProperties"] = False
        out["required"] = list(out.get("properties", {}))
    # «X или null» — в виде `type: [X, "null"]`, когда ветки — простые типы
    branches = out.get("anyOf")
    if isinstance(branches, list) and all(
        isinstance(b, dict) and set(b) == {"type"} and isinstance(b["type"], str) for b in branches
    ):
        del out["anyOf"]
        out["type"] = [b["type"] for b in branches]
    return out


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON Schema для `strict: true`: без `$ref`, у объектов все поля обязательны."""
    raw = model.model_json_schema()
    result: dict[str, Any] = _inline(raw, raw.get("$defs", {}))
    return result
