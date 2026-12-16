"""隔离试点路由，沿用真实工作台鉴权和既有 SSE 事件模型。"""
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from contextlib import aclosing
from sqlalchemy import func, select
from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import insert

from backend.api.workspace_auth import check_module_access
from backend.modules.conversations.models import Conversation, DeletedConversation, Message
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.modules.workspace.router import Session, current_postgres_user
from backend.rag.milvus_adapter import MilvusChunkStore
from backend.schema.chat_schema import ChatRequest, ChatSessionCreateRequest, IndexDocumentRequest, StreamEvent
from backend.schema.document_deletion_schema import DeleteDocumentRequest, RetryDeletionRequest
from backend.schema.rag_index_schema import IndexActionRequest
from backend.utils.stream_helper import to_sse
from .deletion import execute_deletion, stage_deletion
from .indexing import execute_index, ingest_document, prepare_existing_index, stage_version, timestamp
from .qa import follow_up_topic, generate_deltas, load_evidence, persist_answer
from .repository import deletion_receipt, document_preview, document_status
from .models import DeletionTask, Document, IndexTask
from backend.rag.document_text import DocumentExtractionError, extract_document_text, read_document_bytes
from starlette.concurrency import run_in_threadpool
from .service import VersionConflict, rename_document


@dataclass(frozen=True)
class Runtime:
    store: MilvusChunkStore
    embed: Callable
    answer: Callable | None
    threshold: float = .6
    stream_answer: Callable | None = None
    allow_writes: bool = True
    parent_child: bool = False


class Upload(BaseModel):
    file_name: str = Field(min_length=1, max_length=255)
    document_text: str = Field(min_length=1, max_length=2_000_000)
    knowledge_base_id: str
    category_id: str = 'general'
    logical_id: str | None = None


class RenameDocument(BaseModel):
    display_name: str = Field(min_length=1, max_length=255, pattern=r'\S')
    expected_state_version: int = Field(gt=0, strict=True)


def create_rag_router(runtime):
    router = APIRouter()
    retrieval_mode = 'hybrid' if runtime.store.hybrid else 'vector'

    @router.post('/chat_session')
    @router.post('/chat_session_draft')
    async def create_thread(body: ChatSessionCreateRequest, session: Session, user=Depends(current_postgres_user)):
        check_module_access(user, 'chat')
        if not body.session_id.strip() or body.session_id.startswith('knowledge_base:'):
            raise HTTPException(400, '会话 ID 不合法')
        async with session.begin():
            now = timestamp()
            await session.execute(insert(Conversation).values(
                id=body.session_id, mode=body.mode, title=body.title, owner_user_id=user['id'],
                created_at=now, updated_at=now,
            ).on_conflict_do_nothing(index_elements=[Conversation.id]))
            # 插入后复核删除记录，防止客户端重试在并发删除提交后重建同一会话。
            if await session.get(DeletedConversation, body.session_id) is not None:
                raise HTTPException(409, '会话已删除，请新建会话。')
            row = await session.get(Conversation, body.session_id)
            if not row or row.owner_user_id != user['id']:
                raise HTTPException(404, '会话不存在')
        return {'session_id': body.session_id, 'mode': row.mode, 'title': row.title}

    @router.get('/chat_session_pages')
    @router.get('/chat_sessions')
    async def list_threads(session: Session, mode: str | None = None, user=Depends(current_postgres_user)):
        check_module_access(user, 'chat')
        statement = (select(Conversation, func.count(Message.id))
                     .outerjoin(Message, Message.session_id == Conversation.id)
                     .where(Conversation.owner_user_id == user['id'])
                     .group_by(Conversation.id).order_by(Conversation.updated_at.desc(), Conversation.id.desc()).limit(50))
        if mode:
            statement = statement.where(Conversation.mode == mode)
        results = await session.execute(statement)
        return {'sessions': [
            dict(session_id=row.id, mode=row.mode, title=row.title, created_at=row.created_at,
                 updated_at=row.updated_at, message_count=count) for row, count in results
        ], 'next_cursor': None}

    @router.get('/knowledge_bases')
    async def list_bases(session: Session, user=Depends(current_postgres_user)):
        check_module_access(user, 'chat', 'knowledge')
        rows = await session.scalars(select(KnowledgeBase).order_by(KnowledgeBase.name, KnowledgeBase.id))
        return {'knowledge_bases': [dict(knowledge_base_id=row.id, name=row.name,
                                         description=row.description, owner_role=row.owner_role) for row in rows]}

    @router.get('/rag_status/{session_id}')
    async def rag_status(session_id: str, knowledge_base_id: str, session: Session,
                         user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        if not await session.get(KnowledgeBase, knowledge_base_id):
            raise HTTPException(404, '知识库不存在')
        results = await document_status(session, knowledge_base_id, runtime=runtime)
        primary = {}
        for row in results:
            if row['is_current_version'] or row['logical_document_id'] not in primary:
                primary[row['logical_document_id']] = row
        return dict(session_id=session_id, knowledge_base_id=knowledge_base_id, documents=results,
                    has_document=any(row['is_current_version'] for row in results),
                    file_names=sorted({row['file_name'] for row in primary.values() if row['file_name']}),
                    document_count=len(primary), chunk_count=sum(row['chunk_count'] for row in primary.values()),
                    supports_content_replacement=True,
                    supports_document_preview=True,
                    expires_in_seconds=0, effective_retrieval_mode=retrieval_mode)

    @router.post('/index_document') # 接收正文和目标知识库。
    async def upload_compatible(body: IndexDocumentRequest, request: Request, session: Session,
                                user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        if not runtime.allow_writes:
            raise HTTPException(403, '真实模型验收期间暂停文档写入')
        kb = body.knowledge_base_id
        if not kb:
            raise HTTPException(422, '必须明确指定知识库')
        factory = request.app.state.postgres_sessions
        try:
            staged = await ingest_document(factory, knowledge_base_id=kb,
                                           category_id=body.knowledge_base_type or 'general',
                                           logical_id=body.logical_document_id, filename=body.file_name or 'document.txt',
                                           document_text=body.document_text, store=runtime.store, embed=runtime.embed,
                                           parent_child=runtime.parent_child)
        except VersionConflict as error:
            raise HTTPException(409, str(error)) from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        row, = await document_status(session, kb, staged['document_id'], runtime=runtime)
        return dict(row, session_id=body.session_id, operation_id=staged['operation_id'],
                    text_status='persisted', state_confirmed=True, effective_retrieval_mode=retrieval_mode,
                    document_reused=staged['reused'], status_url=row['vector_index']['status_url'])

    @router.post('/extract_document_text')
    async def extract(request: Request, file_name: str, user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        try:
            data = await read_document_bytes(request.stream(), size_error='上传文件超过大小限制')
            return {'document_text': await run_in_threadpool(extract_document_text, file_name, data)}
        except DocumentExtractionError as error:
            raise HTTPException(error.status, str(error)) from None

    async def scoped_operation(session, operation_id, knowledge_base_id):
        row = (await session.execute(select(Document.id, Document.logical_document_id, IndexTask.status)
               .join(IndexTask, IndexTask.document_id == Document.id)
               .where(IndexTask.operation_id == operation_id,
                      Document.knowledge_base_id == knowledge_base_id))).one_or_none()
        if row is None:
            raise HTTPException(404, '索引任务不存在')
        return row

    async def operation_response(session, operation_id, knowledge_base_id, identity):
        row, = await document_status(session, knowledge_base_id, identity, runtime=runtime)
        return dict(operation_id=operation_id, document_id=identity, file_name=row['file_name'],
                    knowledge_base_id=knowledge_base_id, vector_index=row['vector_index'],
                    is_current_version=row['is_current_version'],
                    text_status='persisted', state_confirmed=True, status_url=f'/rag_index_operations/{operation_id}')

    @router.get('/documents/{document_id}/preview')
    async def preview_document(document_id: int, knowledge_base_id: str, session: Session, response: Response,
                               user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        preview = await document_preview(session, knowledge_base_id, document_id)
        if not preview or not preview['text']:
            raise HTTPException(404, '当前知识库没有此文档的可预览正文')
        response.headers['Cache-Control'] = 'no-store'
        return preview

    @router.post('/documents/{document_id}/index')
    async def index_existing(document_id: int, knowledge_base_id: str, request: Request,
                             session: Session, user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        if not runtime.allow_writes:
            raise HTTPException(403, '真实模型验收期间暂停文档写入')
        factory = request.app.state.postgres_sessions
        try:
            logical_id, operation_id, version = await prepare_existing_index(
                factory, knowledge_base_id=knowledge_base_id, document_id=document_id, store=runtime.store)
            if version is not None:
                await execute_index(factory, knowledge_base_id=knowledge_base_id, logical_id=logical_id,
                                    document_id=document_id, store=runtime.store, embed=runtime.embed,
                                    expected_version=version)
        except LookupError as error:
            raise HTTPException(404, str(error)) from None
        except VersionConflict as error:
            raise HTTPException(409, str(error)) from None
        return await operation_response(session, operation_id, knowledge_base_id, document_id)

    @router.get('/rag_index_operations/{operation_id}')
    async def read_operation(operation_id: str, knowledge_base_id: str, session: Session,
                             user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        identity, _, _ = await scoped_operation(session, operation_id, knowledge_base_id)
        return await operation_response(session, operation_id, knowledge_base_id, identity)

    @router.post('/rag_index_operations/{operation_id}/{action}')
    async def retry_operation(operation_id: str, action: str, body: IndexActionRequest, knowledge_base_id: str,
                              request: Request, session: Session, user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        if not runtime.allow_writes:
            raise HTTPException(403, '真实模型验收期间暂停文档写入')
        identity, logical, status = await scoped_operation(session, operation_id, knowledge_base_id)
        if (action, status) not in (('resume', 'pending'), ('retry', 'failed')):
            raise HTTPException(409, '当前状态不允许执行该操作')
        try:
            await execute_index(request.app.state.postgres_sessions, knowledge_base_id=knowledge_base_id,
                                logical_id=logical, document_id=identity, store=runtime.store, embed=runtime.embed,
                                expected_version=body.expected_state_version)
        except VersionConflict as error:
            raise HTTPException(409, str(error)) from None
        return await operation_response(session, operation_id, knowledge_base_id, identity)

    @router.post('/phase1c/documents')
    async def upload(body: Upload, request: Request, user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        if not runtime.allow_writes:
            raise HTTPException(403, '真实模型验收期间暂停文档写入')
        try:
            return await stage_version(request.app.state.postgres_sessions,
                                       knowledge_base_id=body.knowledge_base_id, category_id=body.category_id,
                                       logical_id=body.logical_id, filename=body.file_name,
                                       content=body.document_text.encode(), store=runtime.store,
                                       parent_child=runtime.parent_child)
        except VersionConflict as error:
            raise HTTPException(409, str(error)) from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @router.post('/phase1c/knowledge_bases/{kb}/documents/{logical_id}/{document_id}/index')
    async def index(kb: str, logical_id: str, document_id: int, request: Request,
                    user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        if not runtime.allow_writes:
            raise HTTPException(403, '真实模型验收期间暂停文档写入')
        try:
            return await execute_index(request.app.state.postgres_sessions, knowledge_base_id=kb,
                                       logical_id=logical_id, document_id=document_id, store=runtime.store,
                                       embed=runtime.embed)
        except VersionConflict as error:
            raise HTTPException(409, str(error)) from None

    @router.post('/logical_documents/{logical_id}/rename')
    async def rename(logical_id: str, knowledge_base_id: str, body: RenameDocument,
                     session: Session, user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        if not runtime.allow_writes:
            raise HTTPException(403, '真实模型验收期间暂停文档写入')
        try:
            return await rename_document(session, knowledge_base_id=knowledge_base_id, logical_id=logical_id,
                                         expected_state_version=body.expected_state_version,
                                         name=body.display_name, now=timestamp())
        except VersionConflict as error:
            raise HTTPException(409, str(error)) from None

    async def find_deletion(session, knowledge_base_id, operation_id):
        task = await session.scalar(select(DeletionTask).where(DeletionTask.operation_id == operation_id,
                                                              DeletionTask.knowledge_base_id == knowledge_base_id))
        if task is None:
            raise HTTPException(404, '当前知识库没有此删除任务')
        return task

    @router.delete('/documents/{document_id}')
    async def delete_current(document_id: int, knowledge_base_id: str, body: DeleteDocumentRequest,
                             request: Request, session: Session, user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        if not runtime.allow_writes:
            raise HTTPException(403, '真实模型验收期间暂停文档写入')
        existing = await session.scalar(select(DeletionTask).where(DeletionTask.document_id == document_id,
                                                                  DeletionTask.knowledge_base_id == knowledge_base_id))
        if existing is not None:
            return deletion_receipt(existing)
        logical_id = await session.scalar(select(Document.logical_document_id).where(
            Document.id == document_id, Document.knowledge_base_id == knowledge_base_id,
        ))
        if logical_id is None:
            raise HTTPException(404, '当前知识库没有此文档')
        factory = request.app.state.postgres_sessions
        try:
            operation_id = await stage_deletion(factory, knowledge_base_id=knowledge_base_id, logical_id=logical_id,
                                                document_id=document_id, store=runtime.store,
                                                expected_version=body.expected_document_version)
            await execute_deletion(factory, knowledge_base_id=knowledge_base_id, logical_id=logical_id,
                                   document_id=document_id, store=runtime.store)
        except VersionConflict as error:
            raise HTTPException(409, str(error)) from None
        return deletion_receipt(await find_deletion(session, knowledge_base_id, operation_id))

    @router.get('/document_deletions/{operation_id}')
    async def deletion_status(operation_id: str, knowledge_base_id: str, session: Session,
                              user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        task = await find_deletion(session, knowledge_base_id, operation_id)
        return deletion_receipt(task, allow_writes=runtime.allow_writes)

    @router.post('/document_deletions/{operation_id}/retry')
    async def deletion_retry(operation_id: str, knowledge_base_id: str, body: RetryDeletionRequest,
                             request: Request, session: Session, user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        if not runtime.allow_writes:
            raise HTTPException(403, '真实模型验收期间暂停文档写入')
        task = await find_deletion(session, knowledge_base_id, operation_id)
        try:
            await execute_deletion(request.app.state.postgres_sessions, knowledge_base_id=knowledge_base_id,
                                   logical_id=task.logical_document_id, document_id=task.document_id,
                                   store=runtime.store, expected_version=body.expected_state_version)
        except VersionConflict as error:
            raise HTTPException(409, str(error)) from None
        await session.refresh(task)
        return deletion_receipt(task)

    @router.post('/phase1c/knowledge_bases/{kb}/documents/{logical_id}/{document_id}/delete')
    async def remove(kb: str, logical_id: str, document_id: int, request: Request,
                     user=Depends(current_postgres_user)):
        check_module_access(user, 'knowledge')
        if not runtime.allow_writes:
            raise HTTPException(403, '真实模型验收期间暂停文档写入')
        factory = request.app.state.postgres_sessions
        try:
            task = await stage_deletion(factory, knowledge_base_id=kb, logical_id=logical_id,
                                        document_id=document_id, store=runtime.store)
            state = await execute_deletion(factory, knowledge_base_id=kb, logical_id=logical_id,
                                           document_id=document_id, store=runtime.store)
            return {'operation_id': task, 'status': state}
        except VersionConflict as error:
            raise HTTPException(409, str(error)) from None

    @router.post('/agent_stream')
    async def stream(body: ChatRequest, request: Request, session: Session, user=Depends(current_postgres_user)):
        check_module_access(user, 'chat')
        kb = body.user_options.get('knowledge_base_id') or 'enterprise_default'
        if not isinstance(kb, str) or not body.input_text.strip() or len(body.input_text) > 4000:
            raise HTTPException(422, '问题或知识库范围不合法')
        thread = await session.get(Conversation, body.session_id) if body.session_id else None
        if not thread or thread.owner_user_id != user['id'] or body.session_id.startswith('knowledge_base:'):
            raise HTTPException(404, '会话不存在')
        if not await session.get(KnowledgeBase, kb):
            raise HTTPException(404, '知识库不存在')

        def event(kind, **kwargs):
            return to_sse(StreamEvent(event_type=kind, session_id=body.session_id, task_type='agent', **kwargs))

        async def events():
            yield event('workflow_start')
            try:
                factory = request.app.state.postgres_sessions
                async with factory() as history:
                    topic = await follow_up_topic(history, session_id=body.session_id, user_id=user['id'],
                                                  knowledge_base_id=kb, question=body.input_text)
                query = f'{topic}\n{body.input_text.strip()}' if topic else body.input_text
                evidence = await load_evidence(factory, runtime, knowledge_base_id=kb,
                                               question=query, limit=body.rag_top_k)
                parts = []
                async with aclosing(generate_deltas(runtime, evidence, body.input_text, topic=topic)) as replies:
                    async for delta in replies:
                        if await request.is_disconnected():
                            return
                        parts.append(delta)
                if await request.is_disconnected():
                    return
                generated = ''.join(parts)
                identity, answer, metadata = await persist_answer(
                    factory, session_id=body.session_id, user_id=user['id'], knowledge_base_id=kb,
                    question=body.input_text, evidence=evidence, answer=generated)
            except Exception:
                yield event('error', error_message='问答执行失败', is_final=True)
                return
            # 只有引用和文档版本通过校验、回答成功落库后，才向客户端交付正文。
            if answer != generated:
                parts = [answer]
            pending_citation = False
            for delta in parts:
                visible = []
                for char in delta:
                    if char == '[':
                        pending_citation = True
                    elif pending_citation and char == ']':
                        pending_citation = False
                    elif not pending_citation:
                        visible.append(char)
                if visible:
                    yield event('delta', content=''.join(visible))
            yield event('final', message_id=identity, content=answer, metadata=metadata, is_final=True)

        return StreamingResponse(events(), media_type='text/event-stream')

    return router
