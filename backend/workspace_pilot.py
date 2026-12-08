"""用于验收账号、会话和工单审批的独立 PostgreSQL 应用。"""
from backend.api.workspace_auth import current_user
from backend.catalog_pilot import create_catalog_pilot
from backend.modules.conversations.router import router as conversations
from backend.modules.tickets.router import router as tickets
from backend.modules.workspace.router import current_postgres_user, router as workspace


def create_workspace_pilot(settings=None, *, rag_runtime=None, mount_tickets=True):
    app = create_catalog_pilot(settings)
    app.dependency_overrides[current_user] = current_postgres_user
    app.include_router(workspace)
    app.include_router(conversations)
    if mount_tickets:
        app.include_router(tickets)
    if rag_runtime is not None:
        from backend.modules.documents.router import create_rag_router

        app.include_router(create_rag_router(rag_runtime))
    return app
