/*
 * 知识库相关接口封装。
 *
 * 功能说明：
 * 1. 把页面里需要调用的知识库接口集中放在这里。
 * 2. 页面只关心“我要获取知识库列表”，不用重复写 fetch 路径。
 * 3. 如果后端接口路径变化，优先改这里，不要到页面里到处找。
 */

// 引入统一 GET / POST 请求函数，避免每个接口重复写 fetch 和错误处理。
import { apiDelete, apiGet, apiPatch, apiPost, apiPostFile } from './httpClient'

// 引入接口返回值类型，让调用方能获得字段提示。
import type {
  IndexDocumentRequest,
  IndexDocumentResponse,
  KnowledgeBaseCategoryListResponse,
  KnowledgeBaseCategory,
  KnowledgeBaseListResponse,
  KnowledgeBaseItem,
  RagStatusResponse,
  IndexOperationResponse,
  IndexOperationScope,
  DocumentPreview,
} from '../types/knowledgeBase'

// 获取企业知识库列表，用于渲染“知识库范围”下拉框。
export function fetchKnowledgeBases() {
  // 后端返回结构是 { knowledge_bases: [...] }。
  return apiGet<KnowledgeBaseListResponse>('/knowledge_bases')
}

export function createKnowledgeBase(name: string, description: string) {
  return apiPost<{ name: string; description: string; user_role: string }, KnowledgeBaseItem>(
    '/knowledge_bases', { name, description, user_role: 'kb_admin' }, AbortSignal.timeout(15_000))
}

export function updateKnowledgeBase(id: string, name: string, description: string) {
  return apiPatch<KnowledgeBaseItem>(`/knowledge_bases/${encodeURIComponent(id)}`, { name, description })
}

export function deleteKnowledgeBase(id: string) {
  return apiDelete<{ deleted: boolean }>(`/knowledge_bases/${encodeURIComponent(id)}`)
}

export function fetchDocumentPreview(documentId: number, knowledgeBaseId: string, signal: AbortSignal) {
  const query = new URLSearchParams({ knowledge_base_id: knowledgeBaseId })
  return apiGet<DocumentPreview>(`/documents/${documentId}/preview?${query}`, signal)
}

// 获取知识库分类列表，用于渲染 HR / 财务 / IT / 产品等分类选项。
export function fetchKnowledgeBaseCategories() {
  // 后端返回结构是 { categories: [...] }。
  return apiGet<KnowledgeBaseCategoryListResponse>('/knowledge_base_categories')
}

export function createDocumentCategory(label: string, description: string) {
  return apiPost<{ label: string; description: string }, KnowledgeBaseCategory>(
    '/knowledge_base_categories', { label, description }, AbortSignal.timeout(15_000))
}

export function updateDocumentCategory(id: string, label: string, description: string) {
  return apiPatch<KnowledgeBaseCategory>(`/knowledge_base_categories/${encodeURIComponent(id)}`, { label, description })
}

export function deleteDocumentCategory(id: string) {
  return apiDelete<{ deleted: boolean }>(`/knowledge_base_categories/${encodeURIComponent(id)}`)
}

/**
 * 调用后端文档解析接口，提取文件正文。
 *
 * 职责：
 * 1. 构造包含文件名称的 URL 查询参数。
 * 2. 将原始文件发送至后端文档解析接口。
 * 3. 等待解析完成并返回文档正文。
 */
export async function extractKnowledgeDocument(file: File) {
  // 构造 URL 查询参数，并对文件名称进行 URL 编码。
  const params = new URLSearchParams({
    file_name: file.name
  })

  // 调用后端文档正文提取接口，上传原始文件。
  // 云端解析涉及任务排队、文档解析和 Markdown 下载，因此将请求超时时间设置为 180 秒。
  const result = await apiPostFile<{ document_text: string }>(
    `/extract_document_text?${params}`,  // /extract_document_text?file_name=insurance.pdf
    file,
    AbortSignal.timeout(180_000)
  )

  // 从后端响应对象中提取文档正文字符串。
  return result.document_text
}

// 上传并索引企业知识库文档。
export function indexKnowledgeBaseDocument(request: IndexDocumentRequest, signal?: AbortSignal) {
  // 后端 /index_document 接收 JSON，不是 multipart；前端需要先把文件读成 document_text。
  // <IndexDocumentRequest, IndexDocumentResponse> 不是普通参数，而是 TypeScript 泛型参数，它们只是 TypeScript 编译阶段用来检查类型的，不会作为真实代码传到浏览器运行时。
  // 它的意思是：告诉 apiPost 这次请求体的类型是 IndexDocuemntRequest, 这次后端响应的类型是 IndexDocumentResponse。
  return apiPost<IndexDocumentRequest, IndexDocumentResponse>('/index_document', request, indexSignal(signal))
}

// 获取某个 session 或企业知识库下的 RAG 文档状态。
export function fetchRagStatus(sessionId: string, knowledgeBaseId?: string, signal?: AbortSignal) {
  // URLSearchParams 用来安全拼接 query string，避免手动字符串拼接出错。
  const params = new URLSearchParams()

  // 如果传入 knowledgeBaseId，就让后端按企业知识库范围查询状态。
  if (knowledgeBaseId) {
    // 在 query string 里设置一个参数，参数名是 knowledge_base_id, 参数值是 knowledgeBaseId
    params.set('knowledge_base_id', knowledgeBaseId)
  }

  // 把 query 参数转换成字符串，例如 knowledge_base_id=enterprise_default。
  // params 之前是一个 URLSearchParams 对象
  const queryString = params.toString()

  // 如果有 query 参数就拼到路径后面，没有就只访问基础路径。
  const path = `/rag_status/${encodeURIComponent(sessionId)}${queryString ? `?${queryString}` : ''}`

  // 返回类型是 RagStatusResponse，页面可以直接读取 document_count、chunk_count 等字段。
  return apiGet<RagStatusResponse>(path, signal)
}

// 同步索引预算为 120 秒；HTTP 等待结束只表示结果未知，不自动重发 POST。
function indexSignal(signal?: AbortSignal) {
  const timeout = AbortSignal.timeout(135_000)
  return signal ? AbortSignal.any([signal, timeout]) : timeout
}

function operationPath(operationId: string, scope: IndexOperationScope, action = '') {
  const query = new URLSearchParams({ session_id: scope.session_id })
  if (scope.knowledge_base_id) query.set('knowledge_base_id', scope.knowledge_base_id)
  if (scope.user_role) query.set('user_role', scope.user_role)
  return `/rag_index_operations/${encodeURIComponent(operationId)}${action}?${query}`
}

export function indexExistingDocument(documentId: number, scope: IndexOperationScope) {
  const query = new URLSearchParams({ session_id: scope.session_id, knowledge_base_id: scope.knowledge_base_id || '',
    user_role: scope.user_role || '' })
  return apiPost<Record<string, never>, IndexOperationResponse>(`/documents/${documentId}/index?${query}`, {}, indexSignal())
}

export function fetchIndexOperation(operationId: string, scope: IndexOperationScope, signal?: AbortSignal) {
  return apiGet<IndexOperationResponse>(operationPath(operationId, scope), signal)
}

export function resumeIndexOperation(operationId: string, version: number, scope: IndexOperationScope, signal?: AbortSignal) {
  return apiPost<{ expected_state_version: number }, IndexOperationResponse>(
    operationPath(operationId, scope, '/resume'), { expected_state_version: version }, indexSignal(signal),
  )
}

export function retryIndexOperation(operationId: string, version: number, scope: IndexOperationScope, signal?: AbortSignal) {
  return apiPost<{ expected_state_version: number }, IndexOperationResponse>(
    operationPath(operationId, scope, '/retry'), { expected_state_version: version }, indexSignal(signal),
  )
}
