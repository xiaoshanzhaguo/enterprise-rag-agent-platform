"""在本机 PostgreSQL 与持久 Milvus 上运行隔离的开发入口。"""
from contextlib import asynccontextmanager
import json
import os
import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import make_url

from backend.config import settings as model_settings
from backend.db.postgres import PostgresSettings
from backend.modules.documents.models import IndexTask
from backend.modules.documents.router import Runtime
from backend.rag.milvus_adapter import EmbeddingProfile, MilvusChunkStore
from backend.postgres_app import create_postgres_app


def fixture_answer(prompt, context, question):
    # 固定回答只用于测试，引用直接取自本轮渲染后的证据标题。
    yield '这是固定模型的'
    yield '验收回答，请核对引用。'
    for source in re.findall(r'^\[参考片段 \d+ \| [^\r\n]+ \| source=([^\]\r\n]+)\]$', context, re.MULTILINE):
        yield f'[来源: {source}]'


# 决定用什么配置和资源运行。
def create_app():
    from pymilvus import MilvusClient

    # 读取 PostgreSQL 连接配置
    settings = PostgresSettings()
    url = make_url(settings.url.get_secret_value())
    if url.host not in ('127.0.0.1', 'localhost') or not url.database.startswith('rag_migration_'):
        raise ValueError('开发入口仅允许使用本机迁移数据库')
    mode = os.getenv('RAG_PHASE1C_MODEL_MODE', '')
    # 要求显式选择 fixture 或 live 模型模式
    if mode not in ('fixture', 'live'):
        raise ValueError('请明确设置 RAG_PHASE1C_MODEL_MODE=fixture 或 live')

    if mode == 'fixture':
        if url.database == 'rag_migration_catalog':
            raise ValueError('固定模型请使用独立开发库，保留历史数据导入库')
        profile = EmbeddingProfile('synthetic', 'fixture', 2, False)

        def embed(texts):
            return [[1., 0.] for _ in texts]

        answer = fixture_answer
    else:
        from backend.phase1c_models import live_model_adapters

        budgets = {
            name: int(os.environ[variable])
            for name, variable in (
                ('answer_budget', 'RAG_PHASE1C_ANSWER_BUDGET'),
                ('embedding_budget', 'RAG_PHASE1C_EMBEDDING_BUDGET'),
            )
            if variable in os.environ
        }
        profile, embed, answer = live_model_adapters(**budgets)

    location = os.environ['RAG_PHASE1C_MILVUS_URI']
    database = os.getenv('RAG_PHASE1C_MILVUS_DATABASE', 'default')
    token = os.getenv('RAG_PHASE1C_MILVUS_TOKEN')
    retrieval_mode = os.getenv('RAG_PHASE1C_RETRIEVAL_MODE', 'vector')
    if retrieval_mode not in ('vector', 'hybrid'):
        raise ValueError('RAG_PHASE1C_RETRIEVAL_MODE 仅接受 vector 或 hybrid')
    hybrid = retrieval_mode == 'hybrid'
    if hybrid and not url.database.startswith('rag_migration_dev_hybrid_'):
        raise ValueError('混合检索需要独立的 rag_migration_dev_hybrid_ PostgreSQL 数据库')
    standalone = location.startswith(('http://', 'https://'))
    if standalone:
        if database == 'default':
            raise ValueError('Standalone 必须使用独立数据库')
    else:
        path = Path(location)
        if not path.is_absolute() or path.suffix != '.db':
            raise ValueError('Lite 需要独立的 .db 绝对路径')
        path.parent.mkdir(parents=True, exist_ok=True)
        location = str(path)
    # 初始化并检查 Milvus 集合
    client = MilvusClient(uri=location, db_name=database, token=token or '', timeout=10)
    try:
        store = MilvusChunkStore(client, os.environ['RAG_PHASE1C_MILVUS_COLLECTION'], profile, hybrid=hybrid,
                                 analyzer={'type': 'chinese'} if standalone else {'tokenizer': 'jieba'})
        if not client.has_collection(collection_name=store.collection, timeout=10):
            if mode == 'live':
                raise ValueError('真实模型必须使用已单独导入并核对的向量集合')
            store.provision()
        store._check_collection(profile)
        client.load_collection(collection_name=store.collection, timeout=30)
    except Exception:
        client.close()
        raise

    # 混合模式与课程一样按子块检索并回查父块。默认向量模式继续使用原来的平铺入口。
    runtime = Runtime(store, embed, answer=None, stream_answer=answer, allow_writes=mode == 'fixture',
                      parent_child=hybrid)
    app = create_postgres_app(settings, rag_runtime=runtime, mount_tickets=True,
                              ticket_delivery_enabled=os.getenv('RAG_PHASE1C_ENABLE_TICKET_DELIVERY') == '1')
    from starlette.exceptions import HTTPException as StarletteHTTPException
    from fastapi.responses import JSONResponse

    @app.get('/phase1c/model_mode')
    async def model_mode():
        # 模型和通用配置来自 backend/config.py，该模块导入时会加载 .env。
        return {'mode': mode, 'embedding_model': profile.model, 'chat_model': model_settings.llm_model if mode == 'live' else 'fixture'}

    @app.exception_handler(StarletteHTTPException)
    async def unavailable(request, error):
        if error.status_code == 404 and request.scope.get('route') is None:
            return JSONResponse({'detail': '此接口尚未接入新栈开发入口。'}, status_code=501)
        return JSONResponse({'detail': error.detail}, status_code=error.status_code, headers=error.headers)

    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def dev_lifespan(application):
        try:
            async with lifespan(application):
                if mode == 'live':
                    from backend.rag.index_adapters import _embedding_profile

                    live = _embedding_profile()
                    async with application.state.postgres_sessions() as session:
                        saved = await session.scalars(select(IndexTask.target_profile_json)
                                                       .where(IndexTask.status == 'ready').distinct())
                        historical = [row for raw in saved if (row := json.loads(raw)).get('collection_name') == 'rag_chunks']
                    for row in historical:
                        if (row.get('endpoint_fingerprint') != live['endpoint_fingerprint']
                                or row.get('provider') != profile.provider or row.get('model') != profile.model
                                or row.get('embedding_dimension') != profile.dimension
                                or row.get('normalize_embeddings') != profile.normalize
                                or row.get('distance_metric') != 'l2'):
                            raise ValueError('真实查询配置与历史向量 Profile 不一致')
                yield
        finally:
            client.close()

    app.router.lifespan_context = dev_lifespan
    return app
