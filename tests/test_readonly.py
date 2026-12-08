"""Reader только читает: в src/diane/reader/ нет вызовов, которые пишут от аккаунта Алекса.

Проверка по AST всех .py в пакете. Не отключать (AGENTS.md, жёсткое правило 1).
"""

import ast
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

READER = Path(__file__).resolve().parents[1] / "src" / "diane" / "reader"

FORBIDDEN = {
    "send_message",
    "send_file",
    "forward_messages",
    "edit_message",
    "delete_messages",
    "delete_dialog",
    "pin_message",
    "send_read_acknowledge",
    "kick_participant",
    "JoinChannelRequest",
    "ImportChatInviteRequest",
}
# Сверх плана: те же действия через объекты сообщений и событий, выход из сессии,
# правка прав и папок.
FORBIDDEN_EXTRA = {
    "reply",
    "respond",
    "edit",
    "delete",
    "forward_to",
    "mark_read",
    "pin",
    "unpin",
    "unpin_message",
    "log_out",
    "edit_admin",
    "edit_permissions",
    "edit_folder",
    "upload_file",
}
ALL_FORBIDDEN = FORBIDDEN | FORBIDDEN_EXTRA
# Единственный сырой запрос, который нужен reader: высокоуровневого чтения папок в Telethon нет.
READ_ONLY_REQUESTS = {"GetDialogFiltersRequest"}


def _sources() -> list[Path]:
    files = sorted(READER.rglob("*.py"))
    assert files, f"нет файлов в {READER}"
    return files


def write_calls(tree: ast.AST) -> list[str]:
    """Запрещённые имена: переменные, атрибуты, импорты, строки (getattr(x, "...")."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in ALL_FORBIDDEN:
            found.append(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in ALL_FORBIDDEN:
            found.append(node.attr)
        elif isinstance(node, ast.alias) and node.name.rsplit(".", 1)[-1] in ALL_FORBIDDEN:
            found.append(node.name)
        elif isinstance(node, ast.Constant) and node.value in ALL_FORBIDDEN:
            found.append(str(node.value))
    return found


def raw_function_imports(tree: ast.AST) -> list[str]:
    """Сырые запросы запрещены, кроме явно разрешённых запросов только на чтение."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith(("telethon.tl.functions", "telethon.functions")):
                found.append(node.module)
                if all(a.name in READ_ONLY_REQUESTS for a in node.names):
                    found.pop()
            elif node.module in ("telethon", "telethon.tl"):
                found += [a.name for a in node.names if a.name == "functions"]
        elif isinstance(node, ast.Import):
            found += [a.name for a in node.names if ".functions" in a.name]
        elif isinstance(node, ast.Attribute) and node.attr == "functions":
            found.append("functions")
    return found


def direct_client_calls(tree: ast.AST) -> list[int]:
    """Строки, где вызывают сам клиент: `client(Request)`, `self._client(Request)`."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr
            if isinstance(func, ast.Attribute)
            else None
        )
        if name is not None and name.lstrip("_") == "client":
            if len(node.args) == 1 and not node.keywords:
                request = node.args[0]
                if (
                    isinstance(request, ast.Call)
                    and isinstance(request.func, ast.Name)
                    and request.func.id in READ_ONLY_REQUESTS
                    and not request.args
                    and not request.keywords
                ):
                    continue
            found.append(node.lineno)
    return found


def _check(checker: Callable[[ast.AST], Sequence[object]]) -> dict[str, object]:
    bad: dict[str, object] = {}
    for path in _sources():
        result = checker(ast.parse(path.read_text(), filename=str(path)))
        if result:
            bad[str(path.relative_to(READER))] = result
    return bad


def test_reader_has_no_write_calls() -> None:
    assert _check(write_calls) == {}


def test_reader_does_not_import_raw_functions() -> None:
    assert _check(raw_function_imports) == {}


def test_reader_does_not_call_client_directly() -> None:
    assert _check(direct_client_calls) == {}


# Сами проверки ловят нарушения (иначе пустой результат ничего не значит).


@pytest.mark.parametrize(
    "code",
    [
        'client.send_message(1, "x")',
        "await event.reply('x')",
        "await msg.delete()",
        'getattr(client, "send_file")',
        "from telethon.tl.functions.channels import JoinChannelRequest",
    ],
)
def test_write_calls_detects(code: str) -> None:
    assert write_calls(ast.parse(code))


@pytest.mark.parametrize(
    "code",
    [
        "from telethon.tl.functions.messages import GetHistoryRequest",
        "from telethon import functions",
        "from telethon.tl import functions",
        "import telethon.tl.functions.messages",
        "telethon.functions.messages.GetHistoryRequest()",
    ],
)
def test_raw_function_imports_detects(code: str) -> None:
    assert raw_function_imports(ast.parse(code))


@pytest.mark.parametrize("code", ["client(req)", "self._client(req)", "self.client(req)"])
def test_direct_client_calls_detects(code: str) -> None:
    assert direct_client_calls(ast.parse(code))


def test_folder_read_request_is_the_only_raw_exception() -> None:
    allowed = (
        "from telethon.tl.functions.messages import GetDialogFiltersRequest\n"
        "client(GetDialogFiltersRequest())"
    )
    tree = ast.parse(allowed)
    assert raw_function_imports(tree) == []
    assert direct_client_calls(tree) == []
    assert direct_client_calls(ast.parse("client(GetHistoryRequest())"))


def test_read_calls_are_allowed() -> None:
    code = "client.iter_messages(e, limit=1)\nclient.get_participants(e, limit=0)\nclient.get_me()"
    tree = ast.parse(code)
    assert write_calls(tree) == []
    assert direct_client_calls(tree) == []
