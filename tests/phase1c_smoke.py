"""本机验收入口：真实 PostgreSQL 与 Milvus Lite，模型使用固定测试数据。"""
from contextlib import asynccontextmanager
import os
from pathlib import Path
from uuid import uuid4

from sqlalchemy.engine import make_url

from backend.db.postgres import PostgresSettings
from backend.dev_app import fixture_answer
from backend.modules.documents.router import Runtime
from backend.rag.milvus_adapter import EmbeddingProfile, MilvusChunkStore
from backend.postgres_app import create_postgres_app


def create_phase1c_smoke_app():
    from pymilvus import MilvusClient

    settings = PostgresSettings(url=os.environ['RAG_MIGRATION_TEST_PG_URL'])
    url = make_url(settings.url.get_secret_value())
    if url.host not in ('127.0.0.1', 'localhost') or url.database != 'rag_migration_tests':
        raise ValueError('试点只允许使用独立的本机 PostgreSQL 测试库')
    root = Path(os.environ['RAG_MIGRATION_LITE_TEST_DIR']).resolve(strict=True)
    identity = uuid4().hex
    client = MilvusClient(str(root/f'phase1c_smoke_{identity}.db'))
    store = MilvusChunkStore(client, 'rag_migration_smoke_' + identity, EmbeddingProfile('synthetic', 'fixture', 2, False))

    def test_embeddings(texts):
        return [[1., 0.] for _ in texts]

    app = create_postgres_app(settings, rag_runtime=Runtime(store, test_embeddings, answer=None,
                                                          stream_answer=fixture_answer), mount_tickets=True)
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def smoke_lifespan(application):
        try:
            store.provision()
            async with lifespan(application):
                yield
        finally:
            client.close()

    app.router.lifespan_context = smoke_lifespan
    return app
