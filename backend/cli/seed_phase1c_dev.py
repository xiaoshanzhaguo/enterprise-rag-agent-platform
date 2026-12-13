"""为独立开发库初始化试用账号、默认知识库和分类，可重复执行。"""
import argparse
import asyncio
from getpass import getpass
import json
from secrets import token_bytes

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from backend.api.workspace_auth import NewUser, password_digest
from backend.db.departments import routing_key
from backend.db.postgres import PostgresSettings, create_engine, create_session_factory
from backend.modules.document_categories.models import DocumentCategory
from backend.modules.knowledge_bases.models import KnowledgeBase
from backend.modules.workspace.models import WorkspaceDepartment, WorkspaceUser
from backend.modules.workspace.repository import lock_department_catalog


async def seed(user, department=None):
    engine = create_engine(PostgresSettings())
    try:
        if (engine.url.host not in ('127.0.0.1', 'localhost')
                or not engine.url.database.startswith(('rag_migration_dev_', 'rag_migration_browser_'))):
            raise ValueError('只允许初始化本机独立开发库')
        factory = create_session_factory(engine)
        salt = token_bytes(16)
        async with factory.begin() as session:
            if department:
                # 脚本可能首次建立部门，也参与在线部门维护使用的锁。
                await lock_department_catalog(session, exclusive=True)
                await session.execute(insert(WorkspaceDepartment).values(name=department, name_key=routing_key(department))
                                      .on_conflict_do_nothing(index_elements=[WorkspaceDepartment.name_key]))
                department = await session.scalar(select(WorkspaceDepartment.name).where(
                    WorkspaceDepartment.name_key == routing_key(department)))
            account = await session.execute(insert(WorkspaceUser).values(
                username=user.username.lower(), display_name=user.display_name, role=user.role,
                password_hash=salt.hex() + ':' + password_digest(user.password, salt),
                module_permissions_json=json.dumps(sorted(user.module_permissions)),
                department=department, work_email=user.work_email,
            ).on_conflict_do_nothing(index_elements=[WorkspaceUser.username]).returning(WorkspaceUser.id))
            await session.execute(insert(KnowledgeBase).values(
                id='enterprise_default', name='本机 RAG 验收库', name_key='本机 rag 验收库',
            ).on_conflict_do_nothing(index_elements=[KnowledgeBase.id]))
            await session.execute(insert(DocumentCategory).values(
                id='general', label='通用', label_key='通用',
            ).on_conflict_do_nothing(index_elements=[DocumentCategory.id]))
            print('测试账号已创建' if account.scalar() else '账号已存在，原密码和权限保持原样')
    finally:
        await engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--username', required=True)
    parser.add_argument('--ticket-role', choices=('applicant', 'approver', 'admin'))
    parser.add_argument('--with-email', action='store_true', help='交互输入工作邮箱')
    args = parser.parse_args()
    password = SecretStr(getpass('设置测试账号密码：'))
    permissions = {'chat', 'knowledge'}
    if args.ticket_role in {'applicant', 'admin'}:
        permissions.add('workflow')
    if args.ticket_role in {'approver', 'admin'}:
        permissions.add('tickets')
    role = 'admin' if args.ticket_role == 'admin' else 'member'
    email = input('工作邮箱：') if args.with_email else None
    account = NewUser(username=args.username, display_name=args.username, password=password,
                      role=role, module_permissions=permissions, work_email=email)
    asyncio.run(seed(account, department='工单演示部' if args.ticket_role else None))
