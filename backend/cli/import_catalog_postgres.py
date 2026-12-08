"""Import the two pilot catalog tables from a read-only SQLite snapshot."""
import argparse
import asyncio
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3

from sqlalchemy import func, select, text

from backend.db.postgres import PostgresSettings, create_engine
from backend.modules.document_categories.models import DocumentCategory
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.modules.knowledge_bases.service import knowledge_base_name_key


def read_catalog(path: Path):
    uri = path.resolve(strict=True).as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute('BEGIN')
        if source.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('SQLite snapshot failed integrity_check')
        if source.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('SQLite snapshot has invalid foreign keys')
        bases = []
        for source_row in source.execute(
            'SELECT id, name, description, owner_role, created_at, updated_at FROM knowledge_bases ORDER BY id'
        ):
            row = dict(source_row)
            row['name_key'] = knowledge_base_name_key(row['name'])
            for field in ('created_at', 'updated_at'):
                row[field] = datetime.fromisoformat(row[field])
                if row[field].tzinfo is not None:
                    raise ValueError('Expected legacy local timestamp without offset')
            bases.append(row)
        categories = []
        columns = {column['name'] for column in source.execute('PRAGMA table_info(document_categories)')}
        if columns == {'id', 'label', 'label_key', 'description'}:
            statement = 'SELECT id, label, label_key, description, 1 AS enabled FROM document_categories ORDER BY id'
        else:
            statement = 'SELECT id, label, label_key, description, enabled FROM document_categories ORDER BY id'
        for source_row in source.execute(statement):
            row = dict(source_row)
            if row['enabled'] not in (0, 1):
                raise ValueError('Unexpected SQLite category state')
            row['enabled'] = bool(row['enabled'])
            categories.append(row)
    return bases, categories


async def import_catalog(engine, bases, categories):
    datasets = ((KnowledgeBase.__table__, bases), (DocumentCategory.__table__, categories))
    async with engine.begin() as connection:
        # Prevent concurrent edits while verifying or populating the pilot catalog.
        await connection.execute(text('LOCK TABLE knowledge_bases, document_categories IN SHARE ROW EXCLUSIVE MODE'))
        counts = [(await connection.scalar(select(func.count()).select_from(table))) for table, _ in datasets]
        if not any(counts):
            for table, rows in datasets:
                if rows:
                    await connection.execute(table.insert(), rows)
        for table, rows in datasets:
            current = (await connection.execute(select(table))).mappings().all()
            if {row['id']: dict(row) for row in current} != {row['id']: row for row in rows}:
                raise ValueError(f'Target differs from the snapshot: {table.name}; no changes committed')
    return {table.name: len(rows) for table, rows in datasets}


async def run(args):
    bases, categories = read_catalog(args.sqlite_snapshot)
    engine = create_engine(PostgresSettings())
    try:
        if engine.url.database != args.target_database:
            raise ValueError('Target database name does not match the selected migration database')
        result = await import_catalog(engine, bases, categories)
        print('Verified catalog row counts:', result)
    finally:
        await engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sqlite_snapshot', type=Path)
    parser.add_argument('--target-database', required=True)
    asyncio.run(run(parser.parse_args()))
