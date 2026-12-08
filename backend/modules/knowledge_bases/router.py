from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.workspace_auth import require_module
from backend.db.postgres import get_postgres_session
from backend.schema.chat_schema import KnowledgeBaseItem
from .schemas import KnowledgeBaseDetails
from .service import KnowledgeBaseNameConflict, KnowledgeBaseNotFound, KnowledgeBaseService

router = APIRouter(dependencies=[Depends(require_module('knowledge'))])


@router.patch('/knowledge_bases/{knowledge_base_id}', response_model=KnowledgeBaseItem)
async def edit_knowledge_base(
    knowledge_base_id: str,
    request: KnowledgeBaseDetails,
    session: Annotated[AsyncSession, Depends(get_postgres_session)],
):
    try:
        return await KnowledgeBaseService(session).rename(knowledge_base_id, request)
    except KnowledgeBaseNotFound as error:
        raise HTTPException(404, str(error)) from error
    except KnowledgeBaseNameConflict as error:
        raise HTTPException(409, str(error)) from error
