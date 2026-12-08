from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Identity, Index, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.postgres import Base


class Conversation(Base):
    __tablename__ = 'chat_sessions'

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    mode: Mapped[str] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey('workspace_users.id'))


class Message(Base):
    __tablename__ = 'chat_messages'

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey('chat_sessions.id', ondelete='CASCADE'))
    role: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    raw_content: Mapped[str | None] = mapped_column(Text)
    metadata_json: Mapped[str | None] = mapped_column(Text)
    message_order: Mapped[int]
    created_at: Mapped[str] = mapped_column(Text)


class Feedback(Base):
    __tablename__ = 'answer_feedback'
    __table_args__ = (CheckConstraint("rating IN ('helpful', 'unhelpful')", name='ck_answer_feedback_rating'),)

    message_id: Mapped[int] = mapped_column(ForeignKey('chat_messages.id', ondelete='CASCADE'), primary_key=True)
    rating: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text, server_default='')
    comment: Mapped[str] = mapped_column(Text, server_default='')
    review_status: Mapped[str] = mapped_column(Text, server_default='pending')
    review_note: Mapped[str] = mapped_column(Text, server_default='')
    revision: Mapped[int] = mapped_column(server_default='1')
    updated_at: Mapped[str] = mapped_column(Text)


class DeletedConversation(Base):
    __tablename__ = 'deleted_chat_sessions'

    session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    deleted_at: Mapped[str] = mapped_column(Text)


Index('ix_pg_chat_owner_recent', Conversation.owner_user_id, Conversation.updated_at.desc(),
      Conversation.created_at.desc(), Conversation.id.desc())
Index('ix_pg_chat_message_order', Message.session_id, Message.message_order, Message.id)
