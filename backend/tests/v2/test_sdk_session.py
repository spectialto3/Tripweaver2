from agents.extensions.memory.sqlalchemy_session import SQLAlchemySession
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import create_async_engine

from app.persistence.session_schema import session_metadata


async def test_sdk_session_schema_survives_reopen_and_isolates_trips(tmp_path):
    path = tmp_path / "sessions.db"
    sync_engine = create_engine(f"sqlite:///{path.as_posix()}")
    session_metadata().create_all(sync_engine)
    sync_engine.dispose()
    engine = create_async_engine(f"sqlite+aiosqlite:///{path.as_posix()}")
    try:
        first = SQLAlchemySession("trip:first", engine=engine, create_tables=False)
        message = {"role": "user", "content": "第二天少安排两个景点"}
        await first.add_items([message])
        reopened = SQLAlchemySession("trip:first", engine=engine, create_tables=False)
        assert await reopened.get_items() == [message]
        other_trip = SQLAlchemySession("trip:other", engine=engine, create_tables=False)
        assert await other_trip.get_items() == []
    finally:
        await engine.dispose()
