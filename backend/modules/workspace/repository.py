from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from backend.modules.tickets.models import ApprovalRule, Ticket
from .models import WorkspaceDepartment, WorkspaceSession, WorkspaceUser


async def lock_department_catalog(session, *, exclusive=False):
    # 部门按名称关联用户和规则。先锁目录，再锁业务行，防止改名或删除时写入旧名称。
    lock = func.pg_advisory_xact_lock if exclusive else func.pg_advisory_xact_lock_shared
    await session.execute(select(lock(func.hashtext('enterprise-rag:workspace-departments'))))


class WorkspaceRepository:
    def __init__(self, session):
        self.session = session

    async def find_user(self, username):
        return await self.session.scalar(select(WorkspaceUser).where(WorkspaceUser.username == username))

    async def lock_user(self, user_id):
        return await self.session.scalar(
            select(WorkspaceUser).where(WorkspaceUser.id == user_id).with_for_update()
            .execution_options(populate_existing=True)
        )

    async def resolve_login(self, token_hash, now):
        return await self.session.scalar(
            select(WorkspaceUser).join(WorkspaceSession, WorkspaceSession.user_id == WorkspaceUser.id)
            .where(WorkspaceSession.token_hash == token_hash, WorkspaceSession.expires_at > now,
                   WorkspaceUser.enabled == 1)
        )

    async def revoke(self, token_hash):
        await self.session.execute(delete(WorkspaceSession).where(WorkspaceSession.token_hash == token_hash))

    async def lock_users(self, *user_ids):
        # 多账号写操作按编号加锁，避免两名管理员或两个工单请求反向加锁。
        users = await self.session.scalars(select(WorkspaceUser).where(WorkspaceUser.id.in_(user_ids))
                                           .order_by(WorkspaceUser.id).with_for_update(key_share=True)
                                           .execution_options(populate_existing=True))
        return {user.id: user for user in users}

    async def department(self, department_id):
        return await self.session.get(WorkspaceDepartment, department_id)

    async def insert_department(self, name, name_key):
        return await self.session.scalar(insert(WorkspaceDepartment).values(name=name, name_key=name_key)
                                         .on_conflict_do_nothing(index_elements=[WorkspaceDepartment.name_key])
                                         .returning(WorkspaceDepartment))

    async def move_department_references(self, old_name, old_key, department):
        await self.session.execute(update(WorkspaceUser).where(WorkspaceUser.department == old_name)
                                   .values(department=department.name))
        await self.session.execute(update(ApprovalRule).where(ApprovalRule.department_key == old_key)
                                   .values(department=department.name, department_key=department.name_key))

    async def has_department_references(self, department):
        users = select(WorkspaceUser.id).where(WorkspaceUser.department == department.name).exists()
        rules = select(ApprovalRule.id).where(ApprovalRule.department_key == department.name_key).exists()
        return await self.session.scalar(select(users | rules))

    async def insert_user(self, **values):
        return await self.session.scalar(insert(WorkspaceUser).values(**values)
                                         .on_conflict_do_nothing(index_elements=[WorkspaceUser.username])
                                         .returning(WorkspaceUser))

    async def has_pending_approvals(self, user_id):
        ticket = await self.session.scalar(select(Ticket.number).where(
            Ticket.approver_id == user_id, Ticket.status == 'pending').limit(1))
        return ticket is not None

    async def revoke_user_sessions(self, user_id):
        await self.session.execute(delete(WorkspaceSession).where(WorkspaceSession.user_id == user_id))
