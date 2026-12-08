import asyncio

from alembic import context

from backend.db.postgres import Base, PostgresSettings, create_engine
from backend.modules.document_categories.models import DocumentCategory
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.modules.conversations import models as conversations_models
from backend.modules.workspace import models as workspace_models
from backend.modules.tickets import models as tickets_models
from backend.modules.documents import models as documents_models


def upgrade_on_connection(connection):
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run():
    engine = create_engine(PostgresSettings())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(upgrade_on_connection)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    raise RuntimeError('Run against an explicitly configured PostgreSQL migration database')
asyncio.run(run())
