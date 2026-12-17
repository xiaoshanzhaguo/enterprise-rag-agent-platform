"""Zero-model, same-index retrieval comparison using the existing hybrid evaluator."""
import argparse
import asyncio
from dataclasses import asdict
from importlib.metadata import version
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select, text

from eval import dev_hybrid_qa as base
from backend.modules.documents import retrieval
from backend.modules.documents.models import Document, ParentChunk
from backend.modules.documents.qa import generate_deltas
from backend.rag import milvus_adapter

MODES = ('bm25', 'dense', 'rrf')


class ComparisonStore(base.MeasuredStore):
    mode = 'rrf'

    def search(self, *args, **kwargs):
        self.legs = {}
        self.ranking = super().search(*args, **kwargs)
        return self.ranking

    def _search_leg(self, query, vector_field, *args, **kwargs):
        wanted = {'bm25': 'sparse', 'dense': 'embedding'}.get(self.mode)
        if wanted and wanted != vector_field:
            return []
        hits = super()._search_leg(query, vector_field, *args, **kwargs)
        self.legs[vector_field] = hits
        return hits


async def context_for(rows, question):
    captured = {}

    def capture(prompt, evidence, question):
        remaining = 4096 - len(prompt.encode()) - len(question.encode())
        captured.update(prompt=prompt, budget=remaining, context=evidence.encode()[:remaining].decode(
            'utf-8', errors='ignore'), original_context_bytes=len(evidence.encode()))
        cursor = 0
        visible = []
        for row in rows:
            start = evidence.index(row['text'], cursor)
            cursor = start + len(row['text'])
            visible.append(captured['context'][start:cursor])
        captured['visible_parent_texts'] = visible
        return ''

    runtime = SimpleNamespace(stream_answer=None, answer=capture)
    async for _ in generate_deltas(runtime, rows, question):
        pass
    return captured


async def run(args):
    dataset = json.loads(args.dataset.read_text(encoding='utf-8')) if args.dataset else None
    cases = dataset['cases'] if dataset else base.load_dataset()[0]
    cases = [row for row in cases if row['category'] != 'process']
    by_question = {case['question']: case for case in cases}
    results = {}
    environment = {}
    original_hydrate = retrieval.hydrate_visible_chunks
    original_fuse = milvus_adapter._fuse_rrf
    cold = {}

    async def compare(factory, store, embedding, **kwargs):
        question = kwargs['question']
        case = by_question[question]
        if not environment:
            async with factory() as session:
                environment['postgres'] = await session.scalar(text('show server_version'))
                environment['migration'] = await session.scalar(text('select version_num from alembic_version'))

        def fuse(*rankings):
            if store.mode == 'bm25':
                return rankings[1]
            if store.mode == 'dense':
                return rankings[0]
            return original_fuse(*rankings)

        async def hydrated(session, scope, hits):
            nonlocal parents
            parents = await original_hydrate(session, scope, hits)
            return parents

        async def measure(mode):
            nonlocal parents
            parents = []
            store.mode = mode
            start = perf_counter()
            await retrieval.retrieve(factory, store, embedding, **{**kwargs, 'limit': 5})
            return 1000 * (perf_counter() - start)

        parents = []
        with patch.object(milvus_adapter, '_fuse_rrf', fuse), patch.object(
                retrieval, 'hydrate_visible_chunks', hydrated):
            if not cold:
                cold['first_query_rrf_ms'] = await measure('rrf')
                for mode in MODES:
                    await measure(mode)

            source = Path(case['expected_source']).name if case['expected_source'] else None
            quote = case['evidence_quote'] if source else None
            async with factory() as session:
                gold_parents = (await session.execute(select(ParentChunk, Document.file_name).join(Document).where(
                    Document.id.in_(await retrieval.eligible_document_ids(session, kwargs['knowledge_base_id']))
                ))).all() if source else []

            def supports(filename, body):
                return bool(source == filename and quote and base.normalize(quote) in base.normalize(body))

            mapped = [p.chunk_index for p, filename in gold_parents
                      if supports(filename, '\n'.join([*p.section_path, p.chunk_text]))]
            row = dict(case=case, gold_parent_indices=mapped, modes={})
            for mode in MODES:
                times = [await measure(mode) for _ in range(args.repeats)]
                ranked = parents
                context = await context_for(ranked[:3], question)
                rank = next((i for i, p in enumerate(ranked, 1) if supports(p['file_name'], p['text'])), None)
                visible = any(supports(p['file_name'], visible) for p, visible in
                              zip(ranked, context.get('visible_parent_texts', [])))
                async with factory() as session:
                    allowed = set(await retrieval.eligible_document_ids(session, kwargs['knowledge_base_id']))
                    violations = sum(hit.document_id not in allowed for hit in store.ranking)
                    violations += sum(p['document_id'] not in allowed for p in ranked)
                    raw_hydration = []
                    for hit in store.ranking:
                        hit_rows = await original_hydrate(session, kwargs['knowledge_base_id'], [hit])
                        raw_hydration.append(hit_rows[0] if hit_rows else None)
                before_dedup = any(p and supports(p['file_name'], p['text']) for p in raw_hydration)
                failure = None
                if source:
                    if not mapped:
                        failure = 'gold_mapping'
                    elif rank is None:
                        failure = 'parent_dedup' if before_dedup else (
                            'filtering_indeterminate' if None in raw_hydration else 'candidate_recall')
                    elif rank > 3:
                        failure = 'top_k'
                    elif not visible:
                        failure = 'context_budget'
                row['modes'][mode] = dict(
                    legs={k: [asdict(h) for h in v] for k, v in store.legs.items()},
                    ranking=[asdict(h) for h in store.ranking], before_dedup=raw_hydration,
                    parents=ranked, rank=rank, visible=visible, context=context, latency_ms=times,
                    version_violations=violations, failure=failure,
                )
            results[case['id']] = row
        return row['modes']['rrf']['parents'][:3]

    def blocked(*args, **kwargs):
        raise AssertionError('Model call blocked in retrieval baseline')

    if args.output.exists():
        raise FileExistsError(args.output)
    with TemporaryDirectory() as temporary, patch.object(base, 'retrieve', compare), patch.object(base, 'MeasuredStore', ComparisonStore), patch.object(
            base, 'generate_embeddings', blocked):
        staging = Path(temporary) / 'legacy.json'
        await base.evaluate(SimpleNamespace(
            dataset=args.dataset, case=None, cache=args.cache, populate_cache=False, live=False,
            before=False, threshold=.6, output=staging,
        ))
        history = json.loads(staging.read_text(encoding='utf-8'))
    git = ['git', '--no-optional-locks', '-c', f'safe.directory={Path.cwd().as_posix()}']
    metadata = {key: subprocess.check_output([*git, *command], text=True).strip()
                for key, command in {'commit': ['rev-parse', 'HEAD'],
                                     'status': ['status', '--porcelain', '--branch']}.items()}
    identities = {path: base.fingerprint(Path(path)) for path in (
        'backend/modules/documents/qa.py', 'backend/rag/service.py', 'backend/services/agent_service.py',
        'backend/phase1c_models.py', 'backend/rag/milvus_adapter.py', 'backend/rag/parent_child_chunker.py',
        'backend/modules/documents/retrieval.py', 'backend/modules/documents/repository.py',
        'eval/dev_hybrid_qa.py', 'eval/dev_retrieval_baseline.py',
    )}
    history.pop('results')
    history.pop('metrics')
    report = dict(**metadata, environment={**environment, 'pymilvus': version('pymilvus'),
                                          'milvus_lite': version('milvus-lite')},
                  setup=history, candidate_k=10, rrf_constant=60, budget_bytes=4096,
                  final_k=[1, 3, 5], cold=cold, repetitions=args.repeats, implementation_sha256=identities,
                  command=[sys.executable, '-B', '-m', 'eval.dev_retrieval_baseline', *sys.argv[1:]],
                  model_calls=dict(embedding=0, llm=0, rerank=0), results=results)
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--dataset', type=Path)
    parser.add_argument('--repeats', type=int, default=5)
    options = parser.parse_args()
    if options.repeats < 1:
        parser.error('--repeats must be positive')
    asyncio.run(run(options))

