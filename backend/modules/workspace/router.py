from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.workspace_auth import COOKIE, SESSION_SECONDS, CreateUser, Login, UpdateUser, UserStatus, require_admin
from backend.api.workspace_departments import DepartmentName
from backend.db.postgres import get_postgres_session
from backend.modules.tickets.models import ApprovalRule
from .service import LoginRejected, UserManagementError, WorkspaceService, managed_profile
from .models import WorkspaceDepartment, WorkspaceUser

router = APIRouter(prefix='/workspace')
Session = Annotated[AsyncSession, Depends(get_postgres_session)]


# 新栈已经把登录会话放进 PostgreSQL，所以用 current_postgres_user() 读取 Cookie，再到 PostgreSQL 验证登录。
async def current_postgres_user(request: Request, session: Session):
    try:
        return await WorkspaceService(session).current_user(request.cookies.get(COOKIE))
    except LoginRejected:
        raise HTTPException(401, '请先登录。') from None


@router.post('/login')
async def login(data: Login, request: Request, response: Response, session: Session):
    try:
        user, token = await WorkspaceService(session).login(data, request.cookies.get(COOKIE))
    except LoginRejected:
        raise HTTPException(401, '用户名或密码不正确，或账号已停用。') from None
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite='strict',
                        secure=request.url.scheme == 'https')
    return {**user, 'supports_ticket_execution_logs': request.app.state.supports_ticket_execution_logs}


@router.post('/logout')
async def logout(request: Request, response: Response, session: Session):
    await WorkspaceService(session).logout(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE)
    return {'ok': True}


@router.get('/me')
async def me(request: Request, user=Depends(current_postgres_user)):
    return {**user, 'supports_ticket_execution_logs': request.app.state.supports_ticket_execution_logs}


@router.get('/users', dependencies=[Depends(require_admin)])
async def list_users(session: Session):
    users = await session.scalars(select(WorkspaceUser).order_by(WorkspaceUser.username))
    return [managed_profile(user) for user in users]


@router.post('/users', status_code=201)
async def create_user(data: CreateUser, session: Session, admin=Depends(require_admin)):
    try:
        return await WorkspaceService(session).create_user(admin['id'], data)
    except UserManagementError as error:
        raise HTTPException(error.status, error.detail) from None


@router.patch('/users/{user_id}')
async def update_user(user_id: int, data: UpdateUser, session: Session, admin=Depends(require_admin)):
    try:
        return await WorkspaceService(session).update_user(admin['id'], user_id, data)
    except UserManagementError as error:
        raise HTTPException(error.status, error.detail) from None


@router.post('/users/{user_id}/status')
async def set_user_status(user_id: int, data: UserStatus, session: Session, admin=Depends(require_admin)):
    try:
        return await WorkspaceService(session).set_user_status(admin['id'], user_id, data.enabled)
    except UserManagementError as error:
        raise HTTPException(error.status, error.detail) from None


@router.get('/departments', dependencies=[Depends(require_admin)])
async def list_departments(session: Session):
    user_count = (select(func.count()).select_from(WorkspaceUser)
                  .where(WorkspaceUser.department == WorkspaceDepartment.name).scalar_subquery())
    rule_count = (select(func.count()).select_from(ApprovalRule)
                  .where(ApprovalRule.department_key == WorkspaceDepartment.name_key).scalar_subquery())
    departments = await session.execute(select(WorkspaceDepartment.id, WorkspaceDepartment.name,
                                                user_count.label('user_count'), rule_count.label('rule_count'))
                                        .order_by(WorkspaceDepartment.name_key))
    return [dict(row) for row in departments.mappings()]


@router.post('/departments', status_code=201)
async def create_department(data: DepartmentName, session: Session, admin=Depends(require_admin)):
    try:
        return await WorkspaceService(session).create_department(admin['id'], data.name)
    except UserManagementError as error:
        raise HTTPException(error.status, error.detail) from None


@router.patch('/departments/{department_id}')
async def rename_department(department_id: int, data: DepartmentName, session: Session, admin=Depends(require_admin)):
    try:
        return await WorkspaceService(session).rename_department(admin['id'], department_id, data.name)
    except UserManagementError as error:
        raise HTTPException(error.status, error.detail) from None


@router.delete('/departments/{department_id}')
async def delete_department(department_id: int, session: Session, admin=Depends(require_admin)):
    try:
        return await WorkspaceService(session).delete_department(admin['id'], department_id)
    except UserManagementError as error:
        raise HTTPException(error.status, error.detail) from None
