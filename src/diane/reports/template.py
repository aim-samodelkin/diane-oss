"""Шаблон итога дня: заголовки, порядок разделов, лимиты. Файл — prompts/daily_report.yaml."""

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

TEMPLATE_FILE = "daily_report.yaml"


class Section(BaseModel):
    """Раздел итога. `highlights` и `stale` — особые, остальные — пункты типов `types`."""

    key: str
    title: str
    types: list[str] = Field(default_factory=list)


class ReportTemplate(BaseModel):
    title: str  # {date}
    title_today: str  # {since}
    empty: str
    footer: str  # {episodes}, {open_count}
    more: str  # {n}
    section_limit: int = Field(default=15, ge=1)
    stale_reasons: dict[str, str]
    sections: list[Section]


def load_template(path: Path) -> ReportTemplate:
    return ReportTemplate.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
