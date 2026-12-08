"""只从 PostgreSQL 读取当前发布版本，Milvus 命中不得自行决定可见性。"""
from sqlalchemy import func, select
from dataclasses import asdict
import json

from .models import Chunk, Document, IndexTask, LogicalDocument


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


async def hydrate_visible_chunks(session, knowledge_base_id, hits):
    if not hits:
        return []
    rows = await session.execute(
        select(Chunk, Document.session_id, Document.version_number)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.id.in_([hit.chunk_id for hit in hits]),
               Chunk.document_id.in_(visible_documents(knowledge_base_id)))
    )
    by_id = {chunk.id: (chunk, scope, version) for chunk, scope, version in rows}
    result = []
    for hit in hits:
        match = by_id.get(hit.chunk_id)
        if match:
            chunk, scope, version = match
            if chunk.document_id == hit.document_id and hit.vector_id == f'{scope}:{chunk.id}':
                result.append(dict(chunk_id=chunk.chunk_index, db_chunk_id=chunk.id,
                                   document_id=chunk.document_id, version_number=version,
                                   file_name=chunk.file_name, knowledge_base_id=knowledge_base_id,
                                   text=chunk.chunk_text, score=hit.score))
    return result


async def document_status(session, knowledge_base_id, document_id=None, *, runtime=None):
    counts = select(Chunk.document_id, func.count(Chunk.id).label('amount')).group_by(Chunk.document_id).subquery()
    statement = (
        select(Document, LogicalDocument, IndexTask, func.coalesce(counts.c.amount, 0))
        .join(LogicalDocument, LogicalDocument.logical_document_id == Document.logical_document_id)
        .outerjoin(IndexTask, IndexTask.document_id == Document.id)
        .outerjoin(counts, counts.c.document_id == Document.id)
        .where(Document.knowledge_base_id == knowledge_base_id,
               LogicalDocument.knowledge_base_id == knowledge_base_id)
        .order_by(Document.id.desc())
    )
    if document_id is not None:
        statement = statement.where(Document.id == document_id)
    rows = await session.execute(statement)
    output = []
    for document, logical, task, count in rows:
        status = task.status if task else 'unknown'
        compatible = False
        if runtime and task and task.target_profile_json:
            target = json.loads(task.target_profile_json)
            compatible = (target.get('profile') == asdict(runtime.store.profile)
                          and target.get('collection') == runtime.store.collection and target.get('metric') == 'L2')
        executable = compatible and runtime.allow_writes and not task.attempt_token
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
        ))
    return output
