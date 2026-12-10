"""在明确指定的独立 Milvus 实例上验收，不使用真实 Embedding。"""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.rag.milvus_adapter import ChunkVector, EmbeddingProfile, MilvusChunkStore


@unittest.skipUnless(os.getenv('RAG_MIGRATION_MILVUS_URI'), '需要独立的真实 Milvus 服务')
class MilvusIntegrationTests(unittest.TestCase):
    def test_round_trip(self):
        from pymilvus import MilvusClient

        client = MilvusClient(
            uri=os.environ['RAG_MIGRATION_MILVUS_URI'],
            token=os.getenv('RAG_MIGRATION_MILVUS_TOKEN', ''),
            db_name=os.environ['RAG_MIGRATION_MILVUS_DATABASE'],
            timeout=10,
        )
        self.addCleanup(client.close)
        profile = EmbeddingProfile('synthetic', 'fixture', 2, False)
        collection = 'rag_migration_test_' + uuid4().hex
        store = MilvusChunkStore(client, collection, profile)
        store.provision()
        self.addCleanup(client.drop_collection, collection_name=collection)
        client.load_collection(collection_name=collection, timeout=30)
        rows = [ChunkVector('history', 'allowed', 1, 1, [1., 0.]),
                ChunkVector('live', 'allowed', 2, 2, [2., 0.]),
                ChunkVector('other', 'outside', 2, 3, [1., 0.])]
        # 第一批实际落盘，第二批模拟未收到完整确认；重试采用同一组主键。
        actual_upsert = client.upsert
        with patch('backend.rag.milvus_adapter._UPSERT_BATCH_SIZE', 2):
            def fail_second_batch(**kwargs):
                if len(kwargs['data']) == 1:
                    raise RuntimeError('模拟第二批写入中断')
                return actual_upsert(**kwargs)

            with patch.object(client, 'upsert', side_effect=fail_second_batch):
                with self.assertRaisesRegex(RuntimeError, '第二批'):
                    store.upsert(rows, profile=profile)
            self.assertEqual(len(client.get(collection_name=collection, ids=[row.vector_id for row in rows])), 2)
            store.upsert(rows, profile=profile)
        saved = client.get(collection_name=collection, ids=[row.vector_id for row in rows])
        self.assertCountEqual([row['id'] for row in saved], [row.vector_id for row in rows])
        result = store.search([1., 0.], profile=profile, active_document_ids=[2], knowledge_base_id='allowed')
        self.assertEqual([(row.chunk_id, row.score) for row in result], [(2, .5)])
        self.assertEqual(store.search([1., 0.], profile=profile, active_document_ids=[2],
                                      knowledge_base_id='allowed', threshold=.6), [])
        store.delete(['live:2'], profile=profile)
        store.delete(['live:2'], profile=profile)
        self.assertEqual(store.search([1., 0.], profile=profile, active_document_ids=[2],
                                      knowledge_base_id='allowed'), [])
