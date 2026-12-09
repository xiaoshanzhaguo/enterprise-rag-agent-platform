"""组装 PostgreSQL 应用并管理数据库连接池。"""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.api.workspace_auth import current_user
from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
from backend.modules.conversations.router import router as conversations
from backend.modules.knowledge_bases.router import router as knowledge_bases
from backend.modules.workspace.router import current_postgres_user, router as workspace


def create_postgres_app(settings: PostgresSettings, *, rag_runtime=None, mount_tickets=False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_engine(settings)
        try:
            app.state.postgres_sessions = create_session_factory(engine)
            yield
        finally:
            await engine.dispose()

    app = FastAPI(lifespan=lifespan)
    app.dependency_overrides[current_user] = current_postgres_user
    app.include_router(knowledge_bases)
    app.include_router(workspace)
    app.include_router(conversations)
    if mount_tickets:
        from backend.modules.tickets.router import router as tickets

        app.include_router(tickets)
    if rag_runtime is not None:
        from backend.modules.documents.router import create_rag_router

        app.include_router(create_rag_router(rag_runtime))
    return app
