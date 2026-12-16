
"""在独立 PostgreSQL 与 Milvus Lite 上验收真实 Embedding 入库。"""

import argparse
import asyncio
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import SecretStr
from pymilvus import MilvusClient
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url

from backend.api.workspace_auth import password_digest
from backend.config import settings
from backend.db.postgres import PostgresSettings
from backend.modules.conversations.models import Conversation
from backend.modules.document_categories.models import DocumentCategory
from backend.rag.document_text import MAX_UPLOAD_FILE_BYTES
from backend.rag.parent_child_chunker import CHILD_CHUNK_SIZE
from backend.modules.documents.models import Chunk, LogicalDocument, ParentChunk
from backend.modules.documents.retrieval import retrieve
from backend.modules.documents.router import Runtime
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.modules.workspace.models import WorkspaceUser
from backend.postgres_app import create_postgres_app
from backend.rag.embedding_client import generate_embeddings, REMOTE_EMBEDDING_BATCH_SIZE
from backend.rag.milvus_adapter import EmbeddingProfile, MilvusChunkStore
from backend.rag.service import build_source_label

def log(stage, **details):
    print(json.dumps(dict(stage=stage, **details), ensure_ascii=False), flush=True)

def require(condition, message):
    if not condition:
        raise AssertionError(message)


def read_file(path):
    with path.open("rb") as source:
        data = source.read(MAX_UPLOAD_FILE_BYTES + 1)
    require(0 < len(data) <= MAX_UPLOAD_FILE_BYTES, "每份文档必须非空且不超过 2 MB")
    return data


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v1", required=True, type=Path, help="第一版文档")
    parser.add_argument("--v2", required=True, type=Path, help="替换版文档")
    parser.add_argument("--query", required=True, help="两个版本共用的检索问题")
    parser.add_argument("--expect-v1", required=True, help="旧版检索证据和预览应包含的原文")
    parser.add_argument("--expect-v2", required=True, help="新版检索证据和预览应包含的原文")
    return parser.parse_args()


async def run(args):
    require(all(value.strip() for value in (args.query, args.expect_v1, args.expect_v2)),
            "查询与预期证据不能为空")
    require(args.expect_v1 != args.expect_v2, "请为两个版本分别指定可区分的预期原文")
    v1_data, v2_data = read_file(args.v1), read_file(args.v2)
    require(v1_data != v2_data, "两份文档内容必须不同")
    pg = os.environ.get("RAG_MIGRATION_TEST_PG_URL")
    require(pg, "请设置 RAG_MIGRATION_TEST_PG_URL")
    address = make_url(pg)
    require(address.host in ('127.0.0.1', 'localhost') and address.database == 'rag_migration_tests',
            "请使用本机专用 rag_migration_tests 数据库")
    require(settings.embedding_provider == 'openai', "请配置 OpenAI 兼容 Embedding")
    phase = 'query'
    batches = []

    def embed(texts):
        sizes = iter(min(REMOTE_EMBEDDING_BATCH_SIZE, len(texts) - start)
                     for start in range(0, len(texts), REMOTE_EMBEDDING_BATCH_SIZE))

        def before_batch():
            size = next(sizes)
            batches.append(size)
            log('embedding_request', run=phase, inputs=size)

        try:
            vectors = generate_embeddings(list(texts), before_batch=before_batch,
                                          client_options=lambda: {'max_retries': 0, 'timeout': 25})
        except Exception as exc:
            log('embedding_error', run=phase, kind=type(exc).__name__,
                status=getattr(exc, 'status_code', None), code=getattr(exc, 'code', None))
            raise
        require(len(vectors) == len(texts) and vectors and vectors[0], "Embedding 响应数量错误")
        dimension = len(vectors[0])
        require(all(len(row) == dimension and all(map(math.isfinite, row)) for row in vectors),
                "Embedding 响应维度不一致或含非有限值")
        log('embedding_response', run=phase, vectors=len(vectors), dimension=dimension)
        return vectors

    question = args.query
    query, = await asyncio.to_thread(embed, [question])
    profile = EmbeddingProfile(settings.embedding_provider, settings.embedding_model, len(query), False)
    log('profile', model=profile.model, dimension=profile.dimension)
    scope = 'live_ingest_' + uuid4().hex
    storage = 'knowledge_base:' + scope
    with TemporaryDirectory(prefix='rag-live-ingest-', ignore_cleanup_errors=True) as temp:
        milvus = MilvusClient(str(Path(temp)/'live.db'))
        store = MilvusChunkStore(milvus, 'rag_migration_hybrid_live_smoke', profile, hybrid=True)
        try:
            store.provision()
            milvus.load_collection(collection_name=store.collection, timeout=30)
            app = create_postgres_app(PostgresSettings(url=pg), rag_runtime=Runtime(
                store, embed, None, parent_child=True))
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://testserver'
            ) as client:
                factory = app.state.postgres_sessions
                pwd = uuid4().hex
                salt = uuid4().bytes
                password_hash = salt.hex() + ':' + password_digest(SecretStr(pwd), salt)
                async with factory.begin() as db:
                    db.add(KnowledgeBase(id=scope, name=scope, name_key=scope))
                    db.add(DocumentCategory(id=scope, label=scope, label_key=scope))
                    db.add(WorkspaceUser(username=scope, display_name='隔离测试账号', role='member',
                                         module_permissions_json='["chat","knowledge"]', password_hash=password_hash))
                try:
                    async def post(path, **kwargs):
                        response = await client.post(path, **kwargs)
                        if response.status_code != 200:
                            raise AssertionError(f'{path}: HTTP {response.status_code}')
                        return response.json()

                    await post('/workspace/login', json={'username': scope, 'password': pwd})

                    async def upload(path, data, logical=None):
                        if path.suffix.lower() in ('.txt', '.md'):
                            # 与工作台一致，纯文本先在客户端解码，再提交正文。
                            text = data.decode('utf-8-sig')
                        else:
                            extracted = await post('/extract_document_text', params={'file_name': path.name},
                                                   content=data)
                            text = extracted['document_text']
                        require(text.strip(), f'{phase} 提取后的正文为空')
                        return await post('/index_document', json={
                            'session_id': scope, 'knowledge_base_id': scope, 'knowledge_base_type': scope,
                            'file_name': path.name, 'document_text': text,
                            'logical_document_id': logical,
                        })

                    async def verify_storage(doc_id):
                        async with factory() as db:
                            children = list(await db.scalars(select(Chunk).where(Chunk.document_id == doc_id)
                                                             .order_by(Chunk.chunk_index)))
                            parents = list(await db.scalars(select(ParentChunk).where(ParentChunk.document_id == doc_id)))
                        ids = [f'{storage}:{chunk.id}' for chunk in children]
                        parent_indexes = {parent.chunk_index for parent in parents}
                        require(children and {chunk.parent_chunk_index for chunk in children} == parent_indexes
                                and all(0 < len(chunk.chunk_text) <= CHILD_CHUNK_SIZE for chunk in children),
                                f'{phase} 子块长度或父块关联错误')
                        rows = []
                        for start in range(0, len(ids), 100):
                            rows.extend(await asyncio.to_thread(
                                milvus.get, collection_name=store.collection, ids=ids[start:start + 100],
                                output_fields=['chunk_id', 'document_id', 'embedding'],
                            ))
                        require(len(rows) == len(ids) and {row['id'] for row in rows} == set(ids),
                                f'{phase} Milvus 向量与 Chunk 主键不一致')
                        require(all(row['document_id'] == doc_id and len(row['embedding']) == profile.dimension
                                    for row in rows) and {row['chunk_id'] for row in rows} == {c.id for c in children},
                                f'{phase} 向量维度或文档归属错误')
                        log('storage', document=doc_id, parents=len(parents), chunks=len(children), vectors=len(rows))
                        return ids

                    async def verify_search(doc_id, expected):
                        results = await retrieve(factory, store, query, knowledge_base_id=scope, profile=profile,
                                                 question=question, limit=5)
                        require(results and all(row['document_id'] == doc_id for row in results),
                                f'{phase} 检索未返回当前版本，或返回了其他版本')
                        matched = next((row for row in results if expected in row['text']), None)
                        require(matched is not None, f'{phase} 检索前五条证据中没有预期原文')
                        preview = await client.get(f'/documents/{doc_id}/preview', params={'knowledge_base_id': scope})
                        require(preview.status_code == 200 and expected in preview.json()['text'],
                                f'{phase} 预览中没有预期原文')
                        log('readback', document=doc_id, source=build_source_label(matched))

                    phase = 'v1'
                    v1 = await upload(args.v1, v1_data)
                    require(v1['vector_index']['status'] == 'ready' and v1['is_current_version'], 'V1 未发布')
                    await verify_storage(v1['document_id'])
                    await verify_search(v1['document_id'], args.expect_v1)

                    phase = 'v2_failure'
                    upsert = store.upsert
                    def lose_ack(*args, **kwargs):
                        upsert(*args, **kwargs)
                        raise TimeoutError('injected acknowledgement loss after actual Milvus upsert')
                    with patch.object(store, 'upsert', side_effect=lose_ack):
                        v2 = await upload(args.v2, v2_data, v1['logical_document_id'])
                    require(v2['vector_index']['status'] == 'failed' and not v2['is_current_version'],
                            '故障注入后 V2 应标记失败，V1 应继续生效')
                    require(v2['document_id'] != v1['document_id'], 'V2 未生成独立版本')
                    failed_ids = await verify_storage(v2['document_id'])
                    await verify_search(v1['document_id'], args.expect_v1)
                    log('failure_verified', v1=v1['document_id'], v2=v2['document_id'], status='failed')

                    phase = 'v2_retry'
                    retried = await post(f"/rag_index_operations/{v2['operation_id']}/retry",
                                         params={'knowledge_base_id': scope},
                                         json={'expected_state_version': v2['vector_index']['state_version']})
                    require(retried['vector_index']['status'] == 'ready' and retried['is_current_version'], '重试后 V2 未发布')
                    require(retried['document_id'] == v2['document_id'], '重试生成了新的文档版本')
                    require(await verify_storage(v2['document_id']) == failed_ids, '重试后向量 ID 发生变化')
                    await verify_search(v2['document_id'], args.expect_v2)
                    old = await client.get(f"/documents/{v1['document_id']}/preview", params={'knowledge_base_id': scope})
                    require(old.status_code == 404, 'V1 仍可通过当前版本预览入口访问')
                    log('passed', input_batches=batches, reused_vector_ids=len(failed_ids),
                        old_preview_http=old.status_code)
                finally:
                    async with factory.begin() as db:
                        await db.execute(delete(Conversation).where(Conversation.id == storage))
                        await db.execute(delete(LogicalDocument).where(LogicalDocument.knowledge_base_id == scope))
                        await db.execute(delete(KnowledgeBase).where(KnowledgeBase.id == scope))
                        await db.execute(delete(DocumentCategory).where(DocumentCategory.id == scope))
                        await db.execute(delete(WorkspaceUser).where(WorkspaceUser.username == scope))
        finally:
            milvus.close()


if __name__ == '__main__':
    try:
        asyncio.run(run(arguments()))
    except Exception as exc:
        # 控制台只显示自定义断言及异常类型，避免输出文档正文、服务密钥或数据库 URL。
        safe_message = str(exc) if isinstance(exc, AssertionError) else None
        log('failed', kind=type(exc).__name__, message=safe_message)
        raise SystemExit(1) from None
