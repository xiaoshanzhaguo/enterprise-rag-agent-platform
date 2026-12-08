"""在隔离的 Milvus Lite 实例中对照历史向量，无需调用 Embedding。"""
import argparse
import asyncio
import hashlib
import json
import math
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
from backend.modules.conversations import models as conversations_models
from backend.modules.workspace import models as workspace_models
from backend.modules.documents.repository import eligible_document_ids
from backend.modules.documents.retrieval import retrieve
from backend.rag.milvus_adapter import ChunkVector, EmbeddingProfile, MilvusChunkStore


async def audit(backup, output):
    from chromadb import PersistentClient
    from chromadb.config import Settings
    from pymilvus import MilvusClient

    if (backup/'manifest.json').is_file():
        manifest = json.loads((backup/'manifest.json').read_text(encoding='utf-8'))
        for relative, digest in manifest['chroma_files_sha256'].items():
            path = (backup/'chroma'/relative).resolve()
            if not path.is_relative_to((backup/'chroma').resolve()) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError('Chroma 备份文件摘要不符')
    else:
        raise ValueError('需要具有摘要清单的独立备份')
    output.mkdir(exist_ok=False, parents=True)
    profile = EmbeddingProfile('openai', 'qwen3.7-text-embedding-flash', 1024, False)
    with TemporaryDirectory(prefix='phase1c-chroma-', ignore_cleanup_errors=True) as scratch:
        clone = Path(scratch)/'chroma'
        shutil.copytree(backup/'chroma', clone)
        chroma = PersistentClient(path=str(clone), settings=Settings(anonymized_telemetry=False))
        milvus = MilvusClient(str(output/'vectors.db'))
        engine = create_engine(PostgresSettings())
        try:
            if engine.url.database != 'rag_migration_catalog':
                raise ValueError('对照只允许访问 Phase 1C 数据导入库')
            old = chroma.get_collection('rag_chunks', embedding_function=None)
            data = old.get(include=['embeddings', 'metadatas'])
            rows = [ChunkVector(meta['session_id'], meta['knowledge_base_id'], meta['document_id'],
                                meta['db_chunk_id'], [float(value) for value in vector])
                    for meta, vector in zip(data['metadatas'], data['embeddings'], strict=True)]
            if len(rows) != 68 or [row.vector_id for row in rows] != data['ids']:
                raise ValueError('历史向量 ID 或数量不符')
            name = 'rag_migration_replay_' + uuid4().hex
            store = MilvusChunkStore(milvus, name, profile)
            store.provision()
            store.upsert(rows, profile=profile)
            store.upsert(rows, profile=profile)
            assert milvus.get_collection_stats(collection_name=name)['row_count'] == len(rows)
            factory = create_session_factory(engine)
            details = []
            for scope in sorted({row.knowledge_base_id for row in rows}):
                async with factory() as session:
                    eligible = await eligible_document_ids(session, scope)
                queries = [row for row in rows if row.knowledge_base_id == scope and row.document_id in eligible]
                for query in sorted(queries, key=lambda row: row.chunk_id)[:4]:
                    base_filter = {'$and': [{'knowledge_base_id': scope}, {'document_id': {'$in': eligible}}]}
                    count = min(5, len(queries))
                    expected = old.query(query_embeddings=[query.embedding], n_results=count,
                                         where=base_filter, include=['distances'])
                    actual = store.search(query.embedding, profile=profile, active_document_ids=eligible,
                                          knowledge_base_id=scope, limit=count)
                    left = dict(zip(expected['ids'][0], expected['distances'][0], strict=True))
                    right = {hit.vector_id: hit.distance for hit in actual}
                    assert len(left) == len(right) == count
                    same_distances = all(math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-5)
                                         for a, b in zip(left.values(), right.values(), strict=True))
                    if not same_distances:
                        raise ValueError('向量库的 L2 排名距离不同')
                    # 并列时允许 ID 换位，逐条核对实际命中的距离和阈值。
                    vectors = {row.vector_id: row.embedding for row in queries}
                    for hit in actual:
                        distance = sum((a-b)**2 for a,b in zip(query.embedding, vectors[hit.vector_id], strict=True))
                        assert math.isclose(hit.distance, distance, abs_tol=1e-5, rel_tol=1e-5)
                    hydrated = await retrieve(factory, store, query.embedding, knowledge_base_id=scope,
                                              profile=profile, limit=count, threshold=.6)
                    filtered = [hit for hit in actual if hit.score >= .6]
                    assert [row['db_chunk_id'] for row in hydrated] == [hit.chunk_id for hit in filtered]
                    expected_count = sum(round(1/(1+distance),4) >= .6 for distance in left.values())
                    assert expected_count == len(filtered)
                    details.append(dict(query_chunk_id=query.chunk_id, top_k=count,
                                        same_order=list(left)==list(right), threshold_count=expected_count,
                                        max_distance_error=max(abs(a-b) for a,b in zip(left.values(),right.values()))))
            assert details
            removed = rows[0].vector_id
            store.delete([removed], profile=profile)
            store.delete([removed], profile=profile)
            assert milvus.get_collection_stats(collection_name=name)['row_count'] == len(rows)-1
            # 对照仍在隔离集合内进行，恢复已验证的测试行供后续模型验收复用。
            store.upsert([rows[0]], profile=profile)
            assert milvus.get_collection_stats(collection_name=name)['row_count'] == len(rows)
            report = dict(engine=milvus.get_server_version(), vectors=len(rows), dimension=profile.dimension,
                          collection=name, queries=details, repeated_upsert=True, repeated_delete=True,
                          embedding_api_calls=0)
            (output/'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
            return report
        finally:
            await engine.dispose()
            milvus.close()
            chroma._system.stop()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('backup', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    print(asyncio.run(audit(args.backup.resolve(), args.output.resolve())))
