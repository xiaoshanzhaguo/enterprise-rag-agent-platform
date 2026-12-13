"""智能问答反馈的请求约束，由新旧入口共用。"""
from typing import Literal

from pydantic import BaseModel, Field, model_validator


ReviewStatus = Literal['pending', 'in_progress', 'resolved']


class FeedbackReviewRequest(BaseModel):
    model_config = {'str_strip_whitespace': True, 'extra': 'forbid'}
    status: ReviewStatus
    note: str = Field(default='', max_length=1000)
    expected_revision: int = Field(ge=1, le=9223372036854775807)

    @model_validator(mode='after')
    def require_resolution_note(self):
        if self.status == 'resolved' and not self.note:
            raise ValueError('标记已解决时必须填写处理说明和复核结果。')
        return self


class FeedbackRequest(BaseModel):
    model_config = {'str_strip_whitespace': True, 'extra': 'forbid'}
    rating: Literal['helpful', 'unhelpful']
    reason: Literal['', 'answer_inaccurate', 'citation_mismatch', 'incomplete', 'off_topic', 'response_issue', 'unclear', 'other'] = ''
    comment: str = Field(default='', max_length=500)

    @model_validator(mode='after')
    def check_reason(self):
        if self.rating == 'helpful' and self.reason:
            raise ValueError('回复优秀无需选择问题原因。')
        if self.rating == 'unhelpful' and not self.reason:
            raise ValueError('请选择回复不佳的原因。')
        return self
