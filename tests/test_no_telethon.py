"""Разбор и worker не ходят в Telegram: пакеты не импортируют telethon (AGENTS.md, правило 1)."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "diane"
PACKAGES = ("processing", "llm", "worker", "bot", "reports", "api", "miniapp")


def telethon_imports(tree: ast.AST) -> list[str]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] == "telethon":
                found.append(node.module)
        elif isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name.split(".")[0] == "telethon"]
    return found


def test_processing_llm_worker_do_not_import_telethon() -> None:
    bad: dict[str, list[str]] = {}
    for package in PACKAGES:
        files = sorted((SRC / package).rglob("*.py"))
        assert files, package
        for path in files:
            found = telethon_imports(ast.parse(path.read_text(), filename=str(path)))
            if found:
                bad[str(path.relative_to(SRC))] = found
    assert bad == {}


@pytest.mark.parametrize(
    "code", ["import telethon", "from telethon import TelegramClient", "import telethon.sync"]
)
def test_detects_telethon_imports(code: str) -> None:
    assert telethon_imports(ast.parse(code))


def test_ignores_other_imports() -> None:
    assert telethon_imports(ast.parse("import httpx\nfrom diane.reader import types")) == []
