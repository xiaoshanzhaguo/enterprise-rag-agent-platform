from typing import Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from backend.api.process_approval_rules import ApprovalAssignee, ApprovalRule as RuleInput
from backend.api.process_ticket_automation import RetryEvent
from backend.api.process_tickets import TicketCreate, TicketDecision
from backend.api.workspace_auth import check_module_access, require_admin
from backend.config import settings
from backend.db.departments import routing_key
from backend.modules.workspace.models import WorkspaceDepartment, WorkspaceUser
from backend.modules.workspace.repository import lock_department_catalog
from backend.modules.workspace.router import Session, current_postgres_user
from .delivery import deliver_event
from .execution_log import read_log_detail, read_log_page
from .models import ApprovalRule, Ticket, TicketEvent
from .repository import approval_routes, tickets_with_approver
from .service import DecisionRejected, decide, department_key, has_module, submit, ticket_response

router = APIRouter()


def schedule_delivery(request, background, event_id):
    if event_id and request.app.state.ticket_delivery_enabled:
        background.add_task(deliver_event, request.app.state.postgres_sessions, event_id)


@router.get('/process_ticket_routes')
async def available_routes(session: Session, user=Depends(current_postgres_user)):
    check_module_access(user, 'workflow')
    try:
        async with session.begin():
            await lock_department_catalog(session)
            applicant = await session.get(WorkspaceUser, user['id'])
            key = department_key(applicant)
            matches = await session.execute(approval_routes(key, user['id']))
            return {'department': applicant.department, 'routes': [
                dict(application_type=rule.application_type, approver_id=approver.id, approver_name=approver.display_name)
                for rule, approver in matches if has_module(approver, 'tickets')
            ]}
    except DecisionRejected as error:
        raise HTTPException(error.status, error.detail) from None


@router.post('/process_tickets', status_code=201)
async def create_ticket(body: TicketCreate, request: Request, background: BackgroundTasks, session: Session,
                        user=Depends(current_postgres_user)):
    check_module_access(user, 'workflow')
    try:
        ticket, event_id = await submit(session, body, user['id'])
    except DecisionRejected as error:
        raise HTTPException(error.status, error.detail) from None
    schedule_delivery(request, background, event_id)
    return ticket


@router.get('/process_tickets')
async def list_tickets(session: Session, view: Literal['mine', 'assigned'] = 'mine',
                       user=Depends(current_postgres_user)):
    if view == 'assigned':
        check_module_access(user, 'tickets')
    else:
        check_module_access(user, 'tickets', 'workflow')
    owner = Ticket.applicant_id if view == 'mine' else Ticket.approver_id
    rows = await session.execute(tickets_with_approver().where(owner == user['id']).order_by(
        (Ticket.status == 'pending').desc(), Ticket.number.desc()).limit(100))
    return [ticket_response(ticket, approver, user['id']) for ticket, approver in rows]


@router.get('/process_tickets/pending-count')
async def pending_count(session: Session, user=Depends(current_postgres_user)):
    check_module_access(user, 'tickets')
    count = await session.scalar(select(func.count()).select_from(Ticket).where(
        Ticket.approver_id == user['id'], Ticket.status == 'pending'))
    return {'pending_count': count}


@router.get('/process_tickets/{request_id}')
async def read_ticket(request_id: UUID, session: Session, user=Depends(current_postgres_user)):
    check_module_access(user, 'tickets', 'workflow')
    result = (await session.execute(tickets_with_approver().where(Ticket.request_id == str(request_id)))).one_or_none()
    if result:
        ticket, approver = result
        if ticket.applicant_id == user['id'] or (ticket.approver_id == user['id'] and 'tickets' in user['module_permissions']):
            return ticket_response(ticket, approver, user['id'])
    raise HTTPException(404, '工单不存在。')


@router.post('/process_tickets/{request_id}/decision')
async def decide_ticket(request_id: UUID, body: TicketDecision, request: Request, background: BackgroundTasks, session: Session,
                        user=Depends(current_postgres_user)):
    try:
        ticket = await decide(session, str(request_id), body, user['id'])
    except DecisionRejected as error:
        raise HTTPException(error.status, error.detail) from None
    schedule_delivery(request, background, f'{request_id}:process_ticket.{body.decision}')
    return ticket


def ticket_log_user(user=Depends(current_postgres_user)):
    return check_module_access(user, 'logs')


@router.get('/process_execution_logs')
async def list_execution_logs(
    session: Session, user=Depends(ticket_log_user),
    page: int = Query(1, ge=1, le=100000), page_size: int = Query(10, ge=1, le=50),
    reference: str = Query('', max_length=64),
    approval_status: Literal['pending', 'approved', 'rejected'] | None = None,
    delivery_status: Literal['pending', 'sending', 'sent', 'failed', 'none'] | None = None,
):
    return await read_log_page(session, user, page=page, page_size=page_size, reference=reference,
                               approval_status=approval_status, delivery_status=delivery_status)


@router.get('/process_execution_logs/{request_id}')
async def execution_log_detail(request_id: UUID, session: Session, user=Depends(ticket_log_user)):
    detail = await read_log_detail(session, user, str(request_id))
    if detail is None:
        raise HTTPException(404, '执行日志不存在。')
    return detail


@router.get('/process_ticket_delivery_status', dependencies=[Depends(require_admin)])
async def ticket_delivery_status(request: Request):
    return dict(enabled=request.app.state.ticket_delivery_enabled,
                configured=bool(settings.dify_ticket_api_base_url and settings.dify_ticket_api_key),
                approver_email_enabled=settings.dify_ticket_approver_email_enabled,
                applicant_email_enabled=settings.dify_ticket_applicant_email_enabled)


@router.get('/process_ticket_events', dependencies=[Depends(require_admin)])
async def list_events(session: Session):
    rows = await session.execute(select(TicketEvent, Ticket.number).join(Ticket, TicketEvent.request_id == Ticket.request_id)
                                 .order_by(TicketEvent.status.in_(('failed', 'pending')).desc(),
                                           TicketEvent.updated_at.desc(), TicketEvent.event_id.desc()).limit(100))
    return [dict(event_id=event.event_id, event_type=event.event_type, status=event.status, attempts=event.attempts,
                 error_message=event.error_message, updated_at=event.updated_at, ticket_number=f'WO-{number:06d}')
            for event, number in rows]


@router.post('/process_ticket_events/{event_id}/retry', status_code=202, dependencies=[Depends(require_admin)])
async def retry_event(event_id: str, body: RetryEvent, request: Request, background: BackgroundTasks, session: Session):
    event = await session.get(TicketEvent, event_id)
    if event is None:
        raise HTTPException(404, '自动化事件不存在。')
    if event.status not in ('failed', 'pending') or event.attempts != body.expected_attempts:
        raise HTTPException(409, '事件状态已更新，请刷新执行记录。')
    if not request.app.state.ticket_delivery_enabled:
        raise HTTPException(503, '当前入口尚未开启 Dify 工单投递。')
    background.add_task(deliver_event, request.app.state.postgres_sessions, event_id,
                        status=event.status, expected_attempts=event.attempts)
    return {'queued': True}


@router.get('/process_approval_rules', dependencies=[Depends(require_admin)])
async def list_rules(session: Session):
    rows = await session.execute(select(ApprovalRule, WorkspaceUser)
                                 .join(WorkspaceUser, ApprovalRule.approver_id == WorkspaceUser.id)
                                 .order_by(ApprovalRule.department_key, ApprovalRule.application_key))
    return [dict(id=rule.id, department=rule.department, application_type=rule.application_type,
                 approver_id=approver.id, approver_name=approver.display_name,
                 approver_enabled=bool(approver.enabled and has_module(approver, 'tickets')))
            for rule, approver in rows]


async def require_eligible_approver(session, approver_id):
    user = await session.get(WorkspaceUser, approver_id)
    if user is None or not user.enabled or not has_module(user, 'tickets'):
        raise HTTPException(422, '请选择已启用且开通工单中心的审批账号。')


@router.post('/process_approval_rules', dependencies=[Depends(require_admin)])
async def save_rule(body: RuleInput, session: Session):
    async with session.begin():
        await lock_department_catalog(session)
        department = await session.get(WorkspaceDepartment, body.department_id)
        if department is None:
            raise HTTPException(422, '所选部门不存在或已删除。')
        await require_eligible_approver(session, body.approver_id)
        rule_id = await session.scalar(insert(ApprovalRule).values(
            application_type=body.application_type, application_key=routing_key(body.application_type),
            department=department.name, department_key=department.name_key, approver_id=body.approver_id,
        ).on_conflict_do_nothing(index_elements=[ApprovalRule.application_key, ApprovalRule.department_key])
            .returning(ApprovalRule.id))
        if rule_id is None:
            raise HTTPException(409, '此部门和申请类型已有审批规则，请编辑现有规则。')
    return {'saved': True}


@router.patch('/process_approval_rules/{rule_id}', dependencies=[Depends(require_admin)])
async def update_rule(rule_id: int, body: ApprovalAssignee, session: Session):
    async with session.begin():
        await require_eligible_approver(session, body.approver_id)
        rule = await session.get(ApprovalRule, rule_id, with_for_update=True)
        if rule is None:
            raise HTTPException(404, '审批规则不存在。')
        rule.approver_id = body.approver_id
    return {'saved': True}


@router.delete('/process_approval_rules/{rule_id}', dependencies=[Depends(require_admin)])
async def delete_rule(rule_id: int, session: Session):
    async with session.begin():
        deleted = await session.scalar(delete(ApprovalRule).where(ApprovalRule.id == rule_id).returning(ApprovalRule.id))
        if deleted is None:
            raise HTTPException(404, '审批规则不存在。')
    return {'deleted': True}
