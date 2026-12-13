from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeout

from backend.api.workspace_auth import check_module_access, require_admin
from backend.db.repository import _message_row_to_dict
from backend.modules.workspace.router import Session, current_postgres_user
from backend.schema.chat_schema import ChatSessionDetailResponse, ChatSessionRenameRequest
from backend.schema.feedback_schema import FeedbackRequest, FeedbackReviewRequest, ReviewStatus
from backend.services.session_title import build_fallback_session_title, is_default_title
from .feedback_service import FeedbackConflict, list_feedback, review_feedback, save_feedback
from .repository import (delete_owned_conversation, owned_history, owned_title_input,
                         rename_owned_conversation, save_automatic_title)

router = APIRouter()


def chat_user(session_id: str, user=Depends(current_postgres_user)):
    check_module_access(user, 'chat')
    if session_id.startswith('knowledge_base:'):
        raise HTTPException(403, '公共知识库不是聊天会话。')
    return user


@router.get('/chat_session/{session_id}', response_model=ChatSessionDetailResponse)
async def session_detail(session_id: str, session: Session, user=Depends(chat_user)):
    rows = await owned_history(session, session_id, user['id'])
    if not rows:
        raise HTTPException(404, '会话不存在或已被删除。')
    entry = rows[0]['Conversation']
    return ChatSessionDetailResponse(
        session_id=entry.id, mode=entry.mode, title=entry.title, created_at=entry.created_at,
        updated_at=entry.updated_at, messages=[_message_row_to_dict(row) for row in rows if row['id'] is not None],
    )


@router.patch('/chat_session/{session_id}')
async def rename_session(session_id: str, body: ChatSessionRenameRequest, session: Session, user=Depends(chat_user)):
    now = datetime.now(UTC).isoformat(timespec='seconds')
    async with session.begin():
        if not await rename_owned_conversation(session, session_id, user['id'], body.title, now):
            raise HTTPException(404, '会话不存在。')
    return {'session_id': session_id, 'title': body.title}


@router.post('/chat_session/{session_id}/auto_title')
async def auto_title(session_id: str, session: Session, user=Depends(chat_user)):
    async with session.begin():
        snapshot = await owned_title_input(session, session_id, user['id'])
        if snapshot is None:
            raise HTTPException(404, '会话不存在或已被删除。')
        title, mode, question = snapshot
        if is_default_title(title) and question and question.strip():
            generated = build_fallback_session_title(question, mode)
            title = await save_automatic_title(session, session_id, user['id'], title, generated)
            if title is None:
                latest = await owned_title_input(session, session_id, user['id'])
                if latest is None:
                    raise HTTPException(404, '会话不存在或已被删除。')
                title = latest[0]
    return {'session_id': session_id, 'title': title or '新会话'}


@router.delete('/chat_session/{session_id}')
async def delete_session(session_id: str, session: Session, user=Depends(chat_user)):
    now = datetime.now(UTC).isoformat(timespec='seconds')
    async with session.begin():
        result = await delete_owned_conversation(session, session_id, user['id'], now)
        if result == 'missing':
            raise HTTPException(404, '会话不存在。')
        if result == 'has_documents':
            raise HTTPException(409, '会话仍有关联文档，请先清理文档索引。')
    return {'message': f'session {session_id} 的聊天数据已清理'}


@router.post('/chat_session/{session_id}/messages/{message_id}/feedback')
async def submit_feedback(session_id: str, request: FeedbackRequest, session: Session,
                          user=Depends(chat_user), message_id: int = Path(gt=0, le=9223372036854775807)):
    try:
        result = await save_feedback(session, session_id, message_id, user['id'], request)
    except FeedbackConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (DBAPIError, PoolTimeout) as exc:
        raise HTTPException(503, '反馈暂未确认保存，请刷新历史核对后重试。') from exc
    if result is None:
        raise HTTPException(404, '回答不存在、已删除或不属于当前会话。')
    return result


@router.get('/answer_feedback', dependencies=[Depends(require_admin)])
async def feedback_list(session: Session, rating: Literal['helpful', 'unhelpful'] | None = None,
                        page: int = Query(default=1, ge=1), page_size: int = Query(default=10, ge=1, le=50),
                        review_status: ReviewStatus | None = None):
    try:
        return await list_feedback(session, rating=rating, page=page, page_size=page_size, review_status=review_status)
    except (DBAPIError, PoolTimeout) as exc:
        raise HTTPException(503, '反馈列表暂不可用，请稍后刷新。') from exc


@router.post('/answer_feedback/{message_id}/review', dependencies=[Depends(require_admin)])
async def submit_review(request: FeedbackReviewRequest, session: Session,
                        message_id: int = Path(gt=0, le=9223372036854775807)):
    try:
        result = await review_feedback(session, message_id, request)
    except FeedbackConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (DBAPIError, PoolTimeout) as exc:
        raise HTTPException(503, '处理结果尚未确认保存，请刷新列表核对后重试。') from exc
    if result is None:
        raise HTTPException(404, '反馈不存在或已删除。')
    return result
