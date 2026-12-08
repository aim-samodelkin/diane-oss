import os
import subprocess
import sys

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="нужен TEST_DATABASE_URL"),
]


async def test_upgrade_creates_vector_extension() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        env={**os.environ, "DATABASE_URL": url},
    )
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            names = set((await conn.execute(text("SELECT extname FROM pg_extension"))).scalars())
    finally:
        await engine.dispose()
    assert "vector" in names


async def test_chats_is_client_default_false() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        env={**os.environ, "DATABASE_URL": url},
    )
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT column_default, is_nullable FROM information_schema.columns"
                        " WHERE table_name = 'chats' AND column_name = 'is_client'"
                    )
                )
            ).one()
    finally:
        await engine.dispose()
    assert row == ("false", "NO")


async def test_message_meta_has_no_text_column() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        env={**os.environ, "DATABASE_URL": url},
    )
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            cols = set(
                (
                    await conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns"
                            " WHERE table_name = 'message_meta'"
                        )
                    )
                ).scalars()
            )
    finally:
        await engine.dispose()
    assert cols == {"chat_id", "message_id", "date", "is_outgoing"}


async def test_search_schema() -> None:
    # 0008: векторы с HNSW, источник и напоминание пункта, отзыв «плохой черновик»
    url = os.environ["TEST_DATABASE_URL"]
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        env={**os.environ, "DATABASE_URL": url},
    )
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            indexes = {
                r[0]: r[1]
                for r in await conn.execute(
                    text(
                        "SELECT indexname, indexdef FROM pg_indexes"
                        " WHERE tablename IN ('episode_embeddings', 'message_embeddings', 'items')"
                    )
                )
            }
            cols = {
                r[0]: (r[1], r[2])
                for r in await conn.execute(
                    text(
                        "SELECT column_name, column_default, is_nullable"
                        " FROM information_schema.columns WHERE table_name = 'items'"
                    )
                )
            }
            checks = {
                r[0]: r[1]
                for r in await conn.execute(
                    text(
                        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
                        " WHERE conname IN ('feedback_kind_check', 'items_source_check')"
                    )
                )
            }
            dim = (
                await conn.execute(
                    text(
                        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute"
                        " WHERE attrelid = 'message_embeddings'::regclass"
                        " AND attname = 'embedding'"
                    )
                )
            ).scalar()
    finally:
        await engine.dispose()
    hnsw = [d for d in indexes.values() if "hnsw" in d]
    assert len(hnsw) == 2
    assert all("vector_cosine_ops" in d for d in hnsw)
    assert dim == "vector(384)"
    assert cols["source"] == ("'analysis'::text", "NO")
    assert cols["remind_at"][1] == "YES"
    assert cols["reminded_at"][1] == "YES"
    assert "bad_draft" in checks["feedback_kind_check"]
    # виды сигналов из 0006 не потеряны
    assert "not_important" in checks["feedback_kind_check"]
    assert "forward" in checks["items_source_check"]
    assert any("remind_at" in d and "reminded_at IS NULL" in d for d in indexes.values())
