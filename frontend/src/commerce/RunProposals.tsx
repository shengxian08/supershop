import { useEffect, useRef, useState } from 'react'
import { CommerceError, confirmedAccessDenied, type Role } from './api'
import type { RunProposal, RunProposalApi, RunProposalPage } from './runProposalApi'

const kinds = { aftersale: '售后申请', cart: '购物车修改', catalog: '商品操作', image: '图片任务', dispatch: '订单发货' }
const states = { confirmed: '申请已提交', pending: '待确认', applied: '已执行', accepted: '已提交任务', rejected: '已拒绝', expired: '已过期', stale: '内容已变化' }

export function RunProposals(props: { api: RunProposalApi; runId: string; role: Role; open: (item: RunProposal) => void; onForbidden: () => void }) {
  return <References key={`${props.runId}:${props.role ?? 'customer'}`} {...props} />
}
function References({ api, runId, role, open, onForbidden }: { api: RunProposalApi; runId: string; role: Role; open: (item: RunProposal) => void; onForbidden: () => void }) {
  const [page, setPage] = useState<RunProposalPage | null>(null), [error, setError] = useState('')
  const [request, setRequest] = useState<{ cursor: string | null; refresh: number }>({ cursor: null, refresh: 0 })
  const [busy, setBusy] = useState(true), [denied, setDenied] = useState(false)
  const lock = useRef(false)
  useEffect(() => {
    const controller = new AbortController()
    void api.read(runId, request.cursor, controller.signal).then(result => {
      if (controller.signal.aborted) return
      if (result.access_role !== role) { setPage(null); setDenied(true); onForbidden(); return }
      setPage(previous => request.cursor && previous ? { ...result, items: [...previous.items, ...result.items.filter(item => !previous.items.some(old => old.kind === item.kind && old.proposal_id === item.proposal_id))] } : result)
    }).catch(cause => {
      if (controller.signal.aborted) return
      if (confirmedAccessDenied(cause) || cause instanceof CommerceError && cause.status === 404) { setPage(null); setDenied(true); onForbidden() }
      setError(cause instanceof CommerceError ? cause.message : '暂时无法读取本次运行的提案。')
    }).finally(() => { if (!controller.signal.aborted) { setBusy(false); lock.current = false } })
    return () => controller.abort()
  }, [api, runId, role, request, onForbidden])
  function load(more: boolean) {
    if (lock.current || denied) return
    lock.current = true; setBusy(true); setError('')
    if (!more) setPage(null)
    setRequest(current => ({ cursor: more ? page?.next_cursor ?? null : null, refresh: current.refresh + 1 }))
  }
  return <section className="run-proposals" aria-label="本次运行的业务提案">
    <h3>本次运行的业务提案</h3>
    <p className="muted">查看当前记录后核对处理；运行失败不代表提案未保存。</p>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {busy && <p role="status">正在读取关联提案…</p>}
    {!busy && !error && !page?.items.length && <p className="muted">暂无关联提案。较早的运行未记录关联，可从“待确认操作”查看。</p>}
    <ul>{page?.items.map(item => <li key={`${item.kind}:${item.proposal_id}`}>
      <strong>{kinds[item.kind]} · {states[item.status]}</strong>
      <time dateTime={item.created_at}>{new Date(item.created_at).toLocaleString('zh-CN')}</time>
      <button type="button" disabled={denied} onClick={() => open(item)}>查看{kinds[item.kind]}提案</button>
    </li>)}</ul>
    <div className="run-proposal-controls"><button type="button" disabled={busy || denied} onClick={() => load(false)}>刷新关联提案</button>
      {page?.has_more && <button type="button" disabled={busy || denied} onClick={() => load(true)}>更多关联提案</button>}</div>
  </section>
}
