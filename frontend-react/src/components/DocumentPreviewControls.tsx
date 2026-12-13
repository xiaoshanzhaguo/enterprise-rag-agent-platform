import { Download, FileText } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { RefObject } from 'react'
import { formatApiError } from '../api/httpClient'
import { fetchDocumentPreview } from '../api/knowledgeBaseApi'
import type { DocumentPreview } from '../types/knowledgeBase'
import { SessionActionDialog } from './SessionActionDialog'

function downloadText(preview: DocumentPreview) {
  const filename = (preview.file_name || '文档').replace(/\.[^./]+$/, '').replace(/[\\/]/g, '_') || '文档'
  const url = URL.createObjectURL(new Blob([preview.text], { type: 'text/plain;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `${filename}.txt`
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function PreviewDialog({ documentId, knowledgeBaseId, trigger, onClose }: {
  documentId: number; knowledgeBaseId: string; trigger: RefObject<HTMLButtonElement | null>; onClose: () => void
}) {
  const [preview, setPreview] = useState<DocumentPreview | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    fetchDocumentPreview(documentId, knowledgeBaseId, controller.signal).then(value => {
      if (!controller.signal.aborted) setPreview(value)
    }).catch(reason => {
      if (!controller.signal.aborted) setError(formatApiError(reason, '正文加载失败，请重新打开预览。'))
    })
    return () => controller.abort()
  }, [documentId, knowledgeBaseId])

  return <SessionActionDialog title="文档正文预览" busy={false} returnFocusTo={trigger} onClose={onClose}>
    <div className="kb-document-preview">
      {error ? <p className="alert error" role="alert">{error}</p> : preview ? <>
        <p className="kb-preview-note">{preview.file_name || '未命名文档'} · {preview.kind === 'sections' ? '按章节展示提取的文本' : '按文本片段展示，片段之间可能有重叠'}</p>
        <pre tabIndex={0} aria-label="文档正文">{preview.text}</pre>
      </> : <p role="status">正在加载文档正文…</p>}
      {preview ? <div className="session-dialog-actions">
        <button type="button" className="primary-button" onClick={() => downloadText(preview)}>
          <Download size={16} aria-hidden="true" />下载文本
        </button>
      </div> : null}
    </div>
  </SessionActionDialog>
}

export function DocumentPreviewControls({ documentId, knowledgeBaseId }: { documentId: number; knowledgeBaseId: string }) {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  return <>
    <button ref={trigger} type="button" className="ghost-button kb-detail-secondary-action" onClick={() => setOpen(true)}>
      <FileText size={16} aria-hidden="true" />预览正文
    </button>
    {open ? <PreviewDialog documentId={documentId} knowledgeBaseId={knowledgeBaseId} trigger={trigger}
      onClose={() => setOpen(false)} /> : null}
  </>
}
