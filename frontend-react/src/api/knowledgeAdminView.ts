import { groupDocumentVersions } from './documentVersionState'
import type { KnowledgeBaseItem, RagStatusDocument } from '../types/knowledgeBase'

export const MAX_UPLOAD_FILE_BYTES = 2 * 1024 * 1024
export const DOCUMENT_ACCEPT = '.md,.txt,.docx,.doc,.ppt,.pptx,.pdf,.png,.jpg,.jpeg,.webp'
// 将支持的文件后缀转换为集合，便于快速判断文件格式。
const DOCUMENT_EXTENSIONS = new Set(DOCUMENT_ACCEPT.split(','))

/**
 * 判断文件是否为纯文本文档。
 *
 * 当前仅将 Markdown 和 TXT 文件视为纯文本文档，
 * 这两种文件可以直接在浏览器中读取正文。
 */
export function isPlainTextDocument(fileName: string) {
  // 判断文件名是否以 .md 或 .txt 结尾，忽略大小写。
  return /\.(md|txt)$/i.test(fileName)
}

export async function readPlainTextDocument(file: Blob): Promise<string | null> {
  const bytes = await file.arrayBuffer()
  try {
    // 遇到无效 UTF-8 就停止，避免把替换字符写进正文和索引。
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  } catch (error) {
    if (error instanceof TypeError) return null
    throw error
  }
}

/**
 * 校验文档文件是否合法。
 *
 * 职责：检查文件格式、文件是否为空以及文件大小。
 * 校验失败时返回错误提示，校验通过时返回空字符串。
 */
export function documentFileError(file: Pick<File, 'name' | 'size'>) {
  // 提取文件后缀名，统一转换为小写；如果没有匹配到后缀名，则使用空字符串。
  const suffix = /\.[^.]+$/.exec(file.name)?.[0].toLowerCase() ?? ''

  // 检查文件后缀名是否在系统支持的文档格式集合中。
  if (!DOCUMENT_EXTENSIONS.has(suffix))
    return '请选择 Markdown、TXT、Word、PowerPoint、PDF 或 PNG / JPG / WEBP 图片。'

  // 检查文件大小是否为 0 字节。file.size 的单位是字节。
  if (file.size === 0)
    return '文件内容为空，请选择包含正文的文档。'

  // 检查文件大小是否超过系统允许的最大上传限制。
  if (file.size > MAX_UPLOAD_FILE_BYTES)
    return '文件超过 2 MB，请缩小文件后重新选择。'

  // 所有校验通过，返回空字符串。
  return ''
}

export function searchKnowledgeBases(knowledgeBases: KnowledgeBaseItem[], query: string) {
  const keyword = query.trim().toLocaleLowerCase()
  return knowledgeBases.filter(item => item.name.toLocaleLowerCase().includes(keyword))
}

export function searchDocuments<T extends { name: string; primary: RagStatusDocument }>(groups: T[], query: string) {
  const keyword = query.trim().toLocaleLowerCase()
  return groups.filter(({ name, primary }) => name.toLocaleLowerCase().includes(keyword)
    || primary.file_name?.toLocaleLowerCase().includes(keyword))
}

export function knowledgeAdminView(documents: RagStatusDocument[]) {
  const groups = groupDocumentVersions(documents).map(({ id, name, versions }) => {
    const current = versions.find(document => document.is_current_version && document.logical_enabled !== 0
      && document.lifecycle_state !== 'deleting')
    const primary = current ?? versions[0]
    const latest = versions[0]
    const replacement = current && latest !== current && !latest.published_at
      && latest.lifecycle_state !== 'deleting' && ['pending', 'failed'].includes(latest.vector_index?.status ?? '')
      ? latest : undefined
    return { id, name, primary, replacement }
  })
  return {
    groups,
    currentCount: groups.filter(({ primary }) => primary.is_current_version && primary.logical_enabled !== 0
      && primary.lifecycle_state !== 'deleting').length,
  }
}
