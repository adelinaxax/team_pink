from __future__ import annotations

from collections.abc import AsyncIterator
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import HTTPException
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


class DatabaseConfigurationError(RuntimeError):
    pass


def _get_database_url() -> URL:
    raw_url = os.environ.get("DATABASE_URL")
    if not raw_url:
        raise DatabaseConfigurationError("DATABASE_URL is not configured")

    try:
        url = make_url(raw_url)
    except (TypeError, ValueError) as exc:
        raise DatabaseConfigurationError("DATABASE_URL is invalid") from exc

    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    elif url.drivername != "postgresql+psycopg":
        raise DatabaseConfigurationError(
            "DATABASE_URL must use PostgreSQL with the psycopg driver"
        )

    query = dict(url.query)
    query["sslmode"] = "require"
    return url.set(query=query)


def _get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _engine, _session_factory

    if _session_factory is None:
        url = _get_database_url()
        _engine = create_async_engine(
            url,
            connect_args={"connect_timeout": 60},
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
            pool_timeout=30,
            pool_recycle=1800,
        )
        _session_factory = async_sessionmaker(_engine, expire_on_commit=False)

    return _session_factory


async def get_session() -> AsyncIterator[AsyncSession]:
    try:
        session_factory = _get_session_factory()
    except DatabaseConfigurationError as exc:
        raise HTTPException(
            status_code=503,
            detail="База данных не настроена",
        ) from exc

    async with session_factory() as session:
        yield session


async def dispose_engine() -> None:
    global _engine, _session_factory

    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
