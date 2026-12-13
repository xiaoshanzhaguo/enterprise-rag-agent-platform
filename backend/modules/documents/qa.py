"""问答试点只从 PostgreSQL 写入会话及引用，生成器由独立入口显式注入。"""
import json
import re

import anyio

from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from backend.modules.conversations.models import Conversation, Message
from backend.rag.service import NO_RAG_EVIDENCE_MESSAGE, build_source_label, render_rag_context
from backend.services.agent_service import _build_agent_answer_system_prompt
from .indexing import timestamp
from .models import LogicalDocument
from .repository import eligible_document_ids
from .retrieval import retrieve

REFUSAL = '没有在当前知识库找到足够的证据。'


async def load_evidence(factory, runtime, *, knowledge_base_id, question, limit):
    # 问题与入库片段使用同一个 Embedding 接口，才能在同一向量空间比较。
    vectors = await run_in_threadpool(runtime.embed, (question,))
    if len(vectors) != 1:
        raise ValueError('查询向量数量不符')
    # 检索先过滤生效内容，再回 PostgreSQL 取正文。父子模式在回表时展开章节。
    return await retrieve(factory, runtime.store, vectors[0], knowledge_base_id=knowledge_base_id,
                          profile=runtime.store.profile, limit=limit, threshold=runtime.threshold,
                          question=question if runtime.store.hybrid else None)


_SOURCE = re.compile(r'\[来源\s*[:：]\s*([^\]\r\n]+)\]')


async def generate_deltas(runtime, evidence, question):
    if not evidence:
        yield REFUSAL
        return
    prompt = _build_agent_answer_system_prompt(True)
    prompt += f'如果参考片段不足以回答，请只输出“{NO_RAG_EVIDENCE_MESSAGE}。”'
    context = render_rag_context(evidence)
    if runtime.stream_answer is None:
        yield await run_in_threadpool(runtime.answer, prompt, context, question)
        return
    iterator = iter(runtime.stream_answer(prompt, context, question))
    end = object()
    try:
        while (delta := await run_in_threadpool(next, iterator, end)) is not end:
            if not isinstance(delta, str):
                raise ValueError('生成服务未返回文本')
            if delta:
                yield delta
    finally:
        close = getattr(iterator, 'close', None)
        if close:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(close)


def validate_citations(answer, evidence):
    text = answer.strip()
    if not text:
        raise ValueError('生成服务未返回有效文本')
    # 仅允许独立的拒答语句免引，避免拒答提示后附带未经引用的结论。
    if text.rstrip('。.!！') in {REFUSAL.rstrip('。'), NO_RAG_EVIDENCE_MESSAGE}:
        return set()
    cited = {value.strip() for value in _SOURCE.findall(text)}
    allowed = {build_source_label(row) for row in evidence}
    if not cited:
        raise ValueError('回答缺少本轮证据引用')
    if not cited <= allowed:
        raise ValueError('回答引用不属于本轮证据')
    if not _SOURCE.sub('', text).strip():
        raise ValueError('回答缺少正文')
    return cited


async def persist_answer(factory, *, session_id, user_id, knowledge_base_id, question, evidence, answer):
    cited_sources = validate_citations(answer, evidence)
    async with factory.begin() as session:
        thread = await session.scalar(select(Conversation).where(
            Conversation.id == session_id, Conversation.owner_user_id == user_id).with_for_update())
        if not thread:
            raise LookupError('会话不存在')
        if evidence:
            referenced = {row['document_id'] for row in evidence}
            await session.execute(select(LogicalDocument.logical_document_id).where(
                LogicalDocument.current_document_id.in_(referenced)
            ).order_by(LogicalDocument.logical_document_id).with_for_update())
            visible = set(await eligible_document_ids(session, knowledge_base_id))
            if not referenced <= visible:
                raise ValueError('生成期间知识库版本已变化')
        number = await session.scalar(select(func.coalesce(func.max(Message.message_order), 0))
                                      .where(Message.session_id == session_id))
        now = timestamp()
        metadata = {'rag_preview_chunks': [
            {**{field: row[field] for field in ('file_name', 'chunk_id', 'db_chunk_id', 'document_id', 'score')},
             'source': build_source_label(row), 'text_preview': row['text'][:360],
             'retrieval_mode': row.get('retrieval_mode', 'vector')}
            for row in evidence if build_source_label(row) in cited_sources
        ]}
        session.add(Message(session_id=session_id, role='user', content=question, created_at=now,
                            message_order=number+1))
        saved = Message(session_id=session_id, role='assistant', content=answer, created_at=now,
                        message_order=number+2, metadata_json=json.dumps(metadata, ensure_ascii=False))
        session.add(saved)
        thread.updated_at = now
        await session.flush()
        return saved.id, answer, metadata
