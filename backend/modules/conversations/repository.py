from sqlalchemy import select

from .models import Conversation, Feedback, Message


async def owned_history(session, session_id, user_id):
    message_fields = (Message.id, Message.role, Message.content, Message.raw_content, Message.metadata_json)
    feedback_fields = [getattr(Feedback, field).label('feedback_' + field)
                       for field in ('rating', 'reason', 'comment', 'updated_at')]
    result = await session.execute(
        select(Conversation, *message_fields, *feedback_fields)
        .outerjoin(Message, Message.session_id == Conversation.id)
        .outerjoin(Feedback, Feedback.message_id == Message.id)
        .where(Conversation.id == session_id, Conversation.owner_user_id == user_id)
        .order_by(Message.message_order, Message.id)
    )
    return result.mappings().all()
