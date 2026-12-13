"""先持久化文档版本和稳定 Chunk，再执行外部向量写入。"""
from dataclasses import asdict
from datetime import UTC, datetime
import hashlib
import json
import logging
from uuid import uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import aliased
from starlette.concurrency import run_in_threadpool

from backend.modules.conversations.models import Conversation
from backend.modules.document_categories.models import DocumentCategory
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.rag.chunker import split_text_into_chunks
from backend.rag.document_text import read_index_text
from backend.rag.milvus_adapter import ChunkVector
from backend.rag.parent_child_chunker import split_parent_child_chunks
from .models import Chunk, Document, IndexTask, LogicalDocument, ParentChunk
from .service import VersionConflict, _lock_version

logger = logging.getLogger(__name__)


def timestamp():
    return datetime.now(UTC).isoformat(timespec='seconds')


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _index_target(store) -> str:
    return _json(dict(profile=asdict(store.profile), collection=store.collection, metric='L2'))


def _prepare_text(filename: str, content: bytes, extracted_text: bool, parent_child: bool):
    """在线程池中完成解析和切分，并保留切分前的正文用于版本去重。"""
    text = read_index_text(filename, content, extracted_text=extracted_text)
    sections = split_parent_child_chunks(text) if parent_child else []
    if parent_child:
        parts = [(position, child) for position, section in enumerate(sections, 1) for child in section.children]
    else:
        parts = [(None, part) for part in split_text_into_chunks(text)]
    if not parts:
        raise ValueError('文档没有可索引的正文')
    return text, sections, parts


def _chunk_manifest(chunks: list[Chunk]) -> str:
    # 历史平铺任务继续使用原摘要；父子任务额外核对所属父块。
    entries = []
    for chunk in chunks:
        entry = dict(id=chunk.id, sha256=_digest(chunk.chunk_text))
        if chunk.parent_chunk_index is not None:
            entry['parent_chunk_index'] = chunk.parent_chunk_index
        entries.append(entry)
    return _json(entries)


async def stage_version(factory, *, knowledge_base_id, category_id, logical_id, filename, content, store,
                        extracted_text=False, parent_child=False):
    """准备一个可供索引的新版本，或复用内容与切分策略都相同的版本。"""
    # 1. 先解析和切分，避免在耗时的文档处理中一直持有数据库锁。
    text, sections, parts = await run_in_threadpool(_prepare_text, filename, content, extracted_text, parent_child)
    now = timestamp()
    digest = _digest(text)
    target = _index_target(store)

    async with factory.begin() as session:
        # 2. 锁定知识库，再锁定已有逻辑文档，串行分配同一文档的版本号。
        catalog = await session.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id)
                                       .with_for_update())
        # 在文档版本提交前保留分类共享锁，避免并发删除后留下失效分类。
        category = await session.get(DocumentCategory, category_id, with_for_update={'read': True})
        if catalog is None or category is None or not category.enabled:
            raise VersionConflict('知识库或文档分类不存在')
        logical = await _lock_or_create_logical_document(session, knowledge_base_id, logical_id, filename, now)

        # 3. 已有逻辑文档才查重。同一正文用两种切分策略时可以各建一个版本。
        if logical_id:
            prior = await _find_reusable_task(session, logical, category_id, digest, target, parent_child)
            if prior:
                return {'operation_id': prior.operation_id, 'document_id': prior.document_id,
                        'logical_id': logical.logical_document_id, 'status': prior.status, 'reused': True}

        # 4. 创建候选版本。记下逻辑文档的 state_version，索引完成时据此判断发布状态是否已变化。
        logical.version_counter += 1
        document = Document(session_id=logical.storage_session_id, knowledge_base_id=knowledge_base_id, file_name=filename,
                            knowledge_base_type=category_id, content_hash=digest, content_sha256=digest,
                            logical_document_id=logical.logical_document_id, version_number=logical.version_counter,
                            auto_publish_version=logical.state_version, created_at=now)
        session.add(document)
        # 先取得数据库生成的文档 ID，片段需要用它建立外键关联。
        await session.flush()

        # 5. 保存片段及其快照，登记待执行任务。退出 begin() 时一起提交。
        chunks = await _save_version_chunks(session, document, sections, parts, now)
        manifest = _chunk_manifest(chunks)
        task = IndexTask(operation_id=uuid4().hex, document_id=document.id, status='pending',
                         target_profile_json=target, target_sha256=_digest(target),
                         input_manifest_json=manifest, input_sha256=_digest(manifest),
                         expected_chunk_count=len(chunks), created_at=now, updated_at=now)
        session.add(task)
        return {'operation_id': task.operation_id, 'document_id': document.id,
                'logical_id': logical.logical_document_id, 'status': 'pending', 'reused': False}


async def _lock_or_create_logical_document(session, knowledge_base_id, logical_id, filename, now):
    scope = f'knowledge_base:{knowledge_base_id}'
    if logical_id:
        # 同时校验知识库和存储范围，调用方只能为该范围内的文档新增版本。
        logical = await session.scalar(select(LogicalDocument).where(
            LogicalDocument.logical_document_id == logical_id,
            LogicalDocument.knowledge_base_id == knowledge_base_id,
            LogicalDocument.storage_session_id == scope,
        ).with_for_update())
        if logical is None or not logical.enabled:
            raise VersionConflict('逻辑文档不存在或已停用')
        return logical

    # 首次上传时准备文档使用的知识库存储会话。
    if await session.get(Conversation, scope) is None:
        session.add(Conversation(id=scope, mode='knowledge_base', created_at=now, updated_at=now))
        await session.flush()
    logical = LogicalDocument(logical_document_id=uuid4().hex, storage_session_id=scope,
                              knowledge_base_id=knowledge_base_id, display_name=filename,
                              version_counter=0, state_version=1, created_at=now, updated_at=now)
    session.add(logical)
    await session.flush()
    return logical


async def _find_reusable_task(session, logical, category_id, digest, target, parent_child):
    # 只复用当前生效内容或最新待替换内容，曾经生效的历史正文重新上传时要重新索引。
    has_parents = select(ParentChunk.document_id).where(ParentChunk.document_id == Document.id).exists()
    candidate = aliased(Document)
    candidate_task = aliased(IndexTask)
    has_replacement = (
        select(candidate.id).join(candidate_task, candidate_task.document_id == candidate.id)
        .where(candidate.logical_document_id == logical.logical_document_id,
               candidate.version_number == logical.version_counter, candidate.lifecycle_state == 'active',
               candidate_task.status.in_(('pending', 'failed'))).exists()
    )
    return await session.scalar(
        select(IndexTask).join(Document, Document.id == IndexTask.document_id)
        .where(Document.logical_document_id == logical.logical_document_id,
               Document.lifecycle_state == 'active',
               or_(and_(Document.version_number == logical.version_counter, IndexTask.status.in_(('pending', 'failed'))),
                   and_(Document.id == logical.current_document_id, ~has_replacement)),
               Document.content_sha256 == digest, Document.knowledge_base_type == category_id,
               IndexTask.target_sha256 == _digest(target), has_parents == parent_child)
        .order_by(Document.version_number.desc()).limit(1)
    )


async def _save_version_chunks(session, document, sections, parts, now) -> list[Chunk]:
    # 先写父块，随后子块才能引用同一个版本下的父块编号。
    if sections:
        session.add_all(ParentChunk(document_id=document.id, chunk_index=position,
                                    section_path=section.section_path, chunk_text=section.text)
                        for position, section in enumerate(sections, 1))
        await session.flush()
    chunks = [Chunk(document_id=document.id, file_name=document.file_name, chunk_index=position,
                    parent_chunk_index=parent, chunk_text=part, text_length=len(part), created_at=now)
              for position, (parent, part) in enumerate(parts, 1)]
    session.add_all(chunks)
    # 取得稳定的子块 ID，索引任务用它记录快照，重试也使用相同的 ID。
    await session.flush()
    return chunks


async def execute_index(factory, *, knowledge_base_id, logical_id, document_id, store, embed,
                        expected_version=None):
    """失败后保留原 Chunk ID 重试，只有认领者可以写入最终状态。"""
    token = uuid4().hex
    # 1. 用短事务认领任务，核对输入并取出已有的子块 ID 和正文。
    storage_scope, chunks = await _claim_index(
        factory, knowledge_base_id, logical_id, document_id,
        token=token, target=_index_target(store), expected_version=expected_version,
    )

    # 2. 事务结束后再调用 Embedding 和 Milvus，避免数据库锁跨网络等待。
    error = None
    phase = 'embedding'
    try:
        vectors = await run_in_threadpool(embed, tuple(text for _, text in chunks))
        # ID 和向量必须一一对应。重试会用同一主键覆盖已有向量。
        rows = [ChunkVector(storage_scope, knowledge_base_id, document_id, chunk_id, vector, text=text)
                for (chunk_id, text), vector in zip(chunks, vectors, strict=True)]
        phase = 'milvus_upsert'
        await run_in_threadpool(store.upsert, rows, profile=store.profile)
    except Exception as exc:
        # 记录故障阶段，避免外部 SDK 异常携带正文、凭据或请求详情。
        logger.warning('文档索引失败 document_id=%s phase=%s error_type=%s',
                       document_id, phase, type(exc).__name__)
        error = 'vector_index_failed'

    # 3. 用另一个短事务确认结果。成功且发布状态仍匹配时，才切换当前版本。
    return await _finish_index(factory, knowledge_base_id, logical_id, document_id, token=token, error=error)


async def prepare_existing_index(factory, *, knowledge_base_id, document_id, store):
    """为已保存正文建立索引，沿用文档和片段 ID。"""
    async with factory.begin() as session:
        logical_id = await session.scalar(select(Document.logical_document_id).where(
            Document.id == document_id, Document.knowledge_base_id == knowledge_base_id))
        if logical_id is None:
            raise LookupError('当前知识库没有可建立索引的此文档')
        logical, document, task = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        if (not logical.enabled or document.lifecycle_state != 'active'
                or document.version_number != logical.version_counter):
            raise VersionConflict('只能为当前可维护的文档建立索引')
        if task and task.status != 'not_requested':
            return logical_id, task.operation_id, None
        chunks = list(await session.scalars(select(Chunk).where(Chunk.document_id == document_id)
                                           .order_by(Chunk.chunk_index)))
        if not chunks:
            raise VersionConflict('文档没有可建立索引的文本片段')
        now = timestamp()
        if task is None:
            task = IndexTask(operation_id=uuid4().hex, document_id=document_id, state_version=1, created_at=now)
            session.add(task)
        else:
            task.state_version += 1
        manifest = _chunk_manifest(chunks)
        target = _index_target(store)
        task.status = 'pending'
        task.input_manifest_json, task.input_sha256 = manifest, _digest(manifest)
        task.target_profile_json, task.target_sha256 = target, _digest(target)
        task.expected_chunk_count, task.updated_at = len(chunks), now
        document.auto_publish_version = logical.state_version
        return logical_id, task.operation_id, task.state_version


async def _claim_index(factory, knowledge_base_id, logical_id, document_id, *, token, target, expected_version):
    async with factory.begin() as session:
        logical, version, task = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        # 版本仍可执行、任务未被占用且配置一致，才允许本次认领。
        if (not logical.enabled or version.lifecycle_state != 'active' or not task
                or version.version_number != logical.version_counter
                or task.status not in ('pending', 'failed') or task.attempt_token
                or (expected_version is not None and task.state_version != expected_version)
                or task.target_profile_json != target or task.target_sha256 != _digest(target)):
            raise VersionConflict('索引无法认领或目标配置已变化')
        chunks = list(await session.scalars(select(Chunk).where(Chunk.document_id == document_id)
                                           .order_by(Chunk.chunk_index)))
        # 用登记时的快照检查片段数量、内容与父块关系。
        manifest = _chunk_manifest(chunks)
        if (len(chunks) != task.expected_chunk_count or _digest(manifest) != task.input_sha256
                or manifest != task.input_manifest_json):
            raise VersionConflict('索引输入摘要已变化')

        task.status = 'pending'
        # 保存认领令牌，只有持有同一令牌的执行者才能确认任务结果。
        task.attempt_token = token
        task.owner_instance_id = token
        task.claimed_at = task.updated_at = timestamp()
        task.attempt_count += 1
        task.state_version += 1
        return version.session_id, [(chunk.id, chunk.chunk_text) for chunk in chunks]


async def _finish_index(factory, knowledge_base_id, logical_id, document_id, *, token, error):
    async with factory.begin() as session:
        logical, version, task = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        # 任务被接管后，旧执行者即使拿到了 Milvus 结果也不能更新状态。
        if not task or task.attempt_token != token:
            raise VersionConflict('索引认领已变化')
        task.attempt_token = task.owner_instance_id = task.claimed_at = None
        task.error_code = error
        task.updated_at = timestamp()
        task.state_version += 1
        # 写入失败时只记录任务结果，问答继续使用原生效内容。
        task.status = 'failed' if error else 'ready'
        # 写入成功仍需确认这次替换最新，且等待期间生效状态未被其他操作改变。
        published = (not error and bool(logical.enabled) and version.lifecycle_state == 'active'
                     and version.version_number == logical.version_counter
                     and version.auto_publish_version == logical.state_version)
        if published:
            # 与 ready 状态在同一事务提交，检索才能看见新内容。
            if version.file_name and logical.current_document_id != version.id:
                if logical.current_document_id is None:
                    previous_name = await session.scalar(select(Document.file_name).where(
                        Document.logical_document_id == logical_id, Document.version_number < version.version_number,
                    ).order_by(Document.version_number).limit(1))
                else:
                    previous_name = await session.scalar(select(Document.file_name).where(
                        Document.id == logical.current_document_id))
                # 展示名称仍等于原文件名时才跟随新文件，保留用户手动命名。
                if logical.display_name == previous_name:
                    logical.display_name = version.file_name
            logical.current_document_id = version.id
            logical.state_version += 1
            logical.updated_at = version.published_at = task.updated_at
        return {'status': task.status, 'published': published}


async def ingest_document(factory, *, knowledge_base_id, category_id, logical_id, filename, document_text,
                          store, embed, parent_child=False):
    """串起已提取正文的切分、版本登记、向量写入与发布。"""
    # 先保存待处理正文和索引任务，已有生效内容在此阶段仍可检索。
    staged = await stage_version(factory, knowledge_base_id=knowledge_base_id, category_id=category_id,
                                 logical_id=logical_id, filename=filename, content=document_text.encode(),
                                 store=store, extracted_text=True, parent_child=parent_child)
    if staged['status'] == 'pending':
        # 等待索引执行及结果确认。复用失败任务时由用户显式重试。
        await execute_index(factory, knowledge_base_id=knowledge_base_id, logical_id=staged['logical_id'],
                            document_id=staged['document_id'], store=store, embed=embed)
    return staged
