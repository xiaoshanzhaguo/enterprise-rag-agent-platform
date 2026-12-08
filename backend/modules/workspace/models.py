from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Identity, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.postgres import Base


class WorkspaceUser(Base):
    __tablename__ = 'workspace_users'
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'member')", name='ck_workspace_user_role'),
        CheckConstraint('enabled IN (0, 1)', name='ck_workspace_user_enabled'),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(Text, unique=True)
    display_name: Mapped[str] = mapped_column(Text)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    enabled: Mapped[int] = mapped_column(server_default='1')
    department: Mapped[str | None] = mapped_column(Text)
    module_permissions_json: Mapped[str | None] = mapped_column(Text)
    work_email: Mapped[str | None] = mapped_column(Text)


class WorkspaceSession(Base):
    __tablename__ = 'workspace_sessions'

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('workspace_users.id', ondelete='CASCADE'), index=True)
    expires_at: Mapped[int] = mapped_column(BigInteger, index=True)


class WorkspaceDepartment(Base):
    __tablename__ = 'workspace_departments'

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    name_key: Mapped[str] = mapped_column(Text, unique=True)
