"""在同一 PostgreSQL 事务保存审批和待投递事件，外部投递在事务之外执行。"""
from datetime import UTC, datetime
import json

from backend.api.process_tickets import public_ticket
from backend.services.process_ticket_events import _dify_applicant_email_enabled
from .models import TicketEvent
from .repository import lock_approval_user, lock_ticket


class DecisionRejected(Exception):
    def __init__(self, status, detail):
        self.status = status
        self.detail = detail


async def decide(session, request_id, decision, user_id):
    async with session.begin():
        user = await lock_approval_user(session, user_id)
        if not user or not user.enabled:
            raise DecisionRejected(401, '账号已停用。')
        if user.module_permissions_json is not None and 'tickets' not in json.loads(user.module_permissions_json):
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
        now = datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S')
        ticket.status, ticket.decision_note, ticket.decided_at = decision.decision, note or None, now
        if ticket.status != 'rejected' or _dify_applicant_email_enabled():
            event_type = f'process_ticket.{ticket.status}'
            event_id = f'{request_id}:{event_type}'
            fields = json.loads(ticket.fields_json)
            payload = dict(event_id=event_id, request_id=request_id, event=event_type,
                           ticket_number=f'WO-{ticket.number:06d}', status=ticket.status,
                           application_type=fields['application_type'], department=fields['department'],
                           applicant_id=ticket.applicant_id, approver_id=user_id)
            session.add(TicketEvent(event_id=event_id, request_id=request_id, event_type=event_type,
                                    payload_json=json.dumps(payload, ensure_ascii=False),
                                    created_at=now, updated_at=now))
        row = {column.key: getattr(ticket, column.key) for column in ticket.__table__.columns}
        return public_ticket(dict(row, approver_name=user.display_name), user_id)
