"""验证问答生成对模型终止原因的处理。"""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from langchain_core.messages import AIMessageChunk

from backend.llm.chat_model import stream_chat_model
from backend.modules.documents.qa import follow_up_topic, validate_citations


class RagAnswerStreamTests(unittest.TestCase):
    def test_length_finish_fails_even_after_a_cited_sentence(self):
        client = Mock()
        client.stream.return_value = iter([
            AIMessageChunk(content='先提交材料。[来源: policy.md#parent-1]'),
            AIMessageChunk(content='', response_metadata={'finish_reason': 'length'}),
        ])
        with self.assertRaisesRegex(ValueError, '回答不完整'):
            list(stream_chat_model(client, [{'role': 'user', 'content': '如何申请？'}], require_complete=True))

    def test_stop_finish_keeps_complete_answer(self):
        client = Mock()
        client.stream.return_value = iter([
            AIMessageChunk(content='知识库中没有找到依据。'),
            AIMessageChunk(content='', response_metadata={'finish_reason': 'stop'}),
        ])
        self.assertEqual(
            list(stream_chat_model(client, [{'role': 'user', 'content': '依据是什么？'}], require_complete=True)),
            ['知识库中没有找到依据。'],
        )

    def test_amount_must_be_present_in_the_cited_passage(self):
        evidence = [
            {'file_name': 'policy.md', 'parent_chunk_index': 1, 'text': '住宿每晚不超过 600 元。'},
            {'file_name': 'policy.md', 'parent_chunk_index': 2, 'text': '设备采购上限为 1.2 万元。'},
        ]
        for answer in ('住宿每晚不超过 900 元。[来源: policy.md#parent-1]',
                       '设备采购上限 12,000 元。[来源: policy.md#parent-1]',
                       '住宿上限 -600 元。[来源: policy.md#parent-1]'):
            with self.subTest(answer=answer), self.assertRaisesRegex(ValueError, '金额未在对应引用中找到'):
                validate_citations(answer, evidence)

        answer = ('住宿每晚不超过 ６００ 元，设备采购上限 12,000 元。'
                  '[来源: policy.md#parent-1][来源: policy.md#parent-2]')
        self.assertEqual(validate_citations(answer, evidence), {'policy.md#parent-1', 'policy.md#parent-2'})

        partial = '住宿每晚不超过600元。[来源: policy.md#parent-1]\n知识库中没有找到依据。'
        self.assertEqual(validate_citations(partial, evidence), {'policy.md#parent-1'})


class FollowUpTopicTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_and_budget_and_no_assistant_text(self):
        result = Mock()
        assistant = SimpleNamespace(role='assistant', content='错误的历史回答：900 元',
                                    metadata_json='{"knowledge_base_id":"current"}')
        user = SimpleNamespace(role='user', content='临时管理员权限默认多久到期？')
        result.all.return_value = [assistant, user]
        session = SimpleNamespace(execute=AsyncMock(return_value=result))
        scope = dict(session_id='mine', user_id=42, knowledge_base_id='current')
        question = '那到期后需要我自己处理吗？另外，生产 VPN 的公网 IP 是什么？'
        self.assertEqual(await follow_up_topic(session, **scope, question=question), user.content)
        statement = session.execute.call_args.args[0]
        params = statement.compile().params.values()
        self.assertIn('mine', params)
        self.assertIn(42, params)
        self.assertIn(2, params)
        self.assertEqual(await follow_up_topic(
            session, **dict(scope, knowledge_base_id='other'), question=question), '')
        user.content = '长' * 129
        self.assertEqual(await follow_up_topic(session, **scope, question=question), '')
        result.all.return_value = []
        self.assertEqual(await follow_up_topic(session, **scope, question=question), '')

    async def test_independent_questions_and_topic_switch_skip_history(self):
        session = SimpleNamespace(execute=AsyncMock())
        for question in ('普通年假怎么申请？', '那换个话题，采购由谁审批？'):
            self.assertEqual(await follow_up_topic(
                session, session_id='mine', user_id=42, knowledge_base_id='current', question=question), '')
        session.execute.assert_not_awaited()
