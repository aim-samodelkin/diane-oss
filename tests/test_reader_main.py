"""Старт reader (diane.reader.__main__.run) на фейковом клиенте: в Telegram тесты не ходят."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import FakeRepo, make_settings
from telethon.errors import FloodWaitError

from diane.config import Settings
from diane.reader.__main__ import DISCONNECT_PAUSE, NEED_LOGIN_SLEEP, RESTART_PAUSE, run


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@dataclass
class ConnectClient:
    """connect первые `floods` раз бросает FloodWait. Сессия не авторизована."""

    floods: int
    calls: list[str] = field(default_factory=list)

    async def connect(self) -> None:
        self.calls.append("connect")
        if self.floods:
            self.floods -= 1
            raise FloodWaitError(request=None, capture=5)

    async def disconnect(self) -> None:
        self.calls.append("disconnect")

    async def is_user_authorized(self) -> bool:
        self.calls.append("is_user_authorized")
        return False


def settings(tmp_path: Path, owner_id: int | None = 1) -> Settings:
    session = tmp_path / "telethon.session"
    session.write_text("x")
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql+asyncpg://u:p@db:5432/diane",
        telegram_session_file=session,
        owner_telegram_id=owner_id,
        floodwait_margin=1.2,
    )


async def test_floodwait_on_connect_disconnects_and_retries(tmp_path: Path) -> None:
    client, sleeps = ConnectClient(floods=1), Sleeps()

    code = await run(settings(tmp_path), client_factory=lambda _: client, sleep=sleeps)

    # второй connect — только после disconnect: иначе Telethon считает, что уже подключён,
    # и не запускает приём обновлений
    assert client.calls[:4] == ["connect", "disconnect", "connect", "is_user_authorized"]
    assert sleeps.calls == [pytest.approx(11.0), NEED_LOGIN_SLEEP]
    assert code == 1


async def test_floodwait_on_connect_every_time_waits_and_exits(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, sleeps = ConnectClient(floods=100), Sleeps()

    code = await run(settings(tmp_path), client_factory=lambda _: client, sleep=sleeps)

    assert code == 1
    assert client.calls.count("connect") == 5
    assert "is_user_authorized" not in client.calls
    # 4 паузы между попытками и одна перед выходом: docker не перезапустит сразу
    assert sleeps.calls == [pytest.approx(11.0)] * 5
    assert client.calls[-1] == "disconnect"
    assert "5 раз подряд" in caplog.text


# --- старт целиком: живое чтение включается до списка чатов ---


@dataclass
class ReadyClient:
    """Авторизованный клиент: пишет в `calls` порядок шагов старта."""

    calls: list[str] = field(default_factory=list)
    flood_sleep_threshold: int = 0

    async def connect(self) -> None:
        self.calls.append("connect")

    async def disconnect(self) -> None:
        self.calls.append("disconnect")

    async def is_user_authorized(self) -> bool:
        return True

    async def get_me(self) -> Any:
        return SimpleNamespace(id=1)

    def add_event_handler(self, callback: Any, event: Any) -> None:
        self.calls.append(f"handler:{type(event).__name__}")

    async def iter_dialogs(self) -> AsyncIterator[Any]:
        self.calls.append("iter_dialogs")
        return
        yield  # pragma: no cover

    async def __call__(self, request: Any) -> list[Any]:
        self.calls.append("dialog_filters")
        return []

    async def run_until_disconnected(self) -> None:
        self.calls.append("run_until_disconnected")


class RecordingRepo(FakeRepo):
    def __init__(self, calls: list[str]) -> None:
        super().__init__()
        self._calls = calls

    async def max_message_ids(self) -> dict[int, int]:
        self._calls.append("max_message_ids")
        return await super().max_message_ids()


def repo_factory(repo: FakeRepo) -> Any:
    @asynccontextmanager
    async def factory(_: Settings) -> AsyncIterator[FakeRepo]:
        yield repo

    return factory


async def test_live_handlers_start_before_chat_list(tmp_path: Path) -> None:
    client = ReadyClient()
    repo = RecordingRepo(client.calls)

    await run(
        settings(tmp_path),
        client_factory=lambda _: client,
        repo_factory=repo_factory(repo),
        sleep=Sleeps(),
    )

    first_handler = client.calls.index("handler:NewMessage")
    # снимок «что уже в базе» — до подписки: живые сообщения не сдвинут границу догрузки
    assert client.calls.index("max_message_ids") < first_handler
    assert first_handler < client.calls.index("iter_dialogs")
    assert {"handler:MessageEdited", "handler:MessageDeleted"} <= set(client.calls)


@pytest.mark.parametrize("owner_id", [None, 42])
async def test_reader_requires_matching_owner_before_reading(
    tmp_path: Path,
    owner_id: int | None,
) -> None:
    client, sleeps = ReadyClient(), Sleeps()
    repo = RecordingRepo(client.calls)

    await run(
        settings(tmp_path, owner_id),
        client_factory=lambda _: client,
        repo_factory=repo_factory(repo),
        sleep=sleeps,
    )

    assert "max_message_ids" not in client.calls
    assert "iter_dialogs" not in client.calls
    assert not any(call.startswith("handler:") for call in client.calls)
    assert sleeps.calls == [NEED_LOGIN_SLEEP]


async def test_disabled_client_folder_does_not_read_telegram_filters(tmp_path: Path) -> None:
    class ScheduledClient(ReadyClient):
        async def run_until_disconnected(self) -> None:
            await asyncio.sleep(0)

    client = ScheduledClient()
    repo = RecordingRepo(client.calls)
    s = settings(tmp_path)
    s.client_chat_folder_name = ""
    repo.client_ids = {-5}

    async def yield_control(_: float) -> None:
        await asyncio.sleep(0)

    await run(
        s, client_factory=lambda _: client, repo_factory=repo_factory(repo), sleep=yield_control
    )

    assert not repo.client_ids
    assert "dialog_filters" not in client.calls


# --- прочие ошибки старта: пауза перед выходом, в логе только тип ---

DB_SECRET = "INSERT INTO messages text='секретный текст' password=hunter2"


class BrokenRepo(FakeRepo):
    async def known_chat_sizes(self) -> dict[int, int | None]:
        raise RuntimeError(DB_SECRET)


async def test_db_error_on_start_logs_type_waits_and_exits(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, sleeps = ReadyClient(), Sleeps()

    code = await run(
        settings(tmp_path),
        client_factory=lambda _: client,
        repo_factory=repo_factory(BrokenRepo()),
        sleep=sleeps,
    )

    assert code == 1
    assert RESTART_PAUSE == 300
    assert sleeps.calls == [RESTART_PAUSE]
    assert client.calls[-1] == "disconnect"
    assert "RuntimeError" in caplog.text
    assert "hunter2" not in caplog.text and "секретный" not in caplog.text


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("нет TELEGRAM_API_ID или TELEGRAM_API_HASH: make secrets"),
        PermissionError("session"),
        ValueError("bad session string"),
    ],
)
async def test_bad_credentials_or_session_go_to_need_login(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    sleeps = Sleeps()

    def factory(_: Settings) -> Any:
        raise error

    code = await run(settings(tmp_path), client_factory=factory, sleep=sleeps)

    assert code == 1
    assert sleeps.calls == [NEED_LOGIN_SLEEP]
    assert "нужен вход" in caplog.text


async def test_disconnect_waits_before_exit(tmp_path: Path) -> None:
    client, sleeps = ReadyClient(), Sleeps()

    code = await run(
        settings(tmp_path),
        client_factory=lambda _: client,
        repo_factory=repo_factory(FakeRepo()),
        sleep=sleeps,
    )

    assert code == 1
    assert DISCONNECT_PAUSE == 30
    assert sleeps.calls == [DISCONNECT_PAUSE]
    assert client.calls[-1] == "disconnect"


async def test_get_me_floodwait_uses_injected_sleep(tmp_path: Path) -> None:
    class SlowMe(ReadyClient):
        floods = 1

        async def get_me(self) -> Any:
            if self.floods:
                self.floods -= 1
                raise FloodWaitError(request=None, capture=5)
            return SimpleNamespace(id=1)

    client, sleeps = SlowMe(), Sleeps()

    await run(
        settings(tmp_path),
        client_factory=lambda _: client,
        repo_factory=repo_factory(FakeRepo()),
        sleep=sleeps,
    )

    assert sleeps.calls == [pytest.approx(11.0), DISCONNECT_PAUSE]


async def test_manual_mode_change_refreshes_cache() -> None:
    from fakes import FakeRepo

    from diane.reader.__main__ import watch_loop
    from diane.reader.service import ReaderService
    from diane.reader.types import ChatInfo, ChatKind, ChatMode

    repo = FakeRepo()
    service = ReaderService(repo, self_id=1, max_group_size=50, excluded_ids={777000})
    chat = ChatInfo(
        id=-5, kind=ChatKind.GROUP, title="Г", participants=5, is_bot=False, is_self=False
    )
    await service.sync_chat(chat)
    assert await service.known_mode(-5) is ChatMode.MENTIONS
    # Алекс выключил чат в боте
    repo.chats[-5] = (chat, ChatMode.OFF)
    repo.manual_modes.add(-5)
    repo.chats[777000] = (chat, ChatMode.FULL)
    repo.manual_modes.add(777000)

    ticks = 0

    async def sleep(_: float) -> None:
        nonlocal ticks
        ticks += 1
        if ticks > 1:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await watch_loop(service, repo, 60, sleep=sleep)
    assert await service.known_mode(-5) is ChatMode.OFF
    assert await service.known_mode(777000) is ChatMode.OFF


async def test_watch_loop_survives_db_error(caplog: pytest.LogCaptureFixture) -> None:
    from diane.reader.__main__ import watch_loop
    from diane.reader.service import ReaderService

    class Broken:
        async def modes_changed_since(self, t: object) -> dict[int, object]:
            raise RuntimeError("SELECT ... текст")

    ticks = 0

    async def sleep(_: float) -> None:
        nonlocal ticks
        ticks += 1
        if ticks > 2:
            raise asyncio.CancelledError

    service = ReaderService(Broken(), self_id=1, max_group_size=50)  # type: ignore[arg-type]
    with pytest.raises(asyncio.CancelledError):
        await watch_loop(service, Broken(), 60, sleep=sleep)  # type: ignore[arg-type]
    assert "режимы чатов: RuntimeError" in caplog.text and "текст" not in caplog.text


async def test_heartbeat_only_when_connected() -> None:
    from fakes import FakeRepo

    from diane.reader.__main__ import watch_loop
    from diane.reader.service import ReaderService

    repo = FakeRepo()
    service = ReaderService(repo, self_id=1, max_group_size=50)
    connected = iter([True, False, True])
    ticks = 0

    async def sleep(_: float) -> None:
        nonlocal ticks
        ticks += 1
        if ticks >= 3:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await watch_loop(service, repo, 60, sleep=sleep, is_connected=lambda: next(connected))
    assert [name for name, _ in repo.beats] == ["reader", "reader"]


async def _backfill_order(monkeypatch: pytest.MonkeyPatch, **kw: object) -> list[tuple[str, Any]]:
    from datetime import UTC, datetime

    from fakes import make_settings

    import diane.reader.__main__ as main

    calls: list[tuple[str, Any]] = []

    async def catch_up(*a: Any, **k: Any) -> int:
        calls.append(("catch_up", None))
        return 0

    async def sizes(client: Any, service: Any, chats: list[Any], *a: Any, **k: Any) -> list[Any]:
        return chats

    async def backfill_all(*a: Any, **k: Any) -> None:
        calls.append(("backfill_all", None))

    async def meta_backfill_all(source: Any, repo: Any, dialogs: Any, cfg: Any, *a: Any, **k: Any):  # type: ignore[no-untyped-def]
        calls.append(("meta", (datetime.now(UTC) - cfg.since).days, k.get("excluded")))

    monkeypatch.setattr(main, "catch_up", catch_up)
    monkeypatch.setattr(main, "fill_group_sizes", sizes)
    monkeypatch.setattr(main, "backfill_all", backfill_all)
    monkeypatch.setattr(main, "meta_backfill_all", meta_backfill_all)
    settings = make_settings(**kw)
    await main._run_backfill(SimpleNamespace(), None, FakeRepo(), [], {}, settings, 1)  # type: ignore[arg-type]  # noqa: SLF001
    return calls


async def test_meta_runs_after_history(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = await _backfill_order(monkeypatch)
    assert [c[0] for c in calls] == ["catch_up", "backfill_all", "meta"]
    assert calls[-1][1] == 365
    assert 777000 in calls[-1][2]


async def test_meta_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = await _backfill_order(monkeypatch, meta_backfill_enabled=False)
    assert [c[0] for c in calls] == ["catch_up", "backfill_all"]


class ClientSyncRepo:
    def __init__(self, initial: set[int]) -> None:
        self.client_ids = initial
        self.calls: list[set[int]] = []

    async def sync_client_chats(self, chat_ids: set[int]) -> tuple[int, int]:
        self.calls.append(chat_ids)
        added = len(chat_ids - self.client_ids)
        removed = len(self.client_ids - chat_ids)
        self.client_ids = chat_ids
        return added, removed


async def test_client_folder_loop_syncs_sequentially_and_survives_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import diane.reader.__main__ as main

    repo = ClientSyncRepo({-9})
    responses: list[set[int] | Exception] = [{-1}, RuntimeError(DB_SECRET), {-2}]
    active = 0
    max_active = 0

    async def read_ids(*args: Any, **kwargs: Any) -> set[int]:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0)
        response = responses.pop(0)
        active -= 1
        if isinstance(response, Exception):
            raise response
        return response

    class SleepUntilDone(Sleeps):
        async def __call__(self, seconds: float) -> None:
            await super().__call__(seconds)
            if len(self.calls) == 3:
                raise asyncio.CancelledError

    monkeypatch.setattr(main, "client_folder_chat_ids", read_ids)
    sleeps = SleepUntilDone()
    with pytest.raises(asyncio.CancelledError):
        await main.client_folder_loop(
            SimpleNamespace(), repo, settings=make_settings(), sleep=sleeps
        )

    assert repo.calls == [{-1}, {-2}]
    assert repo.client_ids == {-2}
    assert sleeps.calls == [300.0, 300.0, 300.0]
    assert max_active == 1
    assert "RuntimeError" in caplog.text
    assert DB_SECRET not in caplog.text
