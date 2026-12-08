"""Create catalog pilot tables."""

from alembic import op
import sqlalchemy as sa

revision = '0001_catalog_pilot'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'knowledge_bases',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('name_key', sa.Text(), nullable=False),
        sa.Column('description', sa.Text()),
        sa.Column('owner_role', sa.Text(), nullable=False, server_default='kb_admin'),
        sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.text('LOCALTIMESTAMP')),
        sa.Column('updated_at', sa.DateTime(), nullable=False, server_default=sa.text('LOCALTIMESTAMP')),
        sa.UniqueConstraint('name_key', name='uq_knowledge_bases_name_key'),
    )
    op.create_table(
        'document_categories',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('label', sa.Text(), nullable=False),
        sa.Column('label_key', sa.Text(), nullable=False),
        sa.Column('description', sa.Text(), nullable=False, server_default=''),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.UniqueConstraint('label_key', name='uq_document_categories_label_key'),
    )


def downgrade():
    op.drop_table('document_categories')
    op.drop_table('knowledge_bases')
