from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


@dataclass(frozen=True, slots=True)
class DatabaseOptions:
    url: str = field(repr=False)
    pool_size: int = 5
    max_overflow: int = 5
    pool_timeout_seconds: float = 10.0
    pool_recycle_seconds: int = 1_800


def build_async_engine(options: DatabaseOptions) -> AsyncEngine:
    """Build one application-lifecycle engine with a bounded, health-checked pool."""

    return create_async_engine(
        options.url,
        pool_size=options.pool_size,
        max_overflow=options.max_overflow,
        pool_timeout=options.pool_timeout_seconds,
        pool_recycle=options.pool_recycle_seconds,
        pool_pre_ping=True,
    )


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create factories for short-lived sessions owned by repository calls."""

    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
