"""为 PostgreSQL 文档版本添加可选的父子块关联。"""
from alembic import op
import sqlalchemy as sa

revision = '0005_parent_chunks'
down_revision = '0004_documents'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'document_parent_chunks',
        sa.Column('document_id', sa.BigInteger(), nullable=False),
        sa.Column('chunk_index', sa.Integer(), nullable=False),
        sa.Column('section_path', sa.JSON(), nullable=False),
        sa.Column('chunk_text', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['document_id'], ['documents.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('document_id', 'chunk_index'),
    )
    op.add_column('document_chunks', sa.Column('parent_chunk_index', sa.Integer(), nullable=True))
    op.create_foreign_key('fk_pg_chunk_parent_in_version', 'document_chunks', 'document_parent_chunks',
                          ['document_id', 'parent_chunk_index'], ['document_id', 'chunk_index'])


def downgrade():
    op.drop_constraint('fk_pg_chunk_parent_in_version', 'document_chunks', type_='foreignkey')
    op.drop_column('document_chunks', 'parent_chunk_index')
    op.drop_table('document_parent_chunks')
