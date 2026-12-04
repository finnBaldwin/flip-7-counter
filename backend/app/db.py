"""Manage the async PostgreSQL connection pool and hand each http request its own db session"""

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

# pool_pre_ping drops stale connections after a Postgres restart
engine = create_async_engine(settings.database_url, pool_pre_ping=True)
# expire_on_commit=False avoids implicit lazy-loads in async sessions
async_session_factory = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async database session for a single FastAPI request.

    :returns: An open ``AsyncSession`` closed automatically after the request.
    """
    async with async_session_factory() as session:
        yield session