from diane.db import check_db, create_engine


async def test_check_db_returns_false_when_unreachable() -> None:
    # порт 1 закрыт: соединение не установится, исключение наружу не выходит
    engine = create_engine("postgresql+asyncpg://u:p@127.0.0.1:1/x")
    try:
        assert await check_db(engine) is False
    finally:
        await engine.dispose()


async def test_engine_hides_statement_parameters() -> None:
    # в тексте ошибки SQLAlchemy иначе есть [parameters: ...] с текстами сообщений
    engine = create_engine("postgresql+asyncpg://u:p@127.0.0.1:1/x")
    try:
        assert engine.sync_engine.hide_parameters is True
    finally:
        await engine.dispose()
