"""由独立子进程故意退出，核验数据库认领及持久向量恢复。"""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from uuid import uuid4


@unittest.skipUnless(os.getenv('RAG_MIGRATION_TEST_PG_URL') and os.getenv('RAG_MIGRATION_LITE_TEST_DIR'),
                     '需要 PostgreSQL 与持久 Milvus Lite')
class Phase1CCrashTests(unittest.TestCase):
    def test_real_worker_exit_and_restart(self):
        identity = 'crash_' + uuid4().hex
        self.addCleanup(lambda: self.worker(identity, 'cleanup', 0))
        self.worker(identity, 'prepare', 0)
        self.worker(identity, 'index-crash', 73)
        self.worker(identity, 'index-recover', 0)
        self.worker(identity, 'delete-crash', 73)
        self.worker(identity, 'delete-recover', 0)

    def test_real_postgres_connection_loss_during_publish(self):
        identity = 'crash_' + uuid4().hex
        self.addCleanup(lambda: self.worker(identity, 'cleanup', 0))
        self.worker(identity, 'prepare', 0)
        self.worker(identity, 'index-commit-fail', 0)
        self.worker(identity, 'index-recover', 0)

    def worker(self, identity, action, expected):
        result = subprocess.run([sys.executable, '-m', 'tests.test_phase1c_crash', identity, action],
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, expected,
                         (result.stdout + result.stderr).decode(errors='replace'))


async def run(key, action):
    from pymilvus import MilvusClient
    from sqlalchemy import delete, select
    from backend.cli.recover_phase1c_task import recover
    from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
    from backend.modules.conversations.models import Conversation
    from backend.modules.workspace import models as workspace_models
    from backend.modules.document_categories.models import DocumentCategory
    from backend.modules.documents.deletion import execute_deletion, stage_deletion
    from backend.modules.documents.indexing import execute_index, stage_version
    from backend.modules.documents.models import Chunk, DeletionTask, IndexTask, LogicalDocument
    from backend.modules.documents.repository import eligible_document_ids
    from backend.modules.knowledge_bases.models import KnowledgeBase
    from backend.rag.milvus_adapter import EmbeddingProfile, MilvusChunkStore

    engine = create_engine(PostgresSettings(url=os.environ['RAG_MIGRATION_TEST_PG_URL']))
    assert engine.url.database == 'rag_migration_tests' and engine.url.host in ('127.0.0.1', 'localhost')
    factory = create_session_factory(engine)
    directory = Path(os.environ['RAG_MIGRATION_LITE_TEST_DIR']).resolve(strict=True)
    client = MilvusClient(str(directory/(key+'.db')))
    profile = EmbeddingProfile('synthetic', 'fixture', 2, False)
    store = MilvusChunkStore(client, 'rag_migration_' + key, profile)
    record = directory/(key+'.json')

    def embed(texts):
        return [[1., 0.] for _ in texts]

    def crash():
        # 在已完成真实向量 RPC 后绕过所有 Python 清理逻辑。
        os._exit(73)

    try:
        if action == 'cleanup':
            async with factory.begin() as session:
                await session.execute(delete(DeletionTask).where(DeletionTask.knowledge_base_id == key))
                await session.execute(delete(Conversation).where(Conversation.id == 'knowledge_base:' + key))
                await session.execute(delete(LogicalDocument).where(LogicalDocument.knowledge_base_id == key))
                await session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == key))
                await session.execute(delete(DocumentCategory).where(DocumentCategory.id == key))
            if client.has_collection(collection_name=store.collection):
                client.drop_collection(collection_name=store.collection)
            return
        if action == 'prepare':
            store.provision()
            async with factory.begin() as session:
                session.add(KnowledgeBase(id=key, name=key, name_key=key))
                session.add(DocumentCategory(id=key, label=key, label_key=key))
            one = await stage_version(factory, knowledge_base_id=key, category_id=key, logical_id=None,
                                      filename='fixture.txt', content=('旧版说明。' * 250).encode(), store=store)
            result = await execute_index(factory, knowledge_base_id=key, logical_id=one['logical_id'],
                                         document_id=one['document_id'], store=store, embed=embed)
            assert result['published']
            two = await stage_version(factory, knowledge_base_id=key, category_id=key, logical_id=one['logical_id'],
                                      filename='fixture.txt', content='新版。'.encode(), store=store)
            record.write_text(json.dumps([one, two]), encoding='utf-8')
            return
        one, two = json.loads(record.read_text(encoding='utf-8'))
        client.load_collection(collection_name=store.collection, timeout=10)

        async def visible():
            async with factory() as session:
                return await eligible_document_ids(session, key)

        async def repair(model, kind, row):
            async with factory() as session:
                task = await session.scalar(select(model).where(model.document_id == row['document_id']))
                assert task.status == 'pending' and task.attempt_token
                state = task.state_version
            args = dict(knowledge_base_id=key, logical_id=row['logical_id'], document_id=row['document_id'],
                        kind=kind, state_version=state, stopped=True)
            assert await recover(factory, **args) is True
            assert await recover(factory, **args) is False

        if action.startswith('index'):
            if action == 'index-commit-fail':
                from sqlalchemy import event, inspect, text
                from sqlalchemy.exc import DBAPIError
                from sqlalchemy.orm import Session

                def disconnect(session):
                    if any(isinstance(row, LogicalDocument) and row.current_document_id == two['document_id']
                           and inspect(row).attrs.current_document_id.history.has_changes() for row in session.dirty):
                        # 只断开本测试的数据库连接，模拟向量已落盘时发布事务丢失。
                        # 索引任务可能已被查询触发的 autoflush 刷新，改用生效指针定位提交。
                        session.connection().execute(text('SELECT pg_terminate_backend(pg_backend_pid())'))

                event.listen(Session, 'before_commit', disconnect)
                try:
                    await execute_index(factory, knowledge_base_id=key, logical_id=two['logical_id'],
                                        document_id=two['document_id'], store=store, embed=embed)
                except DBAPIError:
                    pass
                else:
                    raise AssertionError('发布事务应因 PostgreSQL 连接断开而失败')
                finally:
                    event.remove(Session, 'before_commit', disconnect)
                assert await visible() == [one['document_id']]
                return
            if action == 'index-crash':
                upsert = store.upsert

                def interrupt(rows, *, profile):
                    upsert(rows, profile=profile)
                    assert len(client.get(collection_name=store.collection, ids=[row.vector_id for row in rows])) == len(rows)
                    crash()

                store.upsert = interrupt
            else:
                assert await visible() == [one['document_id']]
                async with factory() as session:
                    original_ids = list(await session.scalars(select(Chunk.id).where(Chunk.document_id == two['document_id'])))
                await repair(IndexTask, 'index', two)
            result = await execute_index(factory, knowledge_base_id=key, logical_id=two['logical_id'],
                                         document_id=two['document_id'], store=store, embed=embed)
            assert result['published'] and await visible() == [two['document_id']]
            async with factory() as session:
                after = list(await session.scalars(select(Chunk.id).where(Chunk.document_id == two['document_id'])))
            assert original_ids == after
        else:
            assert await visible() == [two['document_id']]
            if action == 'delete-crash':
                await stage_deletion(factory, knowledge_base_id=key, logical_id=one['logical_id'],
                                     document_id=one['document_id'], store=store)
                remove = store.delete

                def interrupt(ids, *, profile):
                    assert len(ids) > 1
                    remove(ids[:1], profile=profile)
                    crash()

                store.delete = interrupt
            else:
                async with factory() as session:
                    task = await session.scalar(select(DeletionTask).where(DeletionTask.document_id == one['document_id']))
                    ids = json.loads(task.vector_ids_json)
                assert len(client.get(collection_name=store.collection, ids=ids)) == len(ids)-1
                await repair(DeletionTask, 'delete', one)
            assert await execute_deletion(factory, knowledge_base_id=key, logical_id=one['logical_id'],
                                          document_id=one['document_id'], store=store) == 'completed'
            assert client.get(collection_name=store.collection, ids=ids) == []
            assert await visible() == [two['document_id']]
    finally:
        client.close()
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(run(*sys.argv[1:]))
