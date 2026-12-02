"""Async SQLAlchemy engine and session management for SQLite and Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncAttrs,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool

from .config import get_settings


class Base(AsyncAttrs, DeclarativeBase):
    """Base declarative class for all ORM models."""


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_configured_url: str | None = None


def normalize_database_url(database_url: str) -> tuple[str, dict[str, Any]]:
    """Normalize SQLite/Postgres URLs and translate asyncpg SSL query parameters."""
    url = database_url.strip()
    connect_args: dict[str, Any] = {}

    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]

    if url.startswith("sqlite"):
        if ":memory:" in url:
            connect_args["check_same_thread"] = False
        else:
            connect_args["check_same_thread"] = False
            connect_args["timeout"] = 30
            # Ensure parent directory exists for file-backed SQLite DBs
            raw_path = url.split(":///", 1)[-1] if ":///" in url else ""
            raw_path = raw_path.split("?", 1)[0]
            if raw_path and raw_path != ":memory:":
                db_path = Path(raw_path)
                db_path.parent.mkdir(parents=True, exist_ok=True)
        return url, connect_args

    if url.startswith("postgresql+asyncpg://"):
        parsed = urlparse(url)
        query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))
        sslmode = query_items.pop("sslmode", None)
        if sslmode:
            mode = sslmode.lower()
            if mode in {"require", "prefer", "allow"}:
                connect_args["ssl"] = "require"
            elif mode in {"verify-ca", "verify-full"}:
                connect_args["ssl"] = True
            elif mode == "disable":
                connect_args["ssl"] = False
        new_query = urlencode(query_items)
        url = urlunparse(parsed._replace(query=new_query))

    return url, connect_args


def _attach_sqlite_pragmas(engine: AsyncEngine) -> None:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=5000")
        finally:
            cursor.close()


def configure_database(database_url: str | None = None) -> AsyncEngine:
    """Create and register the async SQLAlchemy engine and session maker."""
    global _engine, _session_factory, _configured_url
    target_url = database_url or get_settings().database_url
    normalized_url, connect_args = normalize_database_url(target_url)

    engine_kwargs: dict[str, Any] = {
        "echo": False,
        "connect_args": connect_args,
    }
    if normalized_url.startswith("sqlite"):
        if ":memory:" in normalized_url:
            engine_kwargs["poolclass"] = StaticPool
    else:
        engine_kwargs["pool_pre_ping"] = True
        engine_kwargs["pool_size"] = 10
        engine_kwargs["max_overflow"] = 20

    engine = create_async_engine(normalized_url, **engine_kwargs)
    if normalized_url.startswith("sqlite"):
        _attach_sqlite_pragmas(engine)

    _engine = engine
    _configured_url = target_url
    _session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return engine


def get_engine() -> AsyncEngine:
    """Return active AsyncEngine, configuring from settings if needed."""
    global _engine
    if _engine is None:
        return configure_database()
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return active async session maker."""
    global _session_factory
    if _session_factory is None:
        configure_database()
    if _session_factory is None:
        raise RuntimeError("Database session factory failed to initialize.")
    return _session_factory


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a scoped AsyncSession."""
    session_factory = get_session_factory()
    async with session_factory() as session:
        yield session


async def init_db() -> None:
    """Create database tables if they do not exist yet."""
    from . import models  # noqa: F401  # ensure all models register with Base.metadata

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def close_db() -> None:
    """Dispose the active engine cleanly on shutdown or test teardown."""
    global _engine, _session_factory, _configured_url
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None
    _configured_url = None
