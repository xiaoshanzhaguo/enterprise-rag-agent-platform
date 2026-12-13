"""反馈只针对已经保存的回答；不接受前端上传答案副本。"""
import sqlite3
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from backend.api.session_access import WorkspaceUser, require_session_owner
from backend.api.workspace_auth import require_admin
from backend.db.feedback_repository import FeedbackConflict, list_feedback, review_feedback, save_feedback
from backend.schema.feedback_schema import FeedbackRequest, FeedbackReviewRequest, ReviewStatus


router = APIRouter()


@router.post('/chat_session/{session_id}/messages/{message_id}/feedback')
def submit_feedback(session_id: str, request: FeedbackRequest, user: WorkspaceUser,
                    message_id: int = Path(gt=0, le=9223372036854775807)):
    require_session_owner(session_id, user)
    try:
        result = save_feedback(session_id, message_id, **request.model_dump())
    except FeedbackConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, '反馈暂未确认保存，请刷新历史核对后重试。') from exc
    if result is None:
        raise HTTPException(404, '回答不存在、已删除或不属于当前会话。')
    return {key: result[key] for key in ('message_id', 'rating', 'reason', 'comment', 'updated_at')}


@router.get('/answer_feedback', dependencies=[Depends(require_admin)])
def feedback_list(rating: Literal['helpful', 'unhelpful'] | None = None,
                  page: int = Query(default=1, ge=1), page_size: int = Query(default=10, ge=1, le=50),
                  review_status: ReviewStatus | None = None):
    try:
        return list_feedback(rating=rating, page=page, page_size=page_size, review_status=review_status)
    except sqlite3.Error as exc:
        raise HTTPException(503, '反馈列表暂不可用，请稍后刷新。') from exc


@router.post('/answer_feedback/{message_id}/review', dependencies=[Depends(require_admin)])
def submit_review(request: FeedbackReviewRequest, message_id: int = Path(gt=0, le=9223372036854775807)):
    try:
        result = review_feedback(message_id, **request.model_dump())
    except FeedbackConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, '处理结果尚未确认保存，请刷新列表核对后重试。') from exc
    if result is None:
        raise HTTPException(404, '反馈不存在或已删除。')
    return result
