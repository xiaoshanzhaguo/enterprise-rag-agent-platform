"""Summarize the frozen single-excerpt retrieval baseline JSON files."""
import argparse
from collections import Counter
import json
from math import ceil, log2
from pathlib import Path
from statistics import median


def summarize(path):
    report = json.loads(path.read_text(encoding='utf-8'))
    rows = list(report['results'].values())
    positives = [row for row in rows if row['case']['expected_source']]
    negatives = [row for row in rows if not row['case']['expected_source']]
    mapped = [row for row in positives if row['gold_parent_indices']]
    print(path, 'positive/negative/mapped', len(positives), len(negatives), len(mapped), report['cold'])
    for mode in ('bm25', 'dense', 'rrf'):
        scored = [row['modes'][mode] for row in mapped]
        pool = sum(row['rank'] is not None for row in scored)
        recalls = [sum(0 < (row['rank'] or 0) <= k for row in scored) for k in (1, 3, 5)]
        ranks = [row['rank'] for row in scored if 0 < (row['rank'] or 0) <= 5]
        latency = sorted(t for row in rows for t in row['modes'][mode]['latency_ms'])
        print(mode, 'pool', pool, 'recall', recalls,
              'MRR@5', round(sum(1 / rank for rank in ranks) / len(scored), 4),
              'nDCG@5', round(sum(1 / log2(rank + 1) for rank in ranks) / len(scored), 4),
              'visible', sum(row['visible'] for row in scored),
              'negative nonempty', sum(bool(row['modes'][mode]['ranking']) for row in negatives),
              'violations', sum(row['modes'][mode]['version_violations'] for row in rows),
              'P50/P95 ms', round(median(latency), 2), round(latency[ceil(.95 * len(latency)) - 1], 2),
              'failures', dict(Counter(row['modes'][mode]['failure'] for row in positives)))
    for row in rows:
        print(row['case']['id'], *((row['modes'][mode]['rank'], row['modes'][mode]['visible'],
                                   len(row['modes'][mode]['ranking']), row['modes'][mode]['failure'])
                                  for mode in ('bm25', 'dense', 'rrf')))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reports', type=Path, nargs='+')
    for report in parser.parse_args().reports:
        summarize(report)
