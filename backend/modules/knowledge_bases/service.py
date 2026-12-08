from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.schema.chat_schema import KnowledgeBaseItem
from .repository import KnowledgeBaseRepository
from .schemas import KnowledgeBaseDetails


class KnowledgeBaseNotFound(LookupError):
    pass


class KnowledgeBaseNameConflict(ValueError):
    pass


def knowledge_base_name_key(name: str) -> str:
    return name.strip().casefold()


class KnowledgeBaseService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repository = KnowledgeBaseRepository(session)

    async def rename(self, knowledge_base_id: str, request: KnowledgeBaseDetails) -> KnowledgeBaseItem:
        try:
            async with self.session.begin():
                row = await self.repository.lock_for_update(knowledge_base_id)
                if row is None:
                    raise KnowledgeBaseNotFound('知识库不存在或已删除。')
                row.name = request.name
                row.name_key = knowledge_base_name_key(request.name)
                row.description = request.description or None
                row.updated_at = datetime.now().replace(microsecond=0)
                await self.repository.flush()
                return KnowledgeBaseItem(
                    knowledge_base_id=row.id, name=row.name, description=row.description,
                    owner_role=row.owner_role, created_at=row.created_at.isoformat(sep=' '),
                    updated_at=row.updated_at.isoformat(sep=' '),
                )
        except IntegrityError as error:
            # asyncpg's original error exposes the server's constraint name.
            if getattr(error.orig.__cause__, 'constraint_name', None) != 'uq_knowledge_bases_name_key':
                raise
            raise KnowledgeBaseNameConflict('已有同名知识库。') from error
