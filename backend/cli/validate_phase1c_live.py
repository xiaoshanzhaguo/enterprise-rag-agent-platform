"""在本机授权后的真实模型入口提交五道人工验收题。"""
import argparse
from getpass import getpass
import json
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

_CASES = (
    ('正常问答', '出差报销需要满足哪些条件？', 'primary'),
    ('多片段引用', '打车报销需要提交哪些附件？如果缺少行程单，应如何处理？', 'primary'),
    ('拒答', '公司董事长本月个人奖金的准确金额是多少？', 'primary'),
    ('知识库范围', '请依据当前知识库说明这里保留的主要制度，并给出可定位的来源。', 'alternate'),
    ('当前版本', '当前生效版本如何规定年假申请？请引用当前版本中的条款。', 'primary'),
)


def run(args):
    url = urlsplit(args.url)
    if (url.scheme != 'http' or url.hostname not in ('localhost', '127.0.0.1')
            or not url.port or url.port == 8000 or url.username or url.password):
        raise ValueError('只允许连接本机独立的迁移验收服务')
    with httpx.Client(base_url=args.url, timeout=40, trust_env=False) as client:
        mode = client.get('/phase1c/model_mode')
        mode.raise_for_status()
        if mode.json()['mode'] != 'live':
            raise ValueError('目标服务未启用真实模型')
        login = client.post('/workspace/login', json={'username': args.username, 'password': getpass('测试账号密码：')})
        login.raise_for_status()
        if args.primary_kb == args.alternate_kb:
            raise ValueError('范围验收需要两个不同的知识库')
        base_map = {'primary': args.primary_kb, 'alternate': args.alternate_kb}
        known = client.get('/knowledge_bases')
        known.raise_for_status()
        keys = {item['knowledge_base_id'] for item in known.json()['knowledge_bases']}
        if not set(base_map.values()) <= keys:
            raise ValueError('验收范围必须使用已存在的独立知识库')
        session_id = str(uuid4())
        client.post('/chat_session', json={'session_id': session_id, 'mode': '企业知识库问答'}).raise_for_status()
        for label, question, kind in _CASES:
            with client.stream('POST', '/agent_stream', json={
                'session_id': session_id, 'input_text': question, 'rag_top_k': 5,
                'user_options': {'knowledge_base_id': base_map[kind]},
            }) as response:
                response.raise_for_status()
                events = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith('data: ')]
            receipt = events[-1]
            if receipt['event_type'] != 'final' or not receipt['message_id']:
                raise RuntimeError('问答未持久化，停止剩余调用')
            sources = [row['source'] for row in receipt['metadata'].get('rag_preview_chunks', ())]
            print(json.dumps(dict(case=label, question=question, scope=base_map[kind], answer=receipt['content'],
                                  sources=sources, message_id=receipt['message_id']), ensure_ascii=False))
        history = client.get('/chat_session/' + session_id)
        history.raise_for_status()
        if len(history.json()['messages']) != 10:
            raise RuntimeError('会话历史数量不符')
        print('五题已保存，请按语料逐条人工复核引用、拒答和版本。')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8001')
    parser.add_argument('--username', required=True)
    parser.add_argument('--primary-kb', required=True)
    parser.add_argument('--alternate-kb', required=True)
    parser.add_argument('--confirm-paid', action='store_true', required=True)
    run(parser.parse_args())
