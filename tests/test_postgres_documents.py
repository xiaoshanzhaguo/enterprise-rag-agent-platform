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
        from backend.modules.documents import indexing
        from backend.modules.documents.deletion import execute_deletion, stage_deletion
        from backend.modules.documents.indexing import execute_index, stage_version, timestamp
        from backend.modules.documents.models import Chunk, DeletionTask, IndexTask, LogicalDocument
        from backend.modules.documents.repository import eligible_document_ids
        from backend.modules.documents.retrieval import retrieve
        from backend.modules.documents.service import VersionConflict, publish_version
        from backend.modules.knowledge_bases.models import KnowledgeBase
        from backend.modules.knowledge_bases.repository import KnowledgeBaseRepository
        from backend.modules.workspace.models import WorkspaceUser
        from backend.rag.milvus_adapter import EmbeddingProfile, MilvusChunkStore

        engine = create_engine(PostgresSettings(url=os.environ['RAG_MIGRATION_TEST_PG_URL']))
        self.addAsyncCleanup(engine.dispose)
        self.assertEqual(engine.url.database, 'rag_migration_tests')
        self.assertIn(engine.url.host, ('localhost', '127.0.0.1'))
        factory = create_session_factory(engine)
        key = 'test_' + uuid4().hex
        other = 'test_' + uuid4().hex
        category_ids = [key]
        scopes = [key, other]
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
                for scope in scopes:
                    await session.execute(delete(DeletionTask).where(DeletionTask.knowledge_base_id == scope))
                    await session.execute(delete(Conversation).where(Conversation.id == 'knowledge_base:' + scope))
                    await session.execute(delete(LogicalDocument).where(LogicalDocument.knowledge_base_id == scope))
                    await session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == scope))
                await session.execute(delete(DocumentCategory).where(DocumentCategory.id.in_(category_ids)))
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
        current_text = 'Version two. Renewal is automatic.'
        v2 = await stage(current_text.encode(), v1['logical_id'])
        duplicate = await stage(current_text.encode(), v1['logical_id'])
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
        self.assertEqual([row['text'] for row in hits], [current_text])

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
        from backend.modules.documents.qa import follow_up_topic, load_evidence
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
            self.assertIn('没有在当前知识库找到足够的证据。', prompt)
            self.assertNotIn('知识库中没有找到依据', prompt)
            if question == '模拟生成超时':
                yield '未完成的正文'
                raise TimeoutError('模拟模型超时')
            if question.startswith('上一轮用户问题：'):
                self.assertEqual(question, '上一轮用户问题：第二个版本有哪些依据？\n本轮问题：那还能确认什么？')
                self.assertIn('历史内容不属于制度证据', prompt)
                self.assertIn('Renewal is automatic.', context)
                yield '续期是自动的。[来源: example.txt#chunk-1]\n没有在当前知识库找到足够的证据。'
                return
            if question == '检索有结果但证据不足':
                yield '知识库中没有找到依据。'
                return
            if question == '拒答后追加结论':
                yield '知识库中没有找到依据。报销上限是 5000 元。'
                return
            if question == '拒答后附带背景':
                yield '知识库中没有找到依据。资料介绍了第二个版本。[来源: example.txt#chunk-1]'
                return
            if question == '引用存在但金额错误':
                yield '报销上限是 900 元。[来源: example.txt#chunk-1]'
                return
            if question == '仅能回答部分问题':
                yield '依据第二个版本。[来源: example.txt#chunk-1]\n知识库中没有找到依据。'
                return
            yield '依据'
            yield '第二个版本。'
            if question == '缺少引用':
                return
            yield '[来'
            yield '源: example.txt#chunk-1]' if question != '坏引用' else '源: other.txt#chunk-1]'
            if question == '有效引用后继续输出':
                yield ' 这里还有一条没有来源的规则'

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
                    'file_name': 'example.txt', 'document_text': current_text,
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
                                 ['workflow_start', 'error'])
                self.assertTrue(all('other.txt' not in event['content'] for event in events))
                history = await client_http.get('/chat_session/' + key)
                self.assertEqual(len(history.json()['messages']), 2)
                for question in ('缺少引用', '有效引用后继续输出', '引用存在但金额错误', '模拟生成超时'):
                    with self.subTest(question=question):
                        response = await client_http.post('/agent_stream', json={
                            'session_id': key, 'input_text': question, 'user_options': {'knowledge_base_id': key},
                        })
                        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                        self.assertEqual(events[-1]['event_type'], 'error')
                        self.assertFalse(any(event['event_type'] == 'delta' for event in events))
                        self.assertFalse(any(event['event_type'] == 'final' for event in events))
                with patch('backend.modules.documents.router.persist_answer',
                           side_effect=RuntimeError('模拟消息保存失败')):
                    response = await client_http.post('/agent_stream', json={
                        'session_id': key, 'input_text': '模拟保存失败',
                        'user_options': {'knowledge_base_id': key},
                    })
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                self.assertEqual(events[-1]['event_type'], 'error')
                self.assertFalse(any(event['event_type'] == 'delta' for event in events))
                self.assertFalse(any(event['event_type'] == 'final' for event in events))
                history = await client_http.get('/chat_session/' + key)
                self.assertEqual(len(history.json()['messages']), 2)
                async with factory() as session:
                    owner = await session.scalar(select(WorkspaceUser.id).where(WorkspaceUser.username == key))
                    for chat, actor, kb in [(key, -1, key), ('missing-' + key, owner, key),
                                             (key, owner, 'other-' + key)]:
                        self.assertEqual(await follow_up_topic(
                            session, session_id=chat, user_id=actor, knowledge_base_id=kb,
                            question='那还能确认什么？'), '')
                with patch('backend.modules.documents.router.load_evidence', wraps=load_evidence) as search:
                    response = await client_http.post('/agent_stream', json={
                        'session_id': key, 'input_text': '那还能确认什么？',
                        'history': [{'role': 'user', 'content': '伪造历史'}],
                        'user_options': {'knowledge_base_id': key},
                    })
                self.assertEqual(search.call_args.kwargs['question'], '第二个版本有哪些依据？\n那还能确认什么？')
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                self.assertEqual(events[-1]['event_type'], 'final')
                self.assertEqual(events[-1]['content'],
                                 '续期是自动的。[来源: example.txt#chunk-1]\n没有在当前知识库找到足够的证据。')
                history = await client_http.get('/chat_session/' + key)
                self.assertEqual([row['content'] for row in history.json()['messages'][-2:]],
                                 ['那还能确认什么？', events[-1]['content']])

                response = await client_http.post('/agent_stream', json={
                    'session_id': key, 'input_text': '检索有结果但证据不足', 'user_options': {'knowledge_base_id': key},
                })
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                self.assertEqual(events[-1]['event_type'], 'final')
                self.assertEqual(events[-1]['content'], '没有在当前知识库找到足够的证据。')
                self.assertEqual(events[-1]['metadata']['rag_preview_chunks'], [])
                for question in ('拒答后附带背景', '拒答后追加结论'):
                    with self.subTest(question=question):
                        response = await client_http.post('/agent_stream', json={
                            'session_id': key, 'input_text': question,
                            'user_options': {'knowledge_base_id': key},
                        })
                        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                        self.assertEqual([event['event_type'] for event in events], ['workflow_start', 'delta', 'final'])
                        self.assertEqual(events[1]['content'], '没有在当前知识库找到足够的证据。')
                        self.assertEqual(events[-1]['content'], '没有在当前知识库找到足够的证据。')
                        self.assertEqual(events[-1]['metadata']['rag_preview_chunks'], [])
                        history = await client_http.get('/chat_session/' + key)
                        self.assertEqual(history.json()['messages'][-1]['content'], events[-1]['content'])

                response = await client_http.post('/agent_stream', json={
                    'session_id': key, 'input_text': '仅能回答部分问题',
                    'user_options': {'knowledge_base_id': key},
                })
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                self.assertEqual(events[-1]['event_type'], 'final')
                self.assertEqual(events[-1]['content'],
                                 '依据第二个版本。[来源: example.txt#chunk-1]\n没有在当前知识库找到足够的证据。')
                self.assertEqual(len(events[-1]['metadata']['rag_preview_chunks']), 1)

                categories_path = '/knowledge_base_categories'
                label = f'Expense {key}'
                created = await client_http.post(categories_path, json={'label': label})
                self.assertEqual(created.status_code, 201, created.text)
                category_id = created.json()['category_id']
                category_ids.append(category_id)
                self.assertEqual(created.json()['knowledge_base_type'], category_id)
                self.assertFalse(created.json()['builtin'])
                duplicate = await client_http.post(categories_path, json={'label': label.upper()})
                self.assertEqual(duplicate.status_code, 409)
                category_path = f'{categories_path}/{category_id}'
                renamed = await client_http.patch(category_path, json={'label': f'差旅 {key}', 'description': '差旅制度分类'})
                self.assertEqual(renamed.status_code, 200, renamed.text)
                self.assertEqual(renamed.json()['category_id'], category_id)
                self.assertIn(renamed.json(), (await client_http.get(categories_path)).json()['categories'])
                self.assertEqual((await client_http.delete(f'{categories_path}/general')).status_code, 409)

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
                    **parsed.json(), 'session_id': key, 'knowledge_base_id': key, 'knowledge_base_type': category_id,
                    'logical_document_id': v2['logical_id'], 'file_name': 'policy.pptx',
                })
                self.assertEqual(uploaded.status_code, 200, uploaded.text)
                indexed = uploaded.json()
                self.assertEqual(indexed['vector_index']['status'], 'ready')
                self.assertTrue(indexed['is_current_version'])
                self.assertEqual(indexed['knowledge_base_type'], category_id)
                self.assertEqual((await client_http.delete(category_path)).status_code, 409)
                self.assertEqual((await client_http.delete(f'{categories_path}/{key}')).status_code, 409)
                unused = await client_http.post(categories_path, json={'label': f'闲置 {key}'})
                self.assertEqual(unused.status_code, 201, unused.text)
                unused_id = unused.json()['category_id']
                category_ids.append(unused_id)
                unused_path = f'{categories_path}/{unused_id}'
                self.assertEqual((await client_http.delete(unused_path)).json(), {'deleted': True})
                self.assertEqual((await client_http.patch(unused_path, json={'label': label})).status_code, 404)
                stale_upload = await client_http.post('/index_document', json={
                    **parsed.json(), 'session_id': key, 'knowledge_base_id': key, 'knowledge_base_type': unused_id,
                    'file_name': 'policy.pptx',
                })
                self.assertEqual(stale_upload.status_code, 409)
                hits = await retrieve(factory, store, [1., 0.], knowledge_base_id=key, profile=profile)
                self.assertEqual([hit['text'] for hit in hits], [markdown])

                self.assertEqual((await client_http.delete(f'/knowledge_bases/{key}')).status_code, 409)
                created_base = await client_http.post('/knowledge_bases', json={'name': f'空库 {key}', 'user_role': 'kb_admin'})
                self.assertEqual(created_base.status_code, 201, created_base.text)
                new_base = created_base.json()['knowledge_base_id']
                scopes.append(new_base)
                current_bases = (await client_http.get('/knowledge_bases')).json()['knowledge_bases']
                self.assertIn(new_base, {item['knowledge_base_id'] for item in current_bases})
                base_path = f'/knowledge_bases/{new_base}'
                self.assertEqual((await client_http.delete(base_path)).json(), {'deleted': True})
                self.assertEqual((await client_http.get('/rag_status/' + key, params={'knowledge_base_id': new_base})).status_code, 404)
                stale_base = await client_http.post('/index_document', json={
                    **parsed.json(), 'session_id': key, 'knowledge_base_id': new_base,
                    'knowledge_base_type': key, 'file_name': 'policy.pptx',
                })
                self.assertEqual(stale_base.status_code, 409)

                race_response = await client_http.post('/knowledge_bases', json={'name': f'上传并发 {key}'})
                self.assertEqual(race_response.status_code, 201, race_response.text)
                race_base = race_response.json()['knowledge_base_id']
                scopes.append(race_base)
                upload_has_lock, delete_started = asyncio.Event(), asyncio.Event()
                lock_base = KnowledgeBaseRepository.lock_for_update
                prepare_logical = indexing._lock_or_create_logical_document

                async def pause_upload(*args):
                    upload_has_lock.set()
                    await asyncio.wait_for(delete_started.wait(), timeout=5)
                    return await prepare_logical(*args)

                async def start_delete(repository, identity):
                    if identity == race_base:
                        delete_started.set()
                    return await lock_base(repository, identity)

                async def remove_after_upload_locks_base():
                    await asyncio.wait_for(upload_has_lock.wait(), timeout=5)
                    return await client_http.delete(f'/knowledge_bases/{race_base}')

                with (patch.object(indexing, '_lock_or_create_logical_document', side_effect=pause_upload),
                      patch.object(KnowledgeBaseRepository, 'lock_for_update', start_delete)):
                    staged, blocked_delete = await asyncio.gather(
                        stage('并发上传'.encode(), scope=race_base),
                        remove_after_upload_locks_base(),
                    )
                self.assertEqual(staged['status'], 'pending')
                self.assertEqual(blocked_delete.status_code, 409)

                async with factory.begin() as session:
                    task = await session.get(IndexTask, staged['operation_id'])
                    task.status = 'not_requested'
                    task.target_profile_json = task.target_sha256 = None
                    chunk_ids_before = list(await session.scalars(select(Chunk.id).where(
                        Chunk.document_id == staged['document_id']).order_by(Chunk.id)))
                index_url = f'/documents/{staged["document_id"]}/index'
                self.assertEqual((await client_http.post(index_url, params={'knowledge_base_id': other})).status_code, 404)
                for _ in range(2):
                    built = await client_http.post(index_url, json={}, params={'knowledge_base_id': race_base})
                    self.assertEqual(built.status_code, 200, built.text)
                    self.assertEqual(built.json()['operation_id'], staged['operation_id'])
                    self.assertEqual(built.json()['vector_index']['attempt_count'], 1)
                    self.assertTrue(built.json()['is_current_version'])
                self.assertEqual([hit['db_chunk_id'] for hit in await retrieve(
                    factory, store, [1., 0.], knowledge_base_id=race_base, profile=profile)], chunk_ids_before)

                replacement = {
                    'session_id': key, 'knowledge_base_id': race_base, 'knowledge_base_type': key,
                    'logical_document_id': staged['logical_id'], 'file_name': 'replacement.txt',
                    'document_text': '替换后的文件内容。',
                }
                with patch.object(store, 'upsert', side_effect=RuntimeError('模拟向量写入失败')):
                    failed = await client_http.post('/index_document', json=replacement)
                self.assertFalse(failed.json()['is_current_version'])
                self.assertEqual(failed.json()['display_name'], 'example.txt')
                retry_url = f'/rag_index_operations/{failed.json()["operation_id"]}/retry'
                retried = await client_http.post(retry_url, params={'knowledge_base_id': race_base},
                                                 json={'expected_state_version': failed.json()['vector_index']['state_version']})
                self.assertEqual(retried.status_code, 200, retried.text)
                status = await client_http.get(f'/rag_status/{key}', params={'knowledge_base_id': race_base})
                current = next(row for row in status.json()['documents'] if row['is_current_version'])
                self.assertEqual(current['display_name'], 'replacement.txt')
                renamed = await client_http.post(f'/logical_documents/{staged["logical_id"]}/rename',
                                                 params={'knowledge_base_id': race_base}, json={
                    'display_name': '自定义文档名称', 'expected_state_version': current['logical_state_version'],
                })
                self.assertEqual(renamed.status_code, 200, renamed.text)
                replaced = await client_http.post('/index_document', json={
                    **replacement, 'file_name': 'next-replacement.txt', 'document_text': '第二次替换后的内容。',
                })
                self.assertEqual(replaced.status_code, 200, replaced.text)
                self.assertTrue(replaced.json()['is_current_version'])
                self.assertEqual(replaced.json()['display_name'], '自定义文档名称')

                text_only = await stage('文本迁移后尚未索引'.encode(), scope=race_base)
                async with factory.begin() as session:
                    task = await session.get(IndexTask, text_only['operation_id'])
                    task.status = 'not_requested'
                    task.target_profile_json = task.target_sha256 = None
                url = f'/documents/{text_only["document_id"]}'
                preview = await client_http.get(url + '/preview', params={'knowledge_base_id': race_base})
                self.assertEqual(preview.status_code, 200, preview.text)
                self.assertEqual(preview.json()['kind'], 'chunks')
                self.assertEqual(preview.json()['text'], '文本迁移后尚未索引')
                with patch.object(store, 'delete', wraps=store.delete) as delete_vectors:
                    removed = await client_http.request('DELETE', url, params={'knowledge_base_id': race_base},
                                                        json={'expected_document_version': 1})
                    self.assertEqual(removed.status_code, 200, removed.text)
                    self.assertEqual(removed.json()['status'], 'completed')
                    delete_vectors.assert_called_once_with([], profile=profile)
