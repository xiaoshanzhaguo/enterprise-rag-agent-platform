import unittest
from unittest.mock import Mock, patch

from backend.rag.milvus_adapter import ChunkVector, EmbeddingProfile, MilvusChunkStore, MilvusHit, _fuse_rrf


class MilvusAdapterTests(unittest.TestCase):
    def test_rrf_uses_ranks_and_deduplicates(self):
        dense = [MilvusHit('s:1', 1, 1, .9), MilvusHit('s:2', 1, 2, .8)]
        sparse = [MilvusHit('s:3', 1, 3, 100.), MilvusHit('s:2', 1, 2, 1.),
                  MilvusHit('s:2', 1, 2, 1.)]
        result = _fuse_rrf(dense, sparse)
        self.assertEqual([row.chunk_id for row in result], [2, 1, 3])
        self.assertAlmostEqual(result[0].score, 2 / 62)

    def setUp(self):
        self.client = Mock()
        self.profile = EmbeddingProfile('provider', 'test-model', 2, False)
        self.store = MilvusChunkStore(self.client, 'rag_migration_test', self.profile)
        self.client.describe_collection.return_value = {
            'description': self.store.description, 'fields': [{'name': 'embedding', 'params': {'dim': 2}}]}
        self.client.describe_index.return_value = {'field_name': 'embedding', 'metric_type': 'L2'}
        self.client.upsert.side_effect = lambda **kwargs: {'upsert_count': len(kwargs['data'])}

    def test_stable_upsert_and_profile_error(self):
        row = ChunkVector('session', 'kb', 7, 4, [0., 1.])
        self.store.upsert([row], profile=self.profile)
        self.store.upsert([row], profile=self.profile)
        calls = self.client.upsert.call_args_list
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(calls[0].kwargs['data'][0]['id'], 'session:4')
        with self.assertRaisesRegex(ValueError, 'profile'):
            self.store.upsert([row], profile=EmbeddingProfile('provider', 'other', 2, False))

    def test_whitelist_scope_and_score(self):
        def hit(doc, kb, chunk, distance):
            return {'id': f'session:{chunk}', 'distance': distance, 'entity': {
                'session_id': 'session', 'knowledge_base_id': kb, 'document_id': doc, 'chunk_id': chunk}}
        self.client.search.return_value = [[hit(2, 'kb', 3, 0), hit(7, 'other', 4, 0), hit(7, 'kb', 5, 1)]]
        rows = self.store.search([0., 1.], profile=self.profile, active_document_ids=[7], knowledge_base_id='kb')
        self.assertEqual([(row.chunk_id, row.score) for row in rows], [(5, .5)])
        self.assertEqual(self.client.search.call_args.kwargs['filter'], 'knowledge_base_id == "kb" and document_id in [7]')
        self.client.search.reset_mock()
        self.assertEqual(self.store.search([0., 1.], profile=self.profile, active_document_ids=[]), [])
        self.client.search.assert_not_called()

    def test_upsert_validates_all_rows_and_replays_after_partial_ack(self):
        rows = [ChunkVector('session', 'kb', 7, chunk_id, [0., 1.]) for chunk_id in (4, 5, 6)]
        with patch('backend.rag.milvus_adapter._UPSERT_BATCH_SIZE', 2):
            with self.assertRaisesRegex(ValueError, 'Repeated chunk'):
                self.store.upsert([*rows, rows[0]], profile=self.profile)
            self.client.upsert.assert_not_called()
            self.client.upsert.side_effect = [{'upsert_count': 2}, {'upsert_count': 0},
                                              {'upsert_count': 2}, {'upsert_count': 1}]
            with self.assertRaisesRegex(RuntimeError, '未确认'):
                self.store.upsert(rows, profile=self.profile)
            self.store.upsert(rows, profile=self.profile)
        first, second, replay_first, replay_second = self.client.upsert.call_args_list
        self.assertEqual([row['id'] for row in first.kwargs['data']], ['session:4', 'session:5'])
        self.assertEqual([row['id'] for row in second.kwargs['data']], ['session:6'])
        self.assertEqual((first, second), (replay_first, replay_second))

    def test_delete_failure_remains_retryable(self):
        self.client.get.side_effect = [[{'id': 'session:4'}], []]
        with self.assertRaises(RuntimeError):
            self.store.delete(['session:4'], profile=self.profile)
        self.store.delete(['session:4', 'session:4'], profile=self.profile)
        self.assertEqual(self.client.delete.call_args_list[0], self.client.delete.call_args_list[1])
