import io
import logging

from diane.logs import RedactTokens, redact

TOKEN = "123456:AAE-fake_Token-for-tests"


def test_redact() -> None:
    url = f"https://api.telegram.org/bot{TOKEN}/getUpdates"
    assert redact(url) == "https://api.telegram.org/bot<token>/getUpdates"
    assert redact("ничего") == "ничего"


def test_filter_cleans_args_and_traceback() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactTokens())
    log = logging.getLogger("test_logs")
    log.addHandler(handler)
    log.propagate = False
    try:
        log.error("Failed to fetch updates - %s: %s", "Err", f"url='/bot{TOKEN}/getUpdates'")
        try:
            raise RuntimeError(f"bot{TOKEN}")
        except RuntimeError:
            log.exception("сбой")
    finally:
        log.removeHandler(handler)
    out = stream.getvalue()
    assert TOKEN not in out
    assert "bot<token>" in out and "RuntimeError" in out


def test_redact_agent_token() -> None:
    token = "dia_" + "x" * 43
    assert redact(f"Authorization: Bearer {token}") == "Authorization: Bearer dia_<token>"
    assert redact("dia_short") == "dia_short"
