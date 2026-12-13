"""Opt-in integration tests with a real, disposable PostgreSQL database."""
import asyncio
from datetime import datetime
import os
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient

TEST_URL = os.getenv('RAG_MIGRATION_TEST_PG_URL')


@unittest.skipUnless(TEST_URL, 'Set RAG_MIGRATION_TEST_PG_URL for real PostgreSQL tests')
class PostgresCatalogTests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy.engine import make_url
        from backend.db.postgres import PostgresSettings

        url = make_url(TEST_URL)
        if url.host not in ('127.0.0.1', 'localhost') or url.database != 'rag_migration_tests':
            self.fail('Use the dedicated local rag_migration_tests database')
        self.settings = PostgresSettings(url=TEST_URL)
        self.id = uuid4().hex
        self.created_ids = []
        asyncio.run(self.seed())
        self.addCleanup(lambda: asyncio.run(self.cleanup()))

    async def seed(self):
        from backend.db.postgres import create_engine, create_session_factory
        from backend.modules.knowledge_bases.models import KnowledgeBase

        engine = create_engine(self.settings)
        try:
            async with create_session_factory(engine).begin() as session:
                for suffix in ('a', 'b'):
                    name = f'{self.id}-{suffix}'
                    session.add(KnowledgeBase(id=name, name=name, name_key=name,
                                              created_at=datetime(2026, 12, 1, 10, 0)))
        finally:
            await engine.dispose()

    async def cleanup(self):
        from sqlalchemy import delete
        from backend.db.postgres import create_engine
        from backend.modules.knowledge_bases.models import KnowledgeBase

        engine = create_engine(self.settings)
        try:
            async with engine.begin() as connection:
                await connection.execute(delete(KnowledgeBase).where(
                    KnowledgeBase.id.in_([f'{self.id}-a', f'{self.id}-b', *self.created_ids])
                ))
        finally:
            await engine.dispose()

    def open_client(self, *, allowed=True):
        from backend.api.workspace_auth import current_user
        from backend.postgres_app import create_postgres_app

        app = create_postgres_app(self.settings)
        app.dependency_overrides[current_user] = lambda: {
            'id': 1, 'role': 'admin' if allowed else 'employee',
            'module_permissions': ['knowledge'] if allowed else ['chat'],
        }
        return TestClient(app)

    def test_rename_reloads_same_id_and_timestamps(self):
        with self.open_client() as client:
            endpoint = f'/knowledge_bases/{self.id}-a'
            name = f'{self.id} 企业知识库'
            result = client.patch(endpoint, json={'name': f' {name} ', 'description': '说明'})
            self.assertEqual(result.status_code, 200, result.text)
            data = result.json()
            self.assertEqual(data['knowledge_base_id'], self.id + '-a')
            self.assertEqual(data['name'], name)
            self.assertEqual(data['description'], '说明')
            self.assertEqual(data['created_at'], '2026-12-01 10:00:00')
            again = client.patch(endpoint, json={'name': name, 'description': '说明'})
            self.assertEqual(again.status_code, 200, again.text)

    def test_permission_and_input_validation(self):
        endpoint = f'/knowledge_bases/{self.id}-a'
        with self.open_client(allowed=False) as client:
            self.assertEqual(client.patch(endpoint, json={'name': '新名字'}).status_code, 403)
        with self.open_client() as client:
            self.assertEqual(client.patch(endpoint, json={'name': '  '}).status_code, 422)
            self.assertEqual(client.patch('/knowledge_bases/missing', json={'name': '新名字'}).status_code, 404)

    def test_create_and_delete_use_the_existing_management_contract(self):
        with self.open_client(allowed=False) as client:
            self.assertEqual(client.post('/knowledge_bases', json={'name': self.id, 'user_role': 'kb_admin'}).status_code, 403)
            self.assertEqual(client.delete(f'/knowledge_bases/{self.id}-a').status_code, 403)
        with self.open_client() as client:
            created = client.post('/knowledge_bases', json={
                'name': f' {self.id} ', 'description': '测试空知识库', 'user_role': 'kb_admin',
            })
            self.assertEqual(created.status_code, 201, created.text)
            result = created.json()
            identity = result['knowledge_base_id']
            self.created_ids.append(identity)
            self.assertEqual(result['name'], self.id)
            self.assertEqual(result['description'], '测试空知识库')
            self.assertEqual(result['owner_role'], 'kb_admin')
            self.assertEqual(client.post('/knowledge_bases', json={'name': self.id.upper()}).status_code, 409)
            self.assertEqual(client.delete('/knowledge_bases/enterprise_default').status_code, 409)
            self.assertEqual(client.delete(f'/knowledge_bases/{identity}').json(), {'deleted': True})
            self.assertEqual(client.delete(f'/knowledge_bases/{identity}').status_code, 404)

    def test_duplicate_rolls_back_and_session_remains_usable(self):
        from sqlalchemy import select
        from backend.db.postgres import create_engine, create_session_factory
        from backend.modules.knowledge_bases.models import KnowledgeBase
        from backend.modules.knowledge_bases.schemas import KnowledgeBaseDetails
        from backend.modules.knowledge_bases.service import KnowledgeBaseNameConflict, KnowledgeBaseService

        async def exercise():
            engine = create_engine(self.settings)
            try:
                async with create_session_factory(engine)() as session:
                    service = KnowledgeBaseService(session)
                    with self.assertRaises(KnowledgeBaseNameConflict):
                        await service.rename(f'{self.id}-a', KnowledgeBaseDetails(name=f'{self.id.upper()}-B'))
                    row = await session.scalar(select(KnowledgeBase).where(KnowledgeBase.id == f'{self.id}-a'))
                    self.assertEqual(row.name, f'{self.id}-a')
            finally:
                await engine.dispose()

        asyncio.run(exercise())

    def test_concurrent_renames_allow_one_winner(self):
        from backend.db.postgres import create_engine, create_session_factory
        from backend.modules.knowledge_bases.schemas import KnowledgeBaseDetails
        from backend.modules.knowledge_bases.service import KnowledgeBaseNameConflict, KnowledgeBaseService

        async def exercise():
            engine = create_engine(self.settings)
            factory = create_session_factory(engine)

            async def rename(suffix):
                async with factory() as session:
                    try:
                        await KnowledgeBaseService(session).rename(
                            f'{self.id}-{suffix}', KnowledgeBaseDetails(name=self.id)
                        )
                    except KnowledgeBaseNameConflict:
                        return False
                    return True

            try:
                return await asyncio.gather(rename('a'), rename('b'))
            finally:
                await engine.dispose()

        self.assertEqual(sorted(asyncio.run(exercise())), [False, True])
