"""组装 PostgreSQL 应用并管理数据库连接池。"""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.api.workspace_auth import current_user
from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
from backend.modules.conversations.router import router as conversations
from backend.modules.document_categories.postgres_router import router as categories
from backend.modules.knowledge_bases.router import router as knowledge_bases
from backend.modules.workspace.router import current_postgres_user, router as workspace


# 决定应用提供哪些接口
def create_postgres_app(settings: PostgresSettings, *, rag_runtime=None, mount_tickets=False,
                        ticket_delivery_enabled=False) -> FastAPI:
    @asynccontextmanager
    # 它创建 FastAPI(lifespan=lifespan)，用 include_router() 挂载知识库、账号、会话及有 Runtime 时的 RAG 路由。
    # lifespan 可以读成「yield 前准备资源，yield 后释放资源」。
    async def lifespan(app: FastAPI):
        # 本项目在 PostgreSQL lifespan 里创建 Engine 和 SessionFactory
        engine = create_engine(settings)
        try:
            # postgres_app.py 在启动时把 SessionFactory 放入 app.state
            app.state.postgres_sessions = create_session_factory(engine)
            yield
        finally:
            # 关闭时执行 engine.dispose()
            await engine.dispose()

    app = FastAPI(lifespan=lifespan)
    app.state.ticket_delivery_enabled = ticket_delivery_enabled
    app.state.supports_ticket_execution_logs = mount_tickets
    # 新栈通过 app.dependency_overrides 将共用鉴权依赖 current_user 指向 current_postgres_user()，从 Cookie 查 PostgreSQL 登录会话。
    # 它告诉 当前这个 FastAPI 应用：「解析 Depends(current_user) 时，执行 current_postgres_user。
    # 这里赋值的是函数本身，所以右边没有括号。
    app.dependency_overrides[current_user] = current_postgres_user
    app.include_router(knowledge_bases)
    app.include_router(workspace)
    app.include_router(conversations)
    app.include_router(categories)
    if mount_tickets:
        from backend.modules.tickets.router import router as tickets

        app.include_router(tickets)
    if rag_runtime is not None:
        from backend.modules.documents.router import create_rag_router

        app.include_router(create_rag_router(rag_runtime))
    return app
