"""在明确指定的独立 Milvus 实例上验收，不使用真实 Embedding。"""
import os
import unittest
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
        store.upsert(rows, profile=profile)
        store.upsert(rows, profile=profile)
        result = store.search([1., 0.], profile=profile, active_document_ids=[2], knowledge_base_id='allowed')
        self.assertEqual([(row.chunk_id, row.score) for row in result], [(2, .5)])
        self.assertEqual(store.search([1., 0.], profile=profile, active_document_ids=[2],
                                      knowledge_base_id='allowed', threshold=.6), [])
        store.delete(['live:2'], profile=profile)
        store.delete(['live:2'], profile=profile)
        self.assertEqual(store.search([1., 0.], profile=profile, active_document_ids=[2],
                                      knowledge_base_id='allowed'), [])
