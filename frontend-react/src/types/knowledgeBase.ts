/*
 * 知识库相关类型定义。
 *
 * 功能说明：
 * 1. 约束前端从 FastAPI 获取到的知识库、分类、RAG 状态数据结构。
 * 2. 让页面和 API 封装在写字段名时有 TypeScript 提示，减少拼错字段的风险。
 * 3. 这些类型要尽量和后端 schema 保持一致，后端字段变化时优先来这里同步。
 */

// 单个企业知识库的基础信息。
export interface KnowledgeBaseItem {
  knowledge_base_id: string // 知识库 ID，用于提问、上传、查询状态时告诉后端操作哪个知识库。
  name: string // 知识库展示名称，页面下拉框和配置列表里会显示它。
  description?: string | null // 知识库说明，后端可能返回空字符串、null 或不返回，所以这里写成可选。
  owner_role?: string // 默认维护角色，例如 kb_admin，用于后续做权限控制时使用。
  created_at?: string | null // 创建时间，当前页面暂时不展示，但保留字段方便以后扩展。
  updated_at?: string | null // 更新时间，当前页面暂时不展示，但保留字段方便以后扩展。
}

// /knowledge_bases 接口返回的数据结构。
export interface KnowledgeBaseListResponse {
  knowledge_bases: KnowledgeBaseItem[] // 企业知识库列表，前端会用它渲染“知识库范围”下拉框。
}

// 单个知识库分类，例如 HR、财务、IT、产品。
export interface KnowledgeBaseCategory {
  builtin?: boolean
  category_id: string // 分类 ID，前端选择后会把它作为当前分类值保存。
  label: string // 分类展示名称，例如“财务”，给用户看的文本。
  knowledge_base_type: string // 后端真正用于过滤 documents.knowledge_base_type 的分类值。
  department?: string | null // 分类对应的部门名称，例如“财务部”，没有时允许为空。
  description?: string // 分类说明，后续可以用于 tooltip 或帮助文本。
}

// /knowledge_base_categories 接口返回的数据结构。
export interface KnowledgeBaseCategoryListResponse {
  categories: KnowledgeBaseCategory[] // 可上传、可检索过滤的分类列表。
}

// /index_document 接口请求体。
export interface IndexDocumentRequest {
  logical_document_id?: string
  session_id: string // 当前上传动作使用的会话 ID；企业知识库上传时主要用于兼容后端接口。
  document_text: string // 前端从文件中读取出的完整文本内容。
  file_name?: string // 上传文件名，后端会保存到 documents.file_name。
  knowledge_base_id?: string // 目标企业知识库 ID；传入后写入企业公共知识库。
  user_role?: string // 当前用户角色；后端要求 kb_admin/admin 才能写入企业知识库。
  knowledge_base_type?: string // 文档分类，例如 hr、finance、it、product。
  department?: string | null // 分类对应部门，前端从分类配置里带过去，便于后端保存展示字段。
  process_type?: string // 流程类型；当前页面暂时不强制填写。
  process_status?: string // 流程状态；当前默认 active。
}

// /index_document 接口响应体。
export interface IndexDocumentResponse {
  logical_document_id?: string | null
  version_number?: number | null
  is_current_version?: boolean
  logical_state_version?: number | null
  session_id: string // 后端返回的会话 ID。
  knowledge_base_id: string // 本次文档写入的知识库范围。
  file_name?: string | null // 后端保存的文件名。
  chunk_count: number // 后端切分出的 chunk 数量。
  knowledge_base_type: string // 后端最终保存的文档分类。
  department?: string | null // 后端最终保存的部门字段。
  process_type?: string | null // 后端最终保存的流程类型。
  process_status: string // 后端最终保存的流程状态。
  document_id: number
  operation_id: string | null
  text_status: 'persisted'
  state_confirmed: boolean
  document_reused: boolean
  effective_retrieval_mode: 'keyword' | 'vector' | 'hybrid'
  vector_index: VectorIndexStatus | null
  status_url: string | null
}

// RAG 状态里单个文档的摘要信息。
export interface RagStatusDocument {
  logical_document_id?: string
  version_number?: number
  logical_state_version?: number
  logical_enabled?: number
  is_current_version?: boolean
  published_at?: string | null
  display_name?: string
  lifecycle_state?: 'active' | 'deleting'
  lifecycle_version?: number
  deletion?: DocumentDeletionResponse | null
  document_id?: number // SQLite documents 表里的文档 ID；有些旧数据可能没有，所以可选。
  file_name?: string | null // 文档文件名，用于在前端展示“当前知识库有哪些文件”。
  chunk_count?: number // 当前文档被切成了多少个 chunk，用来判断检索材料是否完整。
  created_at?: string | null // 文档入库时间，当前页面暂时不展示。
  knowledge_base_id?: string | null // 文档所属的企业知识库 ID。
  knowledge_base_type?: string | null // 文档所属分类，例如 finance、it。
  department?: string | null // 文档所属部门，例如 财务部、IT 部。
  process_type?: string | null // 流程类型，例如 reimbursement、permission_apply。
  process_status?: string | null // 流程状态，例如 active、draft。
  text_status?: 'persisted'
  tracking_source?: 'managed' | 'legacy'
  vector_index?: VectorIndexStatus | null
}

// /rag_status/{session_id} 接口返回的数据结构。
export interface RagStatusResponse {
  supports_content_replacement?: boolean
  supports_document_preview?: boolean
  session_id: string // 当前查询状态使用的会话 ID；企业知识库模式下它只用于兼容接口路径。
  knowledge_base_id?: string | null // 当前状态对应的企业知识库 ID。
  has_document: boolean // 是否已经有可检索文档。
  file_names: string[] // 当前范围内的文件名列表。
  document_count: number // 当前范围内的文档总数。
  chunk_count: number // 当前范围内的 chunk 总数。
  documents: RagStatusDocument[] // 文档状态明细，右侧“当前检索上下文”会读取它。
  expires_in_seconds: number // 兼容旧前端字段；SQLite 持久化后一般不会真正过期。
  vector_index_summary?: Partial<Record<VectorIndexStatus['status'], number>>
  effective_retrieval_mode?: 'keyword' | 'vector' | 'hybrid' | null
}

export interface DocumentPreview {
  file_name: string | null
  text: string
  kind: 'sections' | 'chunks'
}

export interface VectorIndexStatus {
  operation_id: string | null
  status: 'not_requested' | 'pending' | 'ready' | 'failed' | 'unknown'
  state_version: number | null
  attempt_count: number
  retry_count: number
  execution_claimed: boolean
  current_config_compatible: boolean
  runtime_validation_required: boolean
  resumable: boolean
  retryable: boolean
  error_code: string | null
  error_message: string | null
  updated_at: string | null
  status_url: string | null
  resume_url: string | null
  retry_url: string | null
}

export interface IndexOperationResponse {
  is_current_version?: boolean
  operation_id: string
  document_id: number
  file_name: string | null
  knowledge_base_id: string | null
  text_status: 'persisted'
  state_confirmed: boolean
  vector_index: VectorIndexStatus | null
  status_url: string
  reason: string | null
  resume_applied: boolean
  retry_applied: boolean
}

export interface IndexOperationScope {
  session_id: string
  knowledge_base_id?: string
  user_role?: string
}

export interface DocumentDeletionResponse {
  operation_id: string
  document_id: number
  knowledge_base_id: string
  file_name: string | null
  status: 'pending' | 'failed' | 'completed'
  state_version: number
  attempt_count: number
  execution_claimed: boolean
  state_confirmed: boolean
  retryable: boolean
  error_message: string | null
  created_at: string
  updated_at: string
  started_at: string | null
  completed_at: string | null
  status_url: string
}
