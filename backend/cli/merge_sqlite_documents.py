"""把 SQLite 知识库文档的文本和版本合并到本机 PostgreSQL 开发库。"""
import argparse
import asyncio
from collections import defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3

from sqlalchemy import select

from backend.db.connection import resolve_sqlite_path
from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
from backend.modules.document_categories.defaults import CATEGORY_BY_TYPE
from backend.modules.document_categories.models import DocumentCategory
from backend.modules.documents.indexing import _chunk_manifest, _digest, _json, timestamp
from backend.modules.documents.models import Chunk, Document, IndexTask, LogicalDocument
from backend.modules.conversations.models import Conversation
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.modules.knowledge_bases.service import knowledge_base_name_key
from backend.modules.workspace import models as workspace_models  # 注册会话外键关联的账号表。


def read_source(path):
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri() + '?mode=ro', uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute('BEGIN')
        if source.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or source.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('SQLite 源数据库完整性检查失败。')
        return {name: [dict(row) for row in source.execute(f'SELECT * FROM {name}')]
                for name in ('knowledge_bases', 'document_categories', 'logical_documents', 'documents', 'document_chunks')}


def chunk_fingerprint(chunks):
    return _digest(_json([_digest(chunk) for chunk in chunks]))


async def collect_existing(session, scopes):
    identifiers = set()
    rows = (await session.execute(select(Document.id, Document.knowledge_base_id, Document.content_sha256, Chunk.chunk_text)
                                  .outerjoin(Chunk, Chunk.document_id == Document.id)
                                  .where(Document.knowledge_base_id.in_(scopes)).order_by(Document.id, Chunk.chunk_index))).all()
    contents = defaultdict(list)
    for identity, scope, digest, text in rows:
        if digest:
            identifiers.add((scope, 'text', digest))
        if text is not None:
            contents[scope, identity].append(text)
    identifiers.update((scope, 'chunks', chunk_fingerprint(chunks)) for (scope, _), chunks in contents.items())
    return identifiers


async def import_category(session, identity, source_categories):
    category = await session.get(DocumentCategory, identity, with_for_update={'read': True})
    if category is not None:
        return
    source = source_categories.get(identity) or CATEGORY_BY_TYPE.get(identity)
    if source is None:
        raise ValueError(f'源文档引用未知分类 {identity}')
    session.add(DocumentCategory(id=identity, label=source['label'], label_key=source['label'].casefold(),
                                 description=source.get('description') or '', enabled=bool(source.get('enabled', 1))))
    await session.flush()


async def merge_documents(session, source):
    source_bases = {row['id']: row for row in source['knowledge_bases']}
    source_categories = {row['id']: row for row in source['document_categories']}
    documents = defaultdict(list)
    chunks = defaultdict(list)
    for row in source['documents']:
        if row['lifecycle_state'] == 'active' and row['logical_document_id'] is not None:
            documents[row['logical_document_id']].append(row)
    for row in sorted(source['document_chunks'], key=lambda row: row['chunk_index']):
        chunks[row['document_id']].append(row)
    logicals = [row for row in source['logical_documents'] if row['enabled'] and row['current_document_id'] is not None]
    scopes = sorted({row['knowledge_base_id'] for row in logicals})
    new_bases = []
    for scope in scopes:
        # 文档上传和空库删除都使用同一行锁。
        base = await session.get(KnowledgeBase, scope, with_for_update=True)
        if base is None:
            source_base = source_bases[scope]
            session.add(KnowledgeBase(id=scope, name=source_base['name'], name_key=knowledge_base_name_key(source_base['name']),
                                      description=source_base['description'], owner_role=source_base['owner_role']))
            await session.flush()
            new_bases.append(source_base['name'])
    existing = await collect_existing(session, scopes)
    imported, skipped = [], []
    for group in logicals:
        scope = group['knowledge_base_id']
        versions = sorted(documents[group['logical_document_id']], key=lambda row: row['version_number'])
        current_id = group['current_document_id']
        if not any(row['id'] == current_id for row in versions):
            raise ValueError(f'源文档 {current_id} 的当前内容缺失')
        keys = {}
        for row in versions:
            parts = chunks[row['id']]
            if not parts or row['knowledge_base_id'] != scope or row['session_id'] != group['storage_session_id']:
                raise ValueError(f'源文档 {row["id"]} 缺少片段或知识库范围不一致')
            digests = {(scope, 'chunks', chunk_fingerprint([part['chunk_text'] for part in parts]))}
            if row['content_sha256']:
                digests.add((scope, 'text', row['content_sha256']))
            keys[row['id']] = digests
        if existing & keys[current_id]:
            skipped.extend(row['id'] for row in versions)
            continue
        # 早期共享文档可能沿用上传会话。核对源归属后，统一写入目标知识库会话。
        storage = f'knowledge_base:{scope}'
        if await session.get(Conversation, storage) is None:
            session.add(Conversation(id=storage, mode='knowledge_base', created_at=timestamp(), updated_at=timestamp()))
            await session.flush()
        logical = LogicalDocument(logical_document_id=group['logical_document_id'], storage_session_id=storage,
                                  knowledge_base_id=scope, display_name=group['display_name'],
                                  version_counter=group['version_counter'], created_at=group['created_at'],
                                  updated_at=group['updated_at'])
        session.add(logical)
        await session.flush()
        for row in versions:
            identity = row['id']
            if identity != current_id and (existing & keys[identity] or keys[current_id] & keys[identity]):
                skipped.append(identity)
                continue
            await import_category(session, row['knowledge_base_type'], source_categories)
            fields = ('file_name', 'content_hash', 'source_type', 'created_at', 'knowledge_base_type', 'department',
                      'process_type', 'process_status', 'version_number', 'content_sha256', 'metadata_sha256', 'published_at')
            document = Document(session_id=storage, knowledge_base_id=scope, logical_document_id=logical.logical_document_id,
                                auto_publish_version=1, **{field: row[field] for field in fields})
            session.add(document)
            await session.flush()
            parts = [Chunk(document_id=document.id, **{field: chunk[field] for field in
                           ('file_name', 'chunk_index', 'chunk_text', 'text_length', 'created_at')})
                     for chunk in chunks[identity]]
            session.add_all(parts)
            await session.flush()
            manifest = _chunk_manifest(parts)
            session.add(IndexTask(operation_id=f'sqlite_{logical.logical_document_id}_{identity}', document_id=document.id,
                                  status='not_requested', input_manifest_json=manifest, input_sha256=_digest(manifest),
                                  expected_chunk_count=len(parts), created_at=timestamp(), updated_at=timestamp()))
            if identity == current_id:
                logical.current_document_id = document.id
            existing.update(keys[identity])
            imported.append((identity, document.id, len(parts)))
    return {'created_bases': new_bases, 'imported': imported, 'skipped': skipped}


async def run(path, expected_database):
    engine = create_engine(PostgresSettings())
    try:
        if (engine.url.database != expected_database or engine.url.host not in ('127.0.0.1', 'localhost')
                or not expected_database.startswith(('rag_migration_browser_', 'rag_migration_dev_'))):
            raise ValueError('目标必须是明确指定的本机 PostgreSQL 开发库。')
        source = read_source(path)
        async with create_session_factory(engine).begin() as session:
            result = await merge_documents(session, source)
        print(_json(result))
    finally:
        await engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=resolve_sqlite_path())
    parser.add_argument('--target-database', required=True)
    args = parser.parse_args()
    asyncio.run(run(args.source, args.target_database))
