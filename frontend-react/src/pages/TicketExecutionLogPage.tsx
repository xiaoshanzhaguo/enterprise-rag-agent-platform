import { FileClock, RefreshCw, Search } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { fetchTicketExecutionDetail, fetchTicketExecutionPage, ticketStatusLabels } from '../api/processApi'
import type { TicketEvent, TicketExecutionDetail, TicketExecutionPage } from '../api/processApi'
import { formatApiError } from '../api/httpClient'
import { formatTime } from '../api/processDisplay'
import { ScopeSelect } from '../components/ScopeSelect'
import { SessionActionDialog } from '../components/SessionActionDialog'
import { DEFAULT_TABLE_PAGE_SIZE, TablePagination } from '../components/TablePagination'
import { ErrorNotice } from '../components/WorkspaceUI'
import { ExecutionLogTabs } from '../components/ExecutionLogTabs'

const deliveryLabels = { pending: '待发送', sending: '发送中', sent: '已收到回执', failed: '投递待核对' }
const eventLabels = {
  'process_ticket.submitted': '提交审批提醒',
  'process_ticket.approved': '审批通过通知',
  'process_ticket.rejected': '审批驳回通知',
}

function DeliveryBadge({ status }: { status: TicketEvent['status'] }) {
  const tone = status === 'sent' ? 'approved' : status === 'failed' ? 'rejected' : 'pending'
  return <span className="ticket-status" data-status={tone}>{deliveryLabels[status]}</span>
}

export function TicketExecutionLogPage() {
  const [params, setParams] = useSearchParams()
  const [reference, setReference] = useState(() => params.get('reference') || '')
  const approvalStatus = params.get('approval_status') || ''
  const deliveryStatus = params.get('delivery_status') || ''
  const requestedPage = Number(params.get('page'))
  const page = Number.isInteger(requestedPage) && requestedPage > 0 && requestedPage <= 100000 ? requestedPage : 1
  const [pageSize, setPageSize] = useState(DEFAULT_TABLE_PAGE_SIZE)
  const [result, setResult] = useState<{ key: string; data?: TicketExecutionPage; error?: string } | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [revision, setRevision] = useState(0)
  const detailTrigger = useRef<HTMLButtonElement>(null)
  const query = new URLSearchParams({ page: String(page), page_size: String(pageSize) })
  if (reference.trim()) query.set('reference', reference.trim())
  if (approvalStatus) query.set('approval_status', approvalStatus)
  if (deliveryStatus) query.set('delivery_status', deliveryStatus)
  const search = query.toString()
  const key = `${revision}:${search}`
  const current = result?.key === key ? result : null
  const loading = !current
  const { data, error } = current ?? {}

  useEffect(() => {
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      fetchTicketExecutionPage(new URLSearchParams(search), AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]))
        .then(data => { if (!controller.signal.aborted) setResult({ key, data }) })
        .catch(reason => {
          if (!controller.signal.aborted) setResult({ key, error: formatApiError(reason, '执行日志暂不可用。') })
        })
    }, 250)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [key, search])

  function changeQuery(values: Record<string, string>, replace = false) {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next, { replace })
  }

  const filtered = Boolean(reference || approvalStatus || deliveryStatus)
  return <section className="page-stack record-admin-page">
    <header className="page-header"><h2>执行日志</h2></header>
    <ExecutionLogTabs />
    <section className="panel kb-library" aria-label="工单执行日志">
      <div className="kb-toolbar ticket-log-toolbar">
        <label className="kb-search"><Search size={17} aria-hidden="true" />
          <input type="search" maxLength={64} aria-label="工单编号" placeholder="输入工单编号" value={reference}
            onChange={event => {
              setReference(event.target.value)
              if (params.has('page') || params.has('reference')) changeQuery({ reference: '', page: '' }, true)
            }} />
        </label>
        <ScopeSelect label="审批状态" hideLabel icon={<FileClock size={16} aria-hidden="true" />} value={approvalStatus}
          options={[{ value: '', label: '全部审批状态' }, ...Object.entries(ticketStatusLabels).map(([value, label]) => ({ value, label }))]}
          onChange={value => changeQuery({ approval_status: value, page: '' })} />
        <ScopeSelect label="投递状态" hideLabel value={deliveryStatus}
          options={[{ value: '', label: '全部投递状态' }, ...Object.entries(deliveryLabels).map(([value, label]) => ({ value, label })), { value: 'none', label: '无投递记录' }]}
          onChange={value => changeQuery({ delivery_status: value, page: '' })} />
        {filtered && <button type="button" className="text-button"
          onClick={() => {
            setReference('')
            changeQuery({ reference: '', approval_status: '', delivery_status: '', page: '' })
          }}>清除筛选</button>}
        <button type="button" className="ghost-button" disabled={loading} onClick={() => setRevision(v => v + 1)}>
          <RefreshCw size={16} aria-hidden="true" />刷新日志
        </button>
      </div>
      {loading ? <div className="kb-empty" role="status">正在读取执行日志…</div> : error ? <ErrorNotice message={error} retry={() => setRevision(v => v + 1)} />
        : !data ? null : <>
          {!data.items.length ? <div className="kb-empty"><h3>{filtered ? '没有符合条件的记录' : '暂无工单执行日志'}</h3></div>
            : <div className="admin-table-scroll kb-table-scroll" tabIndex={0} role="region" aria-label="工单日志列表"><table className="admin-table ticket-log-table">
              <caption className="sr-only">工单审批和自动化投递日志</caption>
              <thead><tr><th>工单</th><th>申请人</th><th>创建时间</th><th>审批状态</th><th>Dify 投递</th><th>操作</th></tr></thead>
              <tbody>{data.items.map(row => <tr key={row.request_id}>
                <td><strong>{row.application_type || '未指定类型'}</strong><code>{row.ticket_number}</code></td>
                <td><strong>{row.applicant || '—'}</strong><small>{row.department || '—'}</small></td>
                <td>{formatTime(row.created_at)}</td>
                <td><span className="ticket-status" data-status={row.status}>{ticketStatusLabels[row.status]}</span></td>
                <td>{row.delivery_statuses.length ? <div className="ticket-log-statuses">
                  {row.delivery_statuses.map(status => <DeliveryBadge key={status} status={status} />)}
                </div> : '无投递记录'}</td>
                <td><button type="button" className="text-button" aria-label={`查看 ${row.ticket_number} 的详情`} onClick={event => {
                  detailTrigger.current = event.currentTarget
                  setSelected(row.request_id)
                }}>查看详情</button></td>
              </tr>)}</tbody>
            </table></div>}
          {(data.total > 0 || page > 1) && <div className="kb-pagination"><TablePagination label="执行日志分页" total={data.total} page={page} pageSize={pageSize}
            onPageChange={next => changeQuery({ page: String(Math.max(1, next)) })}
            onPageSizeChange={size => { setPageSize(size); changeQuery({ page: '' }) }} /></div>}
        </>}
    </section>
    {selected && <SessionActionDialog title="执行日志详情" busy={false} returnFocusTo={detailTrigger} onClose={() => setSelected(null)}>
      <TicketLogDetail key={selected} id={selected} />
    </SessionActionDialog>}
  </section>
}

function TicketLogDetail({ id }: { id: string }) {
  const [detail, setDetail] = useState<TicketExecutionDetail | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    fetchTicketExecutionDetail(id, AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]))
      .then(result => { if (!controller.signal.aborted) setDetail(result) })
      .catch(reason => { if (!controller.signal.aborted) setError(formatApiError(reason, '执行详情暂不可用。')) })
    return () => controller.abort()
  }, [id, revision])

  if (error) return <ErrorNotice message={error} retry={() => { setError(''); setRevision(v => v + 1) }} />
  if (!detail) return <p role="status">正在读取详情…</p>
  const { ticket, events } = detail
  return <div className="ticket-log-detail">
    <dl className="kb-document-facts">
      <div><dt>工单编号</dt><dd className="field-control-surface">{ticket.ticket_number}</dd></div>
      <div><dt>审批状态</dt><dd className="field-control-surface"><span className="ticket-status" data-status={ticket.status}>{ticketStatusLabels[ticket.status]}</span></dd></div>
      <div><dt>申请编号</dt><dd className="field-control-surface">{ticket.request_id}</dd></div>
      <div><dt>申请类型</dt><dd className="field-control-surface">{ticket.fields.application_type || '—'}</dd></div>
      <div><dt>申请人</dt><dd className="field-control-surface">{ticket.fields.applicant || '—'}</dd></div>
      <div><dt>审批人</dt><dd className="field-control-surface">{ticket.approver_name || '—'}</dd></div>
      <div><dt>申请时间</dt><dd className="field-control-surface">{formatTime(ticket.created_at)}</dd></div>
      <div><dt>审批时间</dt><dd className="field-control-surface">{formatTime(ticket.decided_at)}</dd></div>
      {ticket.decision_note && <div><dt>审批意见</dt><dd className="field-control-surface">{ticket.decision_note}</dd></div>}
    </dl>
    <h4>Dify 投递记录</h4>
    {events.length ? <ul className="ticket-log-events">
      {events.map(event => <li key={event.event_id}>
        <div className="ticket-log-statuses"><strong>{eventLabels[event.event_type]}</strong><DeliveryBadge status={event.status} /></div>
        <small>{formatTime(event.updated_at)} · 尝试 {event.attempts} 次</small>
        {event.error_message && <p>{event.error_message}</p>}
      </li>)}
    </ul> : <p>无投递记录</p>}
  </div>
}
