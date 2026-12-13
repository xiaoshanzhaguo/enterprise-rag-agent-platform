"""为 PostgreSQL 开发入口提供文档分类接口。"""
from fastapi import APIRouter, Depends, HTTPException

from backend.api.workspace_auth import require_module
from backend.modules.workspace.router import Session
from .postgres_service import delete_category, list_active_categories, save_category
from .repository import CategoryConflict, CategoryNotFound
from .schemas import CategoryDetails, KnowledgeBaseCategory, KnowledgeBaseCategoryListResponse

router = APIRouter(prefix='/knowledge_base_categories', tags=['文档分类'])
manage_categories = Depends(require_module('knowledge'))


@router.get('', response_model=KnowledgeBaseCategoryListResponse, dependencies=[Depends(require_module('chat', 'knowledge'))])
async def list_categories(session: Session):
    return {'categories': await list_active_categories(session)}


async def save_response(session, details, category_id=None):
    try:
        return await save_category(session, details, category_id)
    except CategoryConflict as error:
        raise HTTPException(409, str(error)) from None
    except CategoryNotFound as error:
        raise HTTPException(404, str(error)) from None


@router.post('', status_code=201, response_model=KnowledgeBaseCategory, dependencies=[manage_categories])
async def create_category(details: CategoryDetails, session: Session):
    return await save_response(session, details)


@router.patch('/{category_id}', response_model=KnowledgeBaseCategory, dependencies=[manage_categories])
async def edit_category(category_id: str, details: CategoryDetails, session: Session):
    return await save_response(session, details, category_id)


@router.delete('/{category_id}', dependencies=[manage_categories])
async def remove_category(category_id: str, session: Session):
    try:
        await delete_category(session, category_id)
    except CategoryConflict as error:
        raise HTTPException(409, str(error)) from None
    except CategoryNotFound as error:
        raise HTTPException(404, str(error)) from None
    return {'deleted': True}
