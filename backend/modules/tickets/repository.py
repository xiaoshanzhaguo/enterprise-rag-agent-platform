from sqlalchemy import select

from backend.modules.workspace.models import WorkspaceUser
from .models import Ticket


async def lock_approval_user(session, user_id):
    return await session.scalar(select(WorkspaceUser).where(WorkspaceUser.id == user_id).with_for_update())


async def lock_ticket(session, request_id):
    return await session.scalar(select(Ticket).where(Ticket.request_id == request_id).with_for_update())
