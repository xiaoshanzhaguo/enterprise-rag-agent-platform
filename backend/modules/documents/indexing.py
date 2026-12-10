"""先持久化文档版本和稳定 Chunk，再执行外部向量写入。"""
from dataclasses import asdict
from datetime import UTC, datetime
import hashlib
import json
import logging
from uuid import uuid4

from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from backend.modules.conversations.models import Conversation
from backend.modules.document_categories.models import DocumentCategory
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.rag.chunker import split_text_into_chunks
from backend.rag.document_text import read_index_text
from backend.rag.milvus_adapter import ChunkVector
from .models import Chunk, Document, IndexTask, LogicalDocument
from .service import VersionConflict, _lock_version

logger = logging.getLogger(__name__)


def timestamp():
    return datetime.now(UTC).isoformat(timespec='seconds')


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _prepare_text(filename: str, content: bytes, extracted_text: bool) -> tuple[str, list[str]]:
    """在线程池中完成解析和切分，并保留切分前的正文用于版本去重。"""
    text = read_index_text(filename, content, extracted_text=extracted_text)
    parts = split_text_into_chunks(text)
    if not parts:
        raise ValueError('文档没有可索引的正文')
    return text, parts


async def stage_version(factory, *, knowledge_base_id, category_id, logical_id, filename, content, store,
                        extracted_text=False):
    """解析放在事务外，版本号和片段在逻辑文档行锁内分配。"""
    text, parts = await run_in_threadpool(_prepare_text, filename, content, extracted_text)
    now = timestamp()
    digest = _digest(text)
    target = _json(dict(profile=asdict(store.profile), collection=store.collection, metric='L2'))
    scope = f'knowledge_base:{knowledge_base_id}'
    async with factory.begin() as session:
        catalog = await session.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id)
                                       .with_for_update())
        category = await session.get(DocumentCategory, category_id)
        if catalog is None or category is None or not category.enabled:
            raise VersionConflict('知识库或文档分类不存在')
        if logical_id:
            logical = await session.scalar(select(LogicalDocument).where(
                LogicalDocument.logical_document_id == logical_id,
                LogicalDocument.knowledge_base_id == knowledge_base_id,
                LogicalDocument.storage_session_id == scope,
            ).with_for_update())
            if logical is None or not logical.enabled:
                raise VersionConflict('逻辑文档不存在或已停用')
            prior = await session.scalar(
                select(IndexTask).join(Document, Document.id == IndexTask.document_id)
                .where(Document.logical_document_id == logical_id, Document.lifecycle_state == 'active',
                       Document.content_sha256 == digest, Document.knowledge_base_type == category_id,
                       IndexTask.target_sha256 == _digest(target)).order_by(Document.version_number.desc()).limit(1)
            )
            if prior:
                return {'operation_id': prior.operation_id, 'document_id': prior.document_id,
                        'logical_id': logical.logical_document_id, 'status': prior.status, 'reused': True}
        else:
            if await session.get(Conversation, scope) is None:
                session.add(Conversation(id=scope, mode='knowledge_base', created_at=now, updated_at=now))
                await session.flush()
            logical = LogicalDocument(logical_document_id=uuid4().hex, storage_session_id=scope,
                                      knowledge_base_id=knowledge_base_id, display_name=filename,
                                      version_counter=0, state_version=1, created_at=now, updated_at=now)
            session.add(logical)
            await session.flush()
        logical.version_counter += 1
        document = Document(session_id=scope, knowledge_base_id=knowledge_base_id, file_name=filename,
                            knowledge_base_type=category_id, content_hash=digest, content_sha256=digest,
                            logical_document_id=logical.logical_document_id, version_number=logical.version_counter,
                            auto_publish_version=logical.state_version, created_at=now)
        session.add(document)
        await session.flush()
        chunks = [Chunk(document_id=document.id, file_name=filename, chunk_index=position,
                        chunk_text=part, text_length=len(part), created_at=now)
                  for position, part in enumerate(parts, 1)]
        session.add_all(chunks)
        await session.flush()
        manifest = _json([dict(id=chunk.id, sha256=_digest(chunk.chunk_text)) for chunk in chunks])
        task = IndexTask(operation_id=uuid4().hex, document_id=document.id, status='pending',
                         target_profile_json=target, target_sha256=_digest(target),
                         input_manifest_json=manifest, input_sha256=_digest(manifest),
                         expected_chunk_count=len(chunks), created_at=now, updated_at=now)
        session.add(task)
        return {'operation_id': task.operation_id, 'document_id': document.id,
                'logical_id': logical.logical_document_id, 'status': 'pending', 'reused': False}


async def execute_index(factory, *, knowledge_base_id, logical_id, document_id, store, embed,
                        expected_version=None):
    """失败后保留原 Chunk ID 重试，只有认领者可以写入最终状态。"""
    token = uuid4().hex
    target = _json(dict(profile=asdict(store.profile), collection=store.collection, metric='L2'))
    async with factory.begin() as session:
        logical, version, task = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        if (not logical.enabled or version.lifecycle_state != 'active' or not task
                or task.status not in ('pending', 'failed') or task.attempt_token
                or (expected_version is not None and task.state_version != expected_version)
                or task.target_profile_json != target or task.target_sha256 != _digest(target)):
            raise VersionConflict('索引无法认领或目标配置已变化')
        chunks = list(await session.scalars(select(Chunk).where(Chunk.document_id == document_id)
                                           .order_by(Chunk.chunk_index)))
        manifest = _json([dict(id=chunk.id, sha256=_digest(chunk.chunk_text)) for chunk in chunks])
        if (len(chunks) != task.expected_chunk_count or _digest(manifest) != task.input_sha256
                or manifest != task.input_manifest_json):
            raise VersionConflict('索引输入摘要已变化')
        task.status = 'pending'
        task.attempt_token = token
        task.owner_instance_id = token
        task.claimed_at = task.updated_at = timestamp()
        task.attempt_count += 1
        task.state_version += 1
        storage_scope = version.session_id
    error = None
    phase = 'embedding'
    try:
        vectors = await run_in_threadpool(embed, tuple(chunk.chunk_text for chunk in chunks))
        rows = [ChunkVector(storage_scope, knowledge_base_id, document_id, chunk.id, vector)
                for chunk, vector in zip(chunks, vectors, strict=True)]
        phase = 'milvus_upsert'
        await run_in_threadpool(store.upsert, rows, profile=store.profile)
    except Exception as exc:
        # 记录故障阶段，避免外部 SDK 异常携带正文、凭据或请求详情。
        logger.warning('文档索引失败 document_id=%s phase=%s error_type=%s',
                       document_id, phase, type(exc).__name__)
        error = 'vector_index_failed'
    async with factory.begin() as session:
        logical, version, task = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        if not task or task.attempt_token != token:
            raise VersionConflict('索引认领已变化')
        task.attempt_token = task.owner_instance_id = task.claimed_at = None
        task.error_code = error
        task.updated_at = timestamp()
        task.state_version += 1
        task.status = 'failed' if error else 'ready'
        published = False
        # 若管理员修改过发布指针，保留已就绪版本，由后续发布操作处理。
        if (not error and logical.enabled and version.lifecycle_state == 'active'
                and version.auto_publish_version == logical.state_version):
            logical.current_document_id = version.id
            logical.state_version += 1
            logical.updated_at = version.published_at = task.updated_at
            published = True
        return {'status': task.status, 'published': published}
