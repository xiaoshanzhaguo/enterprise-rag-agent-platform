"""只从 PostgreSQL 读取当前发布版本，Milvus 命中不得自行决定可见性。"""
from sqlalchemy import and_, func, or_, select
from dataclasses import asdict
import json

from .models import Chunk, DeletionTask, Document, IndexTask, LogicalDocument, ParentChunk


def visible_documents(knowledge_base_id):
    return (
        select(Document.id)
        .join(LogicalDocument, LogicalDocument.logical_document_id == Document.logical_document_id)
        .join(IndexTask, IndexTask.document_id == Document.id)
        .where(
            LogicalDocument.knowledge_base_id == knowledge_base_id,
            Document.knowledge_base_id == knowledge_base_id,
            LogicalDocument.storage_session_id == Document.session_id,
            LogicalDocument.current_document_id == Document.id,
            LogicalDocument.enabled == 1,
            Document.lifecycle_state == 'active',
            IndexTask.status == 'ready',
        )
    )


async def eligible_document_ids(session, knowledge_base_id):
    return list(await session.scalars(visible_documents(knowledge_base_id)))


async def document_preview(session, knowledge_base_id, document_id):
    # 预览只读取详情页可管理的当前正文，首版待索引时也可查看。
    document = await session.scalar(select(Document).join(
        LogicalDocument, LogicalDocument.logical_document_id == Document.logical_document_id,
    ).where(
        Document.id == document_id, Document.knowledge_base_id == knowledge_base_id,
        LogicalDocument.knowledge_base_id == knowledge_base_id,
        Document.session_id == LogicalDocument.storage_session_id,
        Document.lifecycle_state == 'active', LogicalDocument.enabled == 1,
        or_(LogicalDocument.current_document_id == Document.id,
            and_(LogicalDocument.current_document_id.is_(None),
                 LogicalDocument.version_counter == Document.version_number)),
    ).with_for_update(read=True, of=LogicalDocument))
    if document is None:
        return None

    parents = (await session.execute(select(ParentChunk.section_path, ParentChunk.chunk_text).where(
        ParentChunk.document_id == document_id).order_by(ParentChunk.chunk_index))).all()
    if parents:
        parts = ['\n'.join([*headings, text]) for headings, text in parents]
        kind = 'sections'
    else:
        parts = list(await session.scalars(select(Chunk.chunk_text).where(Chunk.document_id == document_id)
                                           .order_by(Chunk.chunk_index)))
        kind = 'chunks'
    return {'file_name': document.file_name, 'text': '\n\n'.join(parts), 'kind': kind}


async def hydrate_visible_chunks(session, knowledge_base_id, hits):
    if not hits:
        return []
    rows = await session.execute(
        select(Chunk, Document.session_id, Document.version_number, ParentChunk)
        .join(Document, Document.id == Chunk.document_id)
        .outerjoin(ParentChunk, and_(ParentChunk.document_id == Chunk.document_id,
                                    ParentChunk.chunk_index == Chunk.parent_chunk_index))
        .where(Chunk.id.in_([hit.chunk_id for hit in hits]),
               Chunk.document_id.in_(visible_documents(knowledge_base_id)))
    )
    by_id = {chunk.id: (chunk, scope, version, parent) for chunk, scope, version, parent in rows}
    result = []
    seen_parents = set()
    for hit in hits:
        match = by_id.get(hit.chunk_id)
        if not match:
            continue
        chunk, scope, version, parent = match
        if chunk.document_id != hit.document_id or hit.vector_id != f'{scope}:{chunk.id}':
            continue
        evidence = dict(chunk_id=chunk.chunk_index, db_chunk_id=chunk.id,
                        document_id=chunk.document_id, version_number=version,
                        file_name=chunk.file_name, knowledge_base_id=knowledge_base_id,
                        text=chunk.chunk_text, score=hit.score)
        if parent is not None:
            # 同一父块只取一次，保留排名最高的子块作为命中锚点。
            key = (parent.document_id, parent.chunk_index)
            if key in seen_parents:
                continue
            seen_parents.add(key)
            evidence['parent_chunk_index'] = parent.chunk_index
            evidence['text'] = '\n'.join([*parent.section_path, parent.chunk_text])
        result.append(evidence)
    return result


async def document_status(session, knowledge_base_id, document_id=None, *, runtime=None):
    counts = select(Chunk.document_id, func.count(Chunk.id).label('amount')).group_by(Chunk.document_id).subquery()
    statement = (
        select(Document, LogicalDocument, IndexTask, DeletionTask, func.coalesce(counts.c.amount, 0))
        .join(LogicalDocument, LogicalDocument.logical_document_id == Document.logical_document_id)
        .outerjoin(IndexTask, IndexTask.document_id == Document.id)
        .outerjoin(DeletionTask, DeletionTask.document_id == Document.id)
        .outerjoin(counts, counts.c.document_id == Document.id)
        .where(Document.knowledge_base_id == knowledge_base_id,
               LogicalDocument.knowledge_base_id == knowledge_base_id)
        .order_by(Document.id.desc())
    )
    if document_id is not None:
        statement = statement.where(Document.id == document_id)
    else:
        # 管理列表只保留生效正文和最新未完成的替换任务。历史正文仍保存在原存储中。
        statement = statement.where(or_(
            Document.lifecycle_state == 'deleting',
            and_(LogicalDocument.enabled == 1, or_(
                Document.id == LogicalDocument.current_document_id,
                and_(Document.version_number == LogicalDocument.version_counter,
                     or_(LogicalDocument.current_document_id.is_(None), IndexTask.status.in_(('pending', 'failed')))),
            )),
        ))
    rows = await session.execute(statement)
    output = []
    for document, logical, task, deletion, count in rows:
        status = task.status if task else 'unknown'
        compatible = False
        if runtime and task and task.target_profile_json:
            target = json.loads(task.target_profile_json)
            compatible = (target.get('profile') == asdict(runtime.store.profile)
                          and target.get('collection') == runtime.store.collection and target.get('metric') == 'L2')
        executable = (compatible and runtime.allow_writes and not task.attempt_token and logical.enabled
                      and document.lifecycle_state == 'active' and document.version_number == logical.version_counter)
        status_url = f'/rag_index_operations/{task.operation_id}' if task else None
        vector = dict(operation_id=task.operation_id, status=status, state_version=task.state_version,
                      attempt_count=task.attempt_count, retry_count=max(0, task.attempt_count - 1),
                      execution_claimed=task.attempt_token is not None, error_code=task.error_code,
                      error_message=task.error_message, updated_at=task.updated_at,
                      current_config_compatible=compatible, runtime_validation_required=False,
                      resumable=bool(executable and status == 'pending'), retryable=bool(executable and status == 'failed'),
                      status_url=status_url, resume_url=(status_url + '/resume') if executable and status == 'pending' else None,
                      retry_url=(status_url + '/retry') if executable and status == 'failed' else None) if task else None
        output.append(dict(
            document_id=document.id, file_name=document.file_name, knowledge_base_id=knowledge_base_id,
            knowledge_base_type=document.knowledge_base_type, department=document.department,
            process_type=document.process_type, process_status=document.process_status,
            created_at=document.created_at, logical_document_id=logical.logical_document_id,
            display_name=logical.display_name, version_number=document.version_number,
            logical_enabled=logical.enabled, logical_state_version=logical.state_version,
            lifecycle_state=document.lifecycle_state, lifecycle_version=document.lifecycle_version,
            is_current_version=(logical.current_document_id == document.id and bool(logical.enabled)
                                and document.lifecycle_state == 'active' and status == 'ready'),
            published_at=document.published_at, chunk_count=count, vector_index=vector, text_status='persisted',
            deletion=deletion_receipt(deletion, allow_writes=bool(runtime and runtime.allow_writes)) if deletion else None,
        ))
    return output


def deletion_receipt(task, *, allow_writes=True):
    return dict(operation_id=task.operation_id, document_id=task.document_id, knowledge_base_id=task.knowledge_base_id,
                file_name=task.file_name, status=task.status, state_version=task.state_version,
                attempt_count=task.attempt_count, execution_claimed=bool(task.attempt_token),
                error_message=task.error_message, created_at=task.created_at, updated_at=task.updated_at,
                started_at=task.started_at, completed_at=task.completed_at, state_confirmed=True,
                retryable=bool(allow_writes and not task.attempt_token and task.status in ('pending', 'failed')),
                status_url=f'/document_deletions/{task.operation_id}')
