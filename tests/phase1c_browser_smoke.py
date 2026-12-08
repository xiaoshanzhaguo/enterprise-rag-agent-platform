"""在独立 Chrome 配置中验收 React 的固定模型 RAG 操作。"""
import argparse
import os
import re
from urllib.parse import urlsplit
from uuid import uuid4


def run(args):
    from playwright.sync_api import sync_playwright

    url = urlsplit(args.url)
    if url.scheme != 'http' or url.hostname not in ('127.0.0.1', 'localhost') or url.port != 15171:
        raise ValueError('只允许指定端口的本机隔离前端')
    name = 'phase1c-browser-' + uuid4().hex[:8] + '.txt'
    with sync_playwright() as runner:
        browser = runner.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page()
        page.set_default_timeout(15000)
        try:
            page.goto(args.url)
            page.get_by_label('用户名').fill(args.username)
            page.get_by_label('密码', exact=True).fill(os.environ['RAG_PHASE1C_BROWSER_PASSWORD'])
            page.get_by_role('button', name='登录', exact=True).click()
            page.wait_for_url('**/chat**')
            page.goto(args.url + '/admin/knowledge')
            page.get_by_role('button', name='查看文档', exact=True).first.click()
            page.get_by_role('button', name='上传文档', exact=True).click()
            dialog = page.get_by_role('dialog')
            dialog.get_by_label('选择文档文件').set_input_files(
                {'name': name, 'mimeType': 'text/plain', 'buffer': '该制度仅用于本机浏览器验收。'.encode()})
            with page.expect_response(lambda result: '/api/index_document' in result.url) as upload:
                dialog.get_by_role('button', name='开始上传').click()
            assert upload.value.status == 200, upload.value.text()
            indexed = upload.value.json()
            assert indexed['vector_index']['status'] == 'ready' and indexed['is_current_version']
            dialog.get_by_text('文本已保存', exact=True).wait_for()
            dialog.get_by_role('button', name='完成').click()
            page.get_by_text(name, exact=True).first.wait_for()
            page.goto(args.url + '/chat')
            question = page.get_by_placeholder('输入你想问的问题…')
            page.get_by_role('button', name='新建会话', exact=True).first.click()
            page.wait_for_url(re.compile(r'/chat\?session='))
            page.wait_for_load_state('networkidle')
            question.fill('这份制度用于什么？')
            with page.expect_response(lambda result: '/api/agent_stream' in result.url) as reply:
                page.get_by_role('button', name='发送问题').click()
            assert reply.value.status == 200
            assert 'text/event-stream' in reply.value.headers['content-type']
            page.get_by_text('这是固定模型的验收回答，请核对引用。', exact=False).first.wait_for()
            page.get_by_text('参考资料 ·', exact=False).first.click()
            page.get_by_text('phase1c-browser-', exact=False).first.wait_for()
            page.reload()
            page.get_by_text('这是固定模型的验收回答，请核对引用。', exact=False).first.wait_for()
            page.get_by_text('参考资料 ·', exact=False).first.wait_for()
            print('浏览器验收通过：登录、上传、索引就绪、SSE、引用及刷新恢复。')
        except Exception:
            print(page.locator('body').inner_text()[-2000:])
            raise
        finally:
            browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:15171')
    parser.add_argument('--username', required=True)
    run(parser.parse_args())
