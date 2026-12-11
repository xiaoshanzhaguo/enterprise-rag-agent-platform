"""由 PostgreSQL 控制可见性，向量库调用在数据库事务外执行。"""
from starlette.concurrency import run_in_threadpool

from .repository import eligible_document_ids, hydrate_visible_chunks


async def retrieve(session_factory, store, embedding, *, knowledge_base_id, profile, limit=3, threshold=0.0,
                   question=None):
    """先按生效范围召回子块，再回 PostgreSQL 复核并读取正文。"""
    # 开一个短会话，只查询允许检索的文档版本 ID。
    async with session_factory() as session:
        # 白名单由知识库、当前生效版本、启用状态和索引状态共同决定。
        active_document_ids = await eligible_document_ids(session, knowledge_base_id)
    # 没有可见版本时直接返回，省去向量库请求。
    if not active_document_ids:
        return []

    # Milvus 的搜索是同步调用，交给线程池以免阻塞 FastAPI 的事件循环。
    hits = await run_in_threadpool(
        store.search,
        embedding,  # 当前问题的查询向量。
        profile=profile,  # 校验查询向量和集合配置是否匹配。
        active_document_ids=active_document_ids,  # 只搜索白名单中的版本。
        knowledge_base_id=knowledge_base_id,  # 再限定到请求的知识库。
        limit=limit,  # 最多取多少个向量命中。
        threshold=threshold,  # 排除低于阈值的命中。
        **({'question': question} if question is not None else {}),  # 原始问题供 BM25 使用。
    )

    # Milvus 返回后开启新会话，检查搜索期间是否发生版本切换或停用。
    async with session_factory() as session:
        # 丢弃已失效的命中。平铺模式取片段正文，父子模式取同版本父块并去重。
        evidence = (await hydrate_visible_chunks(session, knowledge_base_id, hits))[:limit]
    if question is not None:
        for row in evidence:
            row['retrieval_mode'] = 'hybrid'
    return evidence
