"""用第四周冻结题集对 PostgreSQL 和 Milvus Lite 的父子混合检索做同题评测。"""
import argparse
import asyncio
from contextlib import AsyncExitStack
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import SecretStr
from pymilvus import MilvusClient
from sqlalchemy import delete
from sqlalchemy.engine import make_url

from backend.config import settings
from backend.api.workspace_auth import password_digest
from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
from backend.modules.conversations.models import Conversation
from backend.modules.document_categories.models import DocumentCategory
from backend.modules.documents.indexing import _prepare_text, execute_index, stage_version
from backend.modules.documents.models import LogicalDocument
from backend.modules.documents.qa import REFUSAL, validate_citations
from backend.modules.documents import router as document_router
from backend.modules.documents.retrieval import retrieve
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.modules.workspace.models import WorkspaceUser
from backend.postgres_app import create_postgres_app
from backend.rag.embedding_client import generate_embeddings
from backend.rag.milvus_adapter import EmbeddingProfile, MilvusChunkStore
from backend.rag.service import build_source_label
from eval.r4.hybrid_experiments import frozen_inputs, read, sha256, validate_vectors
from eval.run_week4 import CASES, CORPUS, ROOT, fingerprint, load_dataset
from eval.week4_metrics import normalize, ratio

_BEFORE_ROUTER = '9aaa7d0'

class MeasuredStore(MilvusChunkStore):
    """记录每一路召回数量，复用生产检索逻辑。"""

    def __init__(self, client, collection, profile):
        super().__init__(client, collection, profile, hybrid=True)
        self.leg_counts = {}

    def _search_leg(self, query, vector_field, *args, **kwargs):
        hits = super()._search_leg(query, vector_field, *args, **kwargs)
        self.leg_counts[vector_field] = len(hits)
        return hits


def generation_runtime(store, embed, threshold, capture):
    from langchain_deepseek import ChatDeepSeek

    from backend.llm.chat_model import _extract_text_from_content, convert_chat_messages
    from backend.llm.client import _validate_llm_settings
    from backend.phase1c_models import RAG_ANSWER_MAX_TOKENS

    key, url = _validate_llm_settings()
    client = ChatDeepSeek(model=settings.llm_model, api_key=key, api_base=url,
                          temperature=0, max_retries=0, timeout=30, max_tokens=RAG_ANSWER_MAX_TOKENS)

    def answer(prompt, evidence, question):
        try:
            capture['context'] = evidence
            for chunk in client.stream(convert_chat_messages([
                {'role': 'system', 'content': prompt + '\n' + evidence},
                {'role': 'user', 'content': question},
            ])):
                if reason := (chunk.response_metadata or {}).get('finish_reason'):
                    capture['finish_reason'] = reason
                    if reason == 'length':
                        raise ValueError('生成达到输出上限，回答不完整')
                delta = _extract_text_from_content(chunk.content)
                if delta:
                    capture['parts'].append(delta)
                    yield delta
        except Exception as exc:
            capture['error'] = dict(error_type=type(exc).__name__, http_status=getattr(exc, 'status_code', None),
                                    error_code=getattr(exc, 'code', None))
            raise

    return document_router.Runtime(store, embed, None, threshold=threshold, stream_answer=answer, parent_child=True)


def generation_app(pg_url, runtime, before):
    if not before:
        return create_postgres_app(PostgresSettings(url=pg_url), rag_runtime=runtime)
    # 仅加载已知入库提交中的路由。生成、语料和评分复用同一实现。
    prior = subprocess.check_output(['git', '-c', 'safe.directory=' + ROOT.as_posix(), 'show',
                                     f'{_BEFORE_ROUTER}:backend/modules/documents/router.py'], cwd=ROOT)
    namespace = vars(document_router).copy()
    exec(compile(prior, document_router.__file__, 'exec'), namespace)
    with patch.object(document_router, 'create_rag_router', namespace['create_rag_router']):
        return create_postgres_app(PostgresSettings(url=pg_url), rag_runtime=runtime)


async def assess_answer(client, scope, capture, case, hits, quote, source):
    capture.clear()
    capture['parts'] = []
    response = await client.post('/agent_stream', json={
        'session_id': scope, 'input_text': case['question'], 'rag_top_k': 3,
        'user_options': {'knowledge_base_id': scope},
    })
    response.raise_for_status()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    final = next((event for event in events if event['event_type'] == 'final'), None)
    generated = ''.join(capture['parts'])
    answer = final['content'] if final else generated
    delivery = dict(delivered=bool(final and final['message_id']),
                    finish_reason=capture.get('finish_reason'),
                    gold_quote_in_model_context=quote in normalize(capture.get('context', '')) if quote else None,
                    delta_events=sum(event['event_type'] == 'delta' for event in events))
    if final and generated and answer != generated:
        delivery['original_answer'] = generated
    if capture.get('error'):
        return dict(status='generation_error', **capture['error'], **delivery)
    try:
        citations = validate_citations(answer, hits)
    except ValueError:
        return dict(status='invalid_answer', answer=answer, **delivery)
    if not delivery['delivered']:
        return dict(status='delivery_error', answer=answer, **delivery)
    delivered_sources = {item['source'] for item in final['metadata']['rag_preview_chunks']}
    if delivered_sources != citations:
        raise RuntimeError('交付引用与回答校验结果不一致')
    if case['should_reject']:
        return dict(status='refused' if not citations else 'answered_without_gold_evidence', answer=answer, **delivery)
    body = normalize(re.sub(r'\[来源\s*[:：][^\]]+\]', '', answer))
    return dict(
        status='answered' if citations else 'refused', answer=answer,
        expected_citation=any(build_source_label(hit) in citations and hit['file_name'] == source
                              and quote in normalize(hit['text']) for hit in hits),
        fact_groups=[any(normalize(word) in body for word in group) for group in case['keyword_groups']],
        **delivery,
    )


def assess_refusal_contract(hits):
    """用固定回答验证拒答与错误引用契约，供本地回归使用。"""
    if validate_citations(REFUSAL, hits):
        return False
    try:
        validate_citations('这是一条缺少真实来源的结论。[来源: __fixture_missing__.md#parent-1]', hits)
    except ValueError:
        return True
    return False


def load_vectors(texts, profile, cache_path, populate):
    """按输入摘要对齐向量，后续复测读取同一个缓存。"""
    hashes = sorted({sha256(text) for text in texts})
    identity = dict(profile=profile, input_sha256=hashes)
    if cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding='utf-8'))
        if cached['identity'] != identity:
            raise ValueError('向量缓存与语料或模型配置不一致')
        if set(cached['vectors']) != set(hashes):
            raise ValueError('向量缓存缺少对应的查询或正文')
        validate_vectors(list(cached['vectors'].values()), len(hashes), dimension=profile['dimension'])
        return cached['vectors']
    if not populate:
        raise ValueError('缺少向量缓存，请首次运行时指定 --populate-cache')
    if settings.embedding_provider != 'openai':
        raise ValueError('需要配置 OpenAI 兼容 Embedding')
    # 语料与查询在同一轮请求生成，避免把历史查询向量混入当前模型空间。
    inputs = {sha256(text): text for text in texts}
    embeddings = generate_embeddings(list(inputs.values()), client_options=lambda: {'max_retries': 0, 'timeout': 30})
    validate_vectors(embeddings, len(inputs), dimension=profile['dimension'])
    vectors = dict(zip(inputs, embeddings, strict=True))
    with cache_path.open('x', encoding='utf-8') as output:
        json.dump(dict(identity=identity, vectors=vectors), output, ensure_ascii=False)
    return vectors


async def evaluate(args):
    pg_url = os.environ['RAG_MIGRATION_TEST_PG_URL']
    address = make_url(pg_url)
    if address.host not in ('localhost', '127.0.0.1') or address.database != 'rag_migration_tests':
        raise ValueError('请使用独立的本机 rag_migration_tests 库')
    if args.output.exists():
        raise ValueError('报告文件已存在，请指定新路径')

    if args.dataset:
        dataset = json.loads(args.dataset.read_text(encoding='utf-8'))
        cases = dataset['cases']
        documents = [(doc['filename'], doc['text'].encode('utf-8')) for doc in dataset['documents']]
    else:
        cases, docs = load_dataset()
        frozen_inputs()  # 校验题集及语料快照。
        documents = [(doc['filename'], (ROOT / doc['source']).read_bytes()) for doc in docs]
    cases = [case for case in cases if case['category'] != 'process']
    if args.case and not set(args.case) <= {case['id'] for case in cases}:
        raise ValueError('存在未知的问答用例编号')
    manifest = read('embedding_cache_manifest.json')
    profile = EmbeddingProfile('openai', settings.embedding_model, manifest['profile']['embedding_dimension'], False)

    texts = [part for filename, data in documents for _, part in _prepare_text(filename, data, False, True)[2]]
    texts.extend(case['question'] for case in cases)
    vectors = load_vectors(texts, vars(profile), args.cache, args.populate_cache)

    def embed(texts):
        return [vectors[sha256(text)] for text in texts]

    scope = 'hybrid_qa_' + uuid4().hex
    generation_available = args.live
    engine = create_engine(PostgresSettings(url=pg_url))
    factory = create_session_factory(engine)
    rows = []
    try:
        async with AsyncExitStack() as resources:
            folder = resources.enter_context(TemporaryDirectory(prefix=scope, ignore_cleanup_errors=True))
            client = MilvusClient(str(Path(folder) / 'vectors.db'))
            store = MeasuredStore(client, 'rag_migration_hybrid_' + scope, profile)
            try:
                store.provision()
                client.load_collection(collection_name=store.collection, timeout=30)
                async with factory.begin() as session:
                    session.add(KnowledgeBase(id=scope, name=scope, name_key=scope))
                    session.add(DocumentCategory(id=scope, label=scope, label_key=scope))
                    if args.live:
                        password, salt = uuid4().hex, uuid4().bytes
                        session.add(WorkspaceUser(
                            username=scope, display_name='RAG 评测账号', role='member',
                            module_permissions_json='["chat","knowledge"]',
                            password_hash=salt.hex() + ':' + password_digest(SecretStr(password), salt),
                        ))
                for filename, data in documents:
                    document = await stage_version(factory, knowledge_base_id=scope, category_id=scope,
                                                   logical_id=None, filename=filename, content=data,
                                                   store=store, parent_child=True)
                    result = await execute_index(factory, knowledge_base_id=scope, logical_id=document['logical_id'],
                                                 document_id=document['document_id'], store=store, embed=embed)
                    if result != {'status': 'ready', 'published': True}:
                        raise RuntimeError(f'索引未发布：{filename}')

                if args.live:
                    capture = {}
                    app = generation_app(pg_url, generation_runtime(store, embed, args.threshold, capture), args.before)
                    await resources.enter_async_context(app.router.lifespan_context(app))
                    qa_client = await resources.enter_async_context(httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url='http://evaluation',
                    ))
                    (await qa_client.post('/workspace/login', json={'username': scope, 'password': password})).raise_for_status()
                    (await qa_client.post('/chat_session', json={'session_id': scope, 'mode': 'agent'})).raise_for_status()

                for case in cases:
                    if args.case and case['id'] not in args.case:
                        continue
                    store.leg_counts = {}
                    hits = await retrieve(
                        factory, store, embed([case['question']])[0], knowledge_base_id=scope,
                        profile=profile, limit=3, threshold=args.threshold, question=case['question'],
                    )
                    source = Path(case['expected_source']).name if case['expected_source'] else None
                    quote = normalize(case['evidence_quote']) if source else None
                    rank = next((i for i, hit in enumerate(hits, 1) if hit['file_name'] == source
                                 and quote in normalize(hit['text'])), None)
                    accepted = False
                    if rank:
                        citation = build_source_label(hits[rank - 1])
                        accepted = bool(validate_citations(f'{case["evidence_quote"]}[来源: {citation}]', hits))
                    rows.append(dict(
                        id=case['id'], category=case['category'], expected_file=source, evidence_rank=rank,
                        file_hit=any(hit['file_name'] == source for hit in hits) if source else None,
                        no_evidence=not hits, citation_contract=accepted if source else None,
                        refusal_fixture_contract=assess_refusal_contract(hits) if case['should_reject'] else None,
                        candidates=[build_source_label(hit) for hit in hits], leg_counts=store.leg_counts,
                    ))
                    if generation_available:
                        rows[-1]['generation'] = await assess_answer(qa_client, scope, capture, case, hits, quote, source)
                        print(case['id'], rows[-1]['generation']['status'], flush=True)
                        if rows[-1]['generation'].get('http_status') in (401, 403):
                            generation_available = False
                    elif args.live:
                        rows[-1]['generation'] = dict(status='skipped_credentials')
            finally:
                client.close()
                async with factory.begin() as session:
                    await session.execute(delete(Conversation).where(Conversation.id == f'knowledge_base:{scope}'))
                    await session.execute(delete(LogicalDocument).where(LogicalDocument.knowledge_base_id == scope))
                    await session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == scope))
                    await session.execute(delete(DocumentCategory).where(DocumentCategory.id == scope))
                    if args.live:
                        await session.execute(delete(Conversation).where(Conversation.id == scope))
                        await session.execute(delete(WorkspaceUser).where(WorkspaceUser.username == scope))
    finally:
        await engine.dispose()

    positive = [row for row in rows if row['expected_file']]
    negative = [row for row in rows if not row['expected_file']]
    metrics = dict(
        file_hit_at_3=ratio([row['file_hit'] for row in positive]),
        evidence_hit_at_3=ratio([row['evidence_rank'] is not None for row in positive]),
        evidence_hit_at_1=ratio([row['evidence_rank'] == 1 for row in positive]),
        evidence_mrr=round(sum(1 / row['evidence_rank'] for row in positive if row['evidence_rank'])
                           / len(positive), 4) if positive else None,
        citation_contract=ratio([row['citation_contract'] for row in positive]),
        refusal_fixture_contract=ratio([row['refusal_fixture_contract'] for row in negative]),
        empty_context_on_refusal_questions=ratio([row['no_evidence'] for row in negative]),
    )
    if args.live:
        skipped = {'generation_error', 'skipped_credentials'}
        metrics.update(
            generated_gold_citation=ratio([row['generation'].get('expected_citation', False)
                                          for row in positive if row['generation']['status'] not in skipped]),
            refusal_contract=ratio([row['generation']['status'] == 'refused'
                                    for row in negative if row['generation']['status'] not in skipped]),
            generation_errors=sum(row['generation']['status'] == 'generation_error' for row in rows),
        )
    report = dict(
        corpus_sha256=fingerprint(args.dataset or CORPUS), cases_sha256=fingerprint(args.dataset or CASES),
        profile=vars(profile),
        cache_sha256=fingerprint(args.cache),
        threshold=args.threshold, top_k=3, documents=len(documents), chunks=len(texts) - len(cases),
        generation=settings.llm_model if args.live else 'not_run',
        router_revision=_BEFORE_ROUTER if args.before else 'working_tree', metrics=metrics, results=rows,
    )
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')
    print(json.dumps(metrics, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--populate-cache', action='store_true', help='为冻结缓存缺少的样例文本生成向量')
    parser.add_argument('--threshold', type=float, default=.6)
    parser.add_argument('--live', action='store_true', help='使用已授权的配置运行最多 25 道生成评测')
    parser.add_argument('--before', action='store_true', help='使用修复前提交的问答路由')
    parser.add_argument('--case', action='append', help='仅运行指定用例，可重复指定')
    parser.add_argument('--dataset', type=Path, help='包含内嵌 Markdown 与题目的 JSON 文件')
    args = parser.parse_args()
    if args.before and not args.live:
        parser.error('--before 需要与 --live 一起使用')
    asyncio.run(evaluate(args))
