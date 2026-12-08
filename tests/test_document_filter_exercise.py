"""直接调用练习文件的实现，使用独立导入库执行学生编写的 SQL。"""
import os
import unittest


@unittest.skipUnless(os.getenv('RAG_RUN_DOCUMENT_FILTER_EXERCISE') == '1', '仅在完成手写练习后运行')
class DocumentFilterExerciseTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_and_published_pointer(self):
        from sqlalchemy import text
        from backend.db.postgres import PostgresSettings, create_engine
        from practice.current_document_filter import current_document_filter

        engine = create_engine(PostgresSettings())
        self.addAsyncCleanup(engine.dispose)
        self.assertEqual(engine.url.database, 'rag_migration_catalog')
        self.assertIn(engine.url.host, ('127.0.0.1', 'localhost'))
        async with engine.connect() as connection:
            scopes = (await connection.scalars(text(
                'SELECT DISTINCT knowledge_base_id FROM logical_documents'
            ))).all()
            self.assertTrue(scopes)
            for scope in scopes:
                expected = set(await connection.scalars(text("""
                    SELECT d.id FROM documents d JOIN logical_documents l ON l.current_document_id=d.id
                        AND d.logical_document_id=l.logical_document_id
                    JOIN rag_index_tasks t ON t.document_id=d.id
                    WHERE d.knowledge_base_id=:scope AND l.knowledge_base_id=:scope
                        AND d.session_id=l.storage_session_id AND l.enabled=1
                        AND d.lifecycle_state='active' AND t.status='ready'
                """), {'scope': scope}))
                self.assertEqual(set(await connection.scalars(current_document_filter(scope))), expected)
            self.assertEqual(list(await connection.scalars(current_document_filter('missing_scope_fixture'))), [])
