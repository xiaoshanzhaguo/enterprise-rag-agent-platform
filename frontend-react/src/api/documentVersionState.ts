import type { RagStatusDocument, KnowledgeBaseCategory } from '../types/knowledgeBase'

export function versionConfirmation(document: RagStatusDocument, action: 'publish' | 'disable') {
  return { action, stateVersion: document.logical_state_version, documentId: document.document_id,
    identity: document.logical_document_id }
}

/**
 * 构造文档上传时的版本及分类附加参数。
 *
 * 职责：
 * 1. 根据逻辑文档 ID 查找该文档的所有已有版本。
 * 2. 优先获取当前版本，否则获取版本号最大的版本。
 * 3. 根据新增或替换场景，决定需要提交的分类、部门及流程状态信息。
 */
export function versionUploadMetadata(
  documents: RagStatusDocument[],
  identity: string,
  category: KnowledgeBaseCategory
) {
  // 根据逻辑文档 ID 筛选出属于同一逻辑文档的所有版本。
  const versions = documents.filter(
    d => d.logical_document_id === identity
  )

  // 优先获取当前版本；如果没有当前版本，则按版本号降序排列，获取版本号最大的文档版本作为参考版本。
  const previous = versions.find(d => d.is_current_version)
    || versions.sort(
      (a, b) => (b.version_number || 1) - (a.version_number || 1)
    )[0]

  // 构造上传请求所需的附加元数据。
  return {
    // 提交当前选择的知识库类型。
    knowledge_base_type: category.knowledge_base_type,

    // 替换文档且知识库类型未发生变化时，不提交部门字段；
    // 新增文档或知识库类型发生变化时，提交所选分类的部门信息。
    department:
      identity && previous?.knowledge_base_type === category.knowledge_base_type
        ? undefined
        : category.department,

    // 替换已有文档时，不提交流程状态；
    // 新增文档时，将流程状态设置为 active。
    process_status: identity ? undefined : 'active',
  }
}

export function groupDocumentVersions(documents: RagStatusDocument[]) {
  const groups = new Map<string, RagStatusDocument[]>()
  for (const document of documents) {
    const key = document.logical_document_id || `document:${document.document_id}`
    groups.set(key, [...(groups.get(key) || []), document])
  }
  return [...groups].map(([id, versions]) => ({ id,
    name: versions[0].display_name || versions[0].file_name || '未命名文档',
    versions: versions.sort((a, b) => (b.version_number || 1) - (a.version_number || 1)),
  }))
}

export function versionPresentation(document: RagStatusDocument) {
  const status = document.vector_index?.status || 'unknown'
  return {
    label: document.is_current_version ? '当前生效' : document.logical_enabled === 0 ? '已停用' : document.published_at ? '历史版本' : '候选版本',
    publishable: document.lifecycle_state !== 'deleting' && !document.is_current_version &&
      (['ready', 'not_requested'].includes(status) || (status === 'unknown' && Boolean(document.published_at))),
    deletable: !document.is_current_version && !document.vector_index?.execution_claimed && document.lifecycle_state !== 'deleting',
  }
}
