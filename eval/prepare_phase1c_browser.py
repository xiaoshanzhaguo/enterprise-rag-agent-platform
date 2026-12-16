"""用冻结的文档向量准备浏览器验收库，全程不调用模型。"""
import asyncio
import json
import os
from pathlib import Path

from pymilvus import MilvusClient
from sqlalchemy import select

from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
from backend.modules.documents.indexing import _prepare_text, execute_index, stage_version
from backend.modules.documents.models import LogicalDocument
from backend.modules.workspace.models import WorkspaceUser
from backend.rag.milvus_adapter import EmbeddingProfile, MilvusChunkStore
from eval.r4.hybrid_experiments import sha256, validate_vectors
from eval.run_week4 import fingerprint


async def prepare():
    dataset = Path('eval/synthetic_enterprise_qa.json')
    cache_path = Path('eval/local/synthetic-enterprise-v1-cache.json')
    if fingerprint(dataset) != 'f2f6dd43d78a6ea56e2fcef37ed500b99f4ccea6ed65bece9fc8bc0fde61cd51':
        raise ValueError('验收题集摘要不符')
    if fingerprint(cache_path) != '83a6f137aa227e1f701d9eb7fda36c87ee03449d6edcd441ef07276b8806f095':
        raise ValueError('验收向量缓存摘要不符')
    data = json.loads(dataset.read_text(encoding='utf-8'))
    cache = json.loads(cache_path.read_text(encoding='utf-8'))
    profile = EmbeddingProfile('openai', 'qwen3.7-text-embedding-flash', 1024, False)
    documents = [(doc['filename'], doc['text'].encode('utf-8')) for doc in data['documents']]
    texts = [part for name, content in documents for _, part in _prepare_text(name, content, False, True)[2]]
    inputs = {sha256(text) for text in texts + [case['question'] for case in data['cases']]}
    vectors = cache['vectors']
    if cache['identity'] != dict(profile=vars(profile), input_sha256=sorted(inputs)) or set(vectors) != inputs:
        raise ValueError('当前切分或向量配置与冻结缓存不一致')
    validate_vectors(list(vectors.values()), len(inputs), dimension=profile.dimension)

    path = Path(os.environ['RAG_PHASE1C_MILVUS_URI'])
    collection = os.environ['RAG_PHASE1C_MILVUS_COLLECTION']
    if not collection.startswith('rag_migration_hybrid_'):
        raise ValueError('请选择以 rag_migration_hybrid_ 开头的独立集合')
    if not path.is_absolute() or path.suffix != '.db' or path.exists():
        raise ValueError('请选择尚未创建的 Milvus Lite 绝对路径')
    engine = create_engine(PostgresSettings())
    try:
        if engine.url.host not in ('127.0.0.1', 'localhost') or engine.url.database != 'rag_migration_dev_hybrid_phase1c':
            raise ValueError('只允许写入本机 rag_migration_dev_hybrid_phase1c 专用数据库')
        factory = create_session_factory(engine)
        async with factory() as session:
            if not await session.scalar(select(WorkspaceUser.id).where(WorkspaceUser.username == 'phase1c-browser')):
                raise ValueError('请先初始化 phase1c-browser 验收账号')
            if await session.scalar(select(LogicalDocument.logical_document_id).limit(1)):
                raise ValueError('专用数据库已有文档，请使用空验收库')
        client = MilvusClient(str(path))
        try:
            store = MilvusChunkStore(client, collection, profile, hybrid=True, analyzer={'tokenizer': 'jieba'})
            store.provision()
            for filename, content in documents:
                record = await stage_version(factory, knowledge_base_id='enterprise_default',
                                             category_id='general', logical_id=None, filename=filename,
                                             content=content, store=store, parent_child=True)
                result = await execute_index(factory, knowledge_base_id='enterprise_default',
                                             logical_id=record['logical_id'], document_id=record['document_id'],
                                             store=store, embed=lambda parts: [vectors[sha256(part)] for part in parts])
                if result != {'status': 'ready', 'published': True}:
                    raise RuntimeError(f'文档未成功发布：{filename}')
            print(f'已使用缓存发布 {len(documents)} 份文档、{len(texts)} 个子块。模型调用 0 次。')
        finally:
            client.close()
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(prepare())
