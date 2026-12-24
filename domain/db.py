from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool

if TYPE_CHECKING:
    from config.settings import Settings


class DomainBase(DeclarativeBase):
    """业务层（domain/）独立 ORM 声明基类，与核心 core.checkpoint.Base 隔离。"""


def ensure_sqlite_parent_dir(database_url: str) -> None:
    """确保 SQLite 数据库文件父目录存在（兼容 :memory: 与 PostgreSQL URL）。"""
    url = make_url(database_url)
    if not url.drivername.startswith("sqlite"):
        return
    db_path = url.database
    if not db_path or db_path == ":memory:":
        return
    Path(db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def build_domain_engine(database_url: str) -> AsyncEngine:
    """根据统一异步连接串构建业务专属 AsyncEngine（兼容 SQLite 与 PostgreSQL）。"""
    ensure_sqlite_parent_dir(database_url)
    url = make_url(database_url)
    if url.drivername.startswith("sqlite"):
        kwargs: dict[str, object] = {"connect_args": {"check_same_thread": False}}
        if not url.database or url.database == ":memory:":
            kwargs["poolclass"] = StaticPool
        engine = create_async_engine(database_url, **kwargs)

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_conn: object, _connection_record: object) -> None:
            cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return engine

    return create_async_engine(database_url, pool_pre_ping=True)


@dataclass
class DomainDBResources:
    """业务数据库连接池与会话工厂容器（由应用 lifespan 创建与回收）。"""

    database_url: str
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]

    async def create_tables_for_tests(self) -> None:
        """仅限单测/临时 SQLite 环境使用；生产必须通过 Alembic 迁移。"""
        import domain.business.models  # noqa: F401
        import domain.knowledge.models  # noqa: F401
        import domain.metrics.models  # noqa: F401
        import domain.reports.models  # noqa: F401

        async with self.engine.begin() as conn:
            await conn.run_sync(DomainBase.metadata.create_all)

    async def dispose(self) -> None:
        await self.engine.dispose()


def create_domain_db_resources(
    settings: Settings,
    *,
    database_url: str | None = None,
) -> DomainDBResources:
    resolved_url = (database_url or settings.resolved_database_url).strip()
    engine = build_domain_engine(resolved_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    return DomainDBResources(
        database_url=resolved_url,
        engine=engine,
        session_factory=session_factory,
    )
