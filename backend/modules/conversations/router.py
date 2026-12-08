from fastapi import APIRouter, Depends, HTTPException

from backend.api.workspace_auth import check_module_access
from backend.db.repository import _message_row_to_dict
from backend.modules.workspace.router import Session, current_postgres_user
from backend.schema.chat_schema import ChatSessionDetailResponse
from .repository import owned_history

router = APIRouter()


@router.get('/chat_session/{session_id}', response_model=ChatSessionDetailResponse)
async def session_detail(session_id: str, session: Session, user=Depends(current_postgres_user)):
    check_module_access(user, 'chat')
    if session_id.startswith('knowledge_base:'):
        raise HTTPException(403, '公共知识库不是聊天会话。')
    rows = await owned_history(session, session_id, user['id'])
    if not rows:
        raise HTTPException(404, '会话不存在或已被删除。')
    entry = rows[0]['Conversation']
    return ChatSessionDetailResponse(
        session_id=entry.id, mode=entry.mode, title=entry.title, created_at=entry.created_at,
        updated_at=entry.updated_at, messages=[_message_row_to_dict(row) for row in rows if row['id'] is not None],
    )
