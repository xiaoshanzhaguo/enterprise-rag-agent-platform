import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import ts from 'typescript'

async function moduleUrl(path, rewrite = source => source) {
  const source = rewrite(await readFile(new URL(path, import.meta.url), 'utf8'))
  const { outputText } = ts.transpileModule(source, { compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022,
  } })
  return `data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`
}
const versions = await moduleUrl('../src/api/documentVersionState.ts')
const { knowledgeAdminView, documentFileError, searchDocuments, searchKnowledgeBases, isPlainTextDocument, readPlainTextDocument, MAX_UPLOAD_FILE_BYTES } = await import(
  await moduleUrl('../src/api/knowledgeAdminView.ts', source => source.replace("'./documentVersionState'", JSON.stringify(versions))))

const document = extra => ({ document_id: 1, logical_document_id: 'one', version_number: 1,
  file_name: 'policy.md', display_name: '差旅制度', lifecycle_state: 'active', logical_enabled: 1, ...extra })

test('文档搜索匹配显示名称或当前文件名，忽略大小写和首尾空格', () => {
  const { groups } = knowledgeAdminView([document({ is_current_version: true }),
    document({ document_id: 2, logical_document_id: 'two', display_name: '报销制度', file_name: 'invoice.md' })])
  assert.deepEqual(searchDocuments(groups, ' POLICY ').map(group => group.id), ['one'])
  assert.deepEqual(searchDocuments(groups, '报销').map(group => group.id), ['two'])
  assert.deepEqual(searchDocuments(groups, '其他知识库'), [])
  assert.equal(searchDocuments(groups, '  ').length, 2)
})

test('每份文档一行，替换失败时保留当前内容和重试入口', () => {
  const documents = [document({ is_current_version: true }), document({ document_id: 2, version_number: 2, vector_index: { status: 'failed' } }),
    document({ document_id: 3, logical_document_id: 'two', is_current_version: true })]
  const view = knowledgeAdminView(documents)
  assert.equal(view.groups.length, 2)
  assert.equal(view.groups[0].primary.document_id, 1)
  assert.equal(view.groups[0].replacement.document_id, 2)
  assert.equal(view.currentCount, 2)
  assert.deepEqual(documents.map(d => d.document_id), [1, 2, 3])
})

test('停用或删除中版本不计为当前生效', () => {
  const view = knowledgeAdminView([document({ is_current_version: true, logical_enabled: 0 }),
    document({ document_id: 2, logical_document_id: 'two', is_current_version: true, lifecycle_state: 'deleting' })])
  assert.equal(view.currentCount, 0)
  assert.equal(view.groups.length, 2)
})

test('成功替换后只显示当前内容，旧记录不再进入详情', () => {
  const view = knowledgeAdminView([document({ published_at: 'before' }),
    document({ document_id: 2, version_number: 2, published_at: 'after', is_current_version: true })])
  assert.equal(view.groups.length, 1)
  assert.equal(view.groups[0].primary.document_id, 2)
  assert.equal(view.groups[0].replacement, undefined)
  assert.equal('versions' in view.groups[0], false)
})

test('搜索知识库名称，忽略大小写和首尾空格', () => {
  const bases = [{ knowledge_base_id: 'hr', name: 'HR 规章' }, { knowledge_base_id: 'finance', name: '财务资料', description: 'HR' }]
  assert.deepEqual(searchKnowledgeBases(bases, '  hr '), [bases[0]])
  assert.deepEqual(searchKnowledgeBases(bases, '财务'), [bases[1]])
  assert.deepEqual(searchKnowledgeBases(bases, 'missing'), [])
})

test('允许受支持格式，仅 Markdown 和 TXT 在浏览器读取', () => {
  for (const extension of ['MD', 'txt', 'DOCX', 'doc', 'ppt', 'PPTX', 'pdf', 'png', 'jpg', 'JPEG', 'webp']) {
    assert.equal(documentFileError({ name: 'policy.' + extension, size: 10 }), '')
    assert.equal(isPlainTextDocument('policy.' + extension), ['MD', 'txt'].includes(extension))
  }
  for (const name of ['policy.gif', 'policy', 'policy.pdf.exe']) {
    assert.match(documentFileError({ name, size: 10 }), /请选择/)
  }
})

test('空文件及超限文件在提交前被拒绝，2MB边界可以上传', () => {
  assert.match(documentFileError({ name: 'policy.md', size: 0 }), /为空/)
  assert.equal(documentFileError({ name: 'policy.md', size: MAX_UPLOAD_FILE_BYTES }), '')
  assert.match(documentFileError({ name: 'policy.md', size: MAX_UPLOAD_FILE_BYTES + 1 }), /超过/)
})

test('读取 UTF-8 正文和 BOM，拒绝格式非法的字节', async () => {
  assert.equal(await readPlainTextDocument(new Blob(['\ufeff# 差旅制度\r\n  保留缩进'])), '# 差旅制度\r\n  保留缩进')
  assert.equal(await readPlainTextDocument(new Blob([Uint8Array.of(0xff, 0xfe)])), null)
})
