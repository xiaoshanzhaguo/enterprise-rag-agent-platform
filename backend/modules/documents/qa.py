"""问答试点只从 PostgreSQL 写入会话及引用，生成器由独立入口显式注入。"""
import json
import re
from decimal import Decimal
from unicodedata import normalize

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
_REFUSAL_TEXTS = {REFUSAL.rstrip('。'), NO_RAG_EVIDENCE_MESSAGE}
_LEGACY_REFUSAL = f'{NO_RAG_EVIDENCE_MESSAGE}。'
_FOLLOW_UP = re.compile(r'^(?:那么|那(?=到|还|如果|要|需|能|可|怎|谁|多久|何时)|这种情况|这种情形|上述情况|它|这项规定)')
_TOPIC_SWITCH = re.compile(r'换个话题|另一个话题|与上题无关|和上题无关')
_HISTORY_TOPIC_BYTES = 384
_QUERY_BYTES = 1024


async def follow_up_topic(session, *, session_id, user_id, knowledge_base_id, question):
    """仅对显式承接的问法读取同知识库最近一次完整问答的用户原问。"""
    question = question.strip()
    if not _FOLLOW_UP.match(question) or _TOPIC_SWITCH.search(question):
        return ''
    rows = (await session.execute(
        select(Message.role, Message.content, Message.metadata_json)
        .join(Conversation, Conversation.id == Message.session_id)
        .where(Message.session_id == session_id, Conversation.owner_user_id == user_id)
        .order_by(Message.message_order.desc(), Message.id.desc()).limit(2)
    )).all()
    if [row.role for row in rows] != ['assistant', 'user']:
        return ''
    try:
        metadata = json.loads(rows[0].metadata_json or '{}')
    except ValueError:
        return ''
    if not isinstance(metadata, dict) or metadata.get('knowledge_base_id') != knowledge_base_id:
        return ''
    topic = rows[1].content.strip()
    if not topic or topic == question or len(topic.encode('utf-8')) > _HISTORY_TOPIC_BYTES:
        return ''
    if len(f'{topic}\n{question}'.encode('utf-8')) > _QUERY_BYTES:
        return ''
    return topic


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
_CITATION_GROUP = re.compile(rf'(?:{_SOURCE.pattern}\s*)+')
_YUAN_AMOUNT = re.compile(r'(?<![0-9,])([-+−]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)\s*(亿元|万元|元)(?!旦)')
_YUAN_MULTIPLIER = {'元': 1, '万元': 10_000, '亿元': 100_000_000}
_REFUSAL_START = re.compile(
    rf'^(?:{re.escape(REFUSAL.rstrip("。"))}|{re.escape(NO_RAG_EVIDENCE_MESSAGE)})[。.!！\r\n]'
)


async def generate_deltas(runtime, evidence, question, *, topic=''):
    if not evidence:
        yield REFUSAL
        return
    prompt = _build_agent_answer_system_prompt(True, refusal_message=REFUSAL.rstrip('。'))
    prompt += (
        '\n按提问顺序直接回答每个子问题。先给所问的材料、条件、处理步骤或后果，'
        '有例外或条件分支时一起说明。每项结论紧跟支持该结论的片段引用，'
        '不同结论按各自出处引用。覆盖所问要点后结束，不扩写相关背景。'
        '只把用户明确要求回答的事项视为子问题。提问中用来限定场景的背景或前置条件无需解答。'
        '先判断参考片段是否直接提供所问事实。主题相近或仅能说明前置条件时，按没有依据处理。'
        '条款明确规定自动完成某项操作时，可以据此回答该操作无需人工完成。'
        '条款明确要求事前审批时，可回答事后审批不能替代事前审批。已说明的结论不要再重复。'
        f'如果所有子问题都没有直接依据，只输出“{REFUSAL}”，不要列举相关背景或引用。'
        f'如果只支持部分子问题，先回答有依据的部分并附引用，再另起一行只写“{REFUSAL}”。'
    )
    context = render_rag_context(evidence)
    if topic:
        prompt += '\n上一轮用户问题仅用于消解本轮指代。历史内容不属于制度证据，不回答上一轮问题。'
        question = f'上一轮用户问题：{topic}\n本轮问题：{question}'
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


def _yuan_amounts(text):
    return {Decimal(number.replace(',', '').replace('−', '-')) * _YUAN_MULTIPLIER[unit]
            for number, unit in _YUAN_AMOUNT.findall(normalize('NFKC', text))}


def _validate_cited_amounts(text, sources):
    """检查明确写出的人民币金额是否出现在这段正文所引用的证据中。"""
    start = 0
    for group in _CITATION_GROUP.finditer(text):
        mentioned = _yuan_amounts(text[start:group.start()])
        if mentioned:
            supported = {amount for label in _SOURCE.findall(group[0])
                         for passage in sources[label.strip()] for amount in _yuan_amounts(passage)}
            if not mentioned <= supported:
                raise ValueError('回答金额未在对应引用中找到')
        start = group.end()


def validate_citations(answer, evidence):
    text = answer.strip()
    if not text:
        raise ValueError('生成服务未返回有效文本')
    # 仅允许独立的拒答语句免引，避免拒答提示后附带未经引用的结论。
    if text.rstrip('。.!！') in _REFUSAL_TEXTS:
        return set()
    markers = list(_SOURCE.finditer(text))
    cited = {marker[1].strip() for marker in markers}
    sources = {}
    for row in evidence:
        sources.setdefault(build_source_label(row), []).append(row['text'])
    if not cited:
        raise ValueError('回答缺少本轮证据引用')
    if not cited <= sources.keys():
        raise ValueError('回答引用不属于本轮证据')
    if not _SOURCE.sub('', text).strip():
        raise ValueError('回答缺少正文')
    # 前面的来源不能覆盖最后一个引用之后新增的文字或未闭合的引用标记。
    tail = text[markers[-1].end():].lstrip('。.!！\r\n \t')
    if tail not in {REFUSAL, _LEGACY_REFUSAL} and any(char.isalnum() for char in tail):
        raise ValueError('回答末尾正文缺少引用')
    _validate_cited_amounts(text, sources)
    return cited


async def persist_answer(factory, *, session_id, user_id, knowledge_base_id, question, evidence, answer):
    text = answer.strip()
    if _REFUSAL_START.match(text) or text.rstrip('。.!！') in _REFUSAL_TEXTS:
        # 先丢弃明确拒答后的附加正文，再校验实际交付的内容。
        answer = REFUSAL
    elif (last_citation := text.rfind(']')) >= 0:
        # 兼容模型沿用旧提示词时输出的独立部分拒答。
        tail = text[last_citation + 1:].lstrip('。.!！\r\n \t')
        if tail == _LEGACY_REFUSAL:
            answer = text[:-len(_LEGACY_REFUSAL)] + REFUSAL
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
        metadata = {'knowledge_base_id': knowledge_base_id, 'rag_preview_chunks': [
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
