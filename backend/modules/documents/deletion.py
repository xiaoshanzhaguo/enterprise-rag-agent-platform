"""删除请求先退出检索，向量删除成功后再清理非生效版本。"""
from dataclasses import asdict
from uuid import uuid4

from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from .indexing import _digest, _json, timestamp
from .models import Chunk, DeletionTask, Document, IndexTask
from .service import VersionConflict, _lock_version


def _target(store):
    return _json(dict(profile=asdict(store.profile), collection=store.collection, metric='L2'))


async def stage_deletion(factory, *, knowledge_base_id, logical_id, document_id, store, expected_version=None):
    async with factory.begin() as session:
        logical, version, index = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        task = await session.scalar(select(DeletionTask).where(DeletionTask.document_id == document_id))
        if task:
            return task.operation_id
        if ((expected_version is None and logical.current_document_id == document_id)
                or (index and index.attempt_token)):
            raise VersionConflict('需要先切换发布版本，并等待正在执行的索引任务结束')
        if expected_version is not None:
            # 页面只能删除当前一份内容。旧请求不能删除刚被替换的文档版本。
            latest_without_current = (logical.current_document_id is None
                                      and version.version_number == logical.version_counter)
            if (not logical.enabled or version.lifecycle_version != expected_version
                    or (logical.current_document_id != document_id and not latest_without_current)):
                raise VersionConflict('文档内容已变化，请刷新后再删除')
            running = await session.scalar(select(IndexTask.operation_id)
                .join(Document, Document.id == IndexTask.document_id)
                .where(Document.logical_document_id == logical_id, IndexTask.attempt_token.is_not(None)).limit(1))
            if running:
                raise VersionConflict('正在替换文档，请等待索引结束后再删除')
        target = _target(store)
        # 历史 Chroma 删除任务和未绑定当前 Milvus Profile 的版本需另行核验。
        text_only = index is not None and index.status == 'not_requested'
        if not text_only and (not index or index.target_profile_json != target or index.target_sha256 != _digest(target)):
            raise VersionConflict('版本未绑定当前向量集合')
        vectors = '[]'
        if not text_only:
            ids = await session.scalars(select(Chunk.id).where(Chunk.document_id == document_id).order_by(Chunk.id))
            vectors = _json([f'{version.session_id}:{identity}' for identity in ids])
        version.lifecycle_state = 'deleting'
        version.lifecycle_version += 1
        now = timestamp()
        if expected_version is not None:
            logical.enabled = 0
            logical.current_document_id = None
            logical.state_version += 1
            logical.updated_at = now
        task = DeletionTask(operation_id=uuid4().hex, document_id=document_id,
                            knowledge_base_id=knowledge_base_id, storage_session_id=version.session_id,
                            file_name=version.file_name, logical_document_id=logical_id,
                            version_number=version.version_number, vector_ids_json=vectors,
                            target_store_json=target, target_sha256=_digest(target + '\n' + vectors),
                            status='pending', created_at=now, updated_at=now)
        session.add(task)
        return task.operation_id


async def execute_deletion(factory, *, knowledge_base_id, logical_id, document_id, store, expected_version=None):
    import json

    token = uuid4().hex
    async with factory.begin() as session:
        _, version, _ = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        task = await session.scalar(select(DeletionTask).where(DeletionTask.document_id == document_id)
                                    .with_for_update())
        target = _target(store)
        if (not task or task.attempt_token or task.status not in ('pending', 'failed')
                or (expected_version is not None and task.state_version != expected_version)
                or version.lifecycle_state != 'deleting' or task.target_store_json != target
                or task.target_sha256 != _digest(target + '\n' + task.vector_ids_json)):
            raise VersionConflict('删除任务不可执行或目标已变化')
        vector_ids = json.loads(task.vector_ids_json)
        task.attempt_token = token
        task.status = 'pending'
        task.started_at = task.updated_at = timestamp()
        task.state_version += 1
        task.attempt_count += 1
    failed = False
    try:
        await run_in_threadpool(store.delete, vector_ids, profile=store.profile)
    except Exception:
        failed = True
    async with factory.begin() as session:
        logical, version, _ = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        task = await session.scalar(select(DeletionTask).where(DeletionTask.document_id == document_id)
                                    .with_for_update())
        if not task or task.attempt_token != token or logical.current_document_id == document_id:
            raise VersionConflict('删除任务认领已变化')
        task.attempt_token = None
        task.updated_at = timestamp()
        task.state_version += 1
        task.status = 'failed' if failed else 'completed'
        task.error_message = 'vector_delete_failed' if failed else None
        if not failed:
            await session.delete(version)
            task.completed_at = task.updated_at
        return task.status
