"""独立的 30–60 分钟练习，正常路由继续使用项目服务。"""

from sqlalchemy.ext.asyncio import AsyncSession

from backend.modules.knowledge_bases.schemas import KnowledgeBaseDetails
from backend.schema.chat_schema import KnowledgeBaseItem


async def rename_knowledge_base(
    session: AsyncSession, knowledge_base_id: str, request: KnowledgeBaseDetails
) -> KnowledgeBaseItem:
    # TODO(你来写)：在一个事务中锁定记录、更新字段并刷新，再返回 API 结果。
    # 记录不存在或名称冲突时，使用模块已有的异常。
    raise NotImplementedError
