from hmac import compare_digest
import json
from secrets import token_bytes, token_urlsafe
from time import time

from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from backend.api.workspace_auth import SESSION_SECONDS, managed_user, password_digest, public_user, token_digest
from backend.db.departments import routing_key
from .models import WorkspaceSession
from .repository import WorkspaceRepository, lock_department_catalog


class LoginRejected(Exception):
    pass


class UserManagementError(Exception):
    def __init__(self, status, detail):
        self.status = status
        self.detail = detail


def _profile(row):
    fields = ('id', 'username', 'display_name', 'role', 'enabled', 'department', 'module_permissions_json', 'work_email')
    return {field: getattr(row, field) for field in fields}


def managed_profile(row):
    return managed_user(_profile(row))


def _require_active_admin(user):
    if user is None or not user.enabled or user.role != 'admin':
        raise UserManagementError(403, '当前账号已失去管理权限。')


def _check_target(users, admin_id, user_id):
    _require_active_admin(users.get(admin_id))
    target = users.get(user_id)
    if target is None:
        raise UserManagementError(404, '用户不存在。')
    return target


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
            return public_user(_profile(user)), token

    async def current_user(self, token):
        if token and len(token) == 43:
            async with self.session.begin():
                user = await self.repository.resolve_login(token_digest(token), int(time()))
                if user:
                    return public_user(_profile(user))
        raise LoginRejected

    async def logout(self, token):
        if token and len(token) == 43:
            async with self.session.begin():
                await self.repository.revoke(token_digest(token))

    async def _department_name(self, department_id):
        if department_id is None:
            return None
        department = await self.repository.department(department_id)
        if department is None:
            raise UserManagementError(422, '所选部门不存在或已删除，请刷新部门列表。')
        return department.name

    async def create_user(self, admin_id, data):
        salt = token_bytes(16)
        password_hash = salt.hex() + ':' + await run_in_threadpool(password_digest, data.password, salt)
        async with self.session.begin():
            await lock_department_catalog(self.session)
            admins = await self.repository.lock_users(admin_id)
            _require_active_admin(admins.get(admin_id))
            department = await self._department_name(data.department_id)
            user = await self.repository.insert_user(username=data.username.lower(), display_name=data.display_name.strip(),
                                                     role=data.role, department=department, password_hash=password_hash,
                                                     module_permissions_json=json.dumps(sorted(data.module_permissions)),
                                                     work_email=data.work_email)
            if user is None:
                raise UserManagementError(409, '用户名已存在。')
            return managed_profile(user)

    async def update_user(self, admin_id, user_id, data):
        if user_id == admin_id and data.role != 'admin':
            raise UserManagementError(409, '不能修改当前登录账号的管理员角色。')
        try:
            async with self.session.begin():
                await lock_department_catalog(self.session)
                users = await self.repository.lock_users(admin_id, user_id)
                user = _check_target(users, admin_id, user_id)
                department = await self._department_name(data.department_id)
                if 'tickets' not in data.module_permissions and await self.repository.has_pending_approvals(user_id):
                    raise UserManagementError(409, '该用户还有待审批工单，处理完毕后才能关闭工单中心。')
                user.username = data.username.lower()
                user.display_name = data.display_name.strip()
                user.role = data.role
                user.department = department
                user.module_permissions_json = json.dumps(sorted(data.module_permissions))
                if 'work_email' in data.model_fields_set:
                    user.work_email = data.work_email
                await self.session.flush()
                return managed_profile(user)
        except IntegrityError as error:
            if getattr(error.orig, 'sqlstate', None) == '23505':
                raise UserManagementError(409, '用户名已存在。') from None
            raise

    async def set_user_status(self, admin_id, user_id, enabled):
        if user_id == admin_id and not enabled:
            raise UserManagementError(409, '不能停用当前登录账号。')
        async with self.session.begin():
            users = await self.repository.lock_users(admin_id, user_id)
            user = _check_target(users, admin_id, user_id)
            if not enabled and await self.repository.has_pending_approvals(user_id):
                raise UserManagementError(409, '该用户还有待审批工单，请处理完毕后再停用。')
            user.enabled = int(enabled)
            if not enabled:
                await self.repository.revoke_user_sessions(user_id)
            return managed_profile(user)

    async def _lock_catalog_as_admin(self, admin_id):
        await lock_department_catalog(self.session, exclusive=True)
        admins = await self.repository.lock_users(admin_id)
        _require_active_admin(admins.get(admin_id))

    async def _require_department(self, department_id):
        department = await self.repository.department(department_id)
        if department is None:
            raise UserManagementError(404, '部门不存在或已删除。')
        return department

    async def create_department(self, admin_id, name):
        async with self.session.begin():
            await self._lock_catalog_as_admin(admin_id)
            department = await self.repository.insert_department(name, routing_key(name))
            if department is None:
                raise UserManagementError(409, '已存在同名部门。')
            return {'id': department.id, 'name': department.name}

    async def rename_department(self, admin_id, department_id, name):
        try:
            async with self.session.begin():
                await self._lock_catalog_as_admin(admin_id)
                department = await self._require_department(department_id)
                old_name, old_key = department.name, department.name_key
                department.name, department.name_key = name, routing_key(name)
                await self.session.flush()
                # 更新当前分配，已提交工单的部门快照留在原工单中。
                await self.repository.move_department_references(old_name, old_key, department)
                return {'id': department.id, 'name': department.name}
        except IntegrityError as error:
            if getattr(error.orig, 'sqlstate', None) == '23505':
                raise UserManagementError(409, '已存在同名部门。') from None
            raise

    async def delete_department(self, admin_id, department_id):
        async with self.session.begin():
            await self._lock_catalog_as_admin(admin_id)
            department = await self._require_department(department_id)
            if await self.repository.has_department_references(department):
                raise UserManagementError(409, '此部门关联用户或审批规则，无法删除。')
            await self.session.delete(department)
        return {'deleted': True}
