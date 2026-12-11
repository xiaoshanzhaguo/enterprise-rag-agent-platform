from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.workspace_auth import COOKIE, SESSION_SECONDS, Login
from backend.db.postgres import get_postgres_session
from .service import LoginRejected, WorkspaceService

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
    return user


@router.post('/logout')
async def logout(request: Request, response: Response, session: Session):
    await WorkspaceService(session).logout(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE)
    return {'ok': True}


@router.get('/me')
async def me(user=Depends(current_postgres_user)):
    return user
