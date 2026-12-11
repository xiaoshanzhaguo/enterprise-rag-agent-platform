"""将同一个逻辑文档的发布和退出检索串行化。"""
from sqlalchemy import select, update

from .models import Document, IndexTask, LogicalDocument


class VersionConflict(Exception):
    pass


async def _lock_version(session, knowledge_base_id, logical_id, document_id):
    # 所有修改先锁逻辑文档，再锁版本和索引任务，避免发布与删除使用相反的锁顺序。
    logical = await session.scalar(
        select(LogicalDocument).where(LogicalDocument.logical_document_id == logical_id,
                                      LogicalDocument.knowledge_base_id == knowledge_base_id).with_for_update()
    )
    if not logical:
        raise VersionConflict('逻辑文档不存在')
    version = await session.scalar(
        select(Document).where(Document.id == document_id, Document.logical_document_id == logical_id,
                               Document.knowledge_base_id == knowledge_base_id,
                               Document.session_id == logical.storage_session_id).with_for_update()
    )
    if not version:
        raise VersionConflict('文档版本不属于此知识库')
    task = await session.scalar(select(IndexTask).where(IndexTask.document_id == document_id).with_for_update())
    return logical, version, task


async def publish_version(session, *, knowledge_base_id, logical_id, document_id, expected_state_version, now):
    async with session.begin():
        logical, version, task = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        if (logical.state_version != expected_state_version or not logical.enabled
                or version.lifecycle_state != 'active' or not task or task.status != 'ready'):
            raise VersionConflict('版本状态已变化，或向量索引尚未就绪')
        logical.current_document_id = version.id
        logical.state_version += 1
        logical.updated_at = now
        version.published_at = now
        return logical.state_version


async def rename_document(session, *, knowledge_base_id, logical_id, expected_state_version, name, now):
    async with session.begin():
        logical = await session.scalar(select(LogicalDocument).where(
            LogicalDocument.knowledge_base_id == knowledge_base_id,
            LogicalDocument.logical_document_id == logical_id,
        ).with_for_update())
        if not logical or not logical.enabled or logical.state_version != expected_state_version:
            raise VersionConflict('文档状态已变化，请刷新后再保存')
        logical.display_name = name.strip()
        logical.updated_at = now
        logical.state_version += 1
        # 改名更新管理状态，但同一轮替换仍可以正常生效。
        await session.execute(update(Document).where(
            Document.logical_document_id == logical_id, Document.version_number == logical.version_counter,
            Document.published_at.is_(None), Document.auto_publish_version == expected_state_version,
        ).values(auto_publish_version=logical.state_version))
        return {'display_name': logical.display_name}
