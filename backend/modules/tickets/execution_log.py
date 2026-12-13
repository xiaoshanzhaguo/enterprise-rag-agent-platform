"""读取工单及其自动化事件，保持审批状态与投递状态独立。"""
from collections import defaultdict
import re
from uuid import UUID

from sqlalchemy import Text, cast, func, or_, select

from backend.schema.process_schema import ProcessFields
from .models import Ticket, TicketEvent
from .repository import tickets_with_approver
from .service import ticket_response


def ticket_scope(user):
    # 日志权限只开放入口。普通账号的列表和详情都限制为本人参与的工单。
    if user['role'] == 'admin':
        return ()
    return (or_(Ticket.applicant_id == user['id'], Ticket.approver_id == user['id']),)


def ticket_number_filter(reference):
    reference = reference.upper()
    if re.fullmatch(r'WO-[0-9]{6,19}', reference):
        number = int(reference[3:])
        return Ticket.number == number if number <= 9223372036854775807 else None
    if re.fullmatch(r'W|WO|WO-[0-9]{0,5}|[0-9]{1,19}', reference):
        number = cast(Ticket.number, Text)
        # 使用与页面相同的补零规则，让用户可以搜索显示出来的编号。
        displayed = func.concat('WO-', func.lpad(number, func.greatest(6, func.length(number)), '0'))
        if reference.startswith('W'):
            prefix = displayed.startswith(reference, autoescape=True)
            # 保留此前支持的 WO-1 等未补零精确查询。
            return or_(prefix, Ticket.number == int(reference[3:])) if reference[3:] else prefix
        return displayed.contains(reference, autoescape=True)
    try:
        return Ticket.request_id == str(UUID(reference))
    except ValueError:
        return None


async def read_log_page(session, user, *, page, page_size, reference, approval_status, delivery_status):
    filters = list(ticket_scope(user))
    reference = reference.strip()
    if reference:
        condition = ticket_number_filter(reference)
        if condition is None:
            return dict(items=[], total=0, page=page, page_size=page_size)
        filters.append(condition)
    if approval_status:
        filters.append(Ticket.status == approval_status)
    if delivery_status:
        events = select(TicketEvent.event_id).where(TicketEvent.request_id == Ticket.request_id)
        filters.append(~events.exists() if delivery_status == 'none'
                       else events.where(TicketEvent.status == delivery_status).exists())

    async with session.begin():
        # 筛选、页数与投递状态必须来自同一个快照。
        await session.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
        total = await session.scalar(select(func.count()).select_from(Ticket).where(*filters))
        tickets = (await session.scalars(select(Ticket).where(*filters)
                                        .order_by(Ticket.number.desc()).offset((page - 1) * page_size)
                                        .limit(page_size))).all()
        statuses = defaultdict(set)
        if tickets:
            rows = await session.execute(select(TicketEvent.request_id, TicketEvent.status)
                                         .where(TicketEvent.request_id.in_([ticket.request_id for ticket in tickets])))
            for request_id, status in rows:
                statuses[request_id].add(status)
        items = []
        for ticket in tickets:
            fields = ProcessFields.model_validate_json(ticket.fields_json)
            items.append(dict(request_id=ticket.request_id, ticket_number=f'WO-{ticket.number:06d}',
                              application_type=fields.application_type, applicant=fields.applicant,
                              department=fields.department, status=ticket.status, created_at=ticket.created_at,
                              delivery_statuses=sorted(statuses[ticket.request_id])))
        return dict(items=items, total=total, page=page, page_size=page_size)


async def read_log_detail(session, user, request_id):
    async with session.begin():
        await session.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
        row = (await session.execute(tickets_with_approver().where(
            Ticket.request_id == request_id, *ticket_scope(user)))).one_or_none()
        if row is None:
            return None
        ticket, approver = row
        events = await session.scalars(select(TicketEvent).where(TicketEvent.request_id == request_id)
                                       .order_by(TicketEvent.created_at, TicketEvent.event_id.desc()))
        return dict(ticket=ticket_response(ticket, approver, user['id']), events=[
            dict(event_id=event.event_id, event_type=event.event_type, status=event.status, attempts=event.attempts,
                 updated_at=event.updated_at, error_message=event.error_message if user['role'] == 'admin' else None)
            for event in events
        ])
