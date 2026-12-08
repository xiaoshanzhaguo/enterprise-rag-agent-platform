"""Opt-in integration tests with a real, disposable PostgreSQL database."""
import asyncio
from datetime import datetime
import os
import unittest
from unittest.mock import patch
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
                    KnowledgeBase.id.in_([f'{self.id}-a', f'{self.id}-b'])
                ))
        finally:
            await engine.dispose()

    def open_client(self, *, allowed=True):
        from backend.api.workspace_auth import current_user
        from backend.catalog_pilot import create_catalog_pilot

        app = create_catalog_pilot(self.settings)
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


@unittest.skipUnless(TEST_URL and os.getenv('RAG_RUN_RENAME_EXERCISE') == '1', 'Opt-in personal exercise')
class RenameExerciseTests(PostgresCatalogTests):
    def setUp(self):
        super().setUp()
        from backend.modules.knowledge_bases.service import KnowledgeBaseService
        from practice.rename_knowledge_base import rename_knowledge_base

        async def use_exercise(service, knowledge_base_id, request):
            return await rename_knowledge_base(service.session, knowledge_base_id, request)

        self.enterContext(patch.object(KnowledgeBaseService, 'rename', use_exercise))
