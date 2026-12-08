from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Identity, Index, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.postgres import Base


class Ticket(Base):
    __tablename__ = 'process_tickets'
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected')", name='ck_ticket_status'),
        CheckConstraint('applicant_id <> approver_id', name='ck_distinct_ticket_approver'),
        Index('ix_pg_ticket_approver_status', 'approver_id', 'status'),
    )

    number: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    request_id: Mapped[str] = mapped_column(Text, unique=True)
    fields_json: Mapped[str] = mapped_column(Text)
    applicant_id: Mapped[int] = mapped_column(ForeignKey('workspace_users.id'), index=True)
    approver_id: Mapped[int] = mapped_column(ForeignKey('workspace_users.id'))
    status: Mapped[str] = mapped_column(Text, server_default='pending')
    decision_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[str | None] = mapped_column(Text)


class ApprovalRule(Base):
    __tablename__ = 'process_approval_rules'
    __table_args__ = (UniqueConstraint('application_key', 'department_key', name='uq_pg_approval_route'),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    application_type: Mapped[str] = mapped_column(Text)
    department: Mapped[str] = mapped_column(Text)
    application_key: Mapped[str] = mapped_column(Text)
    department_key: Mapped[str] = mapped_column(Text)
    approver_id: Mapped[int] = mapped_column(ForeignKey('workspace_users.id'))


class TicketEvent(Base):
    __tablename__ = 'process_ticket_events'
    __table_args__ = (
        UniqueConstraint('request_id', 'event_type', name='uq_pg_ticket_event_type'),
        CheckConstraint("status IN ('pending', 'sending', 'sent', 'failed')", name='ck_ticket_event_status'),
        CheckConstraint("event_type IN ('process_ticket.submitted', 'process_ticket.approved', 'process_ticket.rejected')",
                        name='ck_ticket_event_type'),
    )

    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    request_id: Mapped[str] = mapped_column(ForeignKey('process_tickets.request_id'))
    event_type: Mapped[str] = mapped_column(Text)
    payload_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default='pending')
    attempts: Mapped[int] = mapped_column(server_default='0')
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)
