"""从 PostgreSQL 领取工单事件，复用现有 Dify 工作流契约。"""
import json
import logging

from sqlalchemy import update
from starlette.concurrency import run_in_threadpool

from backend.modules.workspace.models import WorkspaceUser
from backend.services.process_ticket_events import _deliver, _dify_applicant_email_enabled, _dify_email_target
from .models import TicketEvent
from .service import timestamp

logger = logging.getLogger(__name__)


async def prepare_email(session, payload):
    if payload['event'] == 'process_ticket.rejected' and not _dify_applicant_email_enabled():
        return '请先启用 Dify 发起人邮件通知，再重试驳回通知。'
    target = _dify_email_target(payload['event'])
    if not target:
        return None
    role, label = target
    recipient = await session.get(WorkspaceUser, payload[f'{role}_id'])
    if recipient is None or not recipient.enabled:
        return f'工单{label}已停用，未发送邮件提醒。'
    email_field = f'{role}_email'
    previous = payload.get(email_field)
    if previous and previous != recipient.work_email:
        return f'{label}工作邮箱已变更，请先核对原邮件发送结果。'
    if not recipient.work_email:
        return f'{label}未配置工作邮箱，请在「用户管理」补充后重试。'
    payload[email_field] = recipient.work_email
    return None


async def deliver_event(factory, event_id, *, expected_attempts=0, status='pending'):
    try:
        async with factory.begin() as session:
            # 每个尝试编号只能领取一次。事件编号在重试时保持稳定。
            event = await session.scalar(update(TicketEvent).where(
                TicketEvent.event_id == event_id, TicketEvent.status == status,
                TicketEvent.attempts == expected_attempts,
            ).values(status='sending', attempts=expected_attempts + 1, error_message=None,
                     updated_at=timestamp()).returning(TicketEvent))
            if event is None:
                return
            payload = json.loads(event.payload_json)
            error = await prepare_email(session, payload)
            event.payload_json = json.dumps(payload, ensure_ascii=False)
        if error is None:
            try:
                error = await run_in_threadpool(_deliver, payload)
            except Exception:
                logger.error('Dify 投递结果待确认，事件编号 %s', event_id)
                error = '自动化结果待确认，请先按事件编号核对自动化服务的执行记录。'
        async with factory.begin() as session:
            await session.execute(update(TicketEvent).where(
                TicketEvent.event_id == event_id, TicketEvent.status == 'sending',
                TicketEvent.attempts == expected_attempts + 1,
            ).values(status='failed' if error else 'sent', error_message=error, updated_at=timestamp()))
    except Exception:
        logger.error('工单事件状态写入失败，事件编号 %s', event_id)
