"""创建工单、审批规则和通知事件表。

Revision ID: 0003_ticket
Revises: 0002_workspace
"""

from alembic import op
import sqlalchemy as sa


revision = '0003_ticket'
down_revision = '0002_workspace'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('process_approval_rules',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('application_type', sa.Text(), nullable=False),
    sa.Column('department', sa.Text(), nullable=False),
    sa.Column('application_key', sa.Text(), nullable=False),
    sa.Column('department_key', sa.Text(), nullable=False),
    sa.Column('approver_id', sa.BigInteger(), nullable=False),
    sa.ForeignKeyConstraint(['approver_id'], ['workspace_users.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('application_key', 'department_key', name='uq_pg_approval_route')
    )
    op.create_table('process_tickets',
    sa.Column('number', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('request_id', sa.Text(), nullable=False),
    sa.Column('fields_json', sa.Text(), nullable=False),
    sa.Column('applicant_id', sa.BigInteger(), nullable=False),
    sa.Column('approver_id', sa.BigInteger(), nullable=False),
    sa.Column('status', sa.Text(), server_default='pending', nullable=False),
    sa.Column('decision_note', sa.Text(), nullable=True),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('decided_at', sa.Text(), nullable=True),
    sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name='ck_ticket_status'),
    sa.CheckConstraint('applicant_id <> approver_id', name='ck_distinct_ticket_approver'),
    sa.ForeignKeyConstraint(['applicant_id'], ['workspace_users.id'], ),
    sa.ForeignKeyConstraint(['approver_id'], ['workspace_users.id'], ),
    sa.PrimaryKeyConstraint('number'),
    sa.UniqueConstraint('request_id')
    )
    op.create_index('ix_pg_ticket_approver_status', 'process_tickets', ['approver_id', 'status'], unique=False)
    op.create_index(op.f('ix_process_tickets_applicant_id'), 'process_tickets', ['applicant_id'], unique=False)
    op.create_table('process_ticket_events',
    sa.Column('event_id', sa.Text(), nullable=False),
    sa.Column('request_id', sa.Text(), nullable=False),
    sa.Column('event_type', sa.Text(), nullable=False),
    sa.Column('payload_json', sa.Text(), nullable=False),
    sa.Column('status', sa.Text(), server_default='pending', nullable=False),
    sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=False),
    sa.CheckConstraint("event_type IN ('process_ticket.submitted', 'process_ticket.approved', 'process_ticket.rejected')", name='ck_ticket_event_type'),
    sa.CheckConstraint("status IN ('pending', 'sending', 'sent', 'failed')", name='ck_ticket_event_status'),
    sa.ForeignKeyConstraint(['request_id'], ['process_tickets.request_id'], ),
    sa.PrimaryKeyConstraint('event_id'),
    sa.UniqueConstraint('request_id', 'event_type', name='uq_pg_ticket_event_type')
    )


def downgrade():
    op.drop_table('process_ticket_events')
    op.drop_index(op.f('ix_process_tickets_applicant_id'), table_name='process_tickets')
    op.drop_index('ix_pg_ticket_approver_status', table_name='process_tickets')
    op.drop_table('process_tickets')
    op.drop_table('process_approval_rules')
