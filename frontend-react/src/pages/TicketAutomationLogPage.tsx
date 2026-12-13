import { RefreshCw } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { getTicketDeliveryStatus, listTicketEvents, retryTicketEvent } from '../api/processApi'
import type { TicketDeliveryStatus, TicketEvent } from '../api/processApi'
import { formatApiError } from '../api/httpClient'
import { ExecutionLogTabs } from '../components/ExecutionLogTabs'
import { SessionActionDialog } from '../components/SessionActionDialog'
import { DEFAULT_TABLE_PAGE_SIZE, TablePagination } from '../components/TablePagination'
import { useWorkspaceAccount } from '../components/WorkspaceAccount'
import { ErrorNotice } from '../components/WorkspaceUI'

const statusLabels = { pending: '待发送', sending: '发送中', sent: '已收到回执', failed: '投递待核对' }
const eventLabels = {
  'process_ticket.submitted': '提交审批提醒',
  'process_ticket.approved': '审批通过通知',
  'process_ticket.rejected': '审批驳回通知',
}

export function TicketAutomationLogPage() {
  const { supports_ticket_execution_logs: supportsStatus } = useWorkspaceAccount()
  const [events, setEvents] = useState<TicketEvent[] | null>(null)
  const [delivery, setDelivery] = useState<TicketDeliveryStatus | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  const [loadError, setLoadError] = useState('')
  const [actionError, setActionError] = useState('')
  const [notice, setNotice] = useState('')
  const [pageSize, setPageSize] = useState(DEFAULT_TABLE_PAGE_SIZE)
  const [requestedPage, setRequestedPage] = useState(1)
  const trigger = useRef<HTMLButtonElement>(null)
  const inFlight = useRef(false)
  const selected = events?.find(event => event.event_id === selectedId)
  const page = Math.min(requestedPage, Math.max(1, Math.ceil((events?.length ?? 0) / pageSize)))

  useEffect(() => {
    const controller = new AbortController()
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])
    listTicketEvents(signal).then(items => {
      if (!controller.signal.aborted) { setEvents(items); setLoadError('') }
    }).catch(error => { if (!controller.signal.aborted) setLoadError(formatApiError(error)) })
    if (supportsStatus) getTicketDeliveryStatus(signal).then(status => {
      if (!controller.signal.aborted) setDelivery(status)
    }).catch(() => { if (!controller.signal.aborted) setDelivery(null) })
    return () => controller.abort()
  }, [revision, supportsStatus])

  function refresh() { setRevision(value => value + 1) }

  async function send(event: TicketEvent) {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setActionError('')
    setNotice('')
    try {
      await retryTicketEvent(event.event_id, event.attempts)
      setSelectedId(null)
      setNotice(`${event.ticket_number} 的通知已安排发送，稍后可刷新查看回执。`)
      refresh()
    } catch (error) {
      setActionError(formatApiError(error))
      refresh()
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  return <section className="page-stack record-admin-page">
    <header className="page-header"><h2>执行日志</h2></header>
    <ExecutionLogTabs />
    <section className="panel kb-library" aria-label="工单自动化记录">
      <div className="kb-toolbar ticket-log-toolbar">
        {supportsStatus && <div className="ticket-delivery-summary">
          <strong>{delivery ? (delivery.enabled ? 'Dify 投递已开启' : 'Dify 投递未开启') : '暂未确认 Dify 配置'}</strong>
          {delivery && <small>{!delivery.enabled ? '新事件会保留为待发送。'
            : !delivery.configured ? '请检查 Dify 地址和工作流 API Key。'
              : `审批提醒邮件${delivery.approver_email_enabled ? '已开启' : '未开启'} · 结果通知邮件${delivery.applicant_email_enabled ? '已开启' : '未开启'}`}</small>}
        </div>}
        <button type="button" className="ghost-button" onClick={refresh} disabled={busy}><RefreshCw size={16} aria-hidden="true" />刷新记录</button>
      </div>
      {notice && <p className="ticket-log-notice" role="status">{notice}</p>}
      {loadError ? <ErrorNotice message={loadError} retry={refresh} />
        : !events?.length ? <div className="kb-empty" role="status">{events ? '暂无自动化记录' : '正在读取自动化记录…'}</div>
          : <><div className="admin-table-scroll kb-table-scroll" tabIndex={0} role="region" aria-label="自动化记录列表">
            <table className="admin-table ticket-log-table">
              <thead><tr><th>工单编号</th><th>触发事件</th><th>投递状态</th><th>尝试次数</th><th>操作</th></tr></thead>
              <tbody>{events.slice((page - 1) * pageSize, page * pageSize).map(event => <tr key={event.event_id}>
                <td>{event.ticket_number}</td><td>{eventLabels[event.event_type]}</td>
                <td><span className="ticket-status" data-status={event.status === 'sent' ? 'approved' : event.status === 'failed' ? 'rejected' : 'pending'}>{statusLabels[event.status]}</span></td>
                <td>{event.attempts}</td>
                <td><button className="text-button" type="button" onClick={button => {
                  trigger.current = button.currentTarget
                  setActionError('')
                  setSelectedId(event.event_id)
                }}>查看详情</button></td>
              </tr>)}</tbody>
            </table>
          </div><div className="kb-pagination">
            <TablePagination label="自动化记录分页" total={events.length} page={page} pageSize={pageSize}
              onPageChange={setRequestedPage} onPageSizeChange={size => { setPageSize(size); setRequestedPage(1) }} />
          </div></>}
    </section>
    {selected && <SessionActionDialog title="自动化记录详情" busy={busy} returnFocusTo={trigger} onClose={() => setSelectedId(null)}>
      <div className="ticket-log-detail">
        <dl className="kb-document-facts">
          <div><dt>工单编号</dt><dd className="field-control-surface">{selected.ticket_number}</dd></div>
          <div><dt>触发事件</dt><dd className="field-control-surface">{eventLabels[selected.event_type]}</dd></div>
          <div><dt>事件编号</dt><dd className="field-control-surface">{selected.event_id}</dd></div>
          <div><dt>投递状态</dt><dd className="field-control-surface">{statusLabels[selected.status]}</dd></div>
          {selected.error_message && <div><dt>执行详情</dt><dd className="field-control-surface">{selected.error_message}</dd></div>}
        </dl>
        {selected.status === 'failed' && <p className="muted-text">请先按事件编号核对 Dify 执行记录，再重试。</p>}
        {actionError && <ErrorNotice message={actionError} />}
        {(selected.status === 'pending' || selected.status === 'failed') && <div className="session-dialog-actions">
          <button type="button" className="ghost-button" disabled={busy} onClick={() => setSelectedId(null)}>取消</button>
          <button type="button" className="primary-button" disabled={busy || Boolean(delivery && (!delivery.enabled || !delivery.configured))}
            onClick={() => { void send(selected) }}>{busy ? '提交中…' : selected.status === 'pending' ? '确认发送' : '已核对，重试投递'}</button>
        </div>}
      </div>
    </SessionActionDialog>}
  </section>
}
