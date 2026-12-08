from hmac import compare_digest
from secrets import token_urlsafe
from time import time

from starlette.concurrency import run_in_threadpool

from backend.api.workspace_auth import SESSION_SECONDS, password_digest, public_user, token_digest
from .models import WorkspaceSession
from .repository import WorkspaceRepository


class LoginRejected(Exception):
    pass


def _public(row):
    return public_user({column.key: getattr(row, column.key) for column in row.__table__.columns
                        if column.key != 'password_hash'})


def _valid_password(password, encoded):
    try:
        salt, expected = encoded.split(':')
        return compare_digest(password_digest(password, bytes.fromhex(salt)), expected)
    except ValueError:
        return False


class WorkspaceService:
    def __init__(self, session):
        self.session = session
        self.repository = WorkspaceRepository(session)

    async def login(self, credentials, previous):
        async with self.session.begin():
            user = await self.repository.find_user(credentials.username.strip().lower())
            identity = (user.id, user.password_hash) if user else None
        encoded = identity[1] if identity else '00' * 16 + ':' + '00' * 64
        if not await run_in_threadpool(_valid_password, credentials.password, encoded) or identity is None:
            raise LoginRejected
        async with self.session.begin():
            user = await self.repository.lock_user(identity[0])
            if not user or not user.enabled or user.password_hash != encoded:
                raise LoginRejected
            if previous and len(previous) == 43:
                await self.repository.revoke(token_digest(previous))
            token = token_urlsafe(32)
            self.session.add(WorkspaceSession(token_hash=token_digest(token), user_id=user.id,
                                              expires_at=int(time()) + SESSION_SECONDS))
            return _public(user), token

    async def current_user(self, token):
        if token and len(token) == 43:
            async with self.session.begin():
                user = await self.repository.resolve_login(token_digest(token), int(time()))
                if user:
                    return _public(user)
        raise LoginRejected

    async def logout(self, token):
        if token and len(token) == 43:
            async with self.session.begin():
                await self.repository.revoke(token_digest(token))
