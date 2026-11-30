"""Engine y sesión asíncronos (SQLAlchemy 2.0)."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings
from app.db.base import Base


def make_engine(settings: Settings) -> AsyncEngine:
    url = settings.database_url
    if url.startswith("postgresql"):
        engine = create_async_engine(
            url,
            pool_size=5,
            max_overflow=5,
            pool_pre_ping=True,
            pool_recycle=1800,
            echo=False,
        )
    else:
        # SQLite (desarrollo/pruebas): un solo proceso, sin pool de conexiones pesado
        engine = create_async_engine(url, echo=False)
    return engine


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def ensure_schema(engine: AsyncEngine, settings: Settings) -> None:
    """En desarrollo crea el esquema directamente; en producción exige migraciones
    de Alembic (ejecutadas por el entrypoint de Docker) y solo verifica conexión."""
    from sqlalchemy import text

    async with engine.begin() as conn:
        await conn.execute(text("SELECT 1"))
    if not settings.is_production:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
