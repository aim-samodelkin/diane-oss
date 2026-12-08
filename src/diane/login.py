"""Вход в Telegram от аккаунта владельца и запись сессии.

    python -m diane.login [--method qr|code] [--force]

- `qr` (по умолчанию): в терминале появляется QR-код. Владелец сканирует его в приложении
  Telegram: Настройки → Устройства → Подключить устройство. Код по SMS не нужен.
- `code`: обычный вход по коду. Печатаем, куда Telegram отправил код (приложение, SMS,
  почта, Fragment), пустой ввод — запросить код повторно.

Сессию, телефон и код не печатаем: на экран идёт только id аккаунта. Процесс reader в
это время должен быть остановлен (одна сессия — один клиент).

Модуль лежит вне `diane.reader`: ему нужен сырой запрос `auth.ResendCode`, а в reader
сырые запросы запрещены тестом «только чтение».
"""

import argparse
import asyncio
import contextlib
import getpass
import io
import os
import sys
from pathlib import Path

import qrcode
from telethon import TelegramClient
from telethon.errors import PasswordHashInvalidError, SessionPasswordNeededError
from telethon.tl import functions, types

from diane.config import Settings, get_settings
from diane.reader.telegram import new_client

QR_ATTEMPTS = 3
PASSWORD_ATTEMPTS = 3

_SENT_TYPES: dict[type, str] = {
    types.auth.SentCodeTypeApp: "в приложение Telegram — служебный чат «Telegram» на любом "
    "устройстве, где ты уже вошёл",
    types.auth.SentCodeTypeSms: "по SMS",
    types.auth.SentCodeTypeSmsWord: "по SMS (слово)",
    types.auth.SentCodeTypeSmsPhrase: "по SMS (фраза)",
    types.auth.SentCodeTypeFirebaseSms: "по SMS",
    types.auth.SentCodeTypeCall: "голосовым звонком",
    types.auth.SentCodeTypeFlashCall: "звонком-сбросом (код — последние цифры номера)",
    types.auth.SentCodeTypeMissedCall: "пропущенным звонком (код — последние цифры номера)",
}

_NEXT_TYPES: dict[type, str] = {
    types.auth.CodeTypeSms: "по SMS",
    types.auth.CodeTypeCall: "звонком",
    types.auth.CodeTypeFlashCall: "звонком-сбросом",
    types.auth.CodeTypeMissedCall: "пропущенным звонком",
    types.auth.CodeTypeFragmentSms: "через Fragment",
}


def describe_sent_code(sent: object) -> str:
    """Человеческое описание, куда Telegram отправил код входа."""
    if isinstance(sent, types.auth.SentCodePaymentRequired):
        return (
            "Telegram требует оплату за SMS с кодом для этого номера. "
            "Войди по QR-коду: make tg-login (без --method code)."
        )
    if isinstance(sent, types.auth.SentCodeSuccess):
        return "Вход выполнен без кода."
    if not isinstance(sent, types.auth.SentCode):
        return f"Telegram ответил {type(sent).__name__}: код не отправлен. Войди по QR-коду."
    t = sent.type
    if isinstance(t, types.auth.SentCodeTypeEmailCode):
        where = f"на почту {t.email_pattern}"
    elif isinstance(t, types.auth.SentCodeTypeFragmentSms):
        where = f"через Fragment: открой {t.url}"
    elif isinstance(t, types.auth.SentCodeTypeSetUpEmailRequired):
        return (
            "Telegram просит сначала привязать почту для входа: в приложении "
            "Настройки → Конфиденциальность → Почта для входа. Или войди по QR-коду."
        )
    else:
        where = _SENT_TYPES.get(type(t), f"способом {type(t).__name__}")
    text = f"Код отправлен {where}."
    if sent.next_type is not None:
        how = _NEXT_TYPES.get(type(sent.next_type), type(sent.next_type).__name__)
        wait = f" через {sent.timeout} с" if sent.timeout else ""
        text += f" Если не пришёл — нажми Enter{wait}, код придёт повторно {how}."
    return text


def qr_ascii(url: str) -> str:
    """QR-код строками из символов блока — для терминала."""
    qr = qrcode.QRCode(border=2)
    qr.add_data(url)
    qr.make(fit=True)
    out = io.StringIO()
    qr.print_ascii(out=out, invert=True)
    return out.getvalue()


def write_session(path: Path, session: str, force: bool) -> None:
    """Пишет строку сессии с правами 600. Без `force` существующий файл не трогает."""
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(session)
            f.flush()
            os.fsync(f.fileno())
        if force:
            os.replace(tmp, path)
        else:
            # link не перезаписывает: если файл уже есть — FileExistsError
            os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _ask(prompt: str) -> str:
    print(prompt, end="", file=sys.stderr, flush=True)
    return input()


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


async def _password(client: TelegramClient) -> None:
    """Пароль 2FA. Неверный — спрашиваем ещё раз, всего до 3 попыток."""
    for attempt in range(1, PASSWORD_ATTEMPTS + 1):
        try:
            await client.sign_in(password=getpass.getpass("Пароль 2FA: "))
            return
        except PasswordHashInvalidError:
            if attempt == PASSWORD_ATTEMPTS:
                raise
            _say(f"Неверный пароль, попытка {attempt + 1} из {PASSWORD_ATTEMPTS}.")


async def _login_qr(client: TelegramClient) -> None:
    qr = await client.qr_login()
    for attempt in range(1, QR_ATTEMPTS + 1):
        _say(qr_ascii(qr.url))
        _say(
            "Отсканируй QR-код в Telegram на телефоне: Настройки → Устройства → "
            f"Подключить устройство. Код действует до {qr.expires:%H:%M:%S} UTC "
            f"(попытка {attempt} из {QR_ATTEMPTS})."
        )
        try:
            await qr.wait()
            return
        except SessionPasswordNeededError:
            await _password(client)
            return
        except TimeoutError:
            if attempt == QR_ATTEMPTS:
                raise
            await qr.recreate()


async def _login_code(client: TelegramClient) -> int:
    """Вход по коду. 0 — вход выполнен, 1 — Telegram код не отправил (совет напечатан).

    Код запрашиваем сырым auth.SendCode, а не send_code_request: Telethon на
    SentCodeSuccess бросает RuntimeError, а на SentCodePaymentRequired падает с
    AttributeError. Здесь каждый ответ разбираем сами.
    """
    phone = _ask("Телефон (+7…): ").strip()
    sent = await client(
        functions.auth.SendCodeRequest(
            phone_number=phone,
            api_id=client.api_id,
            api_hash=client.api_hash,
            settings=types.CodeSettings(),
        )
    )
    while True:
        _say(describe_sent_code(sent))
        if isinstance(sent, types.auth.SentCodeSuccess):
            return 0
        if not isinstance(sent, types.auth.SentCode):
            return 1  # оплата за SMS и прочее: код не придёт, совет уже напечатан
        code = _ask("Код (Enter — запросить повторно): ").strip()
        if code:
            break
        sent = await client(
            functions.auth.ResendCodeRequest(
                phone_number=phone, phone_code_hash=sent.phone_code_hash
            )
        )
    try:
        await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
    except SessionPasswordNeededError:
        await _password(client)
    return 0


async def _login(settings: Settings, path: Path, force: bool, method: str) -> int:
    client = new_client(settings, "")
    await client.connect()
    try:
        # Telethon при входе может печатать имя аккаунта в stdout — глушим, печатаем только id.
        with contextlib.redirect_stdout(io.StringIO()):
            if method == "qr":
                await _login_qr(client)
            elif (code := await _login_code(client)) != 0:
                return code
        me = await client.get_me()
        if settings.owner_telegram_id is not None and me.id != settings.owner_telegram_id:
            _say("Аккаунт сессии не совпадает с OWNER_TELEGRAM_ID. Сессия не записана.")
            return 1
        write_session(path, client.session.save(), force=force)
    finally:
        await client.disconnect()
    print(f"Вход выполнен: аккаунт id={me.id}. Сессия записана в {path} (права 600).")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m diane.login",
        description="Вход в Telegram от аккаунта владельца, запись сессии Telethon.",
    )
    parser.add_argument("--method", choices=["qr", "code"], default="qr", help="способ входа")
    parser.add_argument("--force", action="store_true", help="перезаписать существующую сессию")
    args = parser.parse_args(argv)
    settings = get_settings()
    path = settings.telegram_session_file
    if path.exists() and not args.force:
        print(f"Сессия уже есть: {path}. Новый вход — с флагом --force.", file=sys.stderr)
        return 2
    return asyncio.run(_login(settings, path, args.force, args.method))


if __name__ == "__main__":
    sys.exit(main())
