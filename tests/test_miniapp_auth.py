from datetime import timedelta
from urllib.parse import parse_qsl, urlencode

import pytest
from apifakes import NOW, OWNER, TOKEN, init_data

from diane.miniapp.auth import InitDataError, check_init_data

AGE = timedelta(hours=24)


def _reason(data: str) -> str:
    with pytest.raises(InitDataError) as e:
        check_init_data(data, TOKEN, OWNER, NOW, AGE)
    return e.value.reason


def test_accepts_owner() -> None:
    assert check_init_data(init_data(), TOKEN, OWNER, NOW, AGE) == OWNER


def test_rejects_other_user() -> None:
    assert _reason(init_data(uid=999)) == "not_owner"


def test_rejects_tampered_field() -> None:
    fields = dict(parse_qsl(init_data(uid=999)))
    fields["user"] = fields["user"].replace("999", str(OWNER))
    assert _reason(urlencode(fields)) == "bad_hash"


def test_rejects_other_token() -> None:
    assert _reason(init_data(bot_token="123456:other")) == "bad_hash"


def test_rejects_expired() -> None:
    assert _reason(init_data(auth=NOW - timedelta(hours=25))) == "expired"


def test_rejects_future_auth_date() -> None:
    assert _reason(init_data(auth=NOW + timedelta(minutes=10))) == "expired"


def test_small_clock_skew_is_ok() -> None:
    assert check_init_data(init_data(auth=NOW + timedelta(seconds=30)), TOKEN, OWNER, NOW, AGE)


@pytest.mark.parametrize(
    ("data", "reason"),
    [("", "missing"), ("abc", "malformed"), ("hash=", "malformed"), ("a=1&b=2", "missing")],
)
def test_rejects_garbage(data: str, reason: str) -> None:
    assert _reason(data) == reason


def test_rejects_user_not_json() -> None:
    from apifakes import sign_init_data

    data = sign_init_data({"auth_date": str(int(NOW.timestamp())), "user": "not-json"})
    assert _reason(data) == "malformed"


def test_signature_field_is_part_of_check_string() -> None:
    assert check_init_data(init_data(signature="abc"), TOKEN, OWNER, NOW, AGE) == OWNER


def test_error_text_has_no_init_data() -> None:
    data = init_data(uid=999)
    with pytest.raises(InitDataError) as e:
        check_init_data(data, TOKEN, OWNER, NOW, AGE)
    assert str(e.value) == "not_owner"
