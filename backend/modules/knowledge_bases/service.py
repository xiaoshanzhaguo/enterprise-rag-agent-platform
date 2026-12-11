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
                # Service 更新名称、描述及规范化后的 name_key，然后 flush()。
                row.name = request.name
                row.name_key = knowledge_base_name_key(request.name)
                row.description = request.description or None
                row.updated_at = datetime.now().replace(microsecond=0)
                # 行锁协调对同一条记录的并发修改，name_key 的唯一约束防止不同记录被改成同名。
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
            # 假如 flush() 因为同名抛出 IntegrityError，异常先退出这个 async with，SQLAlchemy 在退出时回滚。
            # 回滚之后，外层 except IntegrityError 才识别具体的唯一约束，并抛出 KnowledgeBaseNameConflict。
            # Router 接住这个业务异常，转换为 409。
            raise KnowledgeBaseNameConflict('已有同名知识库。') from error
