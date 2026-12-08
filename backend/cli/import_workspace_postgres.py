"""从只读 SQLite 备份分阶段导入账号、会话及工单。"""
import argparse
import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3

from sqlalchemy import select, text

from backend.db.postgres import PostgresSettings, create_engine
from backend.modules.conversations.models import Conversation, DeletedConversation, Feedback, Message
from backend.modules.workspace.models import WorkspaceDepartment, WorkspaceUser
from backend.modules.tickets.models import ApprovalRule, Ticket, TicketEvent
from backend.modules.documents.models import Chunk, DeletionTask, Document, IndexTask, LogicalDocument

_MODELS = (WorkspaceUser, WorkspaceDepartment, Conversation, Message, Feedback, DeletedConversation)
_IDENTITIES = (WorkspaceUser, WorkspaceDepartment, Message)


def read_snapshot(path, models=_MODELS):
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri() + '?mode=ro', uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute('BEGIN')
        if source.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or source.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('SQLite snapshot failed integrity or foreign key checks')
        datasets = {}
        for model in models:
            table = model.__table__
            fields = ', '.join(f'"{col.name}"' for col in table.columns)
            datasets[table] = [dict(row) for row in source.execute(f'SELECT {fields} FROM "{table.name}"')]
        high_water = dict(source.execute('SELECT name, seq FROM sqlite_sequence'))
    return datasets, high_water


def keyed(table, rows):
    identity = table.primary_key.columns.keys()
    return {tuple(row[key] for key in identity): dict(row) for row in rows}


def validate_document_snapshot(datasets):
    """检查外键无法表达的跨知识库及发布版本约束。"""
    docs = {row['id']: row for row in datasets[Document.__table__]}
    counts = {}
    for chunk in datasets[Chunk.__table__]:
        counts[chunk['document_id']] = counts.get(chunk['document_id'], 0) + 1
    for task in datasets[IndexTask.__table__]:
        if task['expected_chunk_count'] != counts.get(task['document_id']):
            raise ValueError('索引任务的片段数量与快照不符')
    for logical in datasets[LogicalDocument.__table__]:
        identity = logical['current_document_id']
        if identity is None:
            continue
        row = docs.get(identity)
        if (not row or row['logical_document_id'] != logical['logical_document_id']
                or row['knowledge_base_id'] != logical['knowledge_base_id']
                or row['session_id'] != logical['storage_session_id']):
            raise ValueError('当前版本指针超出逻辑文档范围')


async def import_workspace(engine, datasets, high_water, identities=_IDENTITIES):
    async with engine.begin() as connection:
        names = ', '.join(table.name for table in datasets)
        await connection.execute(text(f'LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE'))
        current = {table: (await connection.execute(select(table))).mappings().all() for table in datasets}
        if not any(current.values()):
            for table, rows in datasets.items():
                if rows:
                    await connection.execute(table.insert(), rows)
            for model in identities:
                table = model.__table__
                key = next(iter(table.primary_key.columns)).name
                maximum = max((row[key] for row in datasets[table]), default=0)
                next_id = max(maximum, high_water.get(table.name, 0)) + 1
                # 事务失败时，RESTART WITH 随数据一同回滚。
                await connection.execute(text(f'ALTER TABLE {table.name} ALTER COLUMN {key} RESTART WITH {next_id}'))
        for table, rows in datasets.items():
            actual = (await connection.execute(select(table))).mappings().all()
            if keyed(table, actual) != keyed(table, rows):
                raise ValueError(f'Target differs from SQLite snapshot in {table.name}')
    return {table.name: len(rows) for table, rows in datasets.items()}


async def run(args):
    if args.stage == 'tickets':
        models, identities = (Ticket, ApprovalRule, TicketEvent), (Ticket, ApprovalRule)
    elif args.stage == 'documents':
        models, identities = (LogicalDocument, Document, Chunk, IndexTask, DeletionTask), (Document, Chunk)
    else:
        models, identities = _MODELS, _IDENTITIES
    source = read_snapshot(args.sqlite_snapshot, models)
    if args.stage == 'documents':
        validate_document_snapshot(source[0])
    engine = create_engine(PostgresSettings())
    try:
        if engine.url.database != args.target_database:
            raise ValueError('Target database name does not match')
        print('Verified row counts:', await import_workspace(engine, *source, identities))
    finally:
        await engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sqlite_snapshot', type=Path)
    parser.add_argument('--target-database', required=True)
    parser.add_argument('--stage', choices=('workspace', 'tickets', 'documents'), default='workspace')
    asyncio.run(run(parser.parse_args()))
