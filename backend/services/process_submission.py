"""将确认后的模拟申请发送至独立 Dify 工作流。"""

import sqlite3

import httpx
from pydantic import ValidationError

from backend.config import settings
from backend.db.process_repository import (
    DuplicateProcessRequest, finish_process_execution, start_process_execution,
)
from backend.schema.process_submission_schema import ProcessSubmissionRequest, ProcessSubmissionResponse
from backend.services.dify_workflow import DifyConfigurationError, run_workflow


class ProcessSubmissionError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _call_dify_application(request: ProcessSubmissionRequest) -> ProcessSubmissionResponse:
    """成功必须收到匹配申请编号的模拟回执；超时不代表对方未执行。"""
    try:
        outputs = run_workflow(
            base_url=settings.dify_ticket_api_base_url, api_key=settings.dify_application_api_key,
            timeout=settings.dify_ticket_timeout_seconds, user='zhixing-process-application',
            inputs={'event': 'process_application.submitted', 'request_id': str(request.request_id),
                    'fields_json': request.fields.model_dump_json()},
        )
        result = ProcessSubmissionResponse.model_validate(outputs)
        if result.request_id != request.request_id:
            raise ValueError("回执编号不匹配")
        return result
    except DifyConfigurationError as exc:
        raise ProcessSubmissionError(503, "请配置独立的 Dify 模拟申请工作流。") from exc
    except httpx.TimeoutException as exc:
        raise ProcessSubmissionError(504, "Dify 响应超时，执行状态未知，请先核对申请编号。") from exc
    except (httpx.HTTPError, httpx.InvalidURL, ValidationError, ValueError) as exc:
        raise ProcessSubmissionError(502, "未收到有效流程回执，请按申请编号核对 Dify 执行记录。") from exc


def submit_process_application(request: ProcessSubmissionRequest) -> ProcessSubmissionResponse:
    """先记录再发送，按 request_id 拒绝重复提交；记录完成前不报告成功。"""
    payload = {"event": "process_application.submitted", **request.model_dump(mode="json")}
    try:
        record_id = start_process_execution(payload)
    except DuplicateProcessRequest as exc:
        raise ProcessSubmissionError(409, "申请编号已存在，请查询执行记录，不要重复提交。") from exc
    except sqlite3.Error as exc:
        raise ProcessSubmissionError(503, "申请记录创建失败，未调用 Dify。") from exc

    try:
        result = _call_dify_application(request)
    except ProcessSubmissionError as exc:
        try:
            finish_process_execution(
                record_id, status="timeout" if exc.status_code == 504 else "failed",
                response_status_code=exc.status_code, error_message=str(exc),
            )
        except (sqlite3.Error, RuntimeError) as storage_error:
            raise ProcessSubmissionError(503, "执行状态保存失败，请按申请编号核对 Dify，勿重复提交。") from storage_error
        raise
    try:
        finish_process_execution(record_id, status="simulated", response_status_code=200, output=result.model_dump(mode="json"))
    except (sqlite3.Error, RuntimeError) as exc:
        raise ProcessSubmissionError(503, "已收到流程回执但保存失败，请按申请编号核对，勿重复提交。") from exc
    return result
