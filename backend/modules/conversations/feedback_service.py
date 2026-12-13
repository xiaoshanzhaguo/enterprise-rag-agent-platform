"""提交问答反馈及管理处理结果。"""
from datetime import UTC, datetime

from .feedback_repository import lock_owned_answer, read_feedback_page
from .models import Feedback


class FeedbackConflict(ValueError):
    """回答已经有反馈，或管理员使用了过期的处理版本。"""


async def save_feedback(session, session_id, message_id, user_id, request):
    async with session.begin():
        if await lock_owned_answer(session, session_id, message_id, user_id) is None:
            return None
        values = request.model_dump()
        feedback = await session.get(Feedback, message_id)
        if feedback is None:
            feedback = Feedback(message_id=message_id, updated_at=datetime.now(UTC).isoformat(), **values)
            session.add(feedback)
        elif any(getattr(feedback, key) != value for key, value in values.items()):
            raise FeedbackConflict('该回答已提交反馈，不能再次修改。请重新进入会话查看。')
        # 员工回执仅包含其提交的反馈，不包含管理员处理备注。
        return {key: getattr(feedback, key) for key in ('message_id', 'rating', 'reason', 'comment', 'updated_at')}


async def review_feedback(session, message_id, request):
    async with session.begin():
        feedback = await session.get(Feedback, message_id, with_for_update=True)
        if feedback is None:
            return None
        if feedback.rating != 'unhelpful':
            raise FeedbackConflict('回复优秀的反馈仅供查看。')
        if feedback.revision != request.expected_revision:
            raise FeedbackConflict('反馈或处理结果已变更，请刷新列表后重新核对。')
        if (feedback.review_status, feedback.review_note) != (request.status, request.note):
            feedback.review_status = request.status
            feedback.review_note = request.note
            feedback.revision += 1
            feedback.updated_at = datetime.now(UTC).isoformat()
        return {column.name: getattr(feedback, column.name) for column in Feedback.__table__.columns}


async def list_feedback(session, *, rating, page, page_size, review_status):
    async with session.begin():
        # 统计与当前页使用同一个数据库快照，避免并发更新导致分页不一致。
        await session.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
        return await read_feedback_page(session, rating=rating, page=page, page_size=page_size,
                                        review_status=review_status)
