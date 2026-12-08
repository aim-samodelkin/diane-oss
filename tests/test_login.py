import stat
from pathlib import Path

import pytest

from diane.login import describe_sent_code, qr_ascii, write_session

FAKE_SESSION = "1FAKEsessionSTRINGnotREAL=="


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_write_session_sets_600(tmp_path: Path) -> None:
    path = tmp_path / "telethon.session"
    write_session(path, FAKE_SESSION, force=False)
    assert path.read_text() == FAKE_SESSION
    assert _mode(path) == 0o600


def test_write_session_refuses_overwrite(tmp_path: Path) -> None:
    path = tmp_path / "telethon.session"
    path.write_text("old")
    with pytest.raises(FileExistsError):
        write_session(path, FAKE_SESSION, force=False)
    assert path.read_text() == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["telethon.session"]  # временных файлов нет


def test_write_session_force_overwrites_and_fixes_mode(tmp_path: Path) -> None:
    path = tmp_path / "telethon.session"
    path.write_text("old")
    path.chmod(0o644)
    write_session(path, FAKE_SESSION, force=True)
    assert path.read_text() == FAKE_SESSION
    assert _mode(path) == 0o600


def test_login_refuses_existing_session_before_asking_phone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from diane import login

    path = tmp_path / "telethon.session"
    path.write_text(FAKE_SESSION)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
    monkeypatch.setenv("TELEGRAM_SESSION_FILE", str(path))
    login.get_settings.cache_clear()

    def no_login(*args: object) -> None:
        raise AssertionError("вход не должен начинаться")

    monkeypatch.setattr(login, "_login", no_login)
    try:
        assert login.main([]) == 2
    finally:
        login.get_settings.cache_clear()
    out = capsys.readouterr()
    assert "--force" in out.err
    assert FAKE_SESSION not in out.out + out.err


# --- куда Telegram отправил код -------------------------------------------------------
from telethon.tl import types  # noqa: E402


def _sent(t: object, next_type: object | None = None) -> types.auth.SentCode:
    return types.auth.SentCode(type=t, phone_code_hash="h", next_type=next_type, timeout=60)


def test_describe_app_code_points_to_telegram_chat() -> None:
    text = describe_sent_code(_sent(types.auth.SentCodeTypeApp(length=5)))
    assert "приложение Telegram" in text


def test_describe_sms() -> None:
    assert "SMS" in describe_sent_code(_sent(types.auth.SentCodeTypeSms(length=5)))


def test_describe_email_shows_pattern() -> None:
    t = types.auth.SentCodeTypeEmailCode(email_pattern="s***@ya.ru", length=6)
    assert "s***@ya.ru" in describe_sent_code(_sent(t))


def test_describe_fragment_shows_url() -> None:
    t = types.auth.SentCodeTypeFragmentSms(url="https://fragment.com/login/x", length=5)
    assert "https://fragment.com/login/x" in describe_sent_code(_sent(t))


def test_describe_setup_email_required() -> None:
    t = types.auth.SentCodeTypeSetUpEmailRequired()
    assert "почт" in describe_sent_code(_sent(t))


def test_describe_payment_required() -> None:
    sent = types.auth.SentCodePaymentRequired(
        store_product="p",
        phone_code_hash="h",
        support_email_address="a@b.c",
        support_email_subject="s",
        premium_days=0,
        currency="USD",
        amount=100,
    )
    assert "оплат" in describe_sent_code(sent)


def test_describe_mentions_next_type() -> None:
    sent = _sent(types.auth.SentCodeTypeApp(length=5), next_type=types.auth.CodeTypeSms())
    assert "повторно" in describe_sent_code(sent) and "SMS" in describe_sent_code(sent)


def test_qr_ascii_renders_block_of_lines() -> None:
    art = qr_ascii("tg://login?token=AAAA")
    lines = art.splitlines()
    assert len(lines) > 10
    assert len({len(line) for line in lines if line}) == 1  # квадрат: строки одной ширины


# --- вход по коду: ответы без кода, оплата, неверный пароль ------------------------------
import ast  # noqa: E402
from typing import Any  # noqa: E402

from telethon.errors import PasswordHashInvalidError, SessionPasswordNeededError  # noqa: E402
from telethon.tl import functions  # noqa: E402

from diane import login  # noqa: E402


def _payment() -> types.auth.SentCodePaymentRequired:
    return types.auth.SentCodePaymentRequired(
        store_product="p",
        phone_code_hash="h",
        support_email_address="a@b.c",
        support_email_subject="s",
        premium_days=0,
        currency="USD",
        amount=100,
    )


class LoginClient:
    """Отвечает на SendCode/ResendCode по очереди; sign_in пишет аргументы."""

    api_id = 1
    api_hash = "fake-hash"

    def __init__(self, answers: list[object], sign_in_errors: list[Exception] | None = None):
        self.answers = answers
        self.requests: list[object] = []
        self.sign_ins: list[dict[str, Any]] = []
        self.sign_in_errors = sign_in_errors or []

    async def __call__(self, request: object) -> object:
        self.requests.append(request)
        return self.answers.pop(0)

    async def sign_in(self, **kwargs: Any) -> None:
        self.sign_ins.append(kwargs)
        if self.sign_in_errors:
            raise self.sign_in_errors.pop(0)


def _inputs(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> list[str]:
    asked: list[str] = []

    def fake_ask(prompt: str) -> str:
        asked.append(prompt)
        return answers.pop(0)

    monkeypatch.setattr(login, "_ask", fake_ask)
    return asked


async def test_login_code_success_without_code(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _inputs(monkeypatch, ["+70000000000"])
    client = LoginClient([types.auth.SentCodeSuccess(authorization=None)])  # type: ignore[arg-type]

    assert await login._login_code(client) == 0  # type: ignore[arg-type]  # noqa: SLF001

    assert len(asked) == 1  # только телефон, код не спрашиваем
    assert client.sign_ins == []
    assert isinstance(client.requests[0], functions.auth.SendCodeRequest)


async def test_login_code_payment_required_fails_with_advice(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _inputs(monkeypatch, ["+70000000000"])
    client = LoginClient([_payment()])

    assert await login._login_code(client) != 0  # type: ignore[arg-type]  # noqa: SLF001

    assert "QR" in capsys.readouterr().err
    assert client.sign_ins == []


async def test_login_code_payment_required_on_resend(monkeypatch: pytest.MonkeyPatch) -> None:
    _inputs(monkeypatch, ["+70000000000", ""])
    client = LoginClient([_sent(types.auth.SentCodeTypeApp(length=5)), _payment()])

    assert await login._login_code(client) != 0  # type: ignore[arg-type]  # noqa: SLF001

    assert isinstance(client.requests[1], functions.auth.ResendCodeRequest)
    assert client.sign_ins == []


async def test_login_code_signs_in_with_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    _inputs(monkeypatch, ["+70000000000", "12345"])
    client = LoginClient([_sent(types.auth.SentCodeTypeApp(length=5))])

    assert await login._login_code(client) == 0  # type: ignore[arg-type]  # noqa: SLF001

    assert client.sign_ins == [{"phone": "+70000000000", "code": "12345", "phone_code_hash": "h"}]


async def test_wrong_2fa_password_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    _inputs(monkeypatch, ["+70000000000", "12345"])
    passwords = ["bad1", "bad2", "good"]
    monkeypatch.setattr(login.getpass, "getpass", lambda prompt: passwords.pop(0))
    wrong = PasswordHashInvalidError(request=None)
    client = LoginClient(
        [_sent(types.auth.SentCodeTypeApp(length=5))],
        sign_in_errors=[SessionPasswordNeededError(request=None), wrong, wrong],
    )

    assert await login._login_code(client) == 0  # type: ignore[arg-type]  # noqa: SLF001

    assert [k.get("password") for k in client.sign_ins[1:]] == ["bad1", "bad2", "good"]


async def test_wrong_2fa_password_three_times_gives_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(login.getpass, "getpass", lambda prompt: "bad")
    client = LoginClient([], sign_in_errors=[PasswordHashInvalidError(request=None)] * 3)

    with pytest.raises(PasswordHashInvalidError):
        await login._password(client)  # type: ignore[arg-type]  # noqa: SLF001

    assert len(client.sign_ins) == 3


def test_login_uses_only_auth_functions() -> None:
    # login.py лежит вне reader и делает сырые запросы, но только для входа: functions.auth.*
    tree = ast.parse(Path(login.__file__).read_text())
    used = set()
    for node in ast.walk(tree):
        is_attr = isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
        if is_attr and node.value.id == "functions":  # type: ignore[attr-defined]
            used.add(node.attr)  # type: ignore[attr-defined]
        if isinstance(node, ast.ImportFrom) and node.module and ".functions." in node.module:
            used.add(node.module.rsplit(".", 1)[-1])
    assert used == {"auth"}
