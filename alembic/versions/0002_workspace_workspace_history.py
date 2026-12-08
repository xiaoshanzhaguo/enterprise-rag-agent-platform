"""创建账号、登录会话和历史记录表。

Revision ID: 0002_workspace
Revises: 0001_catalog_pilot
"""

from alembic import op
import sqlalchemy as sa


revision = '0002_workspace'
down_revision = '0001_catalog_pilot'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('deleted_chat_sessions',
    sa.Column('session_id', sa.Text(), nullable=False),
    sa.Column('deleted_at', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('session_id')
    )
    op.create_table('workspace_departments',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('name_key', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name_key')
    )
    op.create_table('workspace_users',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('username', sa.Text(), nullable=False),
    sa.Column('display_name', sa.Text(), nullable=False),
    sa.Column('password_hash', sa.Text(), nullable=False),
    sa.Column('role', sa.Text(), nullable=False),
    sa.Column('enabled', sa.Integer(), server_default='1', nullable=False),
    sa.Column('department', sa.Text(), nullable=True),
    sa.Column('module_permissions_json', sa.Text(), nullable=True),
    sa.Column('work_email', sa.Text(), nullable=True),
    sa.CheckConstraint("role IN ('admin', 'member')", name='ck_workspace_user_role'),
    sa.CheckConstraint('enabled IN (0, 1)', name='ck_workspace_user_enabled'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('username')
    )
    op.create_table('chat_sessions',
    sa.Column('id', sa.Text(), nullable=False),
    sa.Column('mode', sa.Text(), nullable=False),
    sa.Column('title', sa.Text(), nullable=True),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=False),
    sa.Column('owner_user_id', sa.BigInteger(), nullable=True),
    sa.ForeignKeyConstraint(['owner_user_id'], ['workspace_users.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_pg_chat_owner_recent', 'chat_sessions', ['owner_user_id', sa.literal_column('updated_at DESC'), sa.literal_column('created_at DESC'), sa.literal_column('id DESC')], unique=False)
    op.create_table('workspace_sessions',
    sa.Column('token_hash', sa.Text(), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('expires_at', sa.BigInteger(), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['workspace_users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('token_hash')
    )
    op.create_index(op.f('ix_workspace_sessions_expires_at'), 'workspace_sessions', ['expires_at'], unique=False)
    op.create_index(op.f('ix_workspace_sessions_user_id'), 'workspace_sessions', ['user_id'], unique=False)
    op.create_table('chat_messages',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('session_id', sa.Text(), nullable=False),
    sa.Column('role', sa.Text(), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('raw_content', sa.Text(), nullable=True),
    sa.Column('metadata_json', sa.Text(), nullable=True),
    sa.Column('message_order', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_pg_chat_message_order', 'chat_messages', ['session_id', 'message_order', 'id'], unique=False)
    op.create_table('answer_feedback',
    sa.Column('message_id', sa.BigInteger(), nullable=False),
    sa.Column('rating', sa.Text(), nullable=False),
    sa.Column('reason', sa.Text(), server_default='', nullable=False),
    sa.Column('comment', sa.Text(), server_default='', nullable=False),
    sa.Column('review_status', sa.Text(), server_default='pending', nullable=False),
    sa.Column('review_note', sa.Text(), server_default='', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=False),
    sa.CheckConstraint("rating IN ('helpful', 'unhelpful')", name='ck_answer_feedback_rating'),
    sa.ForeignKeyConstraint(['message_id'], ['chat_messages.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('message_id')
    )


def downgrade():
    op.drop_table('answer_feedback')
    op.drop_index('ix_pg_chat_message_order', table_name='chat_messages')
    op.drop_table('chat_messages')
    op.drop_index(op.f('ix_workspace_sessions_user_id'), table_name='workspace_sessions')
    op.drop_index(op.f('ix_workspace_sessions_expires_at'), table_name='workspace_sessions')
    op.drop_table('workspace_sessions')
    op.drop_index('ix_pg_chat_owner_recent', table_name='chat_sessions')
    op.drop_table('chat_sessions')
    op.drop_table('workspace_users')
    op.drop_table('workspace_departments')
    op.drop_table('deleted_chat_sessions')
