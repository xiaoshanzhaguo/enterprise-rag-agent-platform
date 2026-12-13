"""在同一 PostgreSQL 事务保存审批和待投递事件，外部投递在事务之外执行。"""
from datetime import UTC, datetime
import json

from sqlalchemy.dialects.postgresql import insert

from backend.api.process_tickets import public_ticket
from backend.db.departments import routing_key
from backend.schema.process_schema import ProcessFields
from backend.services.process_ticket_events import _dify_applicant_email_enabled
from backend.modules.workspace.repository import WorkspaceRepository, lock_department_catalog
from .models import ApprovalRule, Ticket, TicketEvent
from .repository import approval_routes, lock_approval_user, lock_ticket, tickets_with_approver


class DecisionRejected(Exception):
    def __init__(self, status, detail):
        self.status = status
        self.detail = detail


def timestamp():
    return datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S')


def has_module(user, module):
    return user.module_permissions_json is None or module in json.loads(user.module_permissions_json)


def ticket_response(ticket, approver_name, user_id):
    row = {column.key: getattr(ticket, column.key) for column in ticket.__table__.columns}
    return public_ticket(dict(row, approver_name=approver_name), user_id)


def enqueue_event(session, ticket, event_type, now):
    if event_type == 'process_ticket.rejected' and not _dify_applicant_email_enabled():
        return None
    event_id = f'{ticket.request_id}:{event_type}'
    fields = json.loads(ticket.fields_json)
    payload = dict(event_id=event_id, request_id=ticket.request_id, event=event_type,
                   ticket_number=f'WO-{ticket.number:06d}', status=ticket.status,
                   application_type=fields['application_type'], department=fields['department'],
                   applicant_id=ticket.applicant_id, approver_id=ticket.approver_id)
    session.add(TicketEvent(event_id=event_id, request_id=ticket.request_id, event_type=event_type,
                            payload_json=json.dumps(payload, ensure_ascii=False), created_at=now, updated_at=now))
    return event_id


def department_key(user):
    if not user or not user.enabled:
        raise DecisionRejected(401, '账号已停用。')
    if not user.department or not routing_key(user.department):
        raise DecisionRejected(422, '当前账号尚未设置所属部门，请联系管理员。')
    return routing_key(user.department)


def check_existing(row, request, user_id):
    ticket, approver_name = row
    if ticket.applicant_id != user_id:
        raise DecisionRejected(404, '工单不存在。')
    fields = ProcessFields.model_validate_json(ticket.fields_json)
    if ticket.approver_id != request.expected_approver_id or fields.department != request.expected_department or any(
        getattr(fields, key) != getattr(request.fields, key)
        for key in ('application_type', 'permission_level', 'additional_info')
    ):
        raise DecisionRejected(409, '该申请编号已用于其他工单内容。')
    return ticket_response(ticket, approver_name, user_id), None


async def submit(session, request, user_id):
    request_id = str(request.request_id)
    lookup = tickets_with_approver().where(Ticket.request_id == request_id)
    async with session.begin():
        await lock_department_catalog(session)
        # 与账号停用和权限修改使用相同的行锁，避免给刚停用的账号创建待审批工单。
        users = await WorkspaceRepository(session).lock_users(user_id, request.expected_approver_id)
        applicant = users.get(user_id)
        if not applicant or not applicant.enabled:
            raise DecisionRejected(401, '账号已停用。')
        if not has_module(applicant, 'workflow'):
            raise DecisionRejected(403, '当前账号未开通此模块。')
        existing = (await session.execute(lookup)).one_or_none()
        if existing:
            return check_existing(existing, request, user_id)
        route = approval_routes(department_key(applicant), user_id).where(
            ApprovalRule.application_key == routing_key(request.fields.application_type))
        match = (await session.execute(route)).one_or_none()
        if match is None or not has_module(match[1], 'tickets'):
            raise DecisionRejected(422, '此申请类型和部门没有可用的审批人，请联系管理员检查审批规则。')
        _, approver = match
        if approver.id != request.expected_approver_id or applicant.department != request.expected_department:
            raise DecisionRejected(409, {'code': 'approval_route_changed', 'message': '审批分配已更新，请重新核对后提交。'})
        fields = request.fields.model_copy(update={'applicant': applicant.display_name,
                                                   'department': applicant.department,
                                                   'approver': approver.display_name})
        now = timestamp()
        # 重复提交沿用原工单，工单和通知事件在同一 PostgreSQL 事务中提交。
        ticket = await session.scalar(insert(Ticket).values(
            request_id=request_id, fields_json=fields.model_dump_json(), applicant_id=user_id,
            approver_id=approver.id, created_at=now,
        ).on_conflict_do_nothing(index_elements=[Ticket.request_id]).returning(Ticket))
        if ticket is None:
            return check_existing((await session.execute(lookup)).one(), request, user_id)
        event_id = enqueue_event(session, ticket, 'process_ticket.submitted', now)
        return ticket_response(ticket, approver.display_name, user_id), event_id


async def decide(session, request_id, decision, user_id):
    async with session.begin():
        user = await lock_approval_user(session, user_id)
        if not user or not user.enabled:
            raise DecisionRejected(401, '账号已停用。')
        if not has_module(user, 'tickets'):
            raise DecisionRejected(403, '当前账号未开通此模块。')
        ticket = await lock_ticket(session, request_id)
        if not ticket:
            raise DecisionRejected(404, '工单不存在。')
        if ticket.approver_id != user_id:
            raise DecisionRejected(403, '只有指定的审批人可以审批。')
        note = decision.note.strip()
        if decision.decision == 'rejected' and not note:
            raise DecisionRejected(422, '请填写驳回原因。')
        if ticket.status != 'pending':
            raise DecisionRejected(409, '工单已审批，请刷新结果。')
        now = timestamp()
        ticket.status, ticket.decision_note, ticket.decided_at = decision.decision, note or None, now
        enqueue_event(session, ticket, f'process_ticket.{ticket.status}', now)
        return ticket_response(ticket, user.display_name, user_id)
