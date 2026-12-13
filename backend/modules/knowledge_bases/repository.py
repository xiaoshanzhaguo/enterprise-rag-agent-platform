from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.modules.documents.models import DeletionTask, Document, LogicalDocument
from .models import KnowledgeBase


class KnowledgeBaseRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    # Repository 的 lock_for_update() 按 ID 查询并锁住目标记录。
    async def lock_for_update(self, knowledge_base_id: str) -> KnowledgeBase | None:
        return await self.session.scalar(
            select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id).with_for_update()
        )

    async def flush(self) -> None:
        await self.session.flush()

    def add(self, knowledge_base: KnowledgeBase) -> None:
        self.session.add(knowledge_base)

    async def has_documents(self, knowledge_base_id: str) -> bool:
        return bool(await self.session.scalar(select(select(Document.id).where(
            Document.knowledge_base_id == knowledge_base_id).exists())))

    async def has_unfinished_deletions(self, knowledge_base_id: str) -> bool:
        return bool(await self.session.scalar(select(select(DeletionTask.operation_id).where(
            DeletionTask.knowledge_base_id == knowledge_base_id, DeletionTask.status != 'completed').exists())))

    async def delete_empty(self, knowledge_base: KnowledgeBase) -> None:
        # 文档版本已清空，只清理剩下的逻辑文档记录。删除任务历史留作审计。
        await self.session.execute(delete(LogicalDocument).where(
            LogicalDocument.knowledge_base_id == knowledge_base.id))
        await self.session.delete(knowledge_base)
