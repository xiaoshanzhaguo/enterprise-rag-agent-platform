"""问答反馈的 PostgreSQL 查询与写入。"""
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import aliased

from .models import Conversation, Feedback, Message


async def lock_owned_answer(session, session_id, message_id, user_id):
    # 锁住同一条回答，串行化首次反馈提交，也避免保存时回答被级联删除。
    return await session.scalar(
        select(Message.id).join(Conversation, Conversation.id == Message.session_id)
        .where(Message.id == message_id, Message.session_id == session_id,
               Message.role == 'assistant', Conversation.owner_user_id == user_id)
        .with_for_update(of=Message)
    )


async def read_feedback_page(session, *, rating, page, page_size, review_status):
    counts = dict(helpful=0, unhelpful=0)
    review_counts = dict(pending=0, in_progress=0, resolved=0)
    grouped = await session.execute(
        select(Feedback.rating, Feedback.review_status, func.count())
        .group_by(Feedback.rating, Feedback.review_status)
    )
    for item_rating, status, count in grouped:
        counts[item_rating] += count
        if item_rating == 'unhelpful':
            review_counts[status] = count

    filters = []
    if rating is not None:
        filters.append(Feedback.rating == rating)
    if review_status is not None:
        filters.extend((Feedback.rating == 'unhelpful', Feedback.review_status == review_status))
    total = await session.scalar(select(func.count()).select_from(Feedback).where(*filters))
    offset = (page - 1) * page_size
    items = []
    if offset < total:
        question_message = aliased(Message)
        # 从同一个会话找对应回答之前最近的用户消息，兼容历史顺序值相同的消息。
        question = (
            select(question_message.content)
            .where(question_message.session_id == Message.session_id, question_message.role == 'user',
                   tuple_(question_message.message_order, question_message.id)
                   < tuple_(Message.message_order, Message.id))
            .order_by(question_message.message_order.desc(), question_message.id.desc()).limit(1)
            .correlate(Message).scalar_subquery()
        )
        rows = await session.execute(
            select(*Feedback.__table__.c, Message.session_id, Message.content.label('answer'),
                   question.label('question')).join(Message, Message.id == Feedback.message_id)
            .where(*filters).order_by(Feedback.updated_at.desc(), Feedback.message_id.desc())
            .limit(page_size).offset(offset)
        )
        items = [dict(row) for row in rows.mappings()]
    return dict(items=items, total=total, counts=counts, review_counts=review_counts,
                page=page, page_size=page_size)
