"""使用真实 PostgreSQL 验证登录、Cookie、会话归属及审批事务。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr

TEST_URL = os.getenv('RAG_MIGRATION_TEST_PG_URL')


@unittest.skipUnless(TEST_URL, 'Requires dedicated local PostgreSQL')
class WorkspacePostgresTests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy.engine import make_url
        from backend.db.postgres import PostgresSettings

        url = make_url(TEST_URL)
        self.assertIn(url.host, ('127.0.0.1', 'localhost'))
        self.assertEqual(url.database, 'rag_migration_tests')
        self.settings = PostgresSettings(url=TEST_URL)
        self.code = uuid4().hex
        self.ticket_id = str(uuid4())
        self.new_ticket_id = str(uuid4())
        self.password = uuid4().hex
        asyncio.run(self.prepare())
        self.addCleanup(lambda: asyncio.run(self.prepare(cleanup=True)))

    async def prepare(self, cleanup=False):
        from sqlalchemy import delete
        from backend.api.workspace_auth import password_digest
        from backend.db.postgres import create_engine, create_session_factory
        from backend.modules.conversations.models import Conversation, Feedback, Message
        from backend.modules.workspace.models import WorkspaceDepartment, WorkspaceUser
        from backend.modules.tickets.models import ApprovalRule, Ticket, TicketEvent

        now = '2026-12-01 10:00:00'
        engine = create_engine(self.settings)
        try:
            async with create_session_factory(engine).begin() as session:
                if cleanup:
                    ticket_ids = [self.ticket_id, self.new_ticket_id]
                    await session.execute(delete(TicketEvent).where(TicketEvent.request_id.in_(ticket_ids)))
                    await session.execute(delete(Ticket).where(Ticket.request_id.in_(ticket_ids)))
                    await session.execute(delete(ApprovalRule).where(
                        ApprovalRule.department_key.in_([self.code, self.code + '-renamed'])))
                    await session.execute(delete(Conversation).where(Conversation.id == self.code))
                    await session.execute(delete(WorkspaceUser).where(WorkspaceUser.username.in_(
                        [self.code + suffix for suffix in ('owner', 'other', 'admin', 'new')]
                    )))
                    await session.execute(delete(WorkspaceDepartment).where(WorkspaceDepartment.name_key.in_(
                        [self.code, self.code + '-unused', self.code + '-renamed'])))
                    return
                salt = uuid4().bytes
                encoded = salt.hex() + ':' + password_digest(SecretStr(self.password), salt)
                owner, other = [
                    WorkspaceUser(username=self.code + suffix, display_name=suffix, password_hash=encoded,
                                  role='member', module_permissions_json='["chat", "tickets", "workflow"]',
                                  department=self.code, work_email=f'{suffix}@example.com')
                    for suffix in ('owner', 'other')
                ]
                session.add_all([owner, other, WorkspaceDepartment(name=self.code, name_key=self.code),
                                 WorkspaceUser(username=self.code + 'admin', display_name='admin', role='admin',
                                               password_hash=encoded)])
                await session.flush()
                session.add(Conversation(id=self.code, mode='agent', owner_user_id=owner.id,
                                         created_at=now, updated_at=now))
                await session.flush()
                message = Message(session_id=self.code, role='assistant', content='answer', message_order=1,
                                  metadata_json=json.dumps({'rag_preview_chunks': [{'chunk_id': 3}]}), created_at=now)
                session.add(message)
                await session.flush()
                session.add(Feedback(message_id=message.id, rating='helpful', updated_at=now))
                session.add(Ticket(request_id=self.ticket_id, applicant_id=owner.id, approver_id=other.id,
                                   created_at=now, fields_json='{"application_type": "请假", "department": "测试"}'))
        finally:
            await engine.dispose()

    def test_cookie_session_ownership_and_logout(self):
        from backend.postgres_app import create_postgres_app

        with TestClient(create_postgres_app(self.settings, mount_tickets=True)) as client:
            endpoint = f'/chat_session/{self.code}'
            self.assertEqual(client.get(endpoint).status_code, 401)
            wrong = client.post('/workspace/login', json={'username': self.code + 'owner', 'password': 'wrong'})
            self.assertEqual(wrong.status_code, 401)
            for suffix, status in (('other', 404), ('owner', 200)):
                login = client.post('/workspace/login', json={
                    'username': self.code + suffix, 'password': self.password,
                })
                self.assertEqual(login.status_code, 200, login.text)
                self.assertIn('HttpOnly', login.headers['set-cookie'])
                self.assertEqual(client.get('/workspace/me').json()['username'], self.code + suffix)
                history = client.get(endpoint)
                self.assertEqual(history.status_code, status, history.text)
            self.assertEqual(history.json()['messages'][0]['rag_preview_chunks'], [{'chunk_id': 3}])
            self.assertEqual(history.json()['messages'][0]['feedback']['rating'], 'helpful')
            self.assertEqual(client.get('/chat_session/knowledge_base:test').status_code, 403)
            token = client.cookies.get('workspace_session')
            self.assertEqual(client.post('/workspace/logout').status_code, 200)
            client.cookies.set('workspace_session', token)
            self.assertEqual(client.get('/workspace/me').status_code, 401)

    def test_auto_title_uses_first_question_and_preserves_ownership(self):
        from backend.db.postgres import create_engine, create_session_factory
        from backend.modules.conversations.models import Message
        from backend.postgres_app import create_postgres_app

        async def add_questions():
            engine = create_engine(self.settings)
            try:
                async with create_session_factory(engine).begin() as session:
                    session.add_all(Message(session_id=self.code, role='user', content=text, message_order=order,
                                            created_at='2026-12-01 10:00:00')
                                    for order, text in enumerate(('年假如何申请？', '报销需要什么？'), start=2))
            finally:
                await engine.dispose()

        history = f'/chat_session/{self.code}'
        url = history + '/auto_title'
        with TestClient(create_postgres_app(self.settings)) as client:
            self.assertEqual(client.post(url).status_code, 401)
            self.assertEqual(client.post('/workspace/login', json={'username': self.code + 'other',
                                                                   'password': self.password}).status_code, 200)
            self.assertEqual(client.post(url).status_code, 404)
            self.assertEqual(client.post('/workspace/login', json={'username': self.code + 'owner',
                                                                   'password': self.password}).status_code, 200)
            self.assertEqual(client.post(url).json()['title'], '新会话')
            self.assertIsNone(client.get(history).json()['title'])
            asyncio.run(add_questions())
            result = client.post(url)
            self.assertEqual(result.status_code, 200, result.text)
            title = result.json()['title']
            self.assertIn('年假', title)
            self.assertEqual(client.get(history).json()['title'], title)
            self.assertEqual(client.patch(history, json={'title': '手工名称'}).status_code, 200)
            self.assertEqual(client.post(url).json()['title'], '手工名称')

    def test_feedback_permissions_history_and_review(self):
        from backend.db.postgres import create_engine, create_session_factory
        from backend.modules.conversations.models import Message
        from backend.postgres_app import create_postgres_app

        async def add_answer_pairs():
            engine = create_engine(self.settings)
            try:
                async with create_session_factory(engine).begin() as session:
                    messages = [Message(session_id=self.code, role=role, content=content, message_order=order,
                                        created_at='2026-12-01 10:00:00')
                                for order, (role, content) in enumerate((
                                    ('user', '加班如何申请？'), ('assistant', '请填写加班申请。'),
                                    ('user', '如何报销？'), ('assistant', '需要发票。'),
                                    ('user', '如何请假？'), ('assistant', '请填写请假申请。'),
                                ), start=2)]
                    session.add_all(messages)
                    await session.flush()
                    return [message.id for message in messages]
            finally:
                await engine.dispose()

        question_id, helpful_id, _, unhelpful_id, _, race_id = asyncio.run(add_answer_pairs())
        history_url = f'/chat_session/{self.code}'
        def feedback_url(message_id):
            return f'{history_url}/messages/{message_id}/feedback'

        helpful = {'rating': 'helpful'}
        unhelpful = {'rating': 'unhelpful', 'reason': 'incomplete', 'comment': '请写清报销流程'}
        review = {'status': 'resolved', 'note': '已补充报销流程并复测', 'expected_revision': 1}
        review_url = f'/answer_feedback/{unhelpful_id}/review'

        with ExitStack() as stack:
            def login(suffix):
                client = stack.enter_context(TestClient(create_postgres_app(self.settings)))
                result = client.post('/workspace/login', json={'username': self.code + suffix, 'password': self.password})
                self.assertEqual(result.status_code, 200, result.text)
                return client

            anonymous = stack.enter_context(TestClient(create_postgres_app(self.settings)))
            owner, other, admin = (login(suffix) for suffix in ('owner', 'other', 'admin'))
            self.assertEqual(anonymous.get('/answer_feedback').status_code, 401)
            self.assertEqual(anonymous.post(feedback_url(helpful_id), json=helpful).status_code, 401)
            self.assertEqual(other.get('/answer_feedback').status_code, 403)
            self.assertEqual(other.post(review_url, json=review).status_code, 403)
            self.assertEqual(other.post(feedback_url(helpful_id), json=helpful).status_code, 404)
            self.assertEqual(admin.post(feedback_url(helpful_id), json=helpful).status_code, 404)
            self.assertEqual(owner.post(feedback_url(question_id), json=helpful).status_code, 404)
            self.assertEqual(owner.post(feedback_url(unhelpful_id), json={'rating': 'unhelpful'}).status_code, 422)
            before = admin.get('/answer_feedback').json()['counts']
            for message_id, body in ((helpful_id, helpful), (unhelpful_id, unhelpful)):
                saved = owner.post(feedback_url(message_id), json=body)
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertEqual(owner.post(feedback_url(message_id), json=body).json(), saved.json())

            self.assertEqual(owner.post(feedback_url(helpful_id), json=unhelpful).status_code, 409)
            history = login('owner').get(history_url).json()
            feedback = {item['message_id']: item.get('feedback') for item in history['messages']}
            self.assertEqual(feedback[helpful_id]['rating'], 'helpful')
            self.assertEqual(feedback[unhelpful_id]['comment'], unhelpful['comment'])
            self.assertTrue({'review_status', 'review_note', 'revision'}.isdisjoint(feedback[unhelpful_id]))
            for rating, message_id, question in (
                ('helpful', helpful_id, '加班如何申请？'), ('unhelpful', unhelpful_id, '如何报销？'),
            ):
                result = admin.get('/answer_feedback', params={'rating': rating, 'page_size': 1}).json()
                self.assertEqual(result['counts'][rating], before[rating] + 1)
                self.assertEqual(result['items'][0]['message_id'], message_id)
                self.assertEqual(result['items'][0]['question'], question)

            self.assertEqual(admin.post(f'/answer_feedback/{helpful_id}/review', json=review).status_code, 409)
            self.assertEqual(admin.post(review_url, json={**review, 'note': ' '}).status_code, 422)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda note: admin.post(review_url, json={**review, 'note': note}),
                                        ('复核通过', '已补充制度')))
                self.assertEqual(sorted(item.status_code for item in results), [200, 409])
                submissions = list(pool.map(lambda body: owner.post(feedback_url(race_id), json=body),
                                            (helpful, unhelpful)))
                self.assertEqual(sorted(item.status_code for item in submissions), [200, 409])
            result = admin.get('/answer_feedback', params={'review_status': 'resolved', 'page_size': 1}).json()
            self.assertEqual(result['items'][0]['review_status'], 'resolved')
            self.assertEqual(result['items'][0]['revision'], 2)
            self.assertEqual(result['items'][0]['message_id'], unhelpful_id)
            self.assertEqual(owner.delete(history_url).status_code, 200)
            self.assertEqual(admin.post(review_url, json=review).status_code, 404)

    def test_concurrent_approval_creates_one_outbox_event(self):
        from sqlalchemy import select
        from backend.api.process_tickets import TicketDecision
        from backend.db.postgres import create_engine, create_session_factory
        from backend.modules.tickets.models import Ticket, TicketEvent
        from backend.modules.tickets.service import DecisionRejected, decide

        async def exercise():
            engine = create_engine(self.settings)
            factory = create_session_factory(engine)
            try:
                async with factory() as session:
                    ticket = await session.scalar(select(Ticket).where(Ticket.request_id == self.ticket_id))
                    approver, applicant = ticket.approver_id, ticket.applicant_id
                request = TicketDecision(decision='approved')
                async with factory() as session:
                    with self.assertRaises(DecisionRejected) as caught:
                        await decide(session, self.ticket_id, request, applicant)
                    self.assertEqual(caught.exception.status, 403)

                async def attempt():
                    async with factory() as session:
                        try:
                            await decide(session, self.ticket_id, request, approver)
                        except DecisionRejected as error:
                            return error.status
                        return 200

                self.assertEqual(sorted(await asyncio.gather(attempt(), attempt())), [200, 409])
                async with factory() as session:
                    ticket = await session.scalar(select(Ticket).where(Ticket.request_id == self.ticket_id))
                    events = (await session.scalars(
                        select(TicketEvent).where(TicketEvent.request_id == self.ticket_id))).all()
                    self.assertEqual(ticket.status, 'approved')
                    self.assertEqual([(entry.event_type, entry.status) for entry in events],
                                     [('process_ticket.approved', 'pending')])
            finally:
                await engine.dispose()

        asyncio.run(exercise())

    def test_execution_logs_filter_and_scope(self):
        from sqlalchemy import select
        from backend.db.postgres import create_engine, create_session_factory
        from backend.modules.tickets.models import Ticket, TicketEvent
        from backend.modules.workspace.models import WorkspaceUser
        from backend.postgres_app import create_postgres_app

        async def seed_logs():
            engine = create_engine(self.settings)
            try:
                async with create_session_factory(engine).begin() as session:
                    owner = await session.scalar(select(WorkspaceUser).where(WorkspaceUser.username == self.code + 'owner'))
                    owner.module_permissions_json = '["chat", "tickets", "workflow", "logs"]'
                    admin = await session.scalar(select(WorkspaceUser).where(WorkspaceUser.username == self.code + 'admin'))
                    own = await session.scalar(select(Ticket).where(Ticket.request_id == self.ticket_id))
                    own.status = 'approved'
                    own.decided_at = own.created_at
                    session.add(Ticket(request_id=self.new_ticket_id, applicant_id=admin.id, approver_id=own.approver_id,
                                       created_at=own.created_at, fields_json='{"application_type":"加班"}'))
                    session.add_all(
                        TicketEvent(event_id=f'{own.request_id}:process_ticket.{kind}', request_id=own.request_id,
                                    event_type=f'process_ticket.{kind}', status=status, attempts=1, error_message=error,
                                    payload_json='{"private":"只在数据库中使用"}',
                                    created_at=own.created_at, updated_at=own.created_at)
                        for kind, status, error in (('submitted', 'sent', None), ('approved', 'failed', '测试投递失败'))
                    )
                    return f'WO-{own.number:06d}'
            finally:
                await engine.dispose()

        number = asyncio.run(seed_logs())
        url = '/process_execution_logs'
        with TestClient(create_postgres_app(self.settings, mount_tickets=True)) as client:
            self.assertEqual(client.get(url).status_code, 401)
            self.assertEqual(client.get('/process_ticket_delivery_status').status_code, 401)

            def login(suffix):
                response = client.post('/workspace/login', json={'username': self.code + suffix, 'password': self.password})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()['supports_ticket_execution_logs'])

            login('other')
            self.assertEqual(client.get(url).status_code, 403)
            self.assertEqual(client.get('/process_ticket_delivery_status').status_code, 403)
            self.assertEqual(client.get(f'{url}/{self.ticket_id}').status_code, 403)
            login('owner')
            result = client.get(url, params={'page_size': 1}).json()
            self.assertEqual(result['total'], 1)
            self.assertEqual(result['items'][0]['ticket_number'], number)
            for partial in (number[:5].lower(), number[-2:]):
                result = client.get(url, params={'reference': partial}).json()
                self.assertEqual([row['ticket_number'] for row in result['items']], [number])
            self.assertEqual(client.get(url, params={'page': 2, 'page_size': 1}).json()['items'], [])
            self.assertEqual(client.get(f'{url}/{self.new_ticket_id}').status_code, 404)
            owner_detail = client.get(f'{url}/{self.ticket_id}').json()
            self.assertTrue(all(event['error_message'] is None for event in owner_detail['events']))
            login('admin')
            self.assertTrue(client.get('/workspace/me').json()['supports_ticket_execution_logs'])
            delivery = client.get('/process_ticket_delivery_status')
            self.assertEqual(delivery.status_code, 200, delivery.text)
            self.assertEqual(set(delivery.json()), {'enabled', 'configured', 'approver_email_enabled', 'applicant_email_enabled'})
            self.assertFalse(delivery.json()['enabled'])
            for reference in (number.lower(), self.ticket_id):
                result = client.get(url, params={'reference': reference,
                                                'approval_status': 'approved', 'delivery_status': 'failed'}).json()
                self.assertEqual(result['total'], 1, result)
                self.assertEqual(result['items'][0]['status'], 'approved')
                self.assertEqual(result['items'][0]['delivery_statuses'], ['failed', 'sent'])
            self.assertEqual(client.get(url, params={'reference': number, 'approval_status': 'rejected'}).json()['total'], 0)
            self.assertEqual(client.get(url, params={'reference': '不存在'}).json()['total'], 0)
            self.assertEqual(client.get(url, params={'reference': self.new_ticket_id, 'delivery_status': 'none'}).json()['total'], 1)
            detail = client.get(f'{url}/{self.ticket_id}')
            self.assertEqual(detail.status_code, 200, detail.text)
            self.assertEqual(detail.json()['ticket']['status'], 'approved')
            self.assertEqual([(event['status'], event['error_message']) for event in detail.json()['events']],
                             [('sent', None), ('failed', '测试投递失败')])
            self.assertNotIn('只在数据库中使用', detail.text)
            self.assertEqual(client.get(f'{url}/{uuid4()}').status_code, 404)

    def test_user_management_and_notification_email(self):
        from backend.postgres_app import create_postgres_app

        app = create_postgres_app(self.settings, mount_tickets=True)

        def login(client, suffix):
            response = client.post('/workspace/login', json={'username': self.code + suffix, 'password': self.password})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['id']

        with TestClient(app) as admin, TestClient(create_postgres_app(self.settings, mount_tickets=True)) as member:
            approver_id = login(member, 'other')
            self.assertEqual(member.post('/workspace/users', json={}).status_code, 403)
            self.assertEqual(member.patch(f'/workspace/users/{approver_id}', json={}).status_code, 403)
            self.assertEqual(member.post(f'/workspace/users/{approver_id}/status', json={'enabled': False}).status_code, 403)
            admin_id = login(admin, 'admin')
            department = next(row for row in admin.get('/workspace/departments').json() if row['name'] == self.code)
            profile = dict(username=self.code + 'new', display_name='演示员工', role='member',
                           module_permissions=['workflow'], department_id=department['id'])
            response = admin.post('/workspace/users', json={**profile, 'password': self.password})
            self.assertEqual(response.status_code, 201, response.text)
            user_id = response.json()['id']
            self.assertNotIn('password_hash', response.json())
            self.assertEqual(admin.post('/workspace/users', json={**profile, 'password': self.password}).status_code, 409)
            updated = admin.patch(f'/workspace/users/{user_id}', json={**profile, 'work_email': 'user@example.com'})
            self.assertEqual(updated.status_code, 200, updated.text)
            self.assertEqual(updated.json()['work_email'], 'user@example.com')
            self.assertEqual(admin.patch(f'/workspace/users/{user_id}', json=profile).json()['work_email'], 'user@example.com')
            self.assertEqual(admin.patch(f'/workspace/users/{user_id}', json={**profile, 'username': self.code + 'other'}).status_code, 409)
            self.assertEqual(admin.post(f'/workspace/users/{admin_id}/status', json={'enabled': False}).status_code, 409)
            self.assertEqual(admin.post(f'/workspace/users/{approver_id}/status', json={'enabled': False}).status_code, 409)
            self.assertEqual(admin.patch(f'/workspace/users/{approver_id}', json={**profile, 'username': self.code + 'other'}).status_code, 409)
            self.assertEqual(login(member, 'new'), user_id)
            self.assertFalse(admin.post(f'/workspace/users/{user_id}/status', json={'enabled': False}).json()['enabled'])
            self.assertTrue(admin.post(f'/workspace/users/{user_id}/status', json={'enabled': True}).json()['enabled'])
            self.assertEqual(member.get('/workspace/me').status_code, 401)
            self.assertEqual(login(member, 'new'), user_id)

    def test_department_rename_updates_users_and_approval_routes(self):
        from backend.postgres_app import create_postgres_app

        def login(client, suffix):
            response = client.post('/workspace/login', json={'username': self.code + suffix, 'password': self.password})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['id']

        path = '/workspace/departments'
        with (TestClient(create_postgres_app(self.settings, mount_tickets=True)) as admin,
              TestClient(create_postgres_app(self.settings, mount_tickets=True)) as member):
            approver_id = login(member, 'other')
            login(admin, 'admin')
            original = next(row for row in admin.get(path).json() if row['name'] == self.code)
            endpoint = f'{path}/{original["id"]}'
            self.assertEqual(member.post(path, json={'name': self.code + '-unused'}).status_code, 403)
            self.assertEqual(member.patch(endpoint, json={'name': self.code + '-renamed'}).status_code, 403)
            self.assertEqual(member.delete(endpoint).status_code, 403)
            unused = admin.post(path, json={'name': self.code + '-unused'})
            self.assertEqual(unused.status_code, 201, unused.text)
            self.assertEqual(admin.post(path, json={'name': self.code.upper() + '-unused'}).status_code, 409)
            self.assertEqual(admin.patch(endpoint, json={'name': unused.json()['name']}).status_code, 409)
            rule = dict(department_id=original['id'], application_type='请假', approver_id=approver_id)
            self.assertEqual(admin.post('/process_approval_rules', json=rule).status_code, 200)
            renamed = admin.patch(endpoint, json={'name': self.code + '-renamed'})
            self.assertEqual(renamed.status_code, 200, renamed.text)
            self.assertEqual(renamed.json()['id'], original['id'])
            login(member, 'owner')
            self.assertEqual(member.get('/workspace/me').json()['department'], self.code + '-renamed')
            routes = member.get('/process_ticket_routes').json()
            self.assertEqual(routes['department'], self.code + '-renamed')
            self.assertEqual(routes['routes'][0]['approver_id'], approver_id)
            self.assertEqual(member.get('/process_tickets/' + self.ticket_id).json()['fields']['department'], '测试')
            current = next(row for row in admin.get(path).json() if row['id'] == original['id'])
            self.assertEqual((current['user_count'], current['rule_count']), (2, 1))
            self.assertEqual(admin.delete(endpoint).status_code, 409)
            unused_path = f'{path}/{unused.json()["id"]}'
            self.assertEqual(admin.delete(unused_path).json(), {'deleted': True})
            self.assertEqual(admin.delete(unused_path).status_code, 404)

    def test_ticket_http_flow_and_dify_retry(self):
        from backend.config import settings
        from backend.postgres_app import create_postgres_app

        calls = []

        def workflow(**kwargs):
            inputs = kwargs['inputs']
            calls.append(inputs)
            accepted = [entry['event'] for entry in calls].count('process_ticket.approved') != 1
            return dict(accepted=accepted, event_id=inputs['event_id'])

        def login(client, suffix):
            result = client.post('/workspace/login', json={'username': self.code + suffix, 'password': self.password})
            self.assertEqual(result.status_code, 200, result.text)
            return result.json()['id']

        app = create_postgres_app(self.settings, mount_tickets=True, ticket_delivery_enabled=True)
        email_settings = replace(settings, dify_ticket_approver_email_enabled=True,
                                 dify_ticket_applicant_email_enabled=True)
        with (patch('backend.services.process_ticket_events.run_workflow', side_effect=workflow),
              patch('backend.services.process_ticket_events.settings', email_settings),
              TestClient(app) as client):
            approver_id = login(client, 'other')
            login(client, 'admin')
            department = next(item for item in client.get('/workspace/departments').json() if item['name'] == self.code)
            self.assertTrue(any(user['id'] == approver_id for user in client.get('/workspace/users').json()))
            body = dict(department_id=department['id'], application_type='请假', approver_id=approver_id)
            self.assertEqual(client.post('/process_approval_rules', json=body).status_code, 200)
            self.assertEqual(client.post('/process_approval_rules', json=body).status_code, 409)
            login(client, 'owner')
            self.assertEqual(client.get('/process_ticket_routes').json()['routes'][0]['approver_id'], approver_id)
            ticket = dict(request_id=self.new_ticket_id, expected_approver_id=approver_id,
                          expected_department=self.code, fields={'application_type': '请假', 'applicant': '伪造的名字'})
            created = client.post('/process_tickets', json=ticket)
            self.assertEqual(created.status_code, 201, created.text)
            self.assertEqual(created.json()['fields']['applicant'], 'owner')
            self.assertEqual(client.post('/process_tickets', json=ticket).json(), created.json())
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]['approver_email'], 'other@example.com')
            self.assertEqual(client.get('/process_ticket_events').status_code, 403)
            path = '/process_tickets/' + self.new_ticket_id
            self.assertEqual(client.post(path + '/decision', json={'decision': 'approved'}).status_code, 403)
            login(client, 'admin')
            self.assertEqual(client.get(path).status_code, 404)
            login(client, 'other')
            self.assertIn(self.new_ticket_id, [row['request_id'] for row in client.get('/process_tickets?view=assigned').json()])
            self.assertEqual(client.get('/process_tickets/pending-count').json()['pending_count'], 2)
            self.assertEqual(client.post(path + '/decision', json={'decision': 'rejected'}).status_code, 422)
            decided = client.post(path + '/decision', json={'decision': 'approved'})
            self.assertEqual(decided.status_code, 200, decided.text)
            self.assertEqual(decided.json()['status'], 'approved')
            self.assertEqual(client.post(path + '/decision', json={'decision': 'approved'}).status_code, 409)
            self.assertEqual(client.get(path).json()['status'], 'approved')
            login(client, 'admin')
            event_id = f'{self.new_ticket_id}:process_ticket.approved'

            def delivery_record():
                return next(event for event in client.get('/process_ticket_events').json() if event['event_id'] == event_id)

            self.assertEqual(delivery_record()['status'], 'failed')
            retry_path = f'/process_ticket_events/{event_id}/retry'
            self.assertEqual(client.post(retry_path, json={'expected_attempts': 0}).status_code, 409)
            self.assertEqual(client.post(retry_path, json={'expected_attempts': 1}).status_code, 202)
            self.assertEqual(delivery_record()['status'], 'sent')
            self.assertEqual(delivery_record()['attempts'], 2)
            self.assertEqual(calls[1], calls[2])
            self.assertEqual(calls[2]['applicant_email'], 'owner@example.com')

    def test_outbox_failure_rolls_back_decision(self):
        from sqlalchemy import select
        from sqlalchemy.exc import IntegrityError
        from backend.api.process_tickets import TicketDecision
        from backend.db.postgres import create_engine, create_session_factory
        from backend.modules.tickets.models import Ticket, TicketEvent
        from backend.modules.tickets.service import decide

        async def exercise():
            engine = create_engine(self.settings)
            factory = create_session_factory(engine)
            try:
                async with factory.begin() as session:
                    ticket = await session.scalar(select(Ticket).where(Ticket.request_id == self.ticket_id))
                    approver = ticket.approver_id
                    session.add(TicketEvent(
                        event_id=f'{self.ticket_id}:process_ticket.approved', request_id=self.ticket_id,
                        event_type='process_ticket.approved', payload_json='{}',
                        created_at='2026-12-01', updated_at='2026-12-01',
                    ))
                async with factory() as session:
                    with self.assertRaises(IntegrityError):
                        await decide(session, self.ticket_id, TicketDecision(decision='approved'), approver)
                    ticket = await session.scalar(select(Ticket).where(Ticket.request_id == self.ticket_id))
                    self.assertEqual(ticket.status, 'pending')
                    self.assertIsNone(ticket.decided_at)
            finally:
                await engine.dispose()

        asyncio.run(exercise())
