import pytest

from diane.api import tokens
from diane.api.tokens import PREFIX, new_token, token_hash


def test_new_token_shape() -> None:
    a, b = new_token(), new_token()
    assert a.startswith(PREFIX) and PREFIX == "dia_"
    assert len(a) >= 40
    assert a != b


def test_token_hash_is_sha256_hex() -> None:
    t = new_token()
    h = token_hash(t)
    assert h == token_hash(t)
    assert len(h) == 64 and all(c in "0123456789abcdef" for c in h)
    assert t not in h and t[len(PREFIX) :] not in h


class FakeRepo:
    def __init__(self) -> None:
        self.created: list[str] = []
        self.revoked: list[str] = []

    async def create(self, name: str) -> str:
        self.created.append(name)
        return "dia_secret"

    async def list(self) -> list[object]:
        return []

    async def revoke(self, name: str) -> bool:
        self.revoked.append(name)
        return name == "hermes"


async def test_cli_create_prints_only_token(capsys: pytest.CaptureFixture[str]) -> None:
    repo = FakeRepo()
    assert await tokens.run(["create", "hermes"], repo) == 0
    out, err = capsys.readouterr()
    assert out == "dia_secret\n"
    assert "hermes" in err and "dia_secret" not in err
    assert repo.created == ["hermes"]


async def test_cli_revoke(capsys: pytest.CaptureFixture[str]) -> None:
    repo = FakeRepo()
    assert await tokens.run(["revoke", "hermes"], repo) == 0
    assert await tokens.run(["revoke", "nobody"], repo) == 1
    out, _ = capsys.readouterr()
    assert out == ""


@pytest.mark.parametrize("name", ["", "a b", "x" * 65, "имя"])
async def test_cli_rejects_bad_name(name: str) -> None:
    repo = FakeRepo()
    with pytest.raises(SystemExit):
        await tokens.run(["create", name], repo)
    assert repo.created == []
