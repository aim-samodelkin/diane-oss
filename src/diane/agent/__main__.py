"""Проверка агента на сервере: вопрос из stdin, в вывод — только числа.

    echo 'что решили с поставкой?' | python -m diane.agent ask --stdin

Печатает `steps=N sources=N episodes=N stop=X cost=0.0000`. Ни вопрос, ни ответ не
печатает и в лог не пишет: ответ владелец видит в боте. Трата идёт в дневной бюджет
(приоритет задач владельца) и в `llm_calls`. Код возврата 0 при любом `stop`, 2 — нет
вопроса или флага `--stdin`.
"""

import argparse
import asyncio
import logging
import sys
from datetime import UTC, datetime

from diane.agent.loop import run_agent
from diane.agent.tools import Tools
from diane.agent.types import AgentAnswer
from diane.config import Settings, get_settings
from diane.llm.budget import budgeted_llm
from diane.llm.client import make_client
from diane.logs import install_redaction
from diane.search.embed import HttpEmbedder
from diane.storage.stores import open_stores


def summary_line(a: AgentAnswer) -> str:
    return (
        f"steps={a.steps} sources={len(a.sources)} episodes={a.episodes} "
        f"stop={a.stop} cost={a.cost:.4f}"
    )


def _now() -> datetime:
    return datetime.now(UTC)


async def ask(question: str, settings: Settings) -> AgentAnswer:
    client = make_client(settings)
    embedder = HttpEmbedder(settings.embed_url)
    try:
        async with open_stores(settings) as stores:
            llm = budgeted_llm(settings, stores.processing, client, _now)
            tools = Tools(stores.search, stores.agent, embedder, settings)
            return await run_agent(question, tools, llm, settings, _now())
    finally:
        await embedder.aclose()
        if client is not None:
            await client.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m diane.agent", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ask = sub.add_parser("ask", help="вопрос агенту; печатает только числа")
    p_ask.add_argument("--stdin", action="store_true", help="вопрос — из stdin")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0) if isinstance(e.code, int) else 2
    if not args.stdin:
        print("вопрос передаётся только через stdin: --stdin", file=sys.stderr)
        return 2
    question = sys.stdin.read().strip()
    if not question:
        print("пустой вопрос", file=sys.stderr)
        return 2
    settings = get_settings()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )  # в stderr: в stdout — только строка с числами
    install_redaction()
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    print(summary_line(asyncio.run(ask(question, settings))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
