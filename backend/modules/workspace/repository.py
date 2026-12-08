from sqlalchemy import delete, select

from .models import WorkspaceSession, WorkspaceUser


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
