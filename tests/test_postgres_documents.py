"""使用真实 PostgreSQL 和 Milvus Lite 验证文档版本事务。"""
import asyncio
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4



@unittest.skipUnless(os.getenv('RAG_MIGRATION_TEST_PG_URL') and os.getenv('RAG_MIGRATION_LITE_TEST_DIR'),
                     '需要专用 PostgreSQL 和 Milvus Lite 测试目录')
class DocumentLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_index_retry_visibility_and_version_race(self):
        from pymilvus import MilvusClient
        from sqlalchemy import delete, select

        from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
        from backend.modules.workspace import models as workspace_models

        from backend.modules.conversations.models import Conversation
        from backend.modules.document_categories.models import DocumentCategory
        from backend.modules.documents.deletion import execute_deletion, stage_deletion
        from backend.modules.documents.indexing import execute_index, stage_version, timestamp
        from backend.modules.documents.models import Chunk, DeletionTask, LogicalDocument
        from backend.modules.documents.repository import eligible_document_ids
        from backend.modules.documents.retrieval import retrieve
        from backend.modules.documents.service import VersionConflict, publish_version
        from backend.modules.knowledge_bases.models import KnowledgeBase
        from backend.modules.workspace.models import WorkspaceUser
        from backend.rag.milvus_adapter import EmbeddingProfile, MilvusChunkStore

        engine = create_engine(PostgresSettings(url=os.environ['RAG_MIGRATION_TEST_PG_URL']))
        self.addAsyncCleanup(engine.dispose)
        self.assertEqual(engine.url.database, 'rag_migration_tests')
        self.assertIn(engine.url.host, ('localhost', '127.0.0.1'))
        factory = create_session_factory(engine)
        key = 'test_' + uuid4().hex
        other = 'test_' + uuid4().hex
        root = Path(os.environ['RAG_MIGRATION_LITE_TEST_DIR']).resolve(strict=True)
        client = MilvusClient(str(root/(key + '.db')))
        self.addCleanup(client.close)
        profile = EmbeddingProfile('synthetic', 'fixture', 2, False)
        store = MilvusChunkStore(client, 'rag_migration_' + key, profile)
        store.provision()
        self.addCleanup(client.drop_collection, collection_name=store.collection)

        async def cleanup():
            async with factory.begin() as session:
                await session.execute(delete(Conversation).where(Conversation.id == key))
                for scope in (key, other):
                    await session.execute(delete(DeletionTask).where(DeletionTask.knowledge_base_id == scope))
                    await session.execute(delete(Conversation).where(Conversation.id == 'knowledge_base:' + scope))
                    await session.execute(delete(LogicalDocument).where(LogicalDocument.knowledge_base_id == scope))
                    await session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == scope))
                await session.execute(delete(DocumentCategory).where(DocumentCategory.id == key))
                await session.execute(delete(WorkspaceUser).where(WorkspaceUser.username == key))

        self.addAsyncCleanup(cleanup)
        async with factory.begin() as session:
            session.add_all([KnowledgeBase(id=name, name=name, name_key=name) for name in (key, other)])
            session.add(DocumentCategory(id=key, label=key, label_key=key))

        async def stage(content, logical_id=None, scope=key):
            return await stage_version(factory, knowledge_base_id=scope, category_id=key, logical_id=logical_id,
                                       filename='example.txt', content=content, store=store)

        async def execute(row, embed, scope=key):
            return await execute_index(factory, knowledge_base_id=scope, logical_id=row['logical_id'],
                                       document_id=row['document_id'], store=store, embed=embed)

        def embed(texts):
            return [[1., 0.] for _ in texts]

        async def visible():
            async with factory() as session:
                return await eligible_document_ids(session, key)

        v1 = await stage(b'Version one.')
        self.assertTrue((await execute(v1, embed))['published'])
        hidden = await stage(b'Separate knowledge base.', scope=other)
        self.assertTrue((await execute(hidden, embed, other))['published'])
        v2 = await stage(b'Version two.', v1['logical_id'])
        duplicate = await stage(b'Version two.', v1['logical_id'])
        self.assertTrue(duplicate['reused'])
        self.assertEqual(duplicate['document_id'], v2['document_id'])
        async with factory() as session:
            ids = list(await session.scalars(select(Chunk.id).where(Chunk.document_id == v2['document_id'])))
        with patch.object(store, 'upsert', side_effect=RuntimeError('模拟向量写入失败')):
            self.assertEqual((await execute(v2, embed))['status'], 'failed')
        self.assertEqual(await visible(), [v1['document_id']])
        self.assertTrue((await execute(v2, embed))['published'])
        hits = await retrieve(factory, store, [1., 0.], knowledge_base_id=key, profile=profile)
        self.assertEqual([row['db_chunk_id'] for row in hits], ids)
        self.assertEqual([row['text'] for row in hits], ['Version two.'])

        v3 = await stage(b'Version three stays unpublished.', v1['logical_id'])
        async with factory() as session:
            logical = await session.get(LogicalDocument, v1['logical_id'])
            snapshot = logical.state_version

        async def retain_published_version():
            async with factory() as session:
                return await publish_version(session, knowledge_base_id=key, logical_id=v2['logical_id'],
                                             document_id=v2['document_id'], expected_state_version=snapshot,
                                             now=timestamp())

        loop = asyncio.get_running_loop()
        upsert = store.upsert

        def race_after_upsert(rows, *, profile):
            upsert(rows, profile=profile)
            asyncio.run_coroutine_threadsafe(retain_published_version(), loop).result(timeout=10)

        with patch.object(store, 'upsert', side_effect=race_after_upsert):
            result = await execute(v3, embed)
        self.assertEqual(result, {'status': 'ready', 'published': False})
        self.assertEqual(await visible(), [v2['document_id']])
        async with factory() as session:
            snapshot = (await session.get(LogicalDocument, v1['logical_id'])).state_version

        async def try_publish():
            async with factory() as session:
                return await publish_version(session, knowledge_base_id=key, logical_id=v1['logical_id'],
                                             document_id=v1['document_id'], expected_state_version=snapshot,
                                             now=timestamp())

        async def try_delete():
            return await stage_deletion(factory, knowledge_base_id=key, logical_id=v1['logical_id'],
                                        document_id=v1['document_id'], store=store)

        publish, deletion = await asyncio.gather(try_publish(), try_delete(), return_exceptions=True)
        self.assertEqual(sum(isinstance(outcome, VersionConflict) for outcome in (publish, deletion)), 1)
        if isinstance(deletion, VersionConflict):
            async with factory() as session:
                await publish_version(session, knowledge_base_id=key, logical_id=v1['logical_id'],
                                      document_id=v2['document_id'], expected_state_version=publish, now=timestamp())
            await try_delete()
        with patch.object(store, 'delete', side_effect=RuntimeError('模拟删除失败')):
            failed = await execute_deletion(factory, knowledge_base_id=key, logical_id=v1['logical_id'],
                                            document_id=v1['document_id'], store=store)
        self.assertEqual(failed, 'failed')
        completed = await execute_deletion(factory, knowledge_base_id=key, logical_id=v1['logical_id'],
                                           document_id=v1['document_id'], store=store)
        self.assertEqual(completed, 'completed')
        self.assertEqual(await visible(), [v2['document_id']])

        import httpx
        import json
        from pydantic import SecretStr
        from backend.api.workspace_auth import password_digest
        from backend.config import settings
        from backend.modules.documents.router import Runtime
        from backend.postgres_app import create_postgres_app

        salt = uuid4().bytes
        password = uuid4().hex
        async with factory.begin() as session:
            session.add(WorkspaceUser(username=key, display_name='测试员工', role='member',
                                      module_permissions_json='["chat","knowledge"]',
                                      password_hash=salt.hex()+':'+password_digest(SecretStr(password), salt)))

        def generate(prompt, context, question):
            self.assertIn('Version two.', context)
            self.assertNotIn('Separate knowledge base.', context)
            yield '依据'
            yield '第二个版本。'
            yield '[来'
            yield '源: example.txt#chunk-1]' if question != '坏引用' else '源: other.txt#chunk-1]'

        app = create_postgres_app(PostgresSettings(url=os.environ['RAG_MIGRATION_TEST_PG_URL']),
                                     rag_runtime=Runtime(store, embed, None, stream_answer=generate))
        # 验收请求一旦意外访问 SQLite 就应失败。
        with patch('sqlite3.connect', side_effect=AssertionError('试点不得访问 SQLite')):
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://pilot'
            ) as client_http:
                response = await client_http.post('/workspace/login', json={'username': key, 'password': password})
                self.assertEqual(response.status_code, 200, response.text)
                response = await client_http.post('/chat_session', json={'session_id': key, 'mode': 'agent'})
                self.assertEqual(response.status_code, 200)
                response = await client_http.post('/phase1c/documents', json={
                    'logical_id': v2['logical_id'], 'knowledge_base_id': key, 'category_id': key,
                    'file_name': 'example.txt', 'document_text': 'Version two.',
                })
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['document_id'], v2['document_id'])
                response = await client_http.post('/agent_stream', json={
                    'session_id': key, 'input_text': '第二个版本有哪些依据？',
                    'user_options': {'knowledge_base_id': key},
                })
                self.assertEqual(response.status_code, 200)
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                self.assertEqual([event['event_type'] for event in events],
                                 ['workflow_start', 'delta', 'delta', 'final'])
                self.assertEqual([event['content'] for event in events[1:3]], ['依据', '第二个版本。'])
                final = events[-1]
                self.assertEqual(final['metadata']['rag_preview_chunks'][0]['db_chunk_id'], ids[0])
                history = await client_http.get('/chat_session/' + key)
                self.assertEqual(history.json()['messages'][-1]['message_id'], final['message_id'])
                self.assertEqual(history.json()['messages'][-1]['content'], final['content'])
                response = await client_http.post('/agent_stream', json={
                    'session_id': key, 'input_text': '坏引用', 'user_options': {'knowledge_base_id': key},
                })
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                self.assertEqual([event['event_type'] for event in events],
                                 ['workflow_start', 'delta', 'delta', 'error'])
                self.assertTrue(all('other.txt' not in event['content'] for event in events))
                history = await client_http.get('/chat_session/' + key)
                self.assertEqual(len(history.json()['messages']), 2)
                with patch('backend.modules.documents.router.persist_answer',
                           side_effect=RuntimeError('模拟消息保存失败')):
                    response = await client_http.post('/agent_stream', json={
                        'session_id': key, 'input_text': '模拟保存失败',
                        'user_options': {'knowledge_base_id': key},
                    })
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                self.assertEqual(events[-1]['event_type'], 'error')
                self.assertFalse(any(event['event_type'] == 'final' for event in events))
                history = await client_http.get('/chat_session/' + key)
                self.assertEqual(len(history.json()['messages']), 2)

                markdown = '# 新版制度\n\n差旅审批需提交订单号。'
                with patch('backend.rag.document_text.settings', replace(
                    settings, document_parser='mineru', mineru_token='test-token',
                )), patch('mineru.MinerU') as mineru:
                    extractor = mineru.return_value.__enter__.return_value
                    extractor.extract.return_value = SimpleNamespace(state='done', markdown=markdown)
                    parsed = await client_http.post('/extract_document_text', params={'file_name': 'policy.pptx'},
                                                    content=b'office-fixture')
                self.assertEqual(parsed.status_code, 200, parsed.text)
                self.assertEqual(parsed.json()['document_text'], markdown)
                uploaded = await client_http.post('/index_document', json={
                    **parsed.json(), 'session_id': key, 'knowledge_base_id': key, 'knowledge_base_type': key,
                    'logical_document_id': v2['logical_id'], 'file_name': 'policy.pptx',
                })
                self.assertEqual(uploaded.status_code, 200, uploaded.text)
                indexed = uploaded.json()
                self.assertEqual(indexed['vector_index']['status'], 'ready')
                self.assertTrue(indexed['is_current_version'])
                hits = await retrieve(factory, store, [1., 0.], knowledge_base_id=key, profile=profile)
                self.assertEqual([hit['text'] for hit in hits], [markdown])
