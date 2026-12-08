from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from backend.api.process_tickets import TicketDecision
from backend.modules.workspace.router import Session, current_postgres_user
from .service import DecisionRejected, decide

router = APIRouter()


@router.post('/process_tickets/{request_id}/decision')
async def decide_ticket(request_id: UUID, request: TicketDecision, session: Session,
                        user=Depends(current_postgres_user)):
    try:
        return await decide(session, str(request_id), request, user['id'])
    except DecisionRejected as error:
        raise HTTPException(error.status, error.detail) from None
