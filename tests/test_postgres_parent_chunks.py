"""在真实 PostgreSQL 和独立 Milvus Lite 上对照两种切分。"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url
from starlette.concurrency import run_in_threadpool


@unittest.skipUnless(os.getenv('RAG_MIGRATION_TEST_PG_URL') and os.getenv('RAG_MIGRATION_LITE_TEST_DIR'),
                     '需要专用 PostgreSQL 和 Milvus Lite 测试目录')
class ParentChunkPilotTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_markdown_flat_and_parent_child_with_version_and_permission_checks(self):
        from pymilvus import MilvusClient

        from backend.api.workspace_auth import password_digest
        from backend.db.postgres import PostgresSettings
        from backend.modules.conversations.models import Conversation, DeletedConversation, Message
        from backend.modules.document_categories.models import DocumentCategory
        from backend.modules.documents.deletion import execute_deletion, stage_deletion
        from backend.modules.documents.indexing import stage_version, timestamp
        from backend.modules.documents.models import Chunk, DeletionTask, Document, LogicalDocument, ParentChunk
        from backend.modules.documents.qa import REFUSAL, load_evidence, validate_citations
        from backend.modules.documents.repository import hydrate_visible_chunks
        from backend.modules.documents.retrieval import retrieve
        from backend.modules.documents.router import Runtime
        from backend.modules.documents.service import publish_version
        from backend.modules.knowledge_bases.models import KnowledgeBase
        from backend.modules.workspace.models import WorkspaceUser
        from backend.postgres_app import create_postgres_app
        from backend.rag.milvus_adapter import ChunkVector, EmbeddingProfile, MilvusChunkStore
        from backend.rag.service import build_source_label, render_rag_context

        pg_url = os.environ['RAG_MIGRATION_TEST_PG_URL']
        address = make_url(pg_url)
        self.assertIn(address.host, ('localhost', '127.0.0.1'))
        self.assertEqual(address.database, 'rag_migration_tests')
        scope = 'parent_' + uuid4().hex
        other = 'other_' + uuid4().hex
        root = Path(os.environ['RAG_MIGRATION_LITE_TEST_DIR']).resolve(strict=True)
        folder = self.enterContext(TemporaryDirectory(prefix='parent-chunk-pilot-', dir=root,
                                                       ignore_cleanup_errors=True))
        milvus = MilvusClient(str(Path(folder) / 'pilot.db'))
        self.addCleanup(milvus.close)
        profile = EmbeddingProfile('synthetic', 'parent-pilot', 2, False)
        store = MilvusChunkStore(milvus, 'rag_migration_hybrid_' + scope, profile, hybrid=True)
        store.provision()
        self.addCleanup(milvus.drop_collection, collection_name=store.collection)

        def embed(texts):
            return [[1., 0.] if 'TAXI-7319' in text else [0., 1.] for text in texts]

        def answer(prompt, context, question):
            self.assertIn('source=policy.md#parent-1', context)
            self.assertIn('source=policy.md#parent-2', context)
            yield '打车报销需提交电子发票与行程单。[来源: policy.md#parent-1]'

        settings = PostgresSettings(url=pg_url)
        flat_app = create_postgres_app(settings, rag_runtime=Runtime(store, embed, None))
        parent_runtime = Runtime(store, embed, None, stream_answer=answer, parent_child=True)
        parent_app = create_postgres_app(settings, rag_runtime=parent_runtime)
        await self.enterAsyncContext(flat_app.router.lifespan_context(flat_app))
        await self.enterAsyncContext(parent_app.router.lifespan_context(parent_app))
        factory = parent_app.state.postgres_sessions

        async def cleanup():
            async with factory.begin() as session:
                await session.execute(delete(DeletionTask).where(DeletionTask.knowledge_base_id == scope))
                await session.execute(delete(Conversation).where(Conversation.id.in_([scope, 'knowledge_base:' + scope])))
                await session.execute(delete(DeletedConversation).where(DeletedConversation.session_id == scope))
                await session.execute(delete(LogicalDocument).where(LogicalDocument.knowledge_base_id == scope))
                await session.execute(delete(KnowledgeBase).where(KnowledgeBase.id.in_([scope, other])))
                await session.execute(delete(DocumentCategory).where(DocumentCategory.id == scope))
                await session.execute(delete(WorkspaceUser).where(WorkspaceUser.username.in_([scope, other])))
        self.addAsyncCleanup(cleanup)

        password = uuid4().hex
        salt = uuid4().bytes
        digest = salt.hex() + ':' + password_digest(SecretStr(password), salt)
        async with factory.begin() as session:
            session.add_all([KnowledgeBase(id=name, name=name, name_key=name) for name in (scope, other)])
            session.add(DocumentCategory(id=scope, label=scope, label_key=scope))
            session.add_all([
                WorkspaceUser(username=scope, display_name='有知识库权限', role='member',
                              module_permissions_json='["chat","knowledge"]', password_hash=digest),
                WorkspaceUser(username=other, display_name='只有问答权限', role='member',
                              module_permissions_json='["chat"]', password_hash=digest),
            ])

        async def login(app, username):
            client = await self.enterAsyncContext(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://pilot',
            ))
            response = await client.post('/workspace/login', json={'username': username, 'password': password})
            self.assertEqual(response.status_code, 200, response.text)
            return client

        flat_client = await login(flat_app, scope)
        parent_client = await login(parent_app, scope)
        denied_client = await login(parent_app, other)
        categories_path = '/knowledge_base_categories'
        self.assertEqual((await denied_client.get(categories_path)).status_code, 200)
        self.assertEqual((await denied_client.post(categories_path, json={'label': '越权新增'})).status_code, 403)
        self.assertEqual((await denied_client.patch(f'{categories_path}/{scope}', json={'label': '越权编辑'})).status_code, 403)
        self.assertEqual((await denied_client.delete(f'{categories_path}/{scope}')).status_code, 403)
        exception = '缺少行程单时，先请部门主管审批并附书面说明。'
        filler = '\n\n'.join('请保存凭证以供财务复核。' * 8 for _ in range(9))
        example = "~~~python\n    print('住宿发票')\n# 围栏内的注释\n~~~"
        markdown = (f'# 差旅制度\n\n## 打车报销\n\nTAXI-7319：报销需提交电子发票与行程单。'
                    f'\n\n{filler}\n\n{exception}\n\n## 住宿报销\n\n住宿发票须单独归档。\n\n{example}')
        body = dict(session_id=scope, knowledge_base_id=scope, knowledge_base_type=scope,
                    file_name='policy.md', document_text=markdown)
        self.assertEqual((await denied_client.post('/index_document', json=body)).status_code, 403)

        async def search(limit=1, kb=scope):
            return await retrieve(factory, store, [1., 0.], knowledge_base_id=kb, profile=profile, limit=limit)

        flat = await flat_client.post('/index_document', json=body)
        self.assertEqual(flat.status_code, 200, flat.text)
        flat_doc = flat.json()
        flat_hit, = await search()
        self.assertIn('TAXI-7319', flat_hit['text'])
        self.assertNotIn(exception, flat_hit['text'])

        logical_id = flat_doc['logical_document_id']
        body['logical_document_id'] = logical_id
        staged = await stage_version(factory, knowledge_base_id=scope, category_id=scope, logical_id=logical_id,
                                     filename='policy.md', content=markdown.encode(), store=store, parent_child=True)
        self.assertNotEqual(staged['document_id'], flat_doc['document_id'])
        async with factory() as session:
            child = await session.scalar(select(Chunk).where(Chunk.document_id == staged['document_id'])
                                         .order_by(Chunk.chunk_index).limit(1))
        # 模拟向量 RPC 已写入而 PostgreSQL 还未确认发布。
        await run_in_threadpool(store.upsert, [
            ChunkVector('knowledge_base:' + scope, scope, staged['document_id'], child.id, [1., 0.], child.chunk_text),
        ], profile=profile)
        self.assertTrue(await run_in_threadpool(store.search, [1., 0.], profile=profile,
                                               active_document_ids=[staged['document_id']], knowledge_base_id=scope))
        self.assertEqual((await search())[0]['document_id'], flat_doc['document_id'])
        published = await parent_client.post('/index_document', json=body)
        self.assertEqual(published.status_code, 200, published.text)
        parent_doc = published.json()
        self.assertEqual(parent_doc['document_id'], staged['document_id'])
        self.assertTrue(parent_doc['is_current_version'])

        parent_hit, = await search()
        self.assertEqual(parent_hit['document_id'], parent_doc['document_id'])
        self.assertIn('TAXI-7319', parent_hit['text'])
        self.assertIn(exception, parent_hit['text'])
        self.assertNotIn('住宿发票', parent_hit['text'])
        self.assertEqual(build_source_label(parent_hit), 'policy.md#parent-1')
        preview_path = f'/documents/{parent_doc["document_id"]}/preview'
        self.assertEqual((await denied_client.get(preview_path, params={'knowledge_base_id': scope})).status_code, 403)
        self.assertEqual((await parent_client.get(preview_path, params={'knowledge_base_id': other})).status_code, 404)
        self.assertEqual((await parent_client.get(f'/documents/{flat_doc["document_id"]}/preview',
                                                    params={'knowledge_base_id': scope})).status_code, 404)
        preview = await parent_client.get(preview_path, params={'knowledge_base_id': scope})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.headers['cache-control'], 'no-store')
        self.assertEqual(preview.json()['kind'], 'sections')
        self.assertIn(exception, preview.json()['text'])
        self.assertIn('住宿发票须单独归档。', preview.json()['text'])
        self.assertIn(example, preview.json()['text'])
        # 查询向量只接近 TAXI 子块，关键词命中住宿子块，两路分别召回候选并回查父块。
        query = 'TAXI-7319 住宿发票'
        dense_hits = await retrieve(factory, store, [1., 0.], knowledge_base_id=scope, profile=profile,
                                    threshold=parent_runtime.threshold, limit=2)
        self.assertEqual([build_source_label(hit) for hit in dense_hits], ['policy.md#parent-1'])
        hybrid_hits = await load_evidence(factory, parent_runtime, knowledge_base_id=scope, question=query, limit=2)
        self.assertEqual({build_source_label(hit) for hit in hybrid_hits},
                         {'policy.md#parent-1', 'policy.md#parent-2'})
        self.assertTrue(all(hit['retrieval_mode'] == 'hybrid' for hit in hybrid_hits))
        self.assertEqual(await load_evidence(factory, parent_runtime, knowledge_base_id=other, question=query, limit=2), [])
        self.assertEqual(await retrieve(factory, store, [9., 9.], knowledge_base_id=scope, profile=profile,
                                        threshold=.6, question='zxquniqueunmatched'), [])

        self.assertEqual((await parent_client.post('/chat_session', json={'session_id': scope, 'mode': 'agent'})).status_code, 200)
        for knowledge_base, source in ((scope, 'policy.md#parent-1'), (other, None)):
            response = await parent_client.post('/agent_stream', json={
                'session_id': scope, 'input_text': query, 'rag_top_k': 2,
                'user_options': {'knowledge_base_id': knowledge_base},
            })
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
            self.assertEqual(events[-1]['event_type'], 'final')
            self.assertEqual([row['source'] for row in events[-1]['metadata']['rag_preview_chunks']], [source] if source else [])
            if source is None:
                self.assertEqual(events[-1]['content'], REFUSAL)
            history = await parent_client.get('/chat_session/' + scope)
            self.assertEqual(history.json()['messages'][-1]['rag_preview_chunks'],
                             events[-1]['metadata']['rag_preview_chunks'])

        # 替换只切换当前指针，旧向量仍在集合中，普通问答只能召回新内容。
        old_vector_id = f'knowledge_base:{scope}:{flat_hit["db_chunk_id"]}'
        self.assertTrue(await run_in_threadpool(store.client.get, collection_name=store.collection,
                                               ids=[old_vector_id], output_fields=['id']))
        listing = (await parent_client.get('/rag_status/' + scope, params={'knowledge_base_id': scope})).json()
        self.assertEqual(listing['document_count'], 1)
        self.assertEqual([row['document_id'] for row in listing['documents']], [parent_doc['document_id']])
        manual_publish = await parent_client.post(
            f'/phase1c/knowledge_bases/{scope}/documents/{logical_id}/{flat_doc["document_id"]}/publish',
            params={'expected_state_version': parent_doc['logical_state_version']},
        )
        self.assertEqual(manual_publish.status_code, 404)

        replacement_body = {**body, 'file_name': 'updated-policy.md',
                            'document_text': markdown.replace('书面说明', '纸质证明')}
        with patch.object(store, 'upsert', side_effect=RuntimeError('模拟替换写入失败')):
            failed_response = await parent_client.post('/index_document', json=replacement_body)
        self.assertEqual(failed_response.status_code, 200, failed_response.text)
        failed = failed_response.json()
        self.assertEqual(failed['vector_index']['status'], 'failed')
        self.assertFalse(failed['is_current_version'])
        self.assertIn(exception, (await search())[0]['text'])
        listing = (await parent_client.get('/rag_status/' + scope, params={'knowledge_base_id': scope})).json()
        self.assertEqual(listing['document_count'], 1)
        self.assertEqual({row['document_id'] for row in listing['documents']},
                         {parent_doc['document_id'], failed['document_id']})

        # 重新提交另一份内容后，旧的失败任务不能再执行并覆盖当前内容。
        await stage_version(factory, knowledge_base_id=scope, category_id=scope, logical_id=logical_id,
                            filename='next-policy.md', content=(markdown + '\n\n补充归档规则。').encode(),
                            store=store, parent_child=True)
        stale_retry = await parent_client.post(
            f'/rag_index_operations/{failed["operation_id"]}/retry', params={'knowledge_base_id': scope},
            json={'expected_state_version': failed['vector_index']['state_version']},
        )
        self.assertEqual(stale_retry.status_code, 409)
        self.assertEqual((await search())[0]['document_id'], parent_doc['document_id'])
        self.assertIn('source=policy.md#parent-1', render_rag_context([parent_hit]))
        validate_citations(f'{exception}[来源: policy.md#parent-1]', [parent_hit])
        validate_citations(f'{exception}[来源: policy.md#parent-1]。', [parent_hit])
        with self.assertRaises(ValueError):
            validate_citations('不在本轮证据。[来源: policy.md#parent-2]', [parent_hit])
        print(f'证据对照（Top-1）平铺 {len(flat_hit["text"])} 字符，父块 {len(parent_hit["text"])} 字符。')

        child_hits = await run_in_threadpool(
            store.search, [1., 0.], profile=profile, active_document_ids=[parent_doc['document_id']],
            knowledge_base_id=scope, limit=5,
        )
        self.assertGreater(len(child_hits), 2)
        evidence = await search(limit=5)
        self.assertEqual([build_source_label(hit) for hit in evidence],
                         ['policy.md#parent-1', 'policy.md#parent-2'])
        self.assertEqual(await search(kb=other), [])
        async with factory() as session:
            self.assertEqual(await hydrate_visible_chunks(session, other, child_hits), [])
            children = (await session.scalars(select(Chunk).where(Chunk.document_id == parent_doc['document_id']))).all()
            self.assertTrue(all(chunk.parent_chunk_index is not None for chunk in children))

        async with factory() as session:
            await publish_version(session, knowledge_base_id=scope, logical_id=logical_id,
                                  document_id=flat_doc['document_id'],
                                  expected_state_version=parent_doc['logical_state_version'], now=timestamp())
        self.assertEqual((await search())[0]['document_id'], flat_doc['document_id'])
        async with factory() as session:
            self.assertEqual(await hydrate_visible_chunks(session, scope, child_hits), [])
        await stage_deletion(factory, knowledge_base_id=scope, logical_id=logical_id,
                             document_id=parent_doc['document_id'], store=store)
        self.assertEqual(await execute_deletion(factory, knowledge_base_id=scope, logical_id=logical_id,
                                                document_id=parent_doc['document_id'], store=store), 'completed')
        async with factory() as session:
            self.assertIsNone(await session.get(Document, parent_doc['document_id']))
            self.assertIsNone(await session.get(ParentChunk, (parent_doc['document_id'], 1)))

        # 用户删除面向整份文档；旧替换任务和保留记录不能重新进入问答。
        with patch.object(store, 'delete', side_effect=RuntimeError('模拟删除向量失败')):
            deletion = await parent_client.request('DELETE', f'/documents/{flat_doc["document_id"]}',
                                                   params={'knowledge_base_id': scope},
                                                   json={'expected_document_version': flat_doc['lifecycle_version']})
        self.assertEqual(deletion.status_code, 200, deletion.text)
        deletion_task = deletion.json()
        self.assertEqual(deletion_task['status'], 'failed')
        self.assertEqual(await search(), [])
        retry = await parent_client.post(
            f'/document_deletions/{deletion_task["operation_id"]}/retry', params={'knowledge_base_id': scope},
            json={'expected_state_version': deletion_task['state_version']},
        )
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(retry.json()['status'], 'completed')
        listing = (await parent_client.get('/rag_status/' + scope, params={'knowledge_base_id': scope})).json()
        self.assertEqual(listing['documents'], [])
        self.assertEqual(await search(), [])

        endpoint = '/chat_session/' + scope
        self.assertEqual((await denied_client.patch(endpoint, json={'title': '越权修改'})).status_code, 404)
        self.assertEqual((await denied_client.delete(endpoint)).status_code, 404)
        self.assertEqual((await parent_client.delete('/chat_session/knowledge_base:' + scope)).status_code, 403)
        renamed = await parent_client.patch(endpoint, json={'title': '差旅材料'})
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual((await parent_client.get(endpoint)).json()['title'], '差旅材料')
        self.assertEqual((await parent_client.delete(endpoint)).status_code, 200)
        self.assertEqual((await parent_client.get(endpoint)).status_code, 404)
        self.assertEqual((await parent_client.post('/chat_session', json={
            'session_id': scope, 'mode': 'agent',
        })).status_code, 409)
        async with factory() as session:
            self.assertIsNone(await session.scalar(select(Message.id).where(Message.session_id == scope).limit(1)))
