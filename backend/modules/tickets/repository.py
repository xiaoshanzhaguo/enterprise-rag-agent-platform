from sqlalchemy import select
from sqlalchemy.orm import aliased

from backend.modules.workspace.models import WorkspaceUser
from .models import ApprovalRule, Ticket


async def lock_approval_user(session, user_id):
    return await session.scalar(select(WorkspaceUser).where(WorkspaceUser.id == user_id)
                                .with_for_update(key_share=True))


async def lock_ticket(session, request_id):
    return await session.scalar(select(Ticket).where(Ticket.request_id == request_id).with_for_update())


def tickets_with_approver():
    approver = aliased(WorkspaceUser)
    return select(Ticket, approver.display_name).join(approver, Ticket.approver_id == approver.id)


def approval_routes(department_key, applicant_id):
    return (select(ApprovalRule, WorkspaceUser).join(WorkspaceUser, ApprovalRule.approver_id == WorkspaceUser.id)
            .where(ApprovalRule.department_key == department_key, WorkspaceUser.enabled == 1,
                   WorkspaceUser.id != applicant_id).order_by(ApprovalRule.application_key))
