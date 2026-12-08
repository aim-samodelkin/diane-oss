import pytest
import pytest_asyncio
from dbhelpers import NOW, sql

from diane.api.tokens import token_hash
from diane.storage.repo import Repo
from diane.storage.tokens import TokenExists, TokensRepo

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def tokens(repo: Repo) -> TokensRepo:
    return TokensRepo(repo._sf)  # noqa: SLF001


async def test_create_stores_hash_only(repo: Repo, tokens: TokensRepo) -> None:
    token = await tokens.create("hermes")
    rows = await sql(repo, "SELECT name, token_hash, scope FROM api_tokens")
    assert rows == [("hermes", token_hash(token), "read")]
    dump = str(await sql(repo, "SELECT * FROM api_tokens"))
    assert token not in dump


async def test_check_marks_last_used(repo: Repo, tokens: TokensRepo) -> None:
    token = await tokens.create("hermes")
    info = await tokens.check(token_hash(token), NOW)
    assert info is not None and info.name == "hermes" and info.scope == "read"
    assert info.last_used_at == NOW
    assert await tokens.check(token_hash("dia_other"), NOW) is None


async def test_revoked_token_rejected(tokens: TokensRepo) -> None:
    token = await tokens.create("hermes")
    assert await tokens.revoke("hermes") is True
    assert await tokens.revoke("hermes") is False
    assert await tokens.check(token_hash(token), NOW) is None
    [info] = await tokens.list()
    assert info.revoked_at is not None


async def test_name_taken(tokens: TokensRepo) -> None:
    await tokens.create("hermes")
    with pytest.raises(TokenExists):
        await tokens.create("hermes")


async def test_revoked_name_cannot_be_reused(tokens: TokensRepo) -> None:
    await tokens.create("hermes")
    await tokens.revoke("hermes")
    with pytest.raises(TokenExists):
        await tokens.create("hermes")


async def test_log_request(repo: Repo, tokens: TokensRepo) -> None:
    token = await tokens.create("hermes")
    info = await tokens.check(token_hash(token), NOW)
    assert info is not None
    await tokens.log_request(info.id, "GET", "/api/v1/agent/items/{item_id}", 200, 12)
    rows = await sql(repo, "SELECT method, route, status, duration_ms FROM api_requests")
    assert rows == [("GET", "/api/v1/agent/items/{item_id}", 200, 12)]


async def test_list_sorted_by_created(tokens: TokensRepo) -> None:
    await tokens.create("b")
    await tokens.create("a")
    assert [t.name for t in await tokens.list()] == ["b", "a"]
