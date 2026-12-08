"""在确认原执行进程停止后，使用版本号和认领标记恢复中断任务。"""
import argparse
import asyncio
import json

from sqlalchemy import select

from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
from backend.modules.documents.indexing import _digest, timestamp
from backend.modules.documents.models import DeletionTask
from backend.modules.documents.service import VersionConflict, _lock_version


async def recover(factory, *, knowledge_base_id, logical_id, document_id, kind, state_version, stopped):
    """只清理指定版本的活跃认领；向量由原任务按稳定 ID 重放。"""
    if not stopped or kind not in ('index', 'delete'):
        raise ValueError('必须确认原进程已停止')
    async with factory.begin() as session:
        logical, version, index = await _lock_version(session, knowledge_base_id, logical_id, document_id)
        task = index if kind == 'index' else await session.scalar(
            select(DeletionTask).where(DeletionTask.document_id == document_id).with_for_update()
        )
        if not task:
            raise VersionConflict('任务不存在')
        if task.state_version == state_version + 1 and task.status == 'failed' and not task.attempt_token:
            return False
        if task.state_version != state_version or task.status != 'pending' or not task.attempt_token:
            raise VersionConflict('任务认领已变化')
        raw = task.target_profile_json if kind == 'index' else task.target_store_json
        target = json.loads(raw)
        snapshot = raw if kind == 'index' else raw + '\n' + task.vector_ids_json
        if (target.get('metric') != 'L2' or not target.get('collection', '').startswith('rag_migration_')
                or task.target_sha256 != _digest(snapshot)):
            raise VersionConflict('历史任务或向量集合不匹配，需单独核验')
        if logical.current_document_id == document_id or version.lifecycle_state != (
                'active' if kind == 'index' else 'deleting'):
            raise VersionConflict('文档状态不允许恢复')
        task.attempt_token = None
        if kind == 'index':
            task.owner_instance_id = task.claimed_at = None
            task.error_code = 'worker_interrupted'
        task.error_message = '原执行进程已停止，可重试'
        task.updated_at = timestamp()
        task.status = 'failed'
        task.state_version += 1
        return True


async def main(args):
    engine = create_engine(PostgresSettings())
    try:
        if not engine.url.database.startswith('rag_migration_') or engine.url.host not in ('127.0.0.1', 'localhost'):
            raise ValueError('只允许本机迁移数据库')
        result = await recover(create_session_factory(engine), **vars(args))
        print('任务可以重试' if result else '已恢复，未再次修改')
    finally:
        await engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=('index', 'delete'))
    parser.add_argument('knowledge_base_id')
    parser.add_argument('logical_id')
    parser.add_argument('document_id', type=int)
    parser.add_argument('state_version', type=int)
    parser.add_argument('--confirm-worker-stopped', dest='stopped', action='store_true', required=True)
    asyncio.run(main(parser.parse_args()))
