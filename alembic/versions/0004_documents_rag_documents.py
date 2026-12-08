"""创建文档版本、片段和向量任务表。

Revision ID: 0004_documents
Revises: 0003_ticket
"""

from alembic import op
import sqlalchemy as sa


revision = '0004_documents'
down_revision = '0003_ticket'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('document_deletion_tasks',
    sa.Column('operation_id', sa.Text(), nullable=False),
    sa.Column('document_id', sa.BigInteger(), nullable=False),
    sa.Column('knowledge_base_id', sa.Text(), nullable=False),
    sa.Column('storage_session_id', sa.Text(), nullable=False),
    sa.Column('file_name', sa.Text(), nullable=True),
    sa.Column('vector_ids_json', sa.Text(), nullable=False),
    sa.Column('target_store_json', sa.Text(), nullable=False),
    sa.Column('target_sha256', sa.Text(), nullable=False),
    sa.Column('status', sa.Text(), nullable=False),
    sa.Column('state_version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('attempt_token', sa.Text(), nullable=True),
    sa.Column('attempt_count', sa.Integer(), server_default='0', nullable=False),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=False),
    sa.Column('started_at', sa.Text(), nullable=True),
    sa.Column('completed_at', sa.Text(), nullable=True),
    sa.Column('logical_document_id', sa.Text(), nullable=True),
    sa.Column('version_number', sa.Integer(), nullable=True),
    sa.CheckConstraint("status IN ('pending', 'failed', 'completed') AND state_version > 0 AND attempt_count >= 0 AND (attempt_token IS NULL OR status = 'pending')", name='ck_pg_deletion_state'),
    sa.PrimaryKeyConstraint('operation_id'),
    sa.UniqueConstraint('document_id')
    )
    op.create_index('ix_pg_deletion_status', 'document_deletion_tasks', ['status', 'updated_at'], unique=False)
    op.create_table('logical_documents',
    sa.Column('logical_document_id', sa.Text(), nullable=False),
    sa.Column('storage_session_id', sa.Text(), nullable=False),
    sa.Column('knowledge_base_id', sa.Text(), nullable=False),
    sa.Column('display_name', sa.Text(), nullable=False),
    sa.Column('current_document_id', sa.BigInteger(), nullable=True),
    sa.Column('version_counter', sa.Integer(), server_default='0', nullable=False),
    sa.Column('state_version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('enabled', sa.Integer(), server_default='1', nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=False),
    sa.CheckConstraint('version_counter >= 0 and state_version > 0 and enabled IN (0, 1)', name='ck_pg_logical_state'),
    sa.PrimaryKeyConstraint('logical_document_id')
    )
    op.create_index('ix_pg_logical_scope', 'logical_documents', ['knowledge_base_id', 'storage_session_id'], unique=False)
    op.create_table('documents',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('session_id', sa.Text(), nullable=False),
    sa.Column('file_name', sa.Text(), nullable=True),
    sa.Column('content_hash', sa.Text(), nullable=True),
    sa.Column('source_type', sa.Text(), server_default='upload', nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('knowledge_base_type', sa.Text(), server_default='general', nullable=False),
    sa.Column('department', sa.Text(), nullable=True),
    sa.Column('process_type', sa.Text(), nullable=True),
    sa.Column('process_status', sa.Text(), server_default='active', nullable=False),
    sa.Column('knowledge_base_id', sa.Text(), nullable=False),
    sa.Column('lifecycle_state', sa.Text(), server_default='active', nullable=False),
    sa.Column('lifecycle_version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('logical_document_id', sa.Text(), nullable=True),
    sa.Column('version_number', sa.Integer(), nullable=True),
    sa.Column('content_sha256', sa.Text(), nullable=True),
    sa.Column('metadata_sha256', sa.Text(), nullable=True),
    sa.Column('auto_publish_version', sa.Integer(), nullable=True),
    sa.Column('published_at', sa.Text(), nullable=True),
    sa.CheckConstraint("lifecycle_state IN ('active', 'deleting') AND lifecycle_version > 0", name='ck_pg_document_state'),
    sa.ForeignKeyConstraint(['logical_document_id'], ['logical_documents.logical_document_id'], ),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('logical_document_id', 'version_number', name='uq_pg_document_version')
    )
    op.create_index('ix_pg_document_kb', 'documents', ['knowledge_base_id'], unique=False)
    op.create_table('document_chunks',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('document_id', sa.BigInteger(), nullable=False),
    sa.Column('file_name', sa.Text(), nullable=True),
    sa.Column('chunk_index', sa.Integer(), nullable=False),
    sa.Column('chunk_text', sa.Text(), nullable=False),
    sa.Column('text_length', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['document_id'], ['documents.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('document_id', 'chunk_index', name='uq_pg_chunk_position')
    )
    op.create_table('rag_index_tasks',
    sa.Column('operation_id', sa.Text(), nullable=False),
    sa.Column('document_id', sa.BigInteger(), nullable=False),
    sa.Column('status', sa.Text(), nullable=False),
    sa.Column('input_manifest_json', sa.Text(), nullable=False),
    sa.Column('input_sha256', sa.Text(), nullable=False),
    sa.Column('target_profile_json', sa.Text(), nullable=True),
    sa.Column('target_sha256', sa.Text(), nullable=True),
    sa.Column('expected_chunk_count', sa.Integer(), nullable=False),
    sa.Column('attempt_count', sa.Integer(), server_default='0', nullable=False),
    sa.Column('state_version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('attempt_token', sa.Text(), nullable=True),
    sa.Column('owner_instance_id', sa.Text(), nullable=True),
    sa.Column('claimed_at', sa.Text(), nullable=True),
    sa.Column('error_code', sa.Text(), nullable=True),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=False),
    sa.CheckConstraint("(attempt_token IS NULL AND owner_instance_id IS NULL AND claimed_at IS NULL) OR (attempt_token IS NOT NULL AND owner_instance_id IS NOT NULL AND claimed_at IS NOT NULL AND status = 'pending')", name='ck_pg_index_owner'),
    sa.CheckConstraint("(status = 'not_requested' AND target_profile_json IS NULL AND target_sha256 IS NULL) OR (status <> 'not_requested' AND target_profile_json IS NOT NULL AND target_sha256 IS NOT NULL)", name='ck_pg_index_profile'),
    sa.CheckConstraint("status IN ('not_requested', 'pending', 'ready', 'failed') AND expected_chunk_count > 0 AND attempt_count >= 0 AND state_version > 0", name='ck_pg_index_status'),
    sa.ForeignKeyConstraint(['document_id'], ['documents.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('operation_id'),
    sa.UniqueConstraint('document_id')
    )
    op.create_index('ix_pg_index_status', 'rag_index_tasks', ['status', 'updated_at'], unique=False)
    # 文档与当前发布指针互相引用，依赖表建立后再添加外键。
    op.create_foreign_key('fk_pg_current_document', 'logical_documents', 'documents',
                          ['current_document_id'], ['id'], ondelete='SET NULL',
                          deferrable=True, initially='DEFERRED')


def downgrade():
    op.drop_constraint('fk_pg_current_document', 'logical_documents', type_='foreignkey')
    op.drop_index('ix_pg_index_status', table_name='rag_index_tasks')
    op.drop_table('rag_index_tasks')
    op.drop_table('document_chunks')
    op.drop_index('ix_pg_document_kb', table_name='documents')
    op.drop_table('documents')
    op.drop_index('ix_pg_logical_scope', table_name='logical_documents')
    op.drop_table('logical_documents')
    op.drop_index('ix_pg_deletion_status', table_name='document_deletion_tasks')
    op.drop_table('document_deletion_tasks')
