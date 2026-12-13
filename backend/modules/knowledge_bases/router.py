from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.workspace_auth import require_module
from backend.db.postgres import get_postgres_session
from backend.schema.chat_schema import KnowledgeBaseItem
from .schemas import CreateKnowledgeBase, KnowledgeBaseDetails
from .service import KnowledgeBaseDeletionConflict, KnowledgeBaseNameConflict, KnowledgeBaseNotFound, KnowledgeBaseService

# 进入这个 Router 的业务前，先通过知识库模块权限检查。
router = APIRouter(dependencies=[Depends(require_module('knowledge'))])
Session = Annotated[AsyncSession, Depends(get_postgres_session)]


@router.post('/knowledge_bases', status_code=201, response_model=KnowledgeBaseItem)
async def create_knowledge_base(request: CreateKnowledgeBase, session: Session):
    try:
        return await KnowledgeBaseService(session).create(request)
    except KnowledgeBaseNameConflict as error:
        raise HTTPException(409, str(error)) from None


@router.patch('/knowledge_bases/{knowledge_base_id}', response_model=KnowledgeBaseItem)
async def edit_knowledge_base(
    knowledge_base_id: str,
    request: KnowledgeBaseDetails,
    # Depends(get_postgres_session) 提供数据库 Session
    session: Session,
):
    try:
        # 这个普通 PATCH 路由使用默认的成功状态码 200，FastAPI 把返回的 KnowledgeBaseItem 序列化成 JSON，所以这里无需手写 JSONResponse(status_code=200, ...)。
        return await KnowledgeBaseService(session).rename(knowledge_base_id, request)
    except KnowledgeBaseNotFound as error:
        # 找不到记录时，Router 把业务异常转换为 404
        raise HTTPException(404, str(error)) from error
    except KnowledgeBaseNameConflict as error:
        # 唯一约束发现同名时，事务回滚，Router 返回 409。
        raise HTTPException(409, str(error)) from error


@router.delete('/knowledge_bases/{knowledge_base_id}')
async def delete_knowledge_base(knowledge_base_id: str, session: Session):
    try:
        await KnowledgeBaseService(session).delete(knowledge_base_id)
    except KnowledgeBaseNotFound as error:
        raise HTTPException(404, str(error)) from None
    except KnowledgeBaseDeletionConflict as error:
        raise HTTPException(409, str(error)) from None
    return {'deleted': True}
