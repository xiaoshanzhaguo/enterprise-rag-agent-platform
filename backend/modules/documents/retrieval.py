"""由 PostgreSQL 控制可见性，向量库调用在数据库事务外执行。"""
from starlette.concurrency import run_in_threadpool

from .repository import eligible_document_ids, hydrate_visible_chunks


async def retrieve(session_factory, store, embedding, *, knowledge_base_id, profile, limit=3, threshold=0.0):
    async with session_factory() as session:
        ids = await eligible_document_ids(session, knowledge_base_id)
    if not ids:
        return []
    hits = await run_in_threadpool(
        store.search, embedding, profile=profile, active_document_ids=ids,
        knowledge_base_id=knowledge_base_id, limit=limit, threshold=threshold,
    )
    # 网络往返期间可能发生发布或停用，需要重新验证命中并从 PostgreSQL 读取正文。
    async with session_factory() as session:
        return await hydrate_visible_chunks(session, knowledge_base_id, hits)
