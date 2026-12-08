from sqlalchemy import Boolean, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.postgres import Base


class DocumentCategory(Base):
    __tablename__ = 'document_categories'
    __table_args__ = (UniqueConstraint('label_key', name='uq_document_categories_label_key'),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    label: Mapped[str] = mapped_column(Text)
    label_key: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, server_default='')
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text('true'))
