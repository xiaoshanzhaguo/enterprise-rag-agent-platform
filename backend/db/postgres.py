"""Async PostgreSQL sessions for the isolated migration application."""
from collections.abc import AsyncIterator

from fastapi import Request
from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase

# 提供访问数据库的基础部件
class PostgresSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix='RAG_MIGRATION_PG_', hide_input_in_errors=True)

    url: SecretStr

    @field_validator('url')
    @classmethod
    def require_async_postgres(cls, value: SecretStr) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
        except ArgumentError:
            raise ValueError('Invalid PostgreSQL connection URL') from None
        if url.drivername != 'postgresql+asyncpg' or not url.database:
            raise ValueError('Use postgresql+asyncpg with an explicit database')
        return value


class Base(DeclarativeBase):
    pass

# 它定义如何创建 Engine、SessionFactory，以及 FastAPI 如何为一次请求提供 Session。
# 业务模块共用这套连接管理，迁移表结构则通过 Alembic 命令单独执行。
def create_engine(settings: PostgresSettings):
    return create_async_engine(
        settings.url.get_secret_value(), pool_pre_ping=True, hide_parameters=True,
        connect_args={'timeout': 5, 'command_timeout': 30},
    )


def create_session_factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


# 请求到达后，db/postgres.py 的 get_postgres_session() 调用工厂，yield 出一个 Session。
async def get_postgres_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.postgres_sessions() as session:
        yield session
