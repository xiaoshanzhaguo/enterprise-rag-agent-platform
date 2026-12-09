"""随工单持久化自动化事件，并在事务提交后投递。"""
import json
import logging
from contextlib import closing

import httpx

from backend.config import settings
from backend.db.connection import get_connection
from backend.services.dify_workflow import DifyConfigurationError, DifyRunNotSucceeded, run_workflow

logger = logging.getLogger(__name__)

_DIFY_INPUT_FIELDS = ('request_id', 'event', 'event_id', 'ticket_number')
_SUBMITTED_EVENT = 'process_ticket.submitted'
_APPROVED_EVENT = 'process_ticket.approved'
_REJECTED_EVENT = 'process_ticket.rejected'


def _dify_applicant_email_enabled() -> bool:
    return settings.dify_ticket_applicant_email_enabled


def _dify_email_target(event: str) -> tuple[str, str] | None:
    if event == _SUBMITTED_EVENT and settings.dify_ticket_approver_email_enabled:
        return 'approver', '审批人'
    if event in {_APPROVED_EVENT, _REJECTED_EVENT} and _dify_applicant_email_enabled():
        return 'applicant', '发起人'
    return None


def enqueue_ticket_event(connection, ticket, event_type):
    if event_type == _REJECTED_EVENT and not _dify_applicant_email_enabled():
        return None
    event_id = f"{ticket['request_id']}:{event_type}"
    fields = json.loads(ticket['fields_json'])
    payload = {
        'event_id': event_id,
        'event': event_type,
        'request_id': ticket['request_id'],
        'ticket_number': f"WO-{ticket['number']:06d}",
        'status': ticket['status'],
        'application_type': fields['application_type'],
        'department': fields['department'],
        'applicant_id': ticket['applicant_id'],
        'approver_id': ticket['approver_id'],
    }
    connection.execute('INSERT INTO process_ticket_events (event_id, request_id, event_type, payload_json) VALUES (?, ?, ?, ?)',
                       (event_id, ticket['request_id'], event_type, json.dumps(payload, ensure_ascii=False)))
    return event_id


def _deliver(payload):
    inputs = {field: payload[field] for field in _DIFY_INPUT_FIELDS}
    target = _dify_email_target(payload['event'])
    if target:
        email_field = f'{target[0]}_email'
        inputs[email_field] = payload[email_field]
    try:
        receipt = run_workflow(
            base_url=settings.dify_ticket_api_base_url, api_key=settings.dify_ticket_api_key,
            timeout=settings.dify_ticket_timeout_seconds, inputs=inputs, user='zhixing-ticket-automation',
        )
        if receipt.get('accepted') is not True or receipt.get('event_id') != payload['event_id']:
            return '回执无效，请先按事件编号核对 Dify 执行记录。'
    except DifyConfigurationError:
        return '请配置 Dify 工作流 API 基础地址、应用 API Key 和有效超时。'
    except DifyRunNotSucceeded:
        return 'Dify 工作流未确认成功，请在 Dify 日志中核对工单事件。'
    except httpx.TimeoutException:
        return 'Dify 请求超时，执行结果待确认，请先按事件编号核对执行记录。'
    except httpx.HTTPStatusError as exc:
        return f'Dify 返回 HTTP {exc.response.status_code}，请先按事件编号核对执行记录。'
    except (httpx.RequestError, httpx.InvalidURL, ValueError):
        return '未收到有效回执，请先按事件编号核对 Dify 执行记录。'
    return None


def _prepare_dify_email(connection, event_id, payload):
    if payload['event'] == _REJECTED_EVENT and not _dify_applicant_email_enabled():
        return '请先启用 Dify 发起人邮件通知，再重试驳回通知。'
    target = _dify_email_target(payload['event'])
    if target is None:
        return None
    role, label = target
    email_field = f'{role}_email'
    recipient = connection.execute('SELECT work_email FROM workspace_users WHERE id = ? AND enabled = 1',
                                   (payload[f'{role}_id'],)).fetchone()
    if not recipient:
        return f'工单{label}已停用，未发送邮件提醒。'
    previous_email = payload.get(email_field)
    current_email = recipient['work_email']
    if previous_email and previous_email != current_email:
        return f'{label}工作邮箱已变更，请先核对原邮件发送结果。'
    if not current_email:
        return f'{label}未配置工作邮箱，请在「用户管理」补充后重试。'
    if not previous_email:
        payload[email_field] = current_email
        connection.execute('UPDATE process_ticket_events SET payload_json = ? WHERE event_id = ?',
                           (json.dumps(payload, ensure_ascii=False), event_id))
    return None


def deliver_ticket_event(event_id, *, retry=False, expected_attempts=0):
    """单次领取，在事务外投递，重试沿用事件编号。"""
    try:
        allowed_status = 'failed' if retry else 'pending'
        with closing(get_connection()) as connection, connection:
            row = connection.execute('''UPDATE process_ticket_events SET status = 'sending', attempts = attempts + 1,
                error_message = NULL, updated_at = CURRENT_TIMESTAMP WHERE event_id = ? AND status = ? AND attempts = ?
                RETURNING payload_json''', (event_id, allowed_status, expected_attempts)).fetchone()
            if not row:
                return
            payload = json.loads(row['payload_json'])
            error = _prepare_dify_email(connection, event_id, payload)
        try:
            if error is None:
                error = _deliver(payload)
        except Exception:
            logger.error('Unexpected ticket event failure: %s', event_id)
            error = '自动化结果待确认，请先按事件编号核对自动化服务的执行记录。'
        with closing(get_connection()) as connection, connection:
            connection.execute('''UPDATE process_ticket_events SET status = ?, error_message = ?, updated_at = CURRENT_TIMESTAMP
                WHERE event_id = ? AND status = 'sending' ''', ('failed' if error else 'sent', error, event_id))
    except Exception:
        logger.error('Could not update ticket event state: %s', event_id)
