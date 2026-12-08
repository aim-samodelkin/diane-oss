"""Вопрос Дайане через агентный цикл этапа 6: тело запроса, ответ и сборка ответа.

Mini App (`POST /api/v1/app/ask`) и агенты (`POST /api/v1/agent/ask`, MCP) получают ответ
простым текстом: метки `[S…]` → номера `[1]`, неизвестные вырезаны; источники — только
процитированные. Без модели (бюджет, нет ключа, сбой, не успела) — причина, как в боте, и
до 5 мест из поиска. В лог — только числа и причина остановки: ни вопроса, ни ответа.
"""

import logging
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Request
from pydantic import BaseModel, Field, field_validator

from diane.agent.loop import AgentLLM, run_agent
from diane.agent.render import HITS_MAX, REASONS, answer_plain, clip_quote
from diane.agent.tools import ToolBox
from diane.agent.types import Source, StopReason
from diane.config import AnalysisSettings

log = logging.getLogger("diane.api")

QUESTION_MAX = 1000


class AskIn(BaseModel):
    """Вопрос — в теле POST, а не в адресе: адрес пишет access-лог uvicorn."""

    question: str

    @field_validator("question")
    @classmethod
    def _length(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("пустой вопрос")
        if len(v) > QUESTION_MAX:
            raise ValueError(f"вопрос длиннее {QUESTION_MAX} символов")
        return v


class AskSource(BaseModel):
    n: int
    chat_title: str
    chat_kind: str
    at: datetime
    link: str | None
    quote: str
    episode_id: int | None


class AskOut(BaseModel):
    answer: str
    sources: list[AskSource] = Field(default_factory=list)
    stop: StopReason
    fallback: bool


def _source(n: int, s: Source) -> AskSource:
    return AskSource(
        n=n,
        chat_title=s.chat_title,
        chat_kind=s.chat_kind,
        at=s.at,
        link=s.link,
        quote=clip_quote(s.quote),
        episode_id=s.episode_id,
    )


async def ask(
    question: str,
    tools: ToolBox,
    llm: AgentLLM,
    s: AnalysisSettings,
    now: datetime,
    who: str = "из Mini App",
) -> AskOut:
    """`who` — откуда вопрос, только для лога: «из Mini App», «агента hermes»."""
    a = await run_agent(question, tools, llm, s, now)
    if a.stop == "answer":
        text, cited = answer_plain(a)
        sources = [_source(n, src) for n, src in cited]
        out = AskOut(answer=text, sources=sources, stop="answer", fallback=False)
    else:
        hits = (await tools.search(question)).hits[:HITS_MAX]
        sources = [
            AskSource(
                n=n,
                chat_title=h.chat_title,
                chat_kind=h.chat_kind,
                at=h.at,
                link=h.link,
                quote=clip_quote(h.text),
                episode_id=h.episode_id,
            )
            for n, h in enumerate(hits, start=1)
        ]
        out = AskOut(answer=REASONS[a.stop], sources=sources, stop=a.stop, fallback=True)
    log.info(
        "вопрос %s: шагов %d, источников %d, стоп %s, $%.4f",
        who,
        a.steps,
        len(out.sources),
        out.stop,
        a.cost,
    )
    return out


def get_tools(request: Request) -> ToolBox:
    tools: ToolBox = request.app.state.tools
    return tools


def get_agent_llm(request: Request) -> AgentLLM:
    llm: AgentLLM = request.app.state.agent_llm
    return llm


ToolsDep = Annotated[ToolBox, Depends(get_tools)]
LLMDep = Annotated[AgentLLM, Depends(get_agent_llm)]
