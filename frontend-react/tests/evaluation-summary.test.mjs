import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const json = async path => JSON.parse(await readFile(new URL(path, import.meta.url), 'utf8'))

test('评测页的公开摘要与冻结报告一致，区分原始召回和上下文召回', async () => {
  const [page, vector, hybrid, baseline] = await Promise.all([
    json('../src/pages/evaluationSummary.json'),
    json('../../eval/r4/vector_baseline_gold_v1.json'),
    json('../../eval/r4/hybrid_rrf_gold_v1.json'),
    json('../../eval/r4/baseline_gold_v1_keyword.json'),
  ])
  const { comparison } = page
  assert.equal(vector.head, hybrid.head)
  assert.equal(comparison.revision, vector.head.slice(0, 7))
  assert.equal(comparison.contextBudget, vector.context_budget)
  assert.equal(comparison.contextBudget, hybrid.context_budget)
  assert.equal(comparison.embedding, vector.profile.model)
  assert.equal(comparison.dimension, vector.profile.embedding_dimension)
  assert.equal(comparison.distanceMetric, vector.profile.distance_metric)
  assert.equal(comparison.documents, baseline.corpus.documents)
  assert.equal(comparison.chunks, vector.storage.vector_count)
  assert.equal(comparison.developmentQuestions, baseline.split_policy.development.count)
  assert.equal(comparison.holdoutQuestions, baseline.split_policy.holdout.count)
  assert.equal(vector.holdout_evaluated, false)
  assert.equal(hybrid.holdout_evaluated, false)
  const sources = { ...vector.pipelines, hybrid_rrf: hybrid.pipeline }
  for (const k of ['1', '3', '5']) {
    for (const [name, source] of Object.entries(sources)) {
      const { retrieval_metrics: retrieval, context_metrics: context } = source.summary[k]
      assert.equal(comparison.scoredQuestions, retrieval.question_count)
      assert.deepEqual(comparison.pipelines[name][k], {
        documentRecall: retrieval.document_recall.mean,
        chunkRecall: retrieval.chunk_recall.mean,
        mrr: retrieval.mrr_at_k.mean,
        ndcg: retrieval.ndcg_at_k.mean,
        visibleChunkRecall: context.chunk_recall.mean,
      })
    }
    const holdout = baseline.summary.keyword.holdout[k].metrics
    assert.equal(comparison.holdoutScoredQuestions, holdout.question_count)
    assert.equal(comparison.holdoutKeyword[k], holdout.chunk_recall.mean)
  }
})
