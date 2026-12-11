"""Milvus Chunk 存储。文档发布和可见性由 PostgreSQL 事务管理。"""
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from math import isfinite
import re


_UPSERT_BATCH_SIZE = 128
_HYBRID_CANDIDATES = 10
_RRF_CONSTANT = 60


@dataclass(frozen=True)
class EmbeddingProfile:
    provider: str
    model: str
    dimension: int
    normalize: bool

    def fingerprint(self):
        return sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class ChunkVector:
    session_id: str
    knowledge_base_id: str
    document_id: int
    chunk_id: int
    embedding: list[float]
    text: str | None = None

    @property
    def vector_id(self):
        return f'{self.session_id}:{self.chunk_id}'


@dataclass(frozen=True)
class MilvusHit:
    vector_id: str
    document_id: int
    chunk_id: int
    score: float
    distance: float | None = None


def _fuse_rrf(*rankings: list[MilvusHit]) -> list[MilvusHit]:
    """按两路名次融合。同一子块在一路中只计一次。"""
    hits = {}
    scores = {}
    for ranking in rankings:
        seen = set()
        for rank, hit in enumerate(ranking, 1):
            key = (hit.document_id, hit.chunk_id)
            if key in seen:
                continue
            seen.add(key)
            hits.setdefault(key, hit)
            scores[key] = scores.get(key, 0.0) + 1 / (_RRF_CONSTANT + rank)
    ordered = sorted(scores, key=lambda key: (-scores[key], key))
    return [replace(hits[key], score=scores[key]) for key in ordered]


class MilvusChunkStore:
    def __init__(self, client, collection: str, profile: EmbeddingProfile, *, hybrid=False, analyzer=None):
        if not re.fullmatch(r'rag_migration_[a-zA-Z0-9_]{1,60}', collection):
            raise ValueError('Use a dedicated migration collection')
        if not profile.provider or not profile.model or not 1 <= profile.dimension <= 32768:
            raise ValueError('Invalid embedding profile')
        if hybrid != collection.startswith('rag_migration_hybrid_'):
            raise ValueError('混合检索必须使用独立的 rag_migration_hybrid_ 集合')
        self.client = client
        self.collection = collection
        self.profile = profile
        self.hybrid = hybrid
        self.analyzer = analyzer or {'tokenizer': 'jieba'}
        # Lite 的多索引查询按字段名识别索引。旧集合保留原有索引命名。
        self.dense_index = 'embedding' if hybrid else 'chunks_l2'
        self.description = 'rag-migration-l2-v1:' + profile.fingerprint()
        self.profile_field = 'profile_' + profile.fingerprint()

    def provision(self):
        """显式创建集合，仅供运维初始化调用。"""
        from pymilvus import DataType

        schema = self.client.create_schema(auto_id=False, enable_dynamic_field=False,
                                           description=self.description)
        schema.add_field('id', DataType.VARCHAR, is_primary=True, max_length=512)
        schema.add_field('session_id', DataType.VARCHAR, max_length=384)
        schema.add_field('knowledge_base_id', DataType.VARCHAR, max_length=384)
        schema.add_field('document_id', DataType.INT64)
        schema.add_field('chunk_id', DataType.INT64)
        schema.add_field('embedding', DataType.FLOAT_VECTOR, dim=self.profile.dimension)
        schema.add_field(self.profile_field, DataType.BOOL, default_value=True)
        params = self.client.prepare_index_params()
        params.add_index(field_name='embedding', index_name=self.dense_index, index_type='FLAT', metric_type='L2')
        if self.hybrid:
            from pymilvus import Function, FunctionType

            # 与课程一致，由 Milvus 根据正文生成 BM25 稀疏向量。
            schema.add_field('text', DataType.VARCHAR, max_length=65535, enable_analyzer=True,
                             analyzer_params=self.analyzer)
            schema.add_field('sparse', DataType.SPARSE_FLOAT_VECTOR)
            schema.add_function(Function(name='chunks_bm25', function_type=FunctionType.BM25,
                                         input_field_names=['text'], output_field_names=['sparse']))
            params.add_index(field_name='sparse', index_name='sparse', index_type='SPARSE_INVERTED_INDEX',
                             metric_type='BM25')
        self.client.create_collection(collection_name=self.collection, schema=schema, index_params=params,
                                      consistency_level='Strong', timeout=30)

    def _check_collection(self, profile):
        if profile != self.profile:
            raise ValueError('Embedding profile mismatch')
        details = self.client.describe_collection(collection_name=self.collection, timeout=5)
        vector = next((field for field in details['fields'] if field['name'] == 'embedding'), {})
        index = self.client.describe_index(collection_name=self.collection, index_name=self.dense_index, timeout=5)
        # Lite 不保留描述，通过已落盘的 Schema 字段绑定 Profile。
        profile_bound = (self.description == details.get('description')
                         or self.profile_field in {field['name'] for field in details['fields']})
        if (not index or not profile_bound or vector.get('params', {}).get('dim') != profile.dimension
                or index.get('metric_type') != 'L2' or index.get('field_name') != 'embedding'):
            raise ValueError('Milvus collection profile mismatch')
        fields = {field['name'] for field in details['fields']}
        if self.hybrid != ('sparse' in fields):
            raise ValueError('Milvus 集合与检索模式不匹配')
        if self.hybrid:
            sparse = self.client.describe_index(collection_name=self.collection, index_name='sparse', timeout=5)
            if not sparse or 'text' not in fields or sparse.get('metric_type') != 'BM25' or sparse.get('field_name') != 'sparse':
                raise ValueError('Milvus 集合缺少匹配的 BM25 索引')

    def _check_vector(self, vector):
        if len(vector) != self.profile.dimension or any(not isfinite(value) for value in vector):
            raise ValueError('Invalid embedding shape or value')

    def upsert(self, chunks: list[ChunkVector], *, profile: EmbeddingProfile):
        """完整校验输入后分批写入，使用稳定 ID 允许失败后重放。"""
        if not chunks:
            return
        rows = []
        for chunk in chunks:
            self._check_vector(chunk.embedding)
            if not chunk.session_id or min(chunk.document_id, chunk.chunk_id) <= 0:
                raise ValueError('Invalid chunk identity')
            if (len(chunk.vector_id.encode()) > 512 or len(chunk.session_id.encode()) > 384
                    or len(chunk.knowledge_base_id.encode()) > 384):
                raise ValueError('Chunk scope exceeds Milvus storage limits')
            rows.append({
                'id': chunk.vector_id, 'session_id': chunk.session_id, 'knowledge_base_id': chunk.knowledge_base_id,
                'document_id': chunk.document_id, 'chunk_id': chunk.chunk_id, 'embedding': chunk.embedding,
            })
            if self.hybrid:
                if not chunk.text or not chunk.text.strip() or len(chunk.text.encode('utf-8')) > 65535:
                    raise ValueError('混合索引需要有效的子块正文')
                rows[-1]['text'] = chunk.text
        if len({row['id'] for row in rows}) != len(rows):
            raise ValueError('Repeated chunk in the same batch')
        self._check_collection(profile)
        for offset in range(0, len(rows), _UPSERT_BATCH_SIZE):
            batch = rows[offset:offset + _UPSERT_BATCH_SIZE]
            result = self.client.upsert(collection_name=self.collection, data=batch, timeout=10)
            if result.get('upsert_count') != len(batch):
                raise RuntimeError('Milvus 未确认写入本批次的全部向量')

    def search(self, embedding, *, profile, active_document_ids, knowledge_base_id=None, session_id=None,
               limit=3, threshold=0.0, question=None):
        """接收由 SQL 生成的有效文档白名单，并复核返回结果。"""
        eligible = set(active_document_ids)
        if not eligible:
            return []
        if bool(knowledge_base_id) == bool(session_id) or not 1 <= limit <= 5 or not 0 <= threshold <= 1:
            raise ValueError('Invalid retrieval scope or bounds')
        field = 'knowledge_base_id' if knowledge_base_id else 'session_id'
        scope = knowledge_base_id or session_id
        # Lite 不识别占位符。过滤式仅允许固定字段、安全范围 ID 和整数文档 ID。
        if (not re.fullmatch(r'[A-Za-z0-9_.:-]{1,384}', scope)
                or any(type(identity) is not int or identity <= 0 for identity in eligible)):
            raise ValueError('Invalid filter identifiers')
        self._check_vector(embedding)
        self._check_collection(profile)
        if question is not None and (not self.hybrid or not question.strip()):
            raise ValueError('混合检索需要 BM25 集合和非空问题')
        scope_filter = f'{field} == {json.dumps(scope)} and document_id in {json.dumps(sorted(eligible))}'
        hits = self._search_leg(embedding, 'embedding', 'L2', scope_filter, field, scope, eligible,
                                limit=_HYBRID_CANDIDATES if question is not None else limit, threshold=threshold)
        if question is None:
            return hits
        # 稠密分数与 BM25 分数尺度不同，各自过滤后只融合排名。
        keyword_hits = self._search_leg(question, 'sparse', 'BM25', scope_filter, field, scope, eligible,
                                        limit=_HYBRID_CANDIDATES)
        return _fuse_rrf(hits, keyword_hits)

    def _search_leg(self, query, vector_field, metric, scope_filter, field, scope, eligible, *, limit, threshold=0.0):
        groups = self.client.search(
            collection_name=self.collection, data=[query], anns_field=vector_field, limit=limit,
            filter=scope_filter,
            output_fields=['session_id', 'knowledge_base_id', 'document_id', 'chunk_id'],
            search_params={'metric_type': metric, 'params': {}}, consistency_level='Strong', timeout=10,
        )
        hits = []
        for hit in groups[0] if groups else []:
            item = hit['entity']
            if (item[field] != scope or item['document_id'] not in eligible
                    or hit['id'] != f"{item['session_id']}:{item['chunk_id']}"):
                continue
            distance = float(hit['distance'])
            if not isfinite(distance):
                raise ValueError('Milvus 检索返回了无效分数')
            if metric == 'BM25':
                # Lite 返回负距离，Standalone 返回相关分。保留服务端顺序，只过滤零分。
                if distance != 0:
                    hits.append(MilvusHit(hit['id'], item['document_id'], item['chunk_id'], abs(distance)))
                continue
            if distance < 0:
                raise ValueError('Invalid L2 distance')
            score = round(1 / (1 + distance), 4)
            if score >= threshold:
                hits.append(MilvusHit(hit['id'], item['document_id'], item['chunk_id'], score, distance))
        return hits

    def delete(self, vector_ids, *, profile):
        ids = list(dict.fromkeys(vector_ids))
        if not ids:
            return
        self._check_collection(profile)
        self.client.delete(collection_name=self.collection, ids=ids, timeout=10)
        remaining = self.client.get(collection_name=self.collection, ids=ids, output_fields=['id'],
                                    consistency_level='Strong', timeout=10)
        if remaining:
            raise RuntimeError('Milvus returned an incomplete deletion')
