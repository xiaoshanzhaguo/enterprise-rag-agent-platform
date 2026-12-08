"""Standalone catalog router assembly for migration tests."""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
from backend.modules.knowledge_bases.router import router


def create_catalog_pilot(settings: PostgresSettings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_engine(settings or PostgresSettings())
        try:
            app.state.postgres_sessions = create_session_factory(engine)
            yield
        finally:
            await engine.dispose()

    app = FastAPI(lifespan=lifespan)
    app.include_router(router)
    return app
