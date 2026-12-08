from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import KnowledgeBase


class KnowledgeBaseRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def lock_for_update(self, knowledge_base_id: str) -> KnowledgeBase | None:
        return await self.session.scalar(
            select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id).with_for_update()
        )

    async def flush(self) -> None:
        await self.session.flush()
