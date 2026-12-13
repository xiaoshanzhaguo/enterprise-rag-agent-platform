from datetime import datetime
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.schema.chat_schema import KnowledgeBaseItem
from backend.rag.knowledge_bases import DEFAULT_KNOWLEDGE_BASE_ID
from .models import KnowledgeBase
from .repository import KnowledgeBaseRepository
from .schemas import KnowledgeBaseDetails


class KnowledgeBaseNotFound(LookupError):
    pass


class KnowledgeBaseNameConflict(ValueError):
    pass


class KnowledgeBaseDeletionConflict(ValueError):
    pass


def knowledge_base_name_key(name: str) -> str:
    return name.strip().casefold()


def knowledge_base_item(row: KnowledgeBase) -> KnowledgeBaseItem:
    return KnowledgeBaseItem(
        knowledge_base_id=row.id, name=row.name, description=row.description,
        owner_role=row.owner_role, created_at=row.created_at.isoformat(sep=' '),
        updated_at=row.updated_at.isoformat(sep=' '),
    )


class KnowledgeBaseService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repository = KnowledgeBaseRepository(session)

    async def create(self, request: KnowledgeBaseDetails) -> KnowledgeBaseItem:
        try:
            async with self.session.begin():
                row = KnowledgeBase(id=f'kb_{uuid4().hex}', name=request.name,
                                    name_key=knowledge_base_name_key(request.name),
                                    description=request.description or None)
                self.repository.add(row)
                await self.repository.flush()
                return knowledge_base_item(row)
        except IntegrityError as error:
            if getattr(error.orig.__cause__, 'constraint_name', None) != 'uq_knowledge_bases_name_key':
                raise
            raise KnowledgeBaseNameConflict('已有同名知识库。') from error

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
                return knowledge_base_item(row)
        except IntegrityError as error:
            # asyncpg's original error exposes the server's constraint name.
            if getattr(error.orig.__cause__, 'constraint_name', None) != 'uq_knowledge_bases_name_key':
                raise
            # 假如 flush() 因为同名抛出 IntegrityError，异常先退出这个 async with，SQLAlchemy 在退出时回滚。
            # 回滚之后，外层 except IntegrityError 才识别具体的唯一约束，并抛出 KnowledgeBaseNameConflict。
            # Router 接住这个业务异常，转换为 409。
            raise KnowledgeBaseNameConflict('已有同名知识库。') from error

    async def delete(self, knowledge_base_id: str) -> None:
        if knowledge_base_id == DEFAULT_KNOWLEDGE_BASE_ID:
            raise KnowledgeBaseDeletionConflict('企业默认知识库不能删除。')
        async with self.session.begin():
            # 文档上传也先锁定知识库。获得同一把锁后再检查所有文本版本及向量清理任务。
            row = await self.repository.lock_for_update(knowledge_base_id)
            if row is None:
                raise KnowledgeBaseNotFound('知识库不存在或已删除。')
            if await self.repository.has_documents(knowledge_base_id):
                raise KnowledgeBaseDeletionConflict('知识库仍有文档。请先在文档管理中删除全部版本。')
            if await self.repository.has_unfinished_deletions(knowledge_base_id):
                raise KnowledgeBaseDeletionConflict('知识库仍有未完成的文档删除任务。请先完成清理。')
            await self.repository.delete_empty(row)
