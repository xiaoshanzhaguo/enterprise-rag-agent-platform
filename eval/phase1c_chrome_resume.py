"""验收固定版本的第二轮真实问答，先执行零调用浏览器和数据库自检。"""
import argparse
import asyncio
import json
import re
from pathlib import Path

import asyncpg
from playwright.async_api import async_playwright, expect
from sqlalchemy.engine import make_url

BASE = 'http://127.0.0.1:15171'
SCOPE = 'enterprise_default'
SOURCE = 'it.md#parent-1'
QUESTION = '那到期后需要我自己处理吗？另外，生产 VPN 的公网 IP 是什么？'
HOOK = r"""
(() => {
  const request = window.fetch.bind(window);
  window.acceptanceStreams = [];
  window.fetch = async (input, options) => {
    const path = new URL(typeof input === 'string' ? input : input.url, location.origin).pathname;
    if (!['/api/agent_stream', '/__acceptance_sse_probe'].includes(path)) return request(input, options);
    const start = performance.now();
    const entry = {request: options?.body ? JSON.parse(options.body) : null, events: [], done: false};
    window.acceptanceStreams.push(entry);
    const response = await request(input, options);
    entry.status = response.status;
    entry.contentType = response.headers.get('content-type');
    const reader = response.clone().body.getReader();
    const decoder = new TextDecoder();
    let pending = '';
    try {
      void (async () => {
        try {
          while (true) {
            const {value, done} = await reader.read();
            if (done) break;
            const ms = Math.round((performance.now() - start) * 1000) / 1000;
            pending += decoder.decode(value, {stream: true});
            const frames = pending.split(/\r?\n\r?\n/);
            pending = frames.pop();
            for (const frame of frames) {
              for (const line of frame.split(/\r?\n/)) {
                if (line.startsWith('data: ')) entry.events.push({...JSON.parse(line.slice(6)), ms});
              }
            }
          }
        } catch (error) {
          entry.readerError = error.name;
        } finally {
          entry.done = true;
        }
      })();
    } catch (error) {
      entry.readerError = error.name;
      entry.done = true;
    }
    return response;
  };
})();
"""


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def sources(metadata):
    return metadata['rag_preview_chunks']


def trace(path):
    rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line]
    counts = {name: sum(row['kind'] == 'request' and row['model_call'] == name for row in rows)
              for name in ('embed', 'answer')}
    return rows, counts


async def stored(local, session_id):
    url = make_url((local / 'phase1c-browser-final.url').read_text(encoding='utf-8').strip())
    require(url.host in ('127.0.0.1', 'localhost') and url.database == 'rag_migration_dev_hybrid_phase1c',
            '必须使用本机隔离验收库')
    db = await asyncpg.connect(host=url.host, port=url.port, user=url.username,
                               password=url.password, database=url.database)
    try:
        owner = await db.fetchval('SELECT u.username FROM chat_sessions s JOIN workspace_users u '
                                  'ON u.id=s.owner_user_id WHERE s.id=$1', session_id)
        rows = await db.fetch('SELECT id, role, content, metadata_json FROM chat_messages '
                              'WHERE session_id=$1 ORDER BY message_order,id', session_id)
        return owner, [dict(id=row['id'], role=row['role'], content=row['content'],
                            metadata=json.loads(row['metadata_json'] or '{}')) for row in rows]
    finally:
        await db.close()


def check_events(stream, session_id):
    events = stream['events']
    kinds = [event['event_type'] for event in events]
    require(stream['status'] == 200 and 'text/event-stream' in stream['contentType'], 'SSE 响应类型不符')
    require(kinds[:1] == ['workflow_start'] and kinds[-1:] == ['final'] and set(kinds[1:-1]) == {'delta'},
            f'SSE 顺序或终态错误：{kinds}')
    require(all(event['session_id'] == session_id for event in events), 'SSE 串到其他会话')
    require([e['ms'] for e in events] == sorted(e['ms'] for e in events), 'SSE 到达时间倒序')
    return events[-1]


async def refresh(page, session_id, rows):
    path = f'/api/chat_session/{session_id}'
    async with page.expect_response(lambda res: res.url.endswith(path) and res.request.method == 'GET') as response:
        await page.reload(wait_until='domcontentloaded')
    history = (await (await response.value).json())['messages']
    require([(x['message_id'], x['role'], x['content']) for x in history] ==
            [(x['id'], x['role'], x['content']) for x in rows], '历史接口存在缺失、重复或正文差异')
    for index, row in enumerate(rows):
        if row['role'] == 'assistant':
            require(history[index]['rag_preview_chunks'] == sources(row['metadata']), '历史接口引用与数据库不同')
    await expect(page.locator('article.chat-message')).to_have_count(len(rows))
    rendered = await page.locator('article.chat-message > p').all_text_contents()
    expected = [re.sub(r'\[来源\s*[:：][^\]]+\]', '', row['content']).strip() for row in rows]
    require([text.strip() for text in rendered] == expected, '刷新后 React 正文不一致')
    await expect(page.locator('.answer-source > summary').filter(has_text='it.md')).to_have_count(len(rows) // 2)
    return history


async def run(args):
    local = args.local
    baseline = json.loads(args.first_report.read_text(encoding='utf-8'))
    session_id = baseline['session_id']
    first = baseline['turns'][0]['events'][-1]
    data = dict(code_revision=baseline['revision'], session_id=session_id, status='running')
    with args.output.open('x', encoding='utf-8') as out:
        json.dump(data, out, ensure_ascii=False)

    def save():
        args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    try:
        owner, rows = await stored(local, session_id)
        require(owner == 'phase1c-browser' and len(rows) == 2 and
                [row['role'] for row in rows] == ['user', 'assistant'], '第一轮会话归属或记录数异常')
        require(rows[0]['content'] == baseline['turns'][0]['request']['input_text'] and
                rows[1]['id'] == first['message_id'] and rows[1]['content'] == first['content'] and
                sources(rows[1]['metadata']) == sources(first['metadata']) and
                rows[1]['metadata']['knowledge_base_id'] == SCOPE and
                [x['source'] for x in sources(rows[1]['metadata'])] == [SOURCE], '第一轮已保存证据与原始报告不一致')
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel='chrome', headless=False)
            data['chrome'] = browser.version
            context = await browser.new_context()
            password = (local / 'phase1c-browser-final.secret').read_text(encoding='utf-8').strip()
            login = await context.request.post(f'{BASE}/api/workspace/login',
                                               data={'username': owner, 'password': password})
            require(login.ok, '隔离账号登录失败')
            mode = await (await context.request.get(f'{BASE}/api/phase1c/model_mode')).json()
            require(mode == dict(mode='live', embedding_model='qwen3.7-text-embedding-flash',
                                 chat_model='deepseek-v4-flash'), '实际模型配置不符')
            await context.add_init_script(HOOK)
            page = await context.new_page()
            await page.goto(f'{BASE}/chat?session={session_id}', wait_until='domcontentloaded')
            data['preflight_history'] = await refresh(page, session_id, rows)
            fixture = ''.join('data: ' + json.dumps(dict(event_type=kind, session_id=session_id)) + '\n\n'
                              for kind in ('workflow_start', 'delta', 'final'))
            await page.route('**/__acceptance_sse_probe',
                             lambda route: route.fulfill(status=200, content_type='text/event-stream', body=fixture))
            await page.evaluate("async () => { await (await fetch('/__acceptance_sse_probe')).text(); }")
            await page.wait_for_function('window.acceptanceStreams[0]?.done')
            data['preflight_sse'] = await page.evaluate('window.acceptanceStreams.shift()')
            check_events(data['preflight_sse'], session_id)
            data['preflight_calls'] = trace(args.trace)[1]
            require(data['preflight_calls'] == dict(embed=0, answer=0), '预检时检测到模型请求')
            data['status'] = 'preflight_passed'
            save()
            print('零调用前置检查通过', flush=True)
            if not args.live:
                return

            field = page.get_by_placeholder('输入你想问的问题…')
            send = page.get_by_role('button', name='发送问题')
            await field.fill(QUESTION)
            await expect(send).to_be_enabled()
            await send.click()
            await page.wait_for_function('window.acceptanceStreams[0]?.done', timeout=60000)
            stream = await page.evaluate('window.acceptanceStreams[0]')
            data['second_turn'] = stream
            data['server_trace'], data['model_calls'] = trace(args.trace)
            save()
            final = check_events(stream, session_id)
            require(stream['request']['input_text'] == QUESTION and
                    stream['request']['user_options']['knowledge_base_id'] == SCOPE, '第二轮浏览器请求不符')
            require(data['model_calls'] == dict(embed=1, answer=1), '续验调用次数不符')
            retrieval = [x for x in data['server_trace'] if x['kind'] == 'load_evidence']
            # 异步生成器恢复时也可能产生跟踪事件，仅用其首次收到原始问题的快照核对。
            generated = [x for x in data['server_trace']
                         if x['kind'] == 'generate_deltas' and x['question'] == QUESTION]
            require([x['question'] for x in retrieval] == [f"{rows[0]['content']}\n{QUESTION}"] and
                    len(generated) == 1 and generated[0]['topic'] == rows[0]['content'] and
                    any(x['file_name'] == 'it.md' and x['parent_chunk_index'] == 1 and '自动撤销' in x['text']
                        for x in generated[0]['evidence']), '未确认沿用上一轮主题并重新检索到制度证据')
            answer = final['content']
            require([x['source'] for x in sources(final['metadata'])] == [SOURCE], '引用与金标不同')
            require(re.search(r'自动(?:撤销|收回|解除|失效|回收)', answer) and
                    re.search(r'(无[需须]|不用|不需要|不必).{0,18}(手动|手工|自行|自己|处理|操作)', answer),
                    '未明确回答自动撤销及无需人工处理')
            require('没有在当前知识库找到足够的证据' in answer and
                    not re.search(r'\b(?:\d{1,3}\.){3}\d{1,3}\b|\b[0-9a-f]{1,4}:(?:[0-9a-f]{0,4}:)+[0-9a-f]{0,4}\b',
                                  answer, re.I), '公网 IP 部分拒答不符合预期')
            owner_after, saved = await stored(local, session_id)
            data['database'] = saved
            require(owner_after == owner and len(saved) == 4 and saved[:2] == rows and
                    saved[2]['role'] == 'user' and saved[2]['content'] == QUESTION and
                    saved[3]['role'] == 'assistant' and saved[3]['id'] == final['message_id'] and
                    saved[3]['content'] == answer and sources(saved[3]['metadata']) == sources(final['metadata']),
                    'PostgreSQL 正文、引用、消息 ID 或记录数量不符')
            data['refresh_history'] = await refresh(page, session_id, saved)
            data['status'] = 'passed'
            save()
            await browser.close()
            print(f"续验通过，消息 ID {final['message_id']}", flush=True)
    except Exception as exc:
        data.update(status='failed', failure=f'{type(exc).__name__}: {exc}')
        if args.trace.exists():
            data['server_trace'], data['model_calls'] = trace(args.trace)
        save()
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--local', type=Path, required=True)
    parser.add_argument('--first-report', type=Path, required=True)
    parser.add_argument('--trace', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--live', action='store_true')
    asyncio.run(run(parser.parse_args()))
