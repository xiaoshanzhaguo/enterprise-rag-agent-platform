from datetime import datetime

from sqlalchemy import DateTime, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.postgres import Base


class KnowledgeBase(Base):
    __tablename__ = 'knowledge_bases'
    __table_args__ = (UniqueConstraint('name_key', name='uq_knowledge_bases_name_key'),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    name_key: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    owner_role: Mapped[str] = mapped_column(Text, server_default='kb_admin')
    created_at: Mapped[datetime] = mapped_column(DateTime(), server_default=text('LOCALTIMESTAMP'))
    updated_at: Mapped[datetime] = mapped_column(DateTime(), server_default=text('LOCALTIMESTAMP'))
