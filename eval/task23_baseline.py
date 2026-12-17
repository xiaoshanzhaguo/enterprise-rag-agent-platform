"""Freeze reviewed diagnostic cases and replay retrieval without model calls."""
import argparse
import asyncio
from dataclasses import asdict
from hashlib import sha256
from itertools import permutations
import json
from math import log2
from pathlib import Path
import re
from statistics import mean
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from eval import dev_hybrid_qa as base
from eval.dev_retrieval_baseline import context_for
from backend.modules.documents.repository import eligible_document_ids, hydrate_visible_chunks
from backend.rag.parent_child_chunker import split_parent_child_chunks
from backend.rag.service import render_rag_context

ROOT = Path('eval')
MODES = ('bm25', 'dense', 'rrf')
FIELDS = ('答案边界', '必要事实及原文', '混淆条款', '保留用途')
STAGES = ('pool', 'top1', 'top3', 'top5', 'budget')


def read(name):
    return json.loads((ROOT / name).read_text(encoding='utf-8'))


def fingerprint(name):
    return sha256((ROOT / name).read_bytes()).hexdigest()


def write(path, data):
    with Path(path).open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def freeze():
    review = (ROOT / 'task22-review.md').read_text(encoding='utf-8')
    blocks = dict(re.findall(r'^## (\S+) [^\n]+\n(.*?)(?=^## |\Z)', review, re.M | re.S))
    rows = read('task22-candidates.json')
    assert set(blocks) == {row['id'] for row in rows}
    docs = {doc['filename']: doc['text'] for doc in read('synthetic_enterprise_qa.json')['documents']}
    caches = [read('local/hybrid-qa-consistent-v2-cache.json'), read('local/synthetic-enterprise-v1-cache.json')]
    accepted, excluded = [], []
    for row in rows:
        block = blocks[row['id']]
        marks = {field: re.findall(r'([√×□])[　 ]*' + field, block) for field in FIELDS}
        notes = re.findall(r'^\*\*批注[：:]\*\*[　 ]*(.*)$', block, re.M)
        review_info = dict(checks={field: (values[0] if len(values) == 1 else None)
                                   for field, values in marks.items()}, notes=notes)
        if any(values != ['√'] for values in marks.values()) or notes:
            excluded.append(dict(id=row['id'], review=review_info, reason='unchecked_or_unresolved'))
            continue
        answer = re.search(r'^\*\*预期答案\*\*[　 ]*(.*)$', block, re.M)[1]
        assert re.search(r'^\*\*问题\*\*[　 ]*(.*)$', block, re.M)[1] == row['question']
        quotes = re.findall(r'^- \*\*必要证据\*\*[　 ]*「(.*?)」', block, re.M)
        assert quotes == [e['text'] for e in row['required']], row['id']
        cache = caches[row['source'].startswith('合成')]
        query_hash = sha256(row['question'].encode()).hexdigest()
        assert query_hash == row['query_sha256']
        assert (query_hash in cache['vectors']) == row['query_cached']
        for evidence in row['required'] + row['optional']:
            source = evidence['source']
            doc = docs[source] if source in docs else Path(source).read_text(encoding='utf-8-sig')
            start, stop = evidence['span']
            assert doc[start:stop] == evidence['text']
            assert sha256(doc.encode()).hexdigest() == evidence['lf_text_sha256']
            found = []
            offset = 0
            for parent, section in enumerate(split_parent_child_chunks(doc), 1):
                if evidence['text'] in section.text:
                    found.append(dict(parent=parent, document_child_ordinals=[
                        offset + index for index, child in enumerate(section.children, 1)
                        if evidence['text'] in child]))
                assert all(sha256(child.encode()).hexdigest() in cache['vectors'] for child in section.children)
                offset += len(section.children)
            assert found == evidence['mapping'], (row['id'], evidence)
        assert not row['alternative_sets']
        row['answer'] = answer
        row['review'] = dict(status='passed', **review_info)
        row['required_groups'] = [[e['evidence_id']] for e in row['required']]
        row['cache_profile'] = cache['identity']['profile']
        accepted.append(row)
    return dict(version='task23-diagnostic-v1', scope='reviewed_diagnostic_not_independent',
                accepted_count=len(accepted), multi_evidence_count=sum(len(x['required_groups']) > 1 for x in accepted),
                sources_sha256={name: fingerprint(name) for name in ('task22-review.md', 'task22-candidates.json',
                    'task22-asset-review.md', 'task21-week4.json', 'task21-synthetic.json')},
                excluded=excluded, cases=accepted)


def visible_texts(parents, budget):
    rendered = render_rag_context(parents)
    clipped = rendered.encode()[:budget].decode(errors='ignore')
    cursor = 0
    parts = []
    for parent in parents:
        start = rendered.index(parent['text'], cursor)
        cursor = start + len(parent['text'])
        parts.append(clipped[start:cursor])
    return parts


def groups_in(case, parents, texts=None):
    identifiers = {e['evidence_id'] for e in case['required'] for ix, parent in enumerate(parents)
                   if parent and parent['file_name'] == Path(e['source']).name
                   and parent['version_number'] == int(e['version'][1:])
                   and base.normalize(e['text']) in base.normalize(parent['text'] if texts is None else texts[ix])}
    return {i for i, group in enumerate(case['required_groups']) if identifiers.intersection(group)}


def oracle(case, parents, context, observed):
    pool = groups_in(case, parents)
    best_top, best_budget = len(observed['top3']), len(observed['budget'])
    best_order = None
    if not parents or (best_top == len(pool) and best_budget == len(pool)):
        return dict(top3=best_top, budget=best_budget, improved_order=best_order)
    for order in permutations(parents, min(3, len(parents))):
        top = len(groups_in(case, order))
        budget = len(groups_in(case, order, visible_texts(order, context['budget'])))
        best_top = max(best_top, top)
        if budget > best_budget:
            best_budget = budget
            best_order = [base.build_source_label(p) for p in order]
        if best_top == len(pool) and best_budget == len(pool):
            break
    return dict(top3=best_top, budget=best_budget, improved_order=best_order)


def score(case, raw, mode):
    parents = raw['parents']
    required = len(case['required_groups'])
    before_dedup = groups_in(case, raw['before_dedup'])
    stages = dict(pool=groups_in(case, parents), top1=groups_in(case, parents[:1]),
                  top3=groups_in(case, parents[:3]), top5=groups_in(case, parents[:5]),
                  budget=groups_in(case, parents[:3], raw['context'].get('visible_parent_texts', [])))
    if parents:
        assert visible_texts(parents[:3], raw['context']['budget']) == raw['context']['visible_parent_texts']
    ranks = {i: [rank for rank, parent in enumerate(parents, 1) if i in groups_in(case, [parent])]
             for i in range(required)}
    failures = {}
    for i, rank in ranks.items():
        if not rank:
            failures[i] = ('parent_dedup' if i in before_dedup else
                           'filtering_indeterminate' if None in raw['before_dedup'] else 'candidate_recall')
        elif rank[0] > 3:
            failures[i] = 'top_k'
        elif i not in stages['budget']:
            failures[i] = 'context_budget'
    seen = set()
    dcg = 0
    for rank, parent in enumerate(parents[:5], 1):
        hits = groups_in(case, [parent])
        dcg += len(hits - seen) / log2(1 + rank)
        seen |= hits
    locations = {}
    for evidence in case['required']:
        for mapping in evidence['mapping']:
            key = (evidence['source'], mapping['parent'])
            locations.setdefault(key, set()).update(i for i, group in enumerate(case['required_groups'])
                                                     if evidence['evidence_id'] in group)
    ideal = 0
    for order in permutations(locations.values(), min(5, len(locations))):
        seen = set()
        gain = 0
        for rank, hits in enumerate(order, 1):
            gain += len(hits - seen) / log2(1 + rank)
            seen |= hits
        ideal = max(ideal, gain)
    return dict(stages={key: sorted(value) for key, value in stages.items()},
                ranks=ranks, failures=failures, before_dedup=sorted(before_dedup),
                parent_order=[base.build_source_label(p) for p in parents],
                child_ranking=raw['ranking'], single_hydration_order=[
                    base.build_source_label(p) if p else None for p in raw['before_dedup']],
                budget_visible_parents=raw['context'].get('visible_parent_texts', []),
                version_violations=raw['version_violations'], nonempty=bool(raw['ranking']),
                mrr5=next((1 / j for j in range(1, 6) if any(j in v for v in ranks.values())), 0),
                ndcg5=dcg / ideal if ideal else None,
                oracle=oracle(case, parents, raw['context'], stages) if mode == 'rrf' and required else None)


def summarize(rows, mode):
    scored = [(r, r['modes'][mode]) for r in rows if mode in r['modes']]
    positives = [(r, m) for r, m in scored if r['groups']]
    multi = [(r, m) for r, m in positives if r['groups'] > 1]
    negatives = [m for r, m in scored if not r['groups']]
    return dict(coverage={stage: [sum(len(m['stages'][stage]) for r, m in positives),
                                  sum(r['groups'] for r, m in positives)] for stage in STAGES},
                multi_complete={stage: [sum(len(m['stages'][stage]) == r['groups'] for r, m in multi),
                                        len(multi)] for stage in ('top3', 'budget')},
                mrr5=mean(m['mrr5'] for _, m in positives) if positives else None,
                ndcg5=mean(m['ndcg5'] for _, m in positives) if positives else None,
                nonempty_negatives=[sum(m['nonempty'] for m in negatives), len(negatives)],
                version_violations=sum(m['version_violations'] for _, m in scored))


async def bm25_holdout(cases, output):
    items = {}

    async def only_sparse(factory, store, _unused, **kwargs):
        scope = kwargs['knowledge_base_id']
        store._check_collection(kwargs['profile'])
        async with factory() as session:
            ids = await eligible_document_ids(session, scope)
            assert ids and re.fullmatch(r'[A-Za-z0-9_.:-]+', scope)
            filters = f'knowledge_base_id == {json.dumps(scope)} and document_id in {json.dumps(sorted(ids))}'
            for case in cases:
                hits = await asyncio.to_thread(store._search_leg, case['question'], 'sparse', 'BM25',
                                               filters, 'knowledge_base_id', scope, set(ids), limit=10)
                parents = await hydrate_visible_chunks(session, scope, hits)
                before = []
                for hit in hits:
                    recovered = await hydrate_visible_chunks(session, scope, [hit])
                    before.append(recovered[0] if recovered else None)
                for p in parents:
                    p['retrieval_mode'] = 'hybrid'  # Same rendered metadata as Task 2.1 BM25.
                items[case['id']] = dict(question=case['question'], ranking=[asdict(h) for h in hits],
                    parents=parents, before_dedup=before, context=await context_for(parents[:3], case['question']),
                    version_violations=sum(h.document_id not in ids for h in hits)
                    + sum(p['document_id'] not in ids for p in parents))
        return []

    def blocked(*args, **kwargs):
        raise AssertionError('Model APIs forbidden')

    with TemporaryDirectory() as tmp, patch.object(base, 'retrieve', only_sparse), patch.object(
            base, 'generate_embeddings', blocked):
        await base.evaluate(SimpleNamespace(dataset=None, case=['hr_01'], populate_cache=False, live=False,
                            before=False, threshold=.6, cache=ROOT / 'local/hybrid-qa-consistent-v2-cache.json',
                            output=Path(tmp) / 'discard.json'))
    assert set(items) == {case['id'] for case in cases}
    write(output, items)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['freeze', 'holdout', 'score'])
    parser.add_argument('output')
    parser.add_argument('--frozen', default='task23-frozen.json')
    parser.add_argument('--holdout', default='task23-bm25-holdout.json')
    args = parser.parse_args()
    if args.action == 'freeze':
        write(args.output, freeze())
        return
    frozen = read(args.frozen)
    assert all(fingerprint(name) == value for name, value in frozen['sources_sha256'].items())
    holdout_cases = [case for case in frozen['cases'] if not case['query_cached']]
    if args.action == 'holdout':
        asyncio.run(bm25_holdout(holdout_cases, args.output))
        return
    reports = [read(name) for name in ('task21-week4.json', 'task21-synthetic.json')]
    assert all(report['candidate_k'] == 10 and report['rrf_constant'] == 60 and report['budget_bytes'] == 4096
               and report['setup']['threshold'] == .6 and not any(report['model_calls'].values())
               for report in reports)
    holdout = read(args.holdout)
    rows = []
    for case in frozen['cases']:
        if case['query_cached']:
            saved = reports[case['source'].startswith('合成')]['results'][case['id']]
            assert saved['case']['question'] == case['question']
            raw = saved['modes']
        else:
            saved = holdout[case['id']]
            assert saved['question'] == case['question']
            raw = {'bm25': saved}
        rows.append(dict(id=case['id'], source=case['source'], groups=len(case['required_groups']),
                         modes={mode: score(case, item, mode) for mode, item in raw.items()}))
    paired = [r for r in rows if len(r['modes']) == len(MODES)]
    complete = [r for r in paired if r['groups']]
    ceiling = {stage: [sum(r['modes']['rrf']['oracle'][stage] == r['groups'] for r in complete), len(complete)]
               for stage in ('top3', 'budget')}
    write(args.output, dict(frozen_sha256=fingerprint(args.frozen), holdout_sha256=fingerprint(args.holdout),
                            model_calls=dict(embedding=0,llm=0,rerank=0),
                            paired={mode: summarize(paired, mode) for mode in MODES},
                            holdout_bm25=summarize([r for r in rows if len(r['modes']) == 1], 'bm25'),
                            hybrid_ceiling=ceiling, cases=rows))


if __name__ == '__main__':
    main()

