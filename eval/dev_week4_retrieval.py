"""用第四周原题和冻结向量验收新栈检索，可显式开启真实生成。"""
import argparse
import asyncio
from contextlib import aclosing
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import delete

from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
from backend.modules.conversations.models import Conversation
from backend.modules.document_categories.models import DocumentCategory
from backend.modules.documents.indexing import _prepare_text, execute_index, stage_version
from backend.modules.documents.models import LogicalDocument
from backend.modules.documents.qa import generate_deltas, validate_citations
from backend.modules.documents.retrieval import retrieve
from backend.modules.documents.router import Runtime
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.modules.workspace import models as workspace_models  # noqa: F401
from backend.rag.milvus_adapter import EmbeddingProfile, MilvusChunkStore
from eval.r4.hybrid_experiments import frozen_inputs, read, sha256, validate_cache
from eval.run_week4 import CASES, CORPUS, ROOT, fingerprint, load_dataset
from eval.week4_metrics import ratio, score_case


async def evaluate(postgres_url, output, *, live=False):
    from pymilvus import MilvusClient

    if output.exists():
        raise ValueError('输出文件已存在')
    cases, docs = load_dataset()
    _, gold_cases, catalog = frozen_inputs()
    manifest, cache = read('embedding_cache_manifest.json'), read('embedding_cache.json')
    validate_cache(manifest, cache, catalog, gold_cases)
    if {row['id']: row['question'] for row in cases} != {row['id']: row['question'] for row in gold_cases}:
        raise ValueError('缓存题目与第四周原题不一致')
    contents = {doc['source']: (ROOT / doc['source']).read_text(encoding='utf-8').encode('utf-8') for doc in docs}
    for doc in docs:
        source = doc['source']
        _, _, chunks = _prepare_text(doc['filename'], contents[source], False, False)
        expected = [row['input_sha256'] for row in manifest['chunk_bindings'] if row['source'] == source]
        if not expected or [sha256(text) for _, text in chunks] != expected:
            raise ValueError(f'当前切分与向量快照不一致：{source}')

    stream_answer = None
    model = None
    if live:
        from backend.config import settings
        from backend.phase1c_models import live_model_adapters

        _, _, stream_answer = live_model_adapters(answer_budget=25)
        model = settings.llm_model
    generation_started = 0
    engine = create_engine(PostgresSettings(url=postgres_url))
    try:
        if engine.url.host not in ('localhost', '127.0.0.1') or engine.url.database != 'rag_migration_tests':
            raise ValueError('仅允许使用本机专用 PostgreSQL 测试库')
        key = 'week4_' + uuid4().hex
        factory = create_session_factory(engine)
        profile = EmbeddingProfile('openai', manifest['profile']['model'], manifest['profile']['embedding_dimension'],
                                   manifest['profile']['normalize_embeddings'])

        def embed(texts):
            # 直接按输入摘要读取已验证的真实向量，整个流程不连接模型服务。
            return [cache['inputs'][sha256(text)]['embedding'] for text in texts]

        # Windows 上 Lite 的锁可能到进程退出才释放。
        with TemporaryDirectory(prefix=key, ignore_cleanup_errors=True) as folder:
            client = MilvusClient(str(Path(folder) / 'vectors.db'))
            try:
                store = MilvusChunkStore(client, 'rag_migration_' + key, profile)
                store.provision()
                async with factory.begin() as session:
                    session.add(KnowledgeBase(id=key, name=key, name_key=key))
                    session.add(DocumentCategory(id=key, label=key, label_key=key))
                for doc in docs:
                    prepared = await stage_version(factory, knowledge_base_id=key, category_id=key, logical_id=None,
                                                   filename=doc['filename'], content=contents[doc['source']], store=store)
                    indexed = await execute_index(factory, knowledge_base_id=key, logical_id=prepared['logical_id'],
                                                  document_id=prepared['document_id'], store=store, embed=embed)
                    if indexed != {'status': 'ready', 'published': True}:
                        raise ValueError(f'缓存索引未完成：{doc["filename"]}')

                results = []
                for case in cases:
                    if case['category'] == 'process':
                        results.append({'id': case['id'], 'status': 'not_assessed_workflow'})
                        continue
                    expected_file = Path(case['expected_source']).name if case['expected_source'] else None
                    hits = await retrieve(factory, store, embed([case['question']])[0], knowledge_base_id=key,
                                          profile=profile, limit=3, threshold=.6)
                    results.append(dict(id=case['id'], expected_file=expected_file,
                                        file_hit=None if expected_file is None else
                                        any(row['file_name'] == expected_file for row in hits),
                                        candidates=[{field: row[field] for field in ('file_name', 'chunk_id', 'score')}
                                                    for row in hits]))
                count = client.get_collection_stats(collection_name=store.collection)['row_count']
                if count != len(catalog):
                    raise ValueError('索引片段数量与冻结语料不匹配')
                if live:
                    # 继续使用原始查询缓存，生成阶段遵循当前 dev 引用契约。
                    runtime = Runtime(store, embed, answer=None, stream_answer=stream_answer)
                    case_by_id = {case['id']: case for case in cases}
                    for result in results:
                        if result.get('status') != 'not_assessed_workflow':
                            result['status'] = 'generation_not_run'
                    for result in results:
                        if result.get('status') == 'not_assessed_workflow':
                            continue
                        case = case_by_id[result['id']]
                        evidence = await retrieve(factory, store, embed([case['question']])[0],
                                                  knowledge_base_id=key, profile=profile, limit=3, threshold=.6)
                        if evidence:
                            generation_started += 1
                        try:
                            async with aclosing(generate_deltas(runtime, evidence, case['question'])) as deltas:
                                answer = ''.join([delta async for delta in deltas])
                        except Exception as exc:
                            result.update(status='generation_error', error_type=type(exc).__name__)
                            break
                        try:
                            validate_citations(answer, evidence)
                        except ValueError:
                            result.update(status='invalid_citations', raw_answer=answer)
                            result['scores'] = score_case(case, dict(chunks=evidence, answer=answer, mode='live', error=True))
                            continue
                        result.update(status='answered', answer=answer)
                        result['scores'] = score_case(case, dict(chunks=evidence, answer=answer, mode='live'))
            finally:
                client.close()
                async with factory.begin() as session:
                    await session.execute(delete(Conversation).where(Conversation.id == f'knowledge_base:{key}'))
                    await session.execute(delete(LogicalDocument).where(LogicalDocument.knowledge_base_id == key))
                    await session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == key))
                    await session.execute(delete(DocumentCategory).where(DocumentCategory.id == key))
    finally:
        await engine.dispose()

    measured = [row for row in results if row.get('file_hit') is not None]
    report = dict(mode='cached_embedding_live_generation' if live else 'cached_embedding_retrieval_only',
                  cases_sha256=fingerprint(CASES),
                  corpus_sha256=fingerprint(CORPUS), model=profile.model, dimension=profile.dimension,
                  documents=len(docs), vectors=count, top_k=3, distance_metric='l2', threshold=.6,
                  embedding_api_calls=0, llm_generation_started=generation_started, llm_model=model,
                  retrieval_hit=dict(passed=sum(row['file_hit'] for row in measured), total=len(measured)),
                  not_assessed=['answer', 'citation_quality', 'refusal_correctness', 'agent_routing'], results=results)
    if live:
        scored = [row['scores'] for row in results if 'scores' in row]
        report.update(
            not_assessed=['semantic_answer_quality', 'refusal_correctness', 'agent_routing'],
            citation_hit=ratio([row['citation_hit'] for row in scored]),
            keyword_coverage=ratio([hit for row in scored for hit in (row['keyword_hits'] or [])]),
            pending_refusal_reviews=[row['id'] for row in results if row['status'] == 'answered'
                                     and case_by_id[row['id']]['should_reject']],
        )
    with output.open('x', encoding='utf-8') as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    return report['retrieval_hit']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--live', action='store_true', help='在缓存检索基础上调用真实生成模型')
    parser.add_argument('--confirm-paid', action='store_true', help='确认最多 25 次真实生成请求的费用')
    arguments = parser.parse_args()
    if arguments.live and not arguments.confirm_paid:
        parser.error('真实生成需要确认费用')
    print(asyncio.run(evaluate(os.environ['RAG_MIGRATION_TEST_PG_URL'], arguments.output, live=arguments.live)))
