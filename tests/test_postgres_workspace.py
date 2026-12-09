"""使用真实 PostgreSQL 验证登录、Cookie、会话归属及审批事务。"""
import asyncio
import json
import os
import unittest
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
        self.password = uuid4().hex
        asyncio.run(self.prepare())
        self.addCleanup(lambda: asyncio.run(self.prepare(cleanup=True)))

    async def prepare(self, cleanup=False):
        from sqlalchemy import delete
        from backend.api.workspace_auth import password_digest
        from backend.db.postgres import create_engine, create_session_factory
        from backend.modules.conversations.models import Conversation, Feedback, Message
        from backend.modules.workspace.models import WorkspaceUser
        from backend.modules.tickets.models import Ticket, TicketEvent

        now = '2026-12-01 10:00:00'
        engine = create_engine(self.settings)
        try:
            async with create_session_factory(engine).begin() as session:
                if cleanup:
                    await session.execute(delete(TicketEvent).where(TicketEvent.request_id == self.ticket_id))
                    await session.execute(delete(Ticket).where(Ticket.request_id == self.ticket_id))
                    await session.execute(delete(Conversation).where(Conversation.id == self.code))
                    await session.execute(delete(WorkspaceUser).where(WorkspaceUser.username.in_(
                        [self.code + 'owner', self.code + 'other']
                    )))
                    return
                salt = uuid4().bytes
                encoded = salt.hex() + ':' + password_digest(SecretStr(self.password), salt)
                owner, other = [
                    WorkspaceUser(username=self.code + suffix, display_name=suffix, password_hash=encoded,
                                  role='member', module_permissions_json='["chat", "tickets"]')
                    for suffix in ('owner', 'other')
                ]
                session.add_all([owner, other])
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
