from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from backend.modules.documents.models import Document
from .models import Conversation, DeletedConversation, Feedback, Message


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


async def rename_owned_conversation(session, session_id, user_id, title, now):
    return await session.scalar(
        update(Conversation).where(Conversation.id == session_id, Conversation.owner_user_id == user_id)
        .values(title=title, updated_at=now).returning(Conversation.id)
    )


async def owned_title_input(session, session_id, user_id):
    first_question = (
        select(Message.content).where(Message.session_id == Conversation.id, Message.role == 'user')
        .order_by(Message.message_order, Message.id).limit(1).correlate(Conversation).scalar_subquery()
    )
    return (await session.execute(
        select(Conversation.title, Conversation.mode, first_question)
        .where(Conversation.id == session_id, Conversation.owner_user_id == user_id)
    )).one_or_none()


async def save_automatic_title(session, session_id, user_id, expected_title, title):
    # 标题由首条问题生成，写入时再检查快照，避免覆盖手动改名。
    return await session.scalar(
        update(Conversation).where(Conversation.id == session_id, Conversation.owner_user_id == user_id,
                                   Conversation.title.is_not_distinct_from(expected_title))
        .values(title=title).returning(Conversation.title)
    )


async def delete_owned_conversation(session, session_id, user_id, now):
    conversation = await session.scalar(select(Conversation).where(
        Conversation.id == session_id, Conversation.owner_user_id == user_id,
    ).with_for_update())
    if conversation is None:
        return 'missing'
    # 旧会话可能关联文档，先阻止 PostgreSQL 级联删除绕过 Milvus 清理流程。
    if await session.scalar(select(Document.id).where(Document.session_id == session_id).limit(1)) is not None:
        return 'has_documents'
    await session.execute(insert(DeletedConversation).values(session_id=session_id, deleted_at=now)
                          .on_conflict_do_nothing(index_elements=[DeletedConversation.session_id]))
    await session.delete(conversation)
    return 'deleted'
